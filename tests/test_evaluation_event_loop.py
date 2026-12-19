"""Execuções consecutivas da avaliação no mesmo processo (specs/002-rag-cenario-avaliacao, FR-015).

Depois que o ragas é importado, o `nest_asyncio` troca `asyncio.run` por uma versão que usa
`asyncio.get_event_loop()`; numa thread de worker sem loop corrente isso falha
("There is no current event loop in thread 'AnyIO worker thread'"). Aqui simulamos esse `asyncio.run`
e rodamos `_retrieve_and_answer` numa thread nova, como faz a background task da API.
"""

from __future__ import annotations

import asyncio
import threading
from uuid import uuid4

import pytest

from app.services import evaluation_service
from app.services.document_processing import ContextLimitExceeded


def _asyncio_run_do_nest_asyncio(main, *, debug=False):  # noqa: ANN001, ARG001 - mesma assinatura do patch
    return asyncio.get_event_loop().run_until_complete(main)


class _FakeDb:
    """Só a leitura do `config` da base (specs/004: a avaliação usa a config da base, como o chat)."""

    def execute(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202, ARG002
        return self

    def scalar(self) -> None:
        return None


class _FakeRetrieval:
    def __init__(self, db) -> None:  # noqa: ANN001
        self.db = db

    def retrieve(self, *args, **kwargs) -> list[dict]:  # noqa: ANN002, ANN003, ARG002
        return [{"id": "c1", "content": "Art. 46 - segurança."}]


def test_retrieve_and_answer_funciona_em_thread_sem_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, "run", _asyncio_run_do_nest_asyncio)
    monkeypatch.setattr(evaluation_service, "request_embedding", lambda question: [1.0])
    monkeypatch.setattr(evaluation_service, "normalize_embedding", lambda embedding: embedding)
    monkeypatch.setattr(evaluation_service, "RetrievalService", _FakeRetrieval)
    monkeypatch.setattr(evaluation_service, "generate_report_answer", lambda question, results: "resposta")

    resultados: list[object] = []

    def worker() -> None:
        try:
            for _ in range(2):  # duas execuções seguidas no mesmo processo
                resultados.append(
                    evaluation_service._retrieve_and_answer(_FakeDb(), knowledge_base_id=uuid4(), question="pergunta")
                )
        except Exception as exc:  # noqa: BLE001 - o teste inspeciona a falha
            resultados.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert len(resultados) == 2, resultados
    for resultado in resultados:
        assert not isinstance(resultado, Exception), resultado
        answer, contexts, _latency = resultado
        assert answer == "resposta"
        assert contexts == ["Art. 46 - segurança."]


def test_pergunta_que_nao_cabe_falha_dizendo_qual(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tirar a pergunta da média em silêncio mudaria o resultado; a avaliação falha e aponta a pergunta."""
    erros: list[str] = []

    def responder(db, *, knowledge_base_id, question):  # noqa: ANN001, ANN202, ARG001
        if question == "longa":
            raise ContextLimitExceeded(9000, 8192)
        return "resposta", [], 1

    class _Db(_FakeDb):
        def close(self) -> None: ...

    perguntas = [{"id": i, "question": q, "reference_answer": "r"} for i, q in enumerate(("curta", "longa"))]
    monkeypatch.setattr(
        evaluation_service, "create_engine", lambda *a, **k: type("E", (), {"dispose": lambda s: None})()
    )
    monkeypatch.setattr(evaluation_service, "sessionmaker", lambda **k: _Db)
    monkeypatch.setattr(evaluation_service, "mark_evaluation_run_running", lambda *a, **k: None)
    monkeypatch.setattr(evaluation_service, "list_golden_questions", lambda *a, **k: perguntas)
    monkeypatch.setattr(evaluation_service, "_retrieve_and_answer", responder)
    monkeypatch.setattr(
        evaluation_service,
        "mark_evaluation_run_failed",
        lambda db, evaluation_run_id, error_message: erros.append(error_message),
    )

    evaluation_service.run_evaluation("postgresql://fake", evaluation_run_id=uuid4(), knowledge_base_id=uuid4())

    assert len(erros) == 1 and "pergunta 2 de 2" in erros[0] and "9000 de 8192" in erros[0]
