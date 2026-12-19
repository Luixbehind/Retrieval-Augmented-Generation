"""Golden dataset por schema JSON (specs/005-rag-modelo-llm, FR-005 e FR-006)."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import evaluations
from app.core.tenant_db import get_tenant_db
from app.main import app
from app.services import golden_dataset_service as servico
from app.services.document_processing import OllamaModelError
from app.services.lgpd_retrieval import AnswerTruncated, PromptTruncated
from app.services.llm_json import InvalidLlmOutput

KB = uuid4()


def _itens(n: int) -> str:
    return json.dumps({"questions": [{"question": f"p{i}", "reference_answer": f"r{i}"} for i in range(n)]})


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch):
    estado: dict = {"criadas": [], "payloads": [], "resposta": {}}
    monkeypatch.setattr(servico, "_load_published_report_context", lambda db, knowledge_base_id: "contexto")
    monkeypatch.setattr(
        servico,
        "call_ollama_json",
        lambda path, payload, **kwargs: estado["payloads"].append(payload) or estado["resposta"],
    )
    monkeypatch.setattr(
        servico, "create_golden_question", lambda db, **campos: estado["criadas"].append(campos) or {"id": 1}
    )
    return estado


def test_pede_o_schema_e_grava_todas(ollama) -> None:
    ollama["resposta"] = {"response": _itens(3), "done_reason": "stop"}

    servico.generate_golden_dataset(object(), knowledge_base_id=KB, num_questions=3)

    assert ollama["payloads"][0]["format"]["properties"]["questions"]["minItems"] == 3
    assert [c["question"] for c in ollama["criadas"]] == ["p0", "p1", "p2"]


@pytest.mark.parametrize("bruto", ["texto solto", "[]", _itens(2)])
def test_saida_invalida_ou_incompleta_nao_grava_nada(ollama, bruto: str) -> None:
    ollama["resposta"] = {"response": bruto, "done_reason": "stop"}

    with pytest.raises(InvalidLlmOutput):
        servico.generate_golden_dataset(object(), knowledge_base_id=KB, num_questions=3)
    assert ollama["criadas"] == []


def test_quantidade_zero_falha_sem_chamar_o_modelo(ollama) -> None:
    """Uma lista vazia "com sucesso" faria o publish apagar todas as perguntas da base."""
    ollama["resposta"] = {"response": _itens(0), "done_reason": "stop"}

    with pytest.raises(ValueError, match="pelo menos 1"):
        servico.generate_golden_dataset(object(), knowledge_base_id=KB, num_questions=0)
    assert ollama["payloads"] == []


def test_resposta_cortada_falha(ollama) -> None:
    ollama["resposta"] = {"response": _itens(3), "done_reason": "length"}

    with pytest.raises(AnswerTruncated):
        servico.generate_golden_dataset(object(), knowledge_base_id=KB, num_questions=3)
    assert ollama["criadas"] == []


def test_falha_na_regeneracao_mantem_o_dataset_anterior(ollama, monkeypatch: pytest.MonkeyPatch) -> None:
    class _Db:
        def close(self) -> None: ...

        def rollback(self) -> None: ...

    falhas: list[str] = []
    monkeypatch.setattr(servico, "create_engine", lambda *a, **k: type("E", (), {"dispose": lambda self: None})())
    monkeypatch.setattr(servico, "sessionmaker", lambda **k: _Db)
    monkeypatch.setattr(servico, "get_knowledge_base_by_id", lambda db, kb: {"config": {"golden_dataset_size": 3}})
    monkeypatch.setattr(servico, "list_golden_questions", lambda db, knowledge_base_id: [{"id": "antiga"}])
    monkeypatch.setattr(
        servico, "soft_delete_golden_questions_by_ids", lambda *a, **k: pytest.fail("apagou o dataset anterior")
    )
    monkeypatch.setattr(
        servico, "mark_golden_dataset_failed", lambda db, knowledge_base_id, error_message: falhas.append(error_message)
    )
    ollama["resposta"] = {"response": "texto solto", "done_reason": "stop"}

    servico.regenerate_golden_dataset_on_publish("postgresql://fake", knowledge_base_id=KB)

    assert len(falhas) == 1 and "não é JSON válido" in falhas[0]


@pytest.mark.parametrize(
    ("falha", "status"),
    [
        (PromptTruncated("não coube"), 400),
        (AnswerTruncated("cortada"), 400),
        (OllamaModelError("sem modelo"), 400),
        (RuntimeError("Ollama fora do ar"), 500),
    ],
)
def test_endpoint_nunca_deixa_o_dataset_pendente(
    monkeypatch: pytest.MonkeyPatch, falha: Exception, status: int
) -> None:
    class _Db:
        def rollback(self) -> None: ...

    def falhar(*args: object, **kwargs: object) -> None:
        raise falha

    estados: list[str] = []
    monkeypatch.setattr(evaluations, "get_knowledge_base_by_id", lambda db, kb: {"config": {}})
    monkeypatch.setattr(evaluations, "mark_golden_dataset_pending", lambda db, **k: estados.append("pendente"))
    monkeypatch.setattr(evaluations, "mark_golden_dataset_failed", lambda db, **k: estados.append(k["error_message"]))
    monkeypatch.setattr(evaluations, "generate_golden_dataset", falhar)
    app.dependency_overrides[get_tenant_db] = _Db
    try:
        resposta = TestClient(app, raise_server_exceptions=False).post(
            f"/api/v1/knowledge-bases/{KB}/golden-questions/generate", json={}
        )
    finally:
        app.dependency_overrides.pop(get_tenant_db, None)

    assert resposta.status_code == status
    assert estados == ["pendente", str(falha)]
