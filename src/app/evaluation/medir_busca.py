"""`poetry run medir-busca`: Hit@5 e latência da busca híbrida, antiga × nova (specs/004-rag-busca-hibrida).

Mede só a etapa de recuperação (sem geração), no mesmo banco e com os mesmos vetores para as duas buscas:
- Hit@5 das perguntas G01–G13 do `saudeconecta_v2` sobre o relatório de referência fixo (FR-014);
- p50/p95 num corpus sintético de ~10 mil itens numa base (FR-015).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import random
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import delete, insert, select, text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.sql.expression import ClauseElement, Executable

from app.core.tenant_db import get_tenant_session_factory
from app.evaluation.busca_legada import buscar_legada
from app.evaluation.hit_at_k import hit_at_k
from app.evaluation.scenario import SCENARIOS_DIR, load_scenario
from app.models.content_environment import ContentEnvironmentEnum
from app.models.knowledge_base import KnowledgeBase
from app.models.legal_chunk import LegalChunk
from app.models.legal_document import LegalDocument, LegalDocumentProcessingStatusEnum
from app.services.document_processing import request_embeddings_batch
from app.services.retrieval_service import (
    RetrievalParams,
    RetrievalService,
    forced_hnsw,
    lexical_statement,
    lexical_tsquery,
    vector_statement,
)

logger = logging.getLogger(__name__)

DIMENSAO = 1536
# bge-m3 gera 1024 posições; o projeto completa com zeros até 1536 (normalize_embedding).
DIMENSAO_MODELO = 1024
VOCABULARIO = (
    "consentimento titular dados pessoais sensíveis saúde eliminação retenção prazo segurança incidente "
    "encarregado compartilhamento parceiro transferência internacional finalidade base legal anonimização "
    "portabilidade acesso correção auditoria registro tratamento controlador operador cookies marketing "
    "criança adolescente biometria genético prontuário paciente médico vídeo gravação agendamento pagamento"
).split()


def gerar_corpus_sintetico(n: int, *, semente: int) -> list[tuple[str, list[float]]]:
    """`n` itens (texto com vocabulário jurídico sorteado, vetor aleatório normalizado), repetíveis pela semente."""
    rnd = random.Random(semente)
    corpus: list[tuple[str, list[float]]] = []
    for _ in range(n):
        texto = " ".join(rnd.choices(VOCABULARIO, k=rnd.randint(12, 40)))
        valores = [rnd.gauss(0.0, 1.0) for _ in range(DIMENSAO_MODELO)]
        norma = math.sqrt(sum(v * v for v in valores))
        corpus.append((texto, [v / norma for v in valores] + [0.0] * (DIMENSAO - DIMENSAO_MODELO)))
    return corpus


def percentil(valores: Sequence[float], p: float) -> float:
    """Percentil com interpolação linear (mesma definição do `numpy.percentile` padrão)."""
    ordenados = sorted(valores)
    if len(ordenados) == 1:
        return ordenados[0]
    posicao = (len(ordenados) - 1) * p / 100
    baixo = math.floor(posicao)
    alto = math.ceil(posicao)
    return ordenados[baixo] + (ordenados[alto] - ordenados[baixo]) * (posicao - baixo)


def medir_latencia(funcao: Callable[[Any], object], consultas: Sequence[Any]) -> dict[str, float]:
    """Chama `funcao` uma vez por consulta e devolve p50/p95 (ms) e o número de consultas."""
    tempos: list[float] = []
    for consulta in consultas:
        inicio = time.perf_counter()
        funcao(consulta)
        tempos.append((time.perf_counter() - inicio) * 1000)
    return {"p50": round(percentil(tempos, 50), 2), "p95": round(percentil(tempos, 95), 2), "n": len(tempos)}


# --- comando ---------------------------------------------------------------------------------------------

REFERENCIA = SCENARIOS_DIR / "saudeconecta_v2" / "relatorio_referencia.json"
CENARIO = SCENARIOS_DIR / "saudeconecta_v2"
DEFAULT_SAIDA = Path(__file__).resolve().parents[3] / "docs" / "avaliacao" / "resultados"
AQUECIMENTO = 3

Busca = Callable[[Session, list[float], str, UUID], list[dict[str, Any]]]


def _busca_legada(session: Session, vetor: list[float], pergunta: str, kb_id: UUID) -> list[dict[str, Any]]:
    return buscar_legada(
        session, vetor, pergunta, environment=ContentEnvironmentEnum.PUBLISHED, knowledge_base_id=kb_id
    )


def _busca_nova(session: Session, vetor: list[float], pergunta: str, kb_id: UUID) -> list[dict[str, Any]]:
    return RetrievalService(session).retrieve(
        vetor, pergunta, environment=ContentEnvironmentEnum.PUBLISHED, knowledge_base_id=kb_id, params=RetrievalParams()
    )


BUSCAS: dict[str, Busca] = {"legada": _busca_legada, "nova": _busca_nova}


@dataclass
class Dependencias:
    embed: Callable[[list[str]], list[list[float]]]
    session: Session


def _base(session: Session, nome: str) -> tuple[UUID, UUID] | None:
    row = session.execute(
        select(KnowledgeBase.id, LegalDocument.id)
        .join(LegalDocument, LegalDocument.knowledge_base_id == KnowledgeBase.id)
        .where(KnowledgeBase.name == nome, KnowledgeBase.deleted_at.is_(None), LegalDocument.deleted_at.is_(None))
    ).first()
    return (row[0], row[1]) if row else None


def _criar_base(session: Session, nome: str, itens: Iterable[dict[str, Any]]) -> tuple[UUID, UUID]:
    kb = KnowledgeBase(name=nome, description="Base criada pelo comando medir-busca (specs/004).")
    session.add(kb)
    session.flush()
    documento = LegalDocument(
        knowledge_base_id=kb.id,
        title=nome,
        environment=ContentEnvironmentEnum.PUBLISHED,
        processing_status=LegalDocumentProcessingStatusEnum.COMPLETED,
    )
    session.add(documento)
    session.flush()
    lote: list[dict[str, Any]] = []
    for item in itens:
        lote.append({"document_id": documento.id, **item})
        if len(lote) == 500:
            session.execute(insert(LegalChunk), lote)
            lote = []
    if lote:
        session.execute(insert(LegalChunk), lote)
    session.commit()
    return kb.id, documento.id


def _remover_base(session: Session, kb_id: UUID) -> None:
    session.execute(delete(LegalDocument).where(LegalDocument.knowledge_base_id == kb_id))  # itens em cascata
    session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == kb_id))
    session.commit()


def _indexar_referencia(deps: Dependencias, itens: list[dict[str, Any]]) -> tuple[UUID, dict[str, str | None]]:
    """Base com o relatório de referência (reaproveitada se o conteúdo for o mesmo); mapa conteúdo → violação."""
    conteudo = json.dumps(itens, ensure_ascii=False, sort_keys=True)
    nome = f"medir-busca-referencia-{hashlib.sha256(conteudo.encode()).hexdigest()[:10]}"
    existente = _base(deps.session, nome)
    if existente is None:
        vetores = deps.embed([item["content"] for item in itens])
        kb_id, _ = _criar_base(
            deps.session,
            nome,
            (
                {"content": item["content"], "section": item["section"], "article": item["article"], "embedding": vetor}
                for item, vetor in zip(itens, vetores, strict=True)
            ),
        )
        logger.info("Base de referência criada (%d itens)", len(itens))
    else:
        kb_id = existente[0]
        logger.info("Base de referência reaproveitada")
    return kb_id, {item["content"]: item["violation_id"] for item in itens}


def _medir_hit(deps: Dependencias, kb_id: UUID, mapa: dict[str, str | None]) -> dict[str, Any]:
    perguntas = load_scenario(CENARIO).golden.questions
    vetores = deps.embed([q.question for q in perguntas])
    anotadas = [{"id": q.id, "violation_id": q.violation_id} for q in perguntas]
    resultado: dict[str, Any] = {}
    for nome, busca in BUSCAS.items():
        recuperados = {
            q.id: [mapa.get(item["content"]) for item in busca(deps.session, vetor, q.question, kb_id)]
            for q, vetor in zip(perguntas, vetores, strict=True)
        }
        deps.session.rollback()  # cada busca nova abre transação (SET LOCAL); não acumula
        resultado[nome] = hit_at_k(anotadas, recuperados, k=5)
    return resultado


class _Explain(Executable, ClauseElement):
    inherit_cache = False

    def __init__(self, statement: ClauseElement) -> None:
        self.statement = statement


@compiles(_Explain)
def _compile_explain(element: _Explain, compiler: Any, **kw: Any) -> str:
    return "EXPLAIN " + compiler.process(element.statement, **kw)


def _resumo_plano(session: Session, statement: ClauseElement) -> dict[str, Any]:
    linhas = list(session.execute(_Explain(statement)).scalars())
    # Só os nós do plano (sem o vetor literal da consulta, que ocupa milhares de caracteres).
    nos = [linha.split("  (cost=")[0].strip().lstrip("-> ").strip() for linha in linhas if "(cost=" in linha]
    texto = "\n".join(nos)
    return {
        "nos": nos,
        "usa_hnsw": "idx_legal_embedding" in texto,
        "usa_gin": "idx_legal_tsv" in texto,
        "usa_indice_documento": "idx_legal_chunks_document_id" in texto,
        "seq_scan": "Seq Scan on legal_chunks" in texto,
    }


def _planos(session: Session, documento_id: UUID, vetor: list[float], pergunta: str) -> dict[str, Any]:
    session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    tsquery = lexical_tsquery(session, pergunta, [documento_id])
    params = RetrievalParams()
    with forced_hnsw(session):  # como o serviço executa a parte vetorial
        vetorial = _resumo_plano(session, vector_statement(vetor, [documento_id], params.candidates_per_part))
    plano = {
        "vetorial": vetorial,
        # None: todos os lexemas da consulta são comuns na base e o serviço pula a parte léxica
        "lexica": None
        if tsquery is None
        else _resumo_plano(session, lexical_statement(tsquery, vetor, [documento_id], params.candidates_per_part)),
    }
    session.rollback()
    return plano


def _medir_sintetico(deps: Dependencias, n: int, consultas: int, semente: int, manter: bool) -> dict[str, Any]:
    nome = f"medir-busca-sintetico-{n}-{semente}"
    existente = _base(deps.session, nome)
    if existente is None:
        inicio = time.perf_counter()
        kb_id, documento_id = _criar_base(
            deps.session,
            nome,
            ({"content": texto, "embedding": vetor} for texto, vetor in gerar_corpus_sintetico(n, semente=semente)),
        )
        deps.session.execute(text("ANALYZE legal_chunks"))
        deps.session.commit()
        logger.info("Base sintética criada: %d itens em %.0f s", n, time.perf_counter() - inicio)
    else:
        kb_id, documento_id = existente
        logger.info("Base sintética reaproveitada (%d itens)", n)

    amostra = gerar_corpus_sintetico(consultas + AQUECIMENTO, semente=semente + 1)
    perguntas = [(vetor, " ".join(texto.split()[:8])) for texto, vetor in amostra]
    latencia: dict[str, Any] = {}
    for nome_busca, busca in BUSCAS.items():
        for vetor, pergunta in perguntas[:AQUECIMENTO]:
            busca(deps.session, vetor, pergunta, kb_id)
            deps.session.rollback()

        def _uma(consulta: tuple[list[float], str], busca: Busca = busca) -> None:
            busca(deps.session, consulta[0], consulta[1], kb_id)
            deps.session.rollback()

        latencia[nome_busca] = medir_latencia(_uma, perguntas[AQUECIMENTO:])
    plano = {"nova": _planos(deps.session, documento_id, perguntas[0][0], perguntas[0][1])}
    if not manter:
        _remover_base(deps.session, kb_id)
    return {"latencia_ms": latencia, "plano": plano}


def executar(
    deps: Dependencias, *, sintetico: int, consultas: int, semente: int, manter: bool, saida: Path, commit: str | None
) -> dict[str, Any]:
    itens = json.loads(REFERENCIA.read_text(encoding="utf-8"))["itens"]
    kb_id, mapa = _indexar_referencia(deps, itens)
    resultado: dict[str, Any] = {
        "commit": commit,
        "executado_em": datetime.now(UTC).isoformat(timespec="seconds"),
        "config": asdict(RetrievalParams()),
        "hit_at_5": _medir_hit(deps, kb_id, mapa),
        "latencia_ms": None,
        "plano": None,
        "corpus_sintetico": sintetico,
    }
    if sintetico > 0 and consultas > 0:
        resultado.update(_medir_sintetico(deps, sintetico, consultas, semente, manter))

    saida.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d-%H%M%S")
    arquivo = saida / f"{stamp}-busca-{commit or 'sem-commit'}.json"
    arquivo.write_text(json.dumps(resultado, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _imprimir(resultado, arquivo)
    return resultado


def _imprimir(resultado: dict[str, Any], arquivo: Path) -> None:
    for nome, hit in resultado["hit_at_5"].items():
        erros = sorted(q for q, ok in hit["por_pergunta"].items() if not ok)
        print(f"Hit@5 {nome}: {hit['valor']:.2f} ({hit['acertos']}/{hit['total']}); erros: {', '.join(erros) or '-'}")
    for nome, lat in (resultado["latencia_ms"] or {}).items():
        print(
            f"Latência {nome} ({resultado['corpus_sintetico']} itens, {lat['n']} consultas): p50 {lat['p50']} ms, p95 {lat['p95']} ms"
        )
    print(f"Resultado: {arquivo}")


class _OllamaIndisponivel(Exception):
    pass


def _embed_ollama(textos: list[str]) -> list[list[float]]:
    try:
        return request_embeddings_batch(textos)
    except (RuntimeError, OSError) as exc:  # call_ollama_json embrulha URLError/HTTPError em RuntimeError
        raise _OllamaIndisponivel(type(exc).__name__) from exc


def _tenant_session(slug: str) -> Session | None:
    from app.core.control_db import ControlSessionLocal
    from app.repositories.clients_repository import get_client_by_slug

    with ControlSessionLocal() as control:
        client = get_client_by_slug(control, slug)
    if client is None:
        return None
    return get_tenant_session_factory(str(client["db_name"]))()


def _git_commit() -> str | None:
    try:
        saida = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=DEFAULT_SAIDA.parents[2],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return saida.stdout.strip() or None


def _erro(mensagem: str) -> int:
    print(f"medir-busca: {mensagem}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="medir-busca", description="Hit@5 e latência da busca híbrida, antiga × nova (feature 004)"
    )
    parser.add_argument("--client-slug", required=True, help="tenant onde as bases de medição são criadas")
    parser.add_argument("--sintetico", type=int, default=10_000, help="itens da base sintética (padrão 10000)")
    parser.add_argument("--consultas", type=int, default=200, help="consultas medidas por busca (padrão 200)")
    parser.add_argument("--sem-sintetico", action="store_true", help="mede só o Hit@5")
    parser.add_argument("--manter", action="store_true", help="não remove a base sintética no fim")
    parser.add_argument("--semente", type=int, default=42)
    parser.add_argument("--saida", type=Path, default=DEFAULT_SAIDA)
    args = parser.parse_args(argv)

    if not REFERENCIA.is_file():
        return _erro(f"arquivo não encontrado: {REFERENCIA.name}")
    session = _tenant_session(args.client_slug)
    if session is None:
        return _erro(f"tenant não encontrado: {args.client_slug}")
    try:
        deps = Dependencias(embed=_embed_ollama, session=session)
        try:
            executar(
                deps,
                sintetico=0 if args.sem_sintetico else args.sintetico,
                consultas=args.consultas,
                semente=args.semente,
                manter=args.manter,
                saida=args.saida,
                commit=_git_commit(),
            )
        except _OllamaIndisponivel as exc:
            return _erro(f"Ollama indisponível ou sem o modelo de embeddings ({exc})")
    finally:
        session.close()
    return 0
