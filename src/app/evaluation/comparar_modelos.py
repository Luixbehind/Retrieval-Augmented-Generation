"""`poetry run comparar-modelos`: compara modelos locais na análise e no chat (specs/005-rag-modelo-llm).

Contrato: specs/005-rag-modelo-llm/contracts/cli-comparar-modelos.md. Chama os serviços direto, trocando o
modelo entre rodadas (a API só lê a configuração ao iniciar). Cada rodada vira um JSON; as já gravadas são
puladas. Por privacidade, os JSONs e o terminal têm só métricas e ids, nunca textos.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import mean
from typing import Any

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.generation import analysis_generation, chat_generation
from app.evaluation.cli import TERMO_POR_CENARIO
from app.evaluation.matching import compare, count_false_positives
from app.evaluation.medir_busca import (
    CENARIO,
    REFERENCIA,
    Dependencias,
    _indexar_referencia,
    _remover_base,
    _tenant_session,
)
from app.evaluation.scenario import SCENARIOS_DIR, load_scenario
from app.models.content_environment import ContentEnvironmentEnum
from app.models.knowledge_base import KnowledgeBase
from app.models.legal_document import LegalDocument, LegalDocumentProcessingStatusEnum
from app.prompts.lgpd_analysis import ANALYSIS_PROMPTS
from app.services.answer_generation import stream_report_answer
from app.services.document_processing import (
    extract_document_text,
    normalize_embedding,
    request_embedding,
    request_embeddings_batch,
)
from app.services.evaluation_service import RAGAS_METRIC_NAMES, _run_ragas
from app.services.lgpd_compliance_service import run_lgpd_compliance_analysis, start_lgpd_compliance_analysis
from app.services.lgpd_retrieval import count_ingested
from app.services.retrieval_service import RetrievalParams, RetrievalService

BASE = "mistral"
MODELOS = (BASE, "qwen2.5:7b-instruct", "qwen3.5:9b", "gemma4:12b", "qwen3:14b")
COM_RACIOCINIO = frozenset({"qwen3.5:9b", "gemma4:12b", "qwen3:14b"})
JUIZ = "ministral-3:8b"
CENARIO_VIOLACOES, CENARIO_CONTROLE = "saudeconecta_v2", "controle_conforme"
LIMITE_ANALISE_S = 600.0
LIMITE_PRIMEIRO_TOKEN_S = 5.0
DEFAULT_SAIDA = Path(__file__).resolve().parents[3] / "docs" / "avaliacao" / "comparativo-modelos"


# --- regras de escolha (funções puras) -------------------------------------------------------------------


@dataclass(frozen=True)
class ResumoAnalise:
    modelo: str
    think: bool
    prompt: str
    rodadas: int  # rodadas com os dois cenários concluídos
    falhas: int
    recall: float | None
    recall_faixa: tuple[float, float] | None
    falsos_positivos: float | None
    fp_faixa: tuple[int, int] | None
    segundos: float | None
    segundos_max: float | None
    memoria_gb: float | None
    gpu: float | None  # fração do modelo na GPU


@dataclass(frozen=True)
class ResumoChat:
    modelo: str
    rodadas: int  # rodadas em que o juiz deu nota de faithfulness
    falhas: int
    cabe_na_gpu: bool
    com_nota: tuple[int, int]  # respostas com nota de faithfulness, de quantas
    metricas: dict[str, float | None]
    faithfulness_faixa: tuple[float, float] | None
    primeiro_token_max: float | None
    segundos: float | None
    memoria_gb: float | None


@dataclass(frozen=True)
class Escolha:
    vencedor: Any | None
    eliminados: dict[str, str]  # rótulo da configuração → motivo


def rotulo(modelo: str, think: bool = False, prompt: str = "atual") -> str:
    return modelo + (" +raciocínio" if think else "") + (" +prompt novo" if prompt == "novo" else "")


def _faixa(valores: list) -> tuple | None:
    return (min(valores), max(valores)) if valores else None


def _media(valores: list) -> float | None:
    return mean(valores) if valores else None


def resumir_analise(rodadas: Iterable[dict[str, Any]]) -> list[ResumoAnalise]:
    grupos: dict[tuple[str, bool, str], list[dict[str, Any]]] = {}
    for r in rodadas:
        grupos.setdefault((r["modelo"], r["think"], r["prompt"]), []).append(r)
    resumos = []
    for (modelo, think, prompt), itens in grupos.items():
        ok = [r for r in itens if r["status"] == "ok"]
        recalls = [r["recall"] for r in ok if r["cenario"] == CENARIO_VIOLACOES]
        fps = [r["falsos_positivos"] for r in ok if r["cenario"] == CENARIO_CONTROLE]
        memoria = [r["memoria"] for r in ok if r["memoria"]]
        resumos.append(
            ResumoAnalise(
                modelo=modelo,
                think=think,
                prompt=prompt,
                rodadas=min(len(recalls), len(fps)),
                falhas=len(itens) - len(ok),
                recall=_media(recalls),
                recall_faixa=_faixa(recalls),
                falsos_positivos=_media(fps),
                fp_faixa=_faixa(fps),
                segundos=_media([r["segundos"] for r in ok]),
                # Inclui as falhas: um estouro de tempo aparece como falha.
                segundos_max=max((r["segundos"] for r in itens), default=None),
                memoria_gb=_media([m["total"] / 1e9 for m in memoria]),
                gpu=_media([m["gpu"] / m["total"] for m in memoria]),
            )
        )
    return resumos


def _motivo_analise(r: ResumoAnalise, fp_base: float | None, rodadas: int) -> str | None:
    if r.segundos_max is not None and r.segundos_max >= LIMITE_ANALISE_S:
        return f"análise de {r.segundos_max:.0f} s (limite {LIMITE_ANALISE_S:.0f} s)"
    if r.falhas:
        return f"{r.falhas} análise(s) com falha"
    if r.rodadas < rodadas:
        return f"só {r.rodadas} de {rodadas} rodadas"
    if fp_base is not None and r.falsos_positivos > fp_base:
        return f"falsos positivos médios {r.falsos_positivos:.2f} > {fp_base:.2f} do {BASE}"
    return None


def escolher_analise(resumos: list[ResumoAnalise], *, rodadas: int = 3) -> Escolha:
    """Maior recall médio com o prompt atual entre os que passam nos limites; desempate por menos falsos
    positivos e depois menor tempo. Sem vencedor, quem chama mantém o modelo base."""
    candidatos = [r for r in resumos if r.prompt == "atual"]
    fp_base = next((r.falsos_positivos for r in candidatos if r.modelo == BASE and not r.think), None)
    if fp_base is None:
        return Escolha(None, {"todos": f"sem falsos positivos do {BASE} para comparar; meça o {BASE} antes"})
    eliminados, aptos = {}, []
    for r in candidatos:
        if motivo := _motivo_analise(r, fp_base, rodadas):
            eliminados[rotulo(r.modelo, r.think)] = motivo
        else:
            aptos.append(r)
    vencedor = min(aptos, key=lambda r: (-r.recall, r.falsos_positivos, r.segundos), default=None)
    return Escolha(vencedor, eliminados)


def adotar_prompt_novo(atual: ResumoAnalise, novo: ResumoAnalise, *, rodadas: int = 3) -> tuple[bool, str]:
    """No vencedor: só se o recall médio subir e os falsos positivos médios não aumentarem."""
    if motivo := _motivo_analise(novo, None, rodadas):
        return False, motivo
    if atual.recall is None or atual.falsos_positivos is None:
        return False, "sem medida do prompt atual para comparar"
    if novo.recall <= atual.recall:
        return False, f"recall médio não subiu ({atual.recall:.3f} → {novo.recall:.3f})"
    if novo.falsos_positivos > atual.falsos_positivos:
        return False, f"falsos positivos médios aumentaram ({atual.falsos_positivos:.2f} → {novo.falsos_positivos:.2f})"
    return True, f"recall médio subiu ({atual.recall:.3f} → {novo.recall:.3f}) sem mais falsos positivos"


def resumir_chat(rodadas: Iterable[dict[str, Any]]) -> list[ResumoChat]:
    grupos: dict[str, list[dict[str, Any]]] = {}
    for r in rodadas:
        grupos.setdefault(r["modelo"], []).append(r)
    resumos = []
    for modelo, itens in grupos.items():
        ok = [r for r in itens if r["status"] == "ok"]
        notas = {
            nome: [r["ragas"][nome] for r in ok if r["ragas"].get(nome) is not None] for nome in RAGAS_METRIC_NAMES
        }
        resumos.append(
            ResumoChat(
                modelo=modelo,
                rodadas=len(notas["faithfulness"]),
                com_nota=(
                    sum(r["perguntas_com_nota"]["faithfulness"] for r in ok),
                    sum(len(r["resposta_s"]) for r in ok),
                ),
                falhas=sum(r["status"] == "falhou" for r in itens),
                cabe_na_gpu=all(r["status"] != "nao_cabe" for r in itens),
                metricas={nome: _media(valores) for nome, valores in notas.items()},
                faithfulness_faixa=_faixa(notas["faithfulness"]),
                primeiro_token_max=max((t for r in ok for t in r["primeiro_token_s"]), default=None),
                segundos=_media([t for r in ok for t in r["resposta_s"]]),
                memoria_gb=_media([r["memoria"]["total"] / 1e9 for r in itens if r.get("memoria")]),
            )
        )
    return resumos


def escolher_chat(resumos: list[ResumoChat], *, rodadas: int = 3) -> Escolha:
    """Maior faithfulness média; desempate por answer relevancy e depois menor tempo."""
    eliminados, aptos = {}, []
    for r in resumos:
        if not r.cabe_na_gpu:
            eliminados[r.modelo] = "não cabe inteiro na GPU junto com o modelo de embeddings"
        elif r.falhas:
            eliminados[r.modelo] = f"{r.falhas} rodada(s) com falha"
        elif r.rodadas < rodadas:
            eliminados[r.modelo] = f"só {r.rodadas} de {rodadas} rodadas com nota"
        elif r.primeiro_token_max >= LIMITE_PRIMEIRO_TOKEN_S:
            eliminados[r.modelo] = f"primeiro token em {r.primeiro_token_max:.1f} s (limite 5 s)"
        else:
            aptos.append(r)
    vencedor = min(
        aptos,
        key=lambda r: (-r.metricas["faithfulness"], -(r.metricas["answer_relevancy"] or 0.0), r.segundos),
        default=None,
    )
    return Escolha(vencedor, eliminados)


# --- Ollama ----------------------------------------------------------------------------------------------


def _ollama(path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    request = urllib.request.Request(
        settings.ollama_base_url.rstrip("/") + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read())


class OllamaIndisponivel(RuntimeError):
    """O Ollama caiu: interrompe o comando sem gravar a rodada, que não diz nada sobre o modelo."""


def _queda_do_ollama(exc: BaseException | None) -> bool:
    """Falha de conexão em qualquer ponto da cadeia. Estouro de tempo não conta: é lentidão do modelo."""
    while exc is not None:
        if isinstance(exc, ConnectionError):
            return True
        if isinstance(exc, httpx.TransportError) and not isinstance(exc, httpx.TimeoutException):
            return True
        if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, ConnectionError):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def _erro_de_conexao(mensagem: str) -> bool:
    """O mesmo, para a análise, que só guarda a mensagem do erro."""
    queda = re.search(r"urlopen error|WinError 100\d\d|Remote end closed|Connection (?:reset|refused)", mensagem)
    return bool(queda) and "timed out" not in mensagem


def _nome(modelo: str) -> str:
    return modelo if ":" in modelo else f"{modelo}:latest"


def _carregados() -> dict[str, dict[str, int]]:
    return {
        m["name"]: {"total": int(m["size"]), "gpu": int(m.get("size_vram") or 0)}
        for m in _ollama("/api/ps").get("models", [])
    }


def _na_gpu(medida: dict[str, int] | None, tamanho: int) -> bool:
    """Modelo inteiro na GPU. Para alguns modelos (gemma4 no Ollama 0.40) o `/api/ps` informa só uma parte
    pequena da memória, toda na GPU; menos da metade do arquivo do modelo não é uma medida confiável."""
    return medida is not None and medida["gpu"] >= medida["total"] and medida["total"] >= tamanho / 2


def _descarregar_outros(modelo: str) -> None:
    """Libera a memória dos modelos da rodada anterior; o de embeddings faz parte da medição e fica."""
    for nome in _carregados():
        if nome not in (_nome(modelo), _nome(settings.embedding_model)):
            _ollama("/api/generate", {"model": nome, "keep_alive": 0})


def _instalados() -> dict[str, int]:
    """Tamanho do arquivo de cada modelo instalado, em bytes."""
    return {m["name"]: int(m["size"]) for m in _ollama("/api/tags").get("models", [])}


# --- rodadas ---------------------------------------------------------------------------------------------


def _arquivo(saida: Path, *partes: object) -> Path:
    return saida / (re.sub(r"[^\w.]+", "-", "-".join(str(p) for p in partes)) + ".json")


class ConfiguracaoDiferente(RuntimeError):
    """Há rodada gravada com outros parâmetros: a média misturaria medidas que não se comparam."""


def rodar_pendentes(tarefas: Iterable[tuple[Path, dict[str, Any], Callable[[], dict[str, Any]]]]) -> int:
    """Executa e grava cada rodada (arquivo, configuração, execução); pula as já gravadas com a mesma
    configuração. Devolve o número de rodadas com falha."""
    tarefas = list(tarefas)
    for arquivo, config, _ in tarefas:  # antes de medir qualquer coisa
        if arquivo.exists() and json.loads(arquivo.read_text(encoding="utf-8")).get("config") != config:
            raise ConfiguracaoDiferente(arquivo.stem)
    falhas = 0
    for arquivo, _, executar in tarefas:
        if arquivo.exists():
            resultado = json.loads(arquivo.read_text(encoding="utf-8"))
            print(f"{arquivo.stem}: já gravada ({resultado['status']})", flush=True)
        else:
            resultado = executar()
            arquivo.parent.mkdir(parents=True, exist_ok=True)
            parcial = arquivo.with_suffix(".tmp")
            parcial.write_text(json.dumps(resultado, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            parcial.replace(arquivo)  # uma interrupção no meio não deixa rodada pela metade
            print(f"{arquivo.stem}: {resultado['status']}", flush=True)
        falhas += resultado["status"] == "falhou"
    return falhas


def metricas_analise(cenario: str, resultado: dict[str, Any]) -> dict[str, Any]:
    """Só números e ids: os trechos em revisão do `compare` têm texto da análise e ficam de fora."""
    if cenario == CENARIO_CONTROLE:
        return {"falsos_positivos": count_false_positives(resultado)}
    metricas = compare(load_scenario(SCENARIOS_DIR / cenario).gabarito, resultado).to_dict()
    return {
        "recall": metricas["recall"],
        "precisao_artigos": metricas["precisao_artigos"],
        "encontrados": metricas["encontrados"],
        "em_revisao": [caso["violation_id"] for caso in metricas["revisao"]],
    }


def _rodada_analise(session: Session, modelo: str, think: bool, prompt: str, cenario: str, rodada: int) -> dict:
    pasta = SCENARIOS_DIR / cenario
    termo = pasta / TERMO_POR_CENARIO.get(cenario, "termo_compromisso.pdf")
    schema_sql = extract_document_text((pasta / "schema.sql").read_bytes(), "schema.sql", "text/plain")
    terms_text = extract_document_text(termo.read_bytes(), termo.name, None)
    config = analysis_generation(model=modelo, think=think)
    _descarregar_outros(modelo)
    base = KnowledgeBase(name=f"comparar-{cenario}-{time.time_ns()}", description="Criada por comparar-modelos.")
    session.add(base)
    session.commit()
    base_id = base.id
    try:
        documento_id = start_lgpd_compliance_analysis(
            session, knowledge_base_id=base_id, schema_file_name="schema.sql", terms_file_name=termo.name, config=config
        ).id
        session.commit()
        inicio = time.perf_counter()
        run_lgpd_compliance_analysis(
            session.get_bind().url.render_as_string(hide_password=False),
            legal_document_id=documento_id,
            schema_sql=schema_sql,
            terms_text=terms_text,
            knowledge_base_id=base_id,
            config=config,
            prompt_version=prompt,
        )
        segundos = time.perf_counter() - inicio
        session.expire_all()
        documento = session.get(LegalDocument, documento_id)
        concluida = documento.processing_status == LegalDocumentProcessingStatusEnum.COMPLETED
        if not concluida and _erro_de_conexao(documento.error_message or ""):
            raise OllamaIndisponivel
        return {
            "tipo": "analise",
            "modelo": modelo,
            "think": think,
            "prompt": prompt,
            "cenario": cenario,
            "rodada": rodada,
            "status": "ok" if concluida else "falhou",
            "erro": None if concluida else (documento.error_message or "")[:200],
            "segundos": round(segundos, 1),
            "memoria": _carregados().get(_nome(modelo)),
            "config": asdict(config),
            **(metricas_analise(cenario, documento.result_json) if concluida else {}),
        }
    finally:
        session.rollback()
        _remover_base(session, base_id)


async def _responder(modelo: str, pergunta: str, trechos: list[dict], inicio: float) -> tuple[str, float, float]:
    """Resposta e segundos até o primeiro texto e até o fim, contados desde o envio da pergunta."""
    partes: list[str] = []
    primeiro = 0.0
    async for texto in stream_report_answer(pergunta, trechos, chat_generation(model=modelo)):
        if not partes:
            primeiro = time.perf_counter() - inicio
        partes.append(texto)
    if not partes:
        raise RuntimeError("o modelo não devolveu texto")
    return "".join(partes).strip(), primeiro, time.perf_counter() - inicio


def _perguntar(session: Session, kb_id: Any, modelo: str, pergunta: str) -> tuple[list[dict], tuple[str, float, float]]:
    inicio = time.perf_counter()
    vetor = normalize_embedding(request_embedding(pergunta))
    trechos = RetrievalService(session).retrieve(
        vetor,
        pergunta,
        environment=ContentEnvironmentEnum.PUBLISHED,
        knowledge_base_id=kb_id,
        params=RetrievalParams(),
    )
    session.rollback()
    return trechos, asyncio.run(_responder(modelo, pergunta, trechos, inicio))


def _rodada_chat(session: Session, kb_id: Any, modelo: str, rodada: int) -> dict[str, Any]:
    resultado: dict[str, Any] = {
        "tipo": "chat",
        "modelo": modelo,
        "rodada": rodada,
        "juiz": JUIZ,
        "config": asdict(chat_generation(model=modelo)),
        "memoria": None,
    }
    try:
        perguntas = load_scenario(CENARIO).golden.questions
        _descarregar_outros(modelo)
        # Aquecimento com duas perguntas: ao carregar o modelo do chat, o Ollama pode descarregar o de embeddings,
        # que só volta (se couber) na pergunta seguinte. Medir antes disso daria "não cabe" a quem cabe.
        for pergunta in perguntas[:2]:
            _perguntar(session, kb_id, modelo, pergunta.question)
        carregados, tamanhos = _carregados(), _instalados()
        resultado["memoria"] = carregados.get(_nome(modelo))
        if not all(_na_gpu(carregados.get(n), tamanhos[n]) for n in (_nome(modelo), _nome(settings.embedding_model))):
            return {**resultado, "status": "nao_cabe", "erro": None}

        linhas, primeiros, totais = [], [], []
        for pergunta in perguntas:
            trechos, (resposta, primeiro, total) = _perguntar(session, kb_id, modelo, pergunta.question)
            primeiros.append(round(primeiro, 2))
            totais.append(round(total, 2))
            linhas.append(
                {
                    "question": pergunta.question,
                    "answer": resposta,
                    "contexts": [t["content"] for t in trechos if t.get("content")],
                    "reference_answer": pergunta.reference_answer,
                }
            )
        _descarregar_outros(JUIZ)
        notas = _run_ragas(linhas)
        _instalados()  # o RAGAS engole a queda do Ollama e devolve tudo sem nota; aqui ela aparece
    except SQLAlchemyError:
        session.rollback()
        raise  # problema do ambiente, não do modelo: não vira rodada com falha
    except Exception as exc:  # noqa: BLE001 - a rodada fica registrada como falha e as outras seguem
        session.rollback()  # senão a transação abortada derrubaria as próximas rodadas
        if _queda_do_ollama(exc):
            raise OllamaIndisponivel from exc
        return {**resultado, "status": "falhou", "erro": type(exc).__name__}

    validas = {nome: [n[nome] for n in notas if n.get(nome) is not None] for nome in RAGAS_METRIC_NAMES}
    return {
        **resultado,
        "status": "ok",
        "erro": None,
        "primeiro_token_s": primeiros,
        "resposta_s": totais,
        "ragas": {nome: _media(valores) for nome, valores in validas.items()},
        "perguntas_com_nota": {nome: len(valores) for nome, valores in validas.items()},
    }


# --- resumo ----------------------------------------------------------------------------------------------


def _f(valor: float | None, casas: int = 2) -> str:
    return "n/a" if valor is None else f"{valor:.{casas}f}".replace(".", ",")


def _intervalo(faixa: tuple | None, casas: int = 2) -> str:
    return "" if faixa is None else f" ({_f(faixa[0], casas)}–{_f(faixa[1], casas)})"


def _imprimir_escolha(tarefa: str, escolha: Escolha, nome: Callable[[Any], str]) -> None:
    print()
    for config, motivo in escolha.eliminados.items():
        print(f"- `{config}` eliminado: {motivo}")
    print(f"Vencedor ({tarefa}): {nome(escolha.vencedor) if escolha.vencedor else f'nenhum; fica o {BASE}'}")


def imprimir_resumo(saida: Path, rodadas: int) -> None:
    dados = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(saida.glob("*.json"))]
    analises = resumir_analise(r for r in dados if r["tipo"] == "analise")
    if analises:
        print("| Configuração | Recall v2 | Falsos positivos | Tempo médio / máx. (s) | Memória (GB) | GPU | Falhas |")
        print("|---|---|---|---|---|---|---|")
        for r in sorted(analises, key=lambda r: (r.prompt, -(r.recall or 0))):
            gpu = "n/a" if r.gpu is None else f"{r.gpu:.0%}"
            print(
                f"| `{rotulo(r.modelo, r.think, r.prompt)}` | {_f(r.recall)}{_intervalo(r.recall_faixa)} "
                f"| {_f(r.falsos_positivos)}{_intervalo(r.fp_faixa, 0)} | {_f(r.segundos, 0)} / {_f(r.segundos_max, 0)} "
                f"| {_f(r.memoria_gb, 1)} | {gpu} | {r.falhas} |"
            )
        escolha = escolher_analise(analises, rodadas=rodadas)
        _imprimir_escolha("análise", escolha, lambda r: rotulo(r.modelo, r.think))
        atuais = {(r.modelo, r.think): r for r in analises if r.prompt == "atual"}
        for novo in (r for r in analises if r.prompt == "novo" and (r.modelo, r.think) in atuais):
            adotar, motivo = adotar_prompt_novo(atuais[novo.modelo, novo.think], novo, rodadas=rodadas)
            nome = rotulo(novo.modelo, novo.think)
            print(f"Prompt novo em `{nome}`: {'passa' if adotar else 'não passa'} na regra — {motivo}")
    chats = resumir_chat(r for r in dados if r["tipo"] == "chat")
    if chats:
        print(
            f"\n| Modelo | {' | '.join(RAGAS_METRIC_NAMES)} | Com nota | 1º token máx. (s) | Resposta média (s) | Memória (GB) |"
        )
        print("|---" * (len(RAGAS_METRIC_NAMES) + 5) + "|")
        for r in sorted(chats, key=lambda r: -(r.metricas["faithfulness"] or 0)):
            notas = [_f(r.metricas[nome]) for nome in RAGAS_METRIC_NAMES]
            notas[0] += _intervalo(r.faithfulness_faixa)
            print(
                f"| `{r.modelo}` | {' | '.join(notas)} | {r.com_nota[0]}/{r.com_nota[1]} | {_f(r.primeiro_token_max, 1)} | {_f(r.segundos, 1)} "
                f"| {_f(r.memoria_gb, 1)} |"
            )
        if any(com < total for com, total in (r.com_nota for r in chats)):
            print("\nAtenção: o juiz não deu nota a todas as respostas; confira a coluna 'Com nota' antes de escolher.")
        _imprimir_escolha("chat", escolher_chat(chats, rodadas=rodadas), lambda r: r.modelo)


# --- comando ---------------------------------------------------------------------------------------------


def _erro(mensagem: str) -> int:
    print(f"comparar-modelos: {mensagem}", file=sys.stderr)
    return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="comparar-modelos", description=__doc__.splitlines()[0])
    comandos = parser.add_subparsers(dest="comando", required=True)
    for nome in ("analise", "chat", "resumo"):
        comando = comandos.add_parser(nome)
        comando.add_argument("--saida", type=Path, default=DEFAULT_SAIDA)
        comando.add_argument("--rodadas", type=int, default=3)
        if nome != "resumo":
            comando.add_argument("--client-slug", required=True, help="tenant onde as bases de medição são criadas")
            comando.add_argument("--modelos", default=",".join(MODELOS), help="lista separada por vírgula")
        if nome == "analise":
            comando.add_argument("--think", choices=("sim", "nao", "ambos"), default="ambos")
            comando.add_argument("--prompt", choices=tuple(ANALYSIS_PROMPTS), default="atual")
    return parser


def configuracoes(modelos: list[str], think: str) -> list[tuple[str, bool]]:
    """Raciocínio ligado só nos modelos que têm o modo."""
    return [
        (modelo, ligado)
        for modelo in modelos
        for ligado in (False, True)
        if (not ligado or modelo in COM_RACIOCINIO) and think in ("ambos", "sim" if ligado else "nao")
    ]


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # "→" e "–" quebram no console padrão do Windows
    args = _parser().parse_args(argv)
    if args.comando == "resumo":
        imprimir_resumo(args.saida, args.rodadas)
        return 0

    modelos = [m.strip() for m in args.modelos.split(",") if m.strip()]
    if JUIZ in modelos:
        return _erro(f"{JUIZ} é o juiz e não pode ser avaliado")
    try:
        faltando = {_nome(m) for m in [*modelos, JUIZ, settings.embedding_model]} - _instalados().keys()
    except OSError as exc:
        return _erro(f"Ollama indisponível ({type(exc).__name__})")
    if faltando:
        return _erro(f"modelos não instalados: {', '.join(sorted(faltando))}")
    session = _tenant_session(args.client_slug)
    if session is None:
        return _erro(f"tenant não encontrado: {args.client_slug}")

    try:
        if args.comando == "analise":
            if count_ingested(session) == 0:
                return _erro("a LGPD não está ingerida neste tenant; rode `ingerir-lgpd` antes")
            tarefas = [
                (
                    _arquivo(
                        args.saida, "analise", modelo, "think" if think else "direto", args.prompt, cenario, rodada
                    ),
                    asdict(analysis_generation(model=modelo, think=think)),
                    lambda m=modelo, t=think, c=cenario, r=rodada: _rodada_analise(session, m, t, args.prompt, c, r),
                )
                for modelo, think in configuracoes(modelos, args.think)
                for rodada in range(1, args.rodadas + 1)
                for cenario in (CENARIO_VIOLACOES, CENARIO_CONTROLE)
            ]
        else:
            settings.ragas_judge_model = JUIZ  # só neste processo: o mesmo juiz para todos (FR-016)
            itens = json.loads(REFERENCIA.read_text(encoding="utf-8"))["itens"]
            kb_id, _ = _indexar_referencia(Dependencias(embed=request_embeddings_batch, session=session), itens)
            tarefas = [
                (
                    _arquivo(args.saida, "chat", modelo, rodada),
                    asdict(chat_generation(model=modelo)),
                    lambda m=modelo, r=rodada: _rodada_chat(session, kb_id, m, r),
                )
                for modelo in modelos
                for rodada in range(1, args.rodadas + 1)
            ]
        return 1 if rodar_pendentes(tarefas) else 0
    except (OSError, RuntimeError, httpx.HTTPError) as exc:
        if isinstance(exc, ConfiguracaoDiferente):
            return _erro(f"{exc} foi gravada com outros parâmetros; use outra --saida ou apague o arquivo")
        if isinstance(exc, OllamaIndisponivel) or _queda_do_ollama(exc):
            return _erro("o Ollama caiu; a rodada atual não foi gravada. Rode de novo para continuar")
        raise
    except SQLAlchemyError as exc:
        return _erro(f"erro de banco ({type(exc).__name__}); a rodada atual não foi gravada")
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
