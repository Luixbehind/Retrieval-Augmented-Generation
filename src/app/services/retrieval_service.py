"""Busca híbrida sobre os itens do relatório (`legal_chunks`), usada pelo chat e pela avaliação RAGAS.

specs/004-rag-busca-hibrida: duas consultas indexadas — vetorial (HNSW com iterative scan) e léxica (`tsv` em
português, GIN) —, cada uma com até `candidates_per_part` candidatos, combinadas por posição (RRF). O limiar
de similaridade só descarta candidatos vindos apenas da parte vetorial.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Select, bindparam, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from app.models.content_environment import ContentEnvironmentEnum
from app.models.legal_chunk import LegalChunk
from app.models.legal_document import LegalDocument, LegalDocumentProcessingStatusEnum

DEFAULT_SIMILARITY_THRESHOLD = 0.1
DEFAULT_TOP_K = 10
DEFAULT_CANDIDATES_PER_PART = 50
MAX_CANDIDATES_PER_PART = 200
RRF_K = 60
# Candidatos (os primeiros da fusão) enviados ao reranker quando ele está ligado (research D5).
RERANK_CANDIDATES = 20

Origem = Literal["lexica", "vetorial", "ambas"]


@dataclass(frozen=True)
class RetrievalParams:
    """Parâmetros da busca lidos de `knowledge_bases.config` (data-model RetrievalParams)."""

    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD
    candidates_per_part: int = DEFAULT_CANDIDATES_PER_PART
    rerank_enabled: bool = False
    # Fixo, como antes da feature 004: a chave `top_k` da base não é usada pela busca (decisão do usuário).
    top_k: int = DEFAULT_TOP_K


def _number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def retrieval_params(config: Mapping[str, Any] | None) -> RetrievalParams:
    """Lê a configuração da base sem nunca falhar: valor ausente, de tipo errado ou fora do intervalo vira o
    padrão; `hybrid_weight_bm25`/`hybrid_weight_vector` (obsoletas) e chaves desconhecidas são ignoradas."""
    config = config or {}
    threshold = config.get("similarity_threshold")
    candidates = config.get("candidates_per_part")
    rerank = config.get("rerank_enabled")
    return RetrievalParams(
        similarity_threshold=float(threshold)
        if _number(threshold) and 0 <= threshold <= 1
        else DEFAULT_SIMILARITY_THRESHOLD,
        candidates_per_part=candidates
        if isinstance(candidates, int)
        and not isinstance(candidates, bool)
        and 1 <= candidates <= MAX_CANDIDATES_PER_PART
        else DEFAULT_CANDIDATES_PER_PART,
        rerank_enabled=rerank if isinstance(rerank, bool) else False,
    )


@dataclass
class Candidate:
    """Item trazido por uma das partes da busca (data-model Candidato)."""

    id: str
    content: str | None
    article: str | None
    section: str | None
    similarity: float
    rank_vetorial: int | None = None
    rank_lexico: int | None = None

    @property
    def origem(self) -> Origem:
        if self.rank_vetorial is not None and self.rank_lexico is not None:
            return "ambas"
        return "vetorial" if self.rank_vetorial is not None else "lexica"

    @property
    def fusion_score(self) -> float:
        """Reciprocal Rank Fusion (Cormack et al., 2009): só a posição em cada parte, nunca a escala do score."""
        return sum(1 / (RRF_K + rank) for rank in (self.rank_vetorial, self.rank_lexico) if rank is not None)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "content": self.content,
            "article": self.article,
            "section": self.section,
            "score": self.similarity,
            "source": "LGPD",
            "fusion_score": self.fusion_score,
            "origem": self.origem,
        }


def fuse(
    vetoriais: Sequence[Candidate],
    lexicos: Sequence[Candidate],
    *,
    similarity_threshold: float,
    top_k: int,
) -> list[Candidate]:
    """Combina as duas partes (cada lista já na ordem da sua parte) por RRF.

    O limiar de similaridade só descarta quem veio **apenas** da parte vetorial (FR-004): o que a parte
    léxica achou fica, mesmo com similaridade baixa. Empates: maior similaridade, depois id.
    """
    merged: dict[str, Candidate] = {}
    for position, candidate in enumerate(vetoriais, start=1):
        merged.setdefault(
            candidate.id, replace(candidate, rank_vetorial=None, rank_lexico=None)
        ).rank_vetorial = position
    for position, candidate in enumerate(lexicos, start=1):
        merged.setdefault(candidate.id, replace(candidate, rank_vetorial=None, rank_lexico=None)).rank_lexico = position

    kept = [c for c in merged.values() if not (c.origem == "vetorial" and c.similarity < similarity_threshold)]
    # Desempate pelo conteúdo antes do id: as cópias EDIT e PUBLISHED do mesmo item têm ids diferentes e
    # precisam sair na mesma ordem para a geração ser reaproveitada (FR-008).
    kept.sort(key=lambda c: (-c.fusion_score, -c.similarity, c.content or "", c.id))
    return kept[:top_k]


# Lexemas da pergunta (português: stemming e stopwords) unidos por OR; 'simple' evita aplicar o stemming de novo.
# Lexemas presentes em mais de 30% dos itens da base ("dados", "pessoais" num relatório LGPD) casam com quase
# tudo: a parte léxica devolveria a base inteira e o RRF empurraria para baixo os itens achados só pela vetorial
# (G10/G12 do medir-busca). Abaixo de 20 itens a frequência não diz nada e todos valem (decisões do usuário).
# O HNSW é aproximado: só compensa forçá-lo em bases grandes. Abaixo disso o planner faz a busca exata,
# barata nesse tamanho e determinística (decisão do usuário após o gate da T044).
HNSW_MIN_ITEMS = 1000
# O iterative scan para em `hnsw.max_scan_tuples` (20 mil) tuplas do tenant inteiro: se a base for uma fração
# pequena do tenant, o HNSW devolveria bem menos que N candidatos. Abaixo desta fração, busca exata (review).
HNSW_MIN_TENANT_FRACTION = 0.05

COMMON_LEXEME_MAX_FRACTION = 0.3
COMMON_LEXEME_MIN_ITEMS = 20
# Cada lexema custa uma contagem na base, e o tsvector tem limite de 1 MB: a parte léxica usa só o começo da
# pergunta (a vetorial e a geração usam a pergunta inteira) e os primeiros lexemas dela (review, ciclo 2).
LEXICAL_MAX_QUERY_CHARS = 4000
LEXICAL_MAX_LEXEMES = 32

_LEXICAL_QUERY_SQL = text(
    """
    WITH lexemas AS (
            SELECT t.lexeme FROM unnest(to_tsvector('portuguese', left(:query, :max_chars))) AS t
            ORDER BY t.positions[1], t.lexeme
            LIMIT :max_lexemes
         ),
         base AS (SELECT count(*) AS n FROM legal_chunks WHERE document_id = ANY(:document_ids))
    SELECT string_agg(quote_literal(l.lexeme), ' | ' ORDER BY l.lexeme)
    FROM lexemas AS l CROSS JOIN base AS b
    WHERE b.n < :min_items
       OR (
            SELECT count(*) FROM legal_chunks AS c
            WHERE c.document_id = ANY(:document_ids) AND c.tsv @@ to_tsquery('simple', quote_literal(l.lexeme))
          ) <= :max_fraction * b.n
    """
).bindparams(bindparam("document_ids", type_=ARRAY(PG_UUID(as_uuid=True))))


def lexical_tsquery(session: Session, query: str, document_ids: Sequence[UUID]) -> str | None:
    """Lexemas da pergunta unidos por OR, sem os comuns na base (ver acima), ou None se não sobrar lexema."""
    return (
        session.execute(
            _LEXICAL_QUERY_SQL,
            {
                "query": query or "",
                "document_ids": list(document_ids),
                "min_items": COMMON_LEXEME_MIN_ITEMS,
                "max_fraction": COMMON_LEXEME_MAX_FRACTION,
                "max_chars": LEXICAL_MAX_QUERY_CHARS,
                "max_lexemes": LEXICAL_MAX_LEXEMES,
            },
        ).scalar()
        or None
    )


def vector_statement(embedding: list[float], document_ids: list[UUID], limit: int) -> Select:
    """Os `limit` vizinhos mais próximos (cosseno) entre os itens dos documentos dados — índice HNSW."""
    distance = LegalChunk.embedding.cosine_distance(embedding)
    return (
        select(LegalChunk.id, LegalChunk.content, LegalChunk.article, LegalChunk.section, distance.label("distance"))
        .where(LegalChunk.document_id.in_(document_ids), LegalChunk.embedding.is_not(None))
        .order_by(distance)
        .limit(limit)
    )


def lexical_statement(tsquery_text: str, embedding: list[float], document_ids: list[UUID], limit: int) -> Select:
    """Os `limit` itens mais bem ranqueados (`ts_rank_cd`) que casam algum lexema da pergunta — índice GIN."""
    tsquery = func.to_tsquery("simple", tsquery_text)
    distance = LegalChunk.embedding.cosine_distance(embedding)
    return (
        select(LegalChunk.id, LegalChunk.content, LegalChunk.article, LegalChunk.section, distance.label("distance"))
        .where(LegalChunk.document_id.in_(document_ids), LegalChunk.tsv.bool_op("@@")(tsquery))
        .order_by(func.ts_rank_cd(LegalChunk.tsv, tsquery).desc(), LegalChunk.content, LegalChunk.id)
        .limit(limit)
    )


@contextmanager
def forced_hnsw(session: Session) -> Iterator[None]:
    """Faz o planner usar o HNSW na consulta vetorial e depois volta ao que era, ainda dentro da transação.

    Medido com 10 mil itens (T030): o planner escolhia Seq Scan + Sort (~40 ms, linear na base) em vez do
    HNSW (~6 ms). Só a parte vetorial é forçada: a léxica casa com boa parte da base e fica mais rápida com a
    varredura que o planner escolhe (decisão do usuário).
    """
    seqscan, sort = session.execute(
        text("SELECT current_setting('enable_seqscan'), current_setting('enable_sort')")
    ).one()
    session.execute(text("SELECT set_config('enable_seqscan', 'off', true), set_config('enable_sort', 'off', true)"))
    yield
    # Sem `finally`: se a consulta falhar, a transação já está abortada e o rollback descarta o SET LOCAL.
    session.execute(
        text("SELECT set_config('enable_seqscan', :seqscan, true), set_config('enable_sort', :sort, true)"),
        {"seqscan": seqscan, "sort": sort},
    )


def _default_reranker(query: str, candidates: list[Candidate]) -> list[Candidate]:
    """Reranker por LLM local (US4); import tardio porque `reranker` importa `Candidate` deste módulo."""
    from app.services import reranker

    return reranker.rerank(query, candidates)


class RetrievalService:
    """Busca híbrida (léxica + vetorial) sobre os itens do relatório de uma base."""

    def __init__(self, session: Session, reranker: Callable[[str, list[Candidate]], list[Candidate]] | None = None):
        self.session = session
        self._reranker = reranker

    def _document_ids(self, environment: ContentEnvironmentEnum, knowledge_base_id: UUID | None) -> list[UUID]:
        conditions = [
            LegalDocument.deleted_at.is_(None),
            LegalDocument.environment == environment,
            LegalDocument.processing_status == LegalDocumentProcessingStatusEnum.COMPLETED,
        ]
        if knowledge_base_id is not None:
            conditions.append(LegalDocument.knowledge_base_id == knowledge_base_id)
        return list(self.session.execute(select(LegalDocument.id).where(*conditions)).scalars())

    def _vector_candidates(self, embedding: list[float], document_ids: list[UUID], limit: int) -> list[Candidate]:
        # Sem o iterative scan, o HNSW devolveria só `ef_search` vizinhos do tenant inteiro *antes* do filtro por
        # documento, e uma base pequena num tenant grande ficaria com poucos candidatos (research D2).
        self.session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        statement = vector_statement(embedding, document_ids, limit)
        if self._use_hnsw(document_ids):
            with forced_hnsw(self.session):
                rows = self.session.execute(statement).all()
        else:
            rows = self.session.execute(statement).all()
        candidates = [self._candidate(row, row.distance) for row in rows]
        # relaxed_order pode devolver os vizinhos levemente fora de ordem: reordena pela distância exata.
        candidates.sort(key=lambda c: (-c.similarity, c.content or "", c.id))
        return candidates

    def _use_hnsw(self, document_ids: list[UUID]) -> bool:
        base = self.session.execute(
            select(func.count()).select_from(LegalChunk).where(LegalChunk.document_id.in_(document_ids))
        ).scalar_one()
        if base < HNSW_MIN_ITEMS:
            return False
        return base >= HNSW_MIN_TENANT_FRACTION * self._tenant_item_estimate()

    def _tenant_item_estimate(self) -> float:
        """Itens do tenant pela estatística do planner (barata); sem ANALYZE ainda, conta de verdade."""
        estimate = self.session.execute(
            text("SELECT reltuples FROM pg_class WHERE oid = 'legal_chunks'::regclass")
        ).scalar_one()
        if estimate is None or estimate <= 0:
            return float(self.session.execute(select(func.count()).select_from(LegalChunk)).scalar_one())
        return float(estimate)

    def _lexical_candidates(
        self, query: str, embedding: list[float], document_ids: list[UUID], limit: int
    ) -> list[Candidate]:
        tsquery_text = lexical_tsquery(self.session, query, document_ids)
        if not tsquery_text:
            return []  # pergunta sem lexemas úteis (só stopwords/pontuação): fica só a parte vetorial
        rows = self.session.execute(lexical_statement(tsquery_text, embedding, document_ids, limit)).all()
        return [self._candidate(row, row.distance) for row in rows]

    @staticmethod
    def _candidate(row: Any, distance: float | None) -> Candidate:
        similarity = 0.0 if distance is None else min(1.0, max(0.0, 1.0 - float(distance)))
        return Candidate(
            id=str(row.id), content=row.content, article=row.article, section=row.section, similarity=similarity
        )

    def candidates(
        self,
        embedding: list[float],
        query: str,
        *,
        environment: ContentEnvironmentEnum,
        knowledge_base_id: UUID | None,
        params: RetrievalParams | None = None,
    ) -> list[Candidate]:
        """Candidatos da fusão (até `top_k`, ou até 20 com o reranking ligado). Única etapa que usa o banco."""
        params = params or RetrievalParams()
        document_ids = self._document_ids(environment, knowledge_base_id)
        if not document_ids:
            return []
        vector = self._vector_candidates(embedding, document_ids, params.candidates_per_part)
        lexical = self._lexical_candidates(query, embedding, document_ids, params.candidates_per_part)
        return fuse(
            vector,
            lexical,
            similarity_threshold=params.similarity_threshold,
            top_k=max(params.top_k, RERANK_CANDIDATES) if params.rerank_enabled else params.top_k,
        )

    def finish(
        self, query: str, candidates: list[Candidate], params: RetrievalParams | None = None
    ) -> list[dict[str, Any]]:
        """Reranking opcional (LLM) e corte em `top_k`. Não usa o banco: quem tem sessão própria deve fechá-la
        antes, para não segurar a conexão durante a chamada ao modelo (até `reranker_timeout_s`)."""
        params = params or RetrievalParams()
        if params.rerank_enabled and candidates:
            candidates = (self._reranker or _default_reranker)(query, candidates)
        return [candidate.as_dict() for candidate in candidates[: params.top_k]]

    def retrieve(
        self,
        embedding: list[float],
        query: str,
        *,
        environment: ContentEnvironmentEnum,
        knowledge_base_id: UUID | None,
        params: RetrievalParams | None = None,
    ) -> list[dict[str, Any]]:
        """Trechos da base e do ambiente pedidos, na ordem final (fusão ou reranker), no máximo `top_k`.

        Síncrono (acesso ao banco bloqueante): chamadores assíncronos devem usar `run_in_threadpool`.
        """
        params = params or RetrievalParams()
        found = self.candidates(
            embedding, query, environment=environment, knowledge_base_id=knowledge_base_id, params=params
        )
        return self.finish(query, found, params)
