"""Resposta do LLM com campos extras não derruba a análise (specs/002-rag-cenario-avaliacao, FR-014)."""

from __future__ import annotations

import json

import pytest

from app.services.lgpd_compliance_service import parse_llm_report
from app.services.llm_json import InvalidLlmOutput

PAYLOAD = {
    "overall_status": "NON_COMPLIANT",
    "summary": "resumo",
    "points_correct": [],
    "points_outside_law": ["CPF sem proteção."],
    "applicable_articles": [{"article": "Art. 46", "description": "segurança"}],
    "risks": [],
    "recommendations": [],
}


def test_campo_extra_do_llm_e_descartado() -> None:
    report = parse_llm_report(json.dumps({**PAYLOAD, "additional_information": "texto que o LLM inventou"}))

    assert report.points_outside_law == ["CPF sem proteção."]
    assert "additional_information" not in report.model_dump()


def test_campo_obrigatorio_ausente_continua_falhando() -> None:
    incompleto = {key: value for key, value in PAYLOAD.items() if key != "summary"}

    with pytest.raises(InvalidLlmOutput, match="summary"):
        parse_llm_report(json.dumps(incompleto))


def test_report_id_vindo_do_llm_e_ignorado() -> None:
    assert parse_llm_report(json.dumps({**PAYLOAD, "report_id": "inventado"})).report_id is None
