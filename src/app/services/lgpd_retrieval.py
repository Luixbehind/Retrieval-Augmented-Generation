"""Contexto jurídico da análise: trechos da LGPD recuperados por parte da entrada, até o orçamento de
tokens (specs/003-rag-ingestao-lgpd, FR-003, FR-004, research D5 e D6).

Cada parte da entrada (parágrafo do termo, tabela do schema) vira uma consulta; os `per_part` trechos
mais próximos de cada uma são unidos sem repetição (melhor similaridade), ordenados e encaixados no
orçamento `num_ctx - prompt fixo - reserva de resposta`, até `lgpd_max_provisions`. Nunca há corte
silencioso: o que não cabe gera erro explícito.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.generation import GenerationConfig, analysis_generation
from app.models.lgpd_provision import LgpdProvision
from app.services.document_processing import request_embeddings_batch

logger = logging.getLogger(__name__)

MIN_TERMS_PART_CHARS = 40
MAX_QUERY_CHARS = 2000

_CREATE_TABLE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w.\"]+)", re.IGNORECASE)
_COMMENT_ON = re.compile(r"COMMENT\s+ON\s+(?:TABLE|COLUMN)\s+([\w.\"]+)[^;]*;", re.IGNORECASE)


class LawNotIngested(RuntimeError):
    """O banco do tenant não tem a LGPD ingerida."""


class ContextOverflow(RuntimeError):
    """Schema + termo não deixam espaço para a base jurídica no contexto do modelo."""


class PromptTruncated(RuntimeError):
    """Prompt + resposta passaram do contexto: o modelo descartou parte do prompt."""

    def __init__(self, message: str, *, prompt_tokens: int | None = None) -> None:
        super().__init__(message)
        self.prompt_tokens = prompt_tokens


class AnswerTruncated(RuntimeError):
    """A resposta do modelo atingiu o teto de tokens (`num_predict`)."""


@dataclass(frozen=True)
class RetrievedProvision:
    reference: str
    article_number: int
    article_label: str
    position: int
    content: str
    score: float


# Estimativa usada só para dividir o orçamento entre os trechos: medido no mistral, ~3,0 caracteres por
# token em português e SQL comum, 1,56 em SQL denso (UUIDs). A garantia contra corte é exata: o Ollama
# recusa o prompt que não cabe (`truncate: false`) e a análise confere prompt + resposta depois.
DEFAULT_CHARS_PER_TOKEN = 3.0


def estimate_tokens(text: str, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    return math.ceil(len(text) / chars_per_token)


def cap_parts(parts: list[str], max_chars: int = MAX_QUERY_CHARS) -> list[str]:
    """Subdivide partes maiores que `max_chars` por linhas (e, se preciso, por tamanho), para que nenhum
    trecho da entrada fique fora das consultas (ex.: termo em .docx, um parágrafo por linha, sem linha em
    branco; schema JSON)."""
    capped: list[str] = []
    for part in parts:
        if len(part) <= max_chars:
            capped.append(part)
            continue
        current = ""
        for line in part.split("\n"):
            pieces = [line[i : i + max_chars] for i in range(0, len(line), max_chars)] or [""]
            for piece in pieces:
                if current and len(current) + 1 + len(piece) > max_chars:
                    capped.append(current)
                    current = piece
                else:
                    current = f"{current}\n{piece}" if current else piece
        if current.strip():
            capped.append(current)
    return [part for part in capped if part.strip()]


def split_terms(text: str) -> list[str]:
    """Parágrafos do termo (separados por linha em branco); trechos curtos (títulos) unem-se ao seguinte;
    partes longas são subdivididas (`cap_parts`)."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.replace("\r\n", "\n")) if p.strip()]
    parts: list[str] = []
    pending = ""
    for paragraph in paragraphs:
        paragraph = f"{pending}\n{paragraph}" if pending else paragraph
        if len(paragraph) < MIN_TERMS_PART_CHARS:
            pending = paragraph
            continue
        parts.append(paragraph)
        pending = ""
    if pending:
        parts.append(pending)
    return cap_parts(parts)


def _table_key(name: str) -> str:
    return name.replace('"', "").split(".")[-1].lower()


