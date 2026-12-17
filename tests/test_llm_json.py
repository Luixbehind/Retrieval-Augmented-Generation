"""Interpretação de JSON vindo de respostas do LLM (specs/001-rag-higiene-codigo, FR-006)."""

from __future__ import annotations

import pytest

from app.services.llm_json import extract_json_array, extract_json_object


def test_extract_json_object_le_json_puro() -> None:
    assert extract_json_object('{"overall_status": "PARTIAL", "risks": []}') == {
        "overall_status": "PARTIAL",
        "risks": [],
    }


def test_extract_json_object_ignora_texto_ao_redor() -> None:
    raw = 'Segue a análise:\n```json\n{"summary": "ok"}\n```\nFim.'

    assert extract_json_object(raw) == {"summary": "ok"}


def test_extract_json_object_corrige_barra_invertida_invalida() -> None:
    raw = r'{"summary": "Multa de até R$\d 50 milhões"}'

    assert extract_json_object(raw) == {"summary": r"Multa de até R$\d 50 milhões"}


def test_extract_json_object_rejeita_resposta_vazia() -> None:
    with pytest.raises(ValueError, match="LLM returned empty response"):
        extract_json_object("   ")


def test_extract_json_object_rejeita_texto_sem_json() -> None:
    with pytest.raises(ValueError, match="LLM response was not valid JSON"):
        extract_json_object("não consegui gerar o relatório")


def test_extract_json_object_extrai_objeto_de_dentro_de_lista() -> None:
    # Comportamento herdado (FR-006 exige o mesmo resultado de antes): o recorte entre o primeiro `{` e o
    # último `}` encontra o objeto dentro da lista.
    assert extract_json_object('[{"summary": "ok"}]') == {"summary": "ok"}


def test_extract_json_object_rejeita_lista_sem_objeto() -> None:
    with pytest.raises(ValueError, match="LLM response was not valid JSON"):
        extract_json_object('["a", "b"]')


def test_extract_json_array_le_json_puro() -> None:
    assert extract_json_array('[{"question": "q", "reference_answer": "r"}]') == [
        {"question": "q", "reference_answer": "r"}
    ]


def test_extract_json_array_ignora_texto_ao_redor() -> None:
    raw = 'Aqui estão as perguntas:\n[{"question": "q"}]\nEspero ter ajudado.'

    assert extract_json_array(raw) == [{"question": "q"}]


def test_extract_json_array_corrige_barra_invertida_invalida() -> None:
    raw = r'[{"question": "O que diz o Art. 7\º?"}]'

    assert extract_json_array(raw) == [{"question": r"O que diz o Art. 7\º?"}]


def test_extract_json_array_rejeita_resposta_vazia() -> None:
    with pytest.raises(ValueError, match="LLM returned empty response"):
        extract_json_array("")


def test_extract_json_array_rejeita_texto_sem_json() -> None:
    with pytest.raises(ValueError, match="LLM response was not a valid JSON array"):
        extract_json_array("sem perguntas")


def test_extract_json_array_rejeita_objeto() -> None:
    with pytest.raises(ValueError, match="LLM response was not a valid JSON array"):
        extract_json_array('{"question": "q"}')
