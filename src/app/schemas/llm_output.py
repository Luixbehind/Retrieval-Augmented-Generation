"""Formato pedido ao modelo (JSON Schema do Ollama) e validado na volta (specs/005-rag-modelo-llm, FR-005).

Separado do contrato da API: não tem os campos que o serviço calcula (`fundamentos`,
`citacoes_descartadas`, `report_id`).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

TextoNaoVazio = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Saida(BaseModel):
    # O schema proíbe chaves extras na geração; se ainda assim vierem, são ignoradas (FR-014 da 002).
    model_config = ConfigDict(extra="ignore", json_schema_extra={"additionalProperties": False})


class ArticleOutput(_Saida):
    article: str
    description: str


class AnalysisOutput(_Saida):
    overall_status: Literal["COMPLIANT", "PARTIAL", "NON_COMPLIANT"]
    summary: str
    points_correct: list[str]
    points_outside_law: list[str]
    applicable_articles: list[ArticleOutput]
    risks: list[str]
    recommendations: list[str]


class GoldenItem(_Saida):
    question: TextoNaoVazio
    reference_answer: TextoNaoVazio


class GoldenOutput(_Saida):
    questions: list[GoldenItem]


def golden_schema(num_questions: int) -> dict[str, Any]:
    schema = GoldenOutput.model_json_schema()
    schema["properties"]["questions"].update(minItems=num_questions, maxItems=num_questions)
    return schema