_SQL_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def _sql_statements(sql: str) -> list[str]:
    """Comandos SQL separados por `;` fora de aspas e de comentários (`--`, `/* */`). Os comentários que
    antecedem um comando ficam com ele (descrevem a tabela e ajudam a consulta)."""
    statements: list[str] = []
    start = 0
    index = 0
    length = len(sql)
    while index < length:
        char = sql[index]
        if sql.startswith("--", index):
            end = sql.find("\n", index)
            index = length if end == -1 else end + 1
            continue
        if sql.startswith("/*", index):
            end = sql.find("*/", index + 2)
            index = length if end == -1 else end + 2
            continue
        if char in ("'", '"'):
            end = sql.find(char, index + 1)
            index = length if end == -1 else end + 1  # '' (aspas escapadas) reabre logo em seguida
            continue
        if char == ";":
            statements.append(sql[start : index + 1].strip())
            start = index + 1
        index += 1
    if sql[start:].strip():
        statements.append(sql[start:].strip())
    return [statement for statement in statements if _SQL_COMMENTS.sub("", statement).strip()]


def split_schema(sql: str) -> list[str]:
    """Cada `CREATE TABLE` mais os `COMMENT ON` daquela tabela; os demais comandos (ALTER TABLE, CREATE
    VIEW, CREATE TYPE...) entram como partes extras. Sem CREATE TABLE (JSON, DBML...), o texto
    subdividido por tamanho. Partes longas passam por `cap_parts`: nada da entrada fica fora das consultas."""
    if not _CREATE_TABLE.search(_SQL_COMMENTS.sub("", sql)):
        return cap_parts([sql.strip()]) if sql.strip() else []
    tables: dict[str, list[str]] = {}
    others: list[str] = []
    for statement in _sql_statements(sql):
        code = _SQL_COMMENTS.sub("", statement).strip()
        if (create := _CREATE_TABLE.match(code)) is not None:
            tables.setdefault(_table_key(create.group(1)), []).insert(0, statement)
        elif (comment := _COMMENT_ON.match(code if code.endswith(";") else code + ";")) is not None:
            target = comment.group(1).replace('"', "").split(".")
            is_column = code[:20].upper().replace(" ", "").startswith("COMMENTONCOLUMN")
            table = target[-2] if is_column and len(target) >= 2 else target[-1]
            tables.setdefault(table.lower(), []).append(statement)
        else:
            others.append(statement)
    parts = ["\n".join(statements) for statements in tables.values()]
    if others:
        parts.append("\n".join(others))
    return cap_parts(parts)


def embed_parts(parts: list[str]) -> list[list[float]]:
    """Embeddings das consultas, em lote; cada parte é cortada só para a consulta."""
    return request_embeddings_batch([part[:MAX_QUERY_CHARS] for part in parts])


def count_ingested(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(LgpdProvision)) or 0


def ingested_index(session: Session) -> dict[str, set[str]]:
    """Artigos ingeridos (rótulo) → incisos do caput ingeridos ("Art. 7º, V" → "7": {"V", ...})."""
    index: dict[str, set[str]] = {}
    for label, reference in session.execute(select(LgpdProvision.article_label, LgpdProvision.reference)):
        parts = reference.split(", ")
        incisos = index.setdefault(label, set())
        if len(parts) == 2 and not parts[1].startswith("§") and parts[1] != "parágrafo único":
            incisos.add(parts[1])
    return index


def search_provisions(session: Session, vectors: list[list[float]], *, per_part: int) -> list[RetrievedProvision]:
    """Os `per_part` trechos mais próximos (cosseno) de cada vetor, na ordem das consultas, sem limiar."""
    if count_ingested(session) == 0:
        raise LawNotIngested(_not_ingested_message())
    hits: list[RetrievedProvision] = []
    for vector in vectors:
        distance = LgpdProvision.embedding.cosine_distance(vector)
        rows = session.execute(
            select(LgpdProvision, distance.label("distance")).order_by(distance, LgpdProvision.position).limit(per_part)
        ).all()
        hits.extend(
            RetrievedProvision(
                row.LgpdProvision.reference,
                row.LgpdProvision.article_number,
                row.LgpdProvision.article_label,
                row.LgpdProvision.position,
                row.LgpdProvision.content,
                1.0 - float(row.distance if row.distance is not None else 1.0),
            )
            for row in rows
        )
    return hits


def merge_ranked(hits: Iterable[RetrievedProvision]) -> list[RetrievedProvision]:
    """União sem repetição (melhor similaridade de cada trecho), por similaridade e depois ordem na lei."""
    best: dict[str, RetrievedProvision] = {}
    for hit in hits:
        if hit.reference not in best or hit.score > best[hit.reference].score:
            best[hit.reference] = hit
    return sorted(best.values(), key=lambda h: (-h.score, h.position))


def _format_one(provision: RetrievedProvision) -> str:
    return f"[{provision.reference}]\n{provision.content}"


def format_legal_context(provisions: list[RetrievedProvision]) -> str:
    return "\n\n".join(_format_one(p) for p in provisions)


