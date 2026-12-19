"""Reranker por LLM local (specs/004-rag-busca-hibrida, US4, research D5): FR-011 e FR-012."""

from __future__ import annotations

import http.client
import json
import logging
import socket
import urllib.error
from typing import Any

import pytest

from app.core.config import settings
from app.services import reranker
from app.services.retrieval_service import Candidate

PERGUNTA = "Dados de saúde podem ser compartilhados com parceiros de publicidade?"


def _candidatos(n: int) -> list[Candidate]:
    return [
        Candidate(
            id=f"id-{i}", content=f"texto confidencial {i}", article=None, section=None, similarity=0.5, rank_vetorial=i
        )
        for i in range(1, n + 1)
    ]


class FakePost:
    """Substitui a chamada HTTP ao Ollama; guarda o que foi enviado."""

    def __init__(self, resposta: Any = None, erro: BaseException | None = None) -> None:
        self.resposta = resposta
        self.erro = erro
        self.chamadas: list[tuple[str, dict, float]] = []

    def __call__(self, path: str, payload: dict, timeout: float) -> dict:
        self.chamadas.append((path, payload, timeout))
        if self.erro is not None:
            raise self.erro
        conteudo = self.resposta if isinstance(self.resposta, str) else json.dumps(self.resposta)
        return {"message": {"role": "assistant", "content": conteudo}}


def _ids(candidatos: list[Candidate]) -> list[str]:
    return [c.id for c in candidatos]


def test_ordena_pela_nota_com_desempate_pela_fusao() -> None:
    post = FakePost({"notas": {"c1": 2, "c2": 9, "c3": 9, "c4": 5}})

    resultado = reranker.rerank(PERGUNTA, _candidatos(4), post=post)

    assert _ids(resultado) == ["id-2", "id-3", "id-4", "id-1"]


def test_ids_ausentes_vao_para_o_fim_na_ordem_da_fusao() -> None:
    post = FakePost({"notas": {"c3": 1}})

    resultado = reranker.rerank(PERGUNTA, _candidatos(4), post=post)

    assert _ids(resultado) == ["id-3", "id-1", "id-2", "id-4"]


def test_nota_invalida_conta_como_ausente() -> None:
    post = FakePost({"notas": {"c1": "alta", "c2": 3, "c3": True}})

    resultado = reranker.rerank(PERGUNTA, _candidatos(3), post=post)

    assert _ids(resultado) == ["id-2", "id-1", "id-3"]


def test_so_os_20_primeiros_vao_ao_modelo_e_o_resto_mantem_a_ordem() -> None:
    post = FakePost({"notas": {"c20": 10}})

    resultado = reranker.rerank(PERGUNTA, _candidatos(25), post=post)

    enviados = post.chamadas[0][1]["messages"][-1]["content"]
    assert "c20" in enviados and "c21" not in enviados
    assert _ids(resultado)[0] == "id-20"
    assert _ids(resultado)[20:] == [f"id-{i}" for i in range(21, 26)]
    assert len(resultado) == 25


def test_payload_usa_json_temperatura_zero_e_modelo_da_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "reranker_model", "modelo-teste")
    monkeypatch.setattr(settings, "reranker_timeout_s", 7.5)
    post = FakePost({"notas": {}})

    reranker.rerank(PERGUNTA, _candidatos(2), post=post)

    path, payload, timeout = post.chamadas[0]
    assert path == "/api/chat"
    assert payload["model"] == "modelo-teste"
    assert payload["format"] == "json"
    assert payload["stream"] is False
    assert payload["options"]["temperature"] == 0
    # contexto explícito, como nas outras chamadas ao Ollama: sem ele o prompt longo seria cortado em silêncio
    assert payload["options"]["num_ctx"] == settings.llm_num_ctx
    assert payload["think"] is False  # omitido, alguns modelos raciocinam e estouram o tempo
    assert payload["truncate"] is False  # prompt grande demais falha e cai na ordem da fusão
    assert timeout == 7.5
    assert PERGUNTA in payload["messages"][-1]["content"]


def test_lista_vazia_nao_chama_o_modelo() -> None:
    post = FakePost({"notas": {}})

    assert reranker.rerank(PERGUNTA, [], post=post) == []
    assert post.chamadas == []


@pytest.mark.parametrize(
    "post",
    [
        FakePost(erro=TimeoutError("timed out")),
        FakePost(erro=socket.timeout("timed out")),
        FakePost(erro=urllib.error.HTTPError("http://x", 500, "erro", {}, None)),  # type: ignore[arg-type]
        FakePost(erro=urllib.error.URLError("recusada")),
        FakePost("isto não é json"),
        FakePost({"outra_chave": 1}),
        FakePost({"notas": ["c1", "c2"]}),
        FakePost(["lista"]),
        FakePost(erro=http.client.IncompleteRead(b"parcial")),
        FakePost(erro=http.client.BadStatusLine("lixo")),
        FakePost(erro=RuntimeError("inesperado")),
    ],
    ids=[
        "timeout",
        "socket-timeout",
        "http-500",
        "sem-conexao",
        "json-invalido",
        "sem-notas",
        "notas-lista",
        "nao-objeto",
        "incomplete-read",
        "bad-status",
        "erro-inesperado",
    ],
)
def test_falha_devolve_a_ordem_da_fusao_e_loga_so_o_tipo(post: FakePost, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="app.services.reranker")
    candidatos = _candidatos(3)

    resultado = reranker.rerank(PERGUNTA, candidatos, post=post)

    assert _ids(resultado) == ["id-1", "id-2", "id-3"]
    avisos = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(avisos) == 1
    assert "confidencial" not in caplog.text and PERGUNTA not in caplog.text


def test_notas_nao_finitas_contam_como_ausentes() -> None:
    """NaN/Infinity são aceitos pelo json.loads e quebrariam a ordenação."""
    post = FakePost('{"notas": {"c1": NaN, "c2": 4, "c3": Infinity, "c4": -Infinity}}')

    resultado = reranker.rerank(PERGUNTA, _candidatos(4), post=post)

    assert _ids(resultado) == ["id-2", "id-1", "id-3", "id-4"]


def test_contexto_igual_ao_do_chat_quando_o_modelo_e_o_mesmo(monkeypatch: pytest.MonkeyPatch) -> None:
    """`num_ctx` diferente faria o Ollama recarregar o modelo a cada pergunta (specs/005-rag-modelo-llm)."""
    monkeypatch.setattr(settings, "chat_num_ctx", 8192)
    monkeypatch.setattr(settings, "llm_num_ctx", 16384)
    monkeypatch.setattr(settings, "chat_model", "outro")
    assert reranker._num_ctx("curto") == 16384

    monkeypatch.setattr(settings, "chat_model", settings.reranker_model)
    assert reranker._num_ctx("curto") == 8192
    # Prompt que não cabe no contexto do chat: melhor recarregar o modelo do que perder o reranking.
    # A conta usa o pior caso medido (1,56 caractere por token), não a média.
    assert reranker._num_ctx("x" * 18_000) == 16384
