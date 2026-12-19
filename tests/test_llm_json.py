"""Leitura estrita da saída estruturada do LLM (specs/005-rag-modelo-llm, FR-005 e FR-006).

Substitui os consertos heurísticos da 001: a saída já é pedida por schema JSON ao Ollama.
"""

from __future__ import annotations

import json

import pytest

from app.schemas.llm_output import AnalysisOutput, GoldenOutput, golden_schema
from app.services.llm_json import InvalidLlmOutput, parse_structured

ANALISE = {
    "overall_status": "PARTIAL",
    "summary": "s",
    "points_correct": [],
    "points_outside_law": [],
    "applicable_articles": [{"article": "Art. 7º", "description": "d"}],
    "risks": [],
    "recommendations": [],
}


def test_le_saida_valida() -> None:
    assert parse_structured(json.dumps(ANALISE), AnalysisOutput).applicable_articles[0].article == "Art. 7º"


@pytest.mark.parametrize(
    "bruto",
    [
        "",
        "não consegui gerar",
        "```json\n" + json.dumps(ANALISE) + "\n```",  # antes era recortado
        json.dumps(ANALISE).replace('"s"', r'"R$\d"'),  # antes a barra era escapada
        json.dumps(ANALISE)[:-5],
    ],
)
def test_json_invalido_falha_sem_conserto(bruto: str) -> None:
    with pytest.raises(InvalidLlmOutput, match="não é JSON válido"):
        parse_structured(bruto, AnalysisOutput)


def test_fora_do_schema_diz_o_campo_sem_expor_o_valor() -> None:
    invalido = {**ANALISE, "summary": {"segredo": "CPF 123"}, "overall_status": "segredo-status"}
    del invalido["risks"]

    with pytest.raises(InvalidLlmOutput) as exc:
        parse_structured(json.dumps(invalido), AnalysisOutput)

    mensagem = str(exc.value)
    assert "summary" in mensagem and "overall_status" in mensagem and "risks" in mensagem
    assert "segredo" not in mensagem and "123" not in mensagem


def test_schema_da_analise_nao_pede_campos_calculados() -> None:
    schema = AnalysisOutput.model_json_schema()

    assert set(schema["properties"]) == set(ANALISE) == set(schema["required"])
    assert schema["additionalProperties"] is False
    texto = json.dumps(schema)
    for calculado in ("report_id", "citacoes_descartadas", "fundamentos"):
        assert calculado not in texto


def test_schema_do_golden_pede_a_quantidade_exata() -> None:
    perguntas = golden_schema(5)["properties"]["questions"]

    assert (perguntas["minItems"], perguntas["maxItems"]) == (5, 5)


def test_golden_rejeita_texto_vazio() -> None:
    with pytest.raises(InvalidLlmOutput, match="questions.0.question"):
        parse_structured('{"questions": [{"question": "  ", "reference_answer": "r"}]}', GoldenOutput)