def fit_to_budget(
    ranked: list[RetrievedProvision],
    *,
    budget_tokens: int,
    max_items: int,
    chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
) -> list[RetrievedProvision]:
    """Trechos em ordem enquanto o contexto formatado couber no orçamento, até `max_items`."""
    selected: list[RetrievedProvision] = []
    used = 0
    for provision in ranked[:max_items]:
        cost = estimate_tokens(("\n\n" if selected else "") + _format_one(provision), chars_per_token)
        if used + cost > budget_tokens:
            break
        selected.append(provision)
        used += cost
    return selected


def _not_ingested_message() -> str:
    return "a LGPD não está ingerida no banco deste cliente: rode o comando `ingerir-lgpd` e refaça a análise"


def _limits(config: GenerationConfig | None) -> tuple[int, int]:
    """Contexto e reserva para a resposta da análise (a configurada, se nenhuma for passada)."""
    config = config or analysis_generation()
    return config.num_ctx, config.num_predict or 0


def build_legal_context(
    session: Session,
    *,
    schema_sql: str,
    terms_text: str,
    fixed_prompt: str,
    chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
    config: GenerationConfig | None = None,
) -> tuple[str, list[RetrievedProvision]]:
    """Contexto jurídico para o prompt e os trechos escolhidos.

    `fixed_prompt` é o template do prompt sem base jurídica, schema nem termo; os três somados formam a
    parte fixa do orçamento. `chars_per_token` é corrigido pela contagem real do modelo numa nova
    tentativa (ver `lgpd_compliance_service`).
    """
    if count_ingested(session) == 0:
        raise LawNotIngested(_not_ingested_message())

    num_ctx, reserve = _limits(config)
    fixed_tokens = estimate_tokens(f"{fixed_prompt}{schema_sql}{terms_text}", chars_per_token)
    budget = num_ctx - fixed_tokens - reserve
    overflow = ContextOverflow(
        "o conteúdo de schema + termo excede o contexto do modelo "
        f"(estimado {fixed_tokens + reserve} de {num_ctx} tokens, "
        "sem espaço para os trechos da LGPD); reduza o schema ou o termo"
    )
    if budget <= 0:
        raise overflow

    parts = split_schema(schema_sql) + split_terms(terms_text)
    if not parts:
        parts = [f"{schema_sql}\n{terms_text}".strip() or "LGPD"]
    hits = search_provisions(session, embed_parts(parts), per_part=settings.lgpd_provisions_per_part)
    ranked = merge_ranked(hits)
    selected = fit_to_budget(
        ranked, budget_tokens=budget, max_items=settings.lgpd_max_provisions, chars_per_token=chars_per_token
    )
    if not selected:
        raise overflow

    logger.info(
        "Contexto jurídico: %d partes, %d trechos distintos, %d no prompt (orçamento %d tokens)",
        len(parts),
        len(ranked),
        len(selected),
        budget,
    )
    return format_legal_context(selected), selected


def check_prompt_fits(
    prompt: str, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN, config: GenerationConfig | None = None
) -> None:
    """Conferência estimada do prompt final, antes da chamada (evita uma chamada fadada a falhar)."""
    num_ctx, reserve = _limits(config)
    estimated = estimate_tokens(prompt, chars_per_token) + reserve
    if estimated > num_ctx:
        raise ContextOverflow(
            f"o prompt excede o contexto do modelo (estimado {estimated} de {num_ctx} tokens); "
            "reduza o schema ou o termo"
        )


def check_generation(response: dict, config: GenerationConfig | None = None) -> None:
    """Conferência exata pós-geração (contagens do modelo).

    - prompt + resposta acima do contexto: o Ollama deslocou o contexto e descartou o início do prompt
      em silêncio durante a geração;
    - `done_reason == "length"`: a resposta atingiu o teto (`num_predict`) e está incompleta.
    """
    num_ctx, reserve = _limits(config)
    prompt_tokens = response.get("prompt_eval_count")
    answer_tokens = response.get("eval_count")
    if isinstance(prompt_tokens, int) and isinstance(answer_tokens, int):
        if prompt_tokens + answer_tokens > num_ctx:
            raise PromptTruncated(
                f"o contexto do modelo foi excedido durante a geração ({prompt_tokens} tokens de prompt + "
                f"{answer_tokens} de resposta > {num_ctx}); o início do prompt foi descartado",
                prompt_tokens=prompt_tokens,
            )
    if response.get("done_reason") == "length":
        raise AnswerTruncated(
            f"a resposta do modelo atingiu o limite de {reserve or num_ctx} tokens e ficou incompleta"
        )
