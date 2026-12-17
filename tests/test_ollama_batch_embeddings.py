"""Embeddings em lote e num_ctx nas chamadas ao Ollama (specs/003-rag-ingestao-lgpd, FR-009, FR-004)."""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.services import document_processing
from app.services.document_processing import MAX_EMBEDDING_DIMENSION, call_ollama_json, request_embeddings_batch


class _FakeOllama:
    def __init__(self, *, drop_one: bool = False) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.drop_one = drop_one

    def __call__(self, path: str, payload: dict) -> dict:
        self.calls.append((path, payload))
        inputs = payload["input"]
        vectors = [[float(len(text)), 1.0] for text in inputs]
        if self.drop_one:
            vectors = vectors[:-1]
        return {"embeddings": vectors}


def test_lotes_de_32_preservando_ordem_e_normalizando(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeOllama()
    monkeypatch.setattr(document_processing, "call_ollama_json", fake)
    textos = ["x" * (i + 1) for i in range(70)]

    vetores = request_embeddings_batch(textos)

    assert [len(payload["input"]) for _, payload in fake.calls] == [32, 32, 6]
    assert all(path == "/api/embed" for path, _ in fake.calls)
    assert all(payload["model"] == settings.embedding_model for _, payload in fake.calls)
    assert len(vetores) == 70
    assert [v[0] for v in vetores] == [float(i + 1) for i in range(70)]
    assert all(len(v) == MAX_EMBEDDING_DIMENSION for v in vetores)


def test_lista_vazia_nao_chama_o_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeOllama()
    monkeypatch.setattr(document_processing, "call_ollama_json", fake)

    assert request_embeddings_batch([]) == []
    assert fake.calls == []


def test_quantidade_de_vetores_divergente_e_erro(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(document_processing, "call_ollama_json", _FakeOllama(drop_one=True))

    with pytest.raises(RuntimeError, match="embeddings"):
        request_embeddings_batch(["a", "b", "c"])


class _Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_generate_envia_num_ctx_configurado(monkeypatch: pytest.MonkeyPatch) -> None:
    enviados: list[dict] = []

    def fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        import json

        enviados.append(json.loads(request.data))
        return _Response(b'{"response": "ok"}')

    monkeypatch.setattr(document_processing.urllib_request, "urlopen", fake_urlopen)

    call_ollama_json("/api/generate", {"model": "m", "prompt": "p", "options": {"temperature": 0}})
    call_ollama_json("/api/embed", {"model": "e", "input": ["x"]})

    assert enviados[0]["options"] == {"temperature": 0, "num_ctx": settings.llm_num_ctx}
    assert "options" not in enviados[1]
