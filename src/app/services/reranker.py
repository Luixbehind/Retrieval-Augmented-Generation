"""Reranker por LLM local (specs/004-rag-busca-hibrida, US4, research D5).

Uma chamada ao Ollama (`/api/chat`, `format: json`, `temperature: 0`) dá uma nota de 0 a 10 a cada um dos
até `limite` primeiros candidatos da fusão. A ordem final segue a nota, com desempate pela ordem da fusão.
Qualquer falha devolve a ordem da fusão (FR-012). O conteúdo dos itens vai só ao Ollama local, como na
geração da resposta; os logs registram apenas o tipo do erro.
"""

from __future__ import annotations

import json
import logging
import math
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from app.core.config import settings
from app.core.generation import chat_generation
from app.services.lgpd_retrieval import estimate_tokens
from app.services.retrieval_service import RERANK_CANDIDATES, Candidate

logger = logging.getLogger(__name__)

Post = Callable[[str, dict[str, Any], float], dict[str, Any]]

_SISTEMA = (
    "Você avalia a relevância de trechos de um relatório de conformidade com a LGPD para uma pergunta. "
    'Responda só com JSON no formato {"notas": {"<id>": <nota>}}, com uma nota inteira de 0 (irrelevante) '
    "a 10 (responde diretamente à pergunta) para cada id."
)


class _RespostaInvalida(Exception):
    pass


def _post_ollama(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        settings.ollama_base_url.rstrip("/") + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


# Folga para as até 20 notas em JSON e a formatação da conversa.
_RESERVA_TOKENS = 512
# Pior caso medido no projeto (1,56): subestimar faria o Ollama recusar o prompt e a busca perder o reranking.
_CARACTERES_POR_TOKEN = 1.5


def _num_ctx(texto: str) -> int:
    """O do chat quando os dois usam o mesmo modelo e o prompt cabe: com valores diferentes o Ollama recarrega
    o modelo a cada pergunta."""
    chat = chat_generation()
    cabe = estimate_tokens(texto, _CARACTERES_POR_TOKEN) + _RESERVA_TOKENS <= chat.num_ctx
    return chat.num_ctx if chat.model == settings.reranker_model and cabe else settings.llm_num_ctx


def _payload(pergunta: str, candidatos: list[Candidate]) -> dict[str, Any]:
    trechos = "\n\n".join(f"[c{i}] {c.content}" for i, c in enumerate(candidatos, start=1))
    usuario = f"Pergunta: {pergunta}\n\nTrechos:\n{trechos}"
    return {
        "model": settings.reranker_model,
        "format": "json",
        "stream": False,
        "think": False,
        # Contexto explícito, como nas demais chamadas ao Ollama (feature 003): sem ele um prompt longo é cortado
        # em silêncio pelo começo e as notas perdem a pergunta. Com `truncate: false`, o prompt que não cabe
        # falha e a busca cai na ordem da fusão (FR-012).
        "options": {"temperature": 0, "num_ctx": _num_ctx(_SISTEMA + usuario)},
        "truncate": False,
        "messages": [
            {"role": "system", "content": _SISTEMA},
            {"role": "user", "content": usuario},
        ],
    }


def _notas(resposta: Any) -> dict[str, float]:
    try:
        conteudo = json.loads(resposta["message"]["content"])
    except (TypeError, KeyError, ValueError) as exc:
        raise _RespostaInvalida from exc
    notas = conteudo.get("notas") if isinstance(conteudo, dict) else None
    if not isinstance(notas, dict):
        raise _RespostaInvalida
    return {
        str(chave): float(valor)
        for chave, valor in notas.items()
        # bool é int em Python; NaN/Infinity passam pelo json.loads e quebrariam a ordenação
        if isinstance(valor, int | float) and not isinstance(valor, bool) and math.isfinite(valor)
    }


def rerank(
    pergunta: str,
    candidatos: list[Candidate],
    *,
    limite: int = RERANK_CANDIDATES,
    post: Post | None = None,
) -> list[Candidate]:
    """Reordena os `limite` primeiros candidatos pela nota do modelo; os demais seguem na ordem da fusão."""
    if not candidatos:
        return []
    cabeca, cauda = candidatos[:limite], candidatos[limite:]
    try:
        resposta = (post or _post_ollama)("/api/chat", _payload(pergunta, cabeca), settings.reranker_timeout_s)
        notas = _notas(resposta)
    except Exception as exc:  # noqa: BLE001 - FR-012: qualquer falha do reranker cai na ordem da fusão
        # Inclui timeout, conexão, HTTP (também http.client.IncompleteRead/BadStatusLine, que não são OSError)
        # e resposta inválida. O log tem só o tipo do erro, sem a pergunta nem os trechos.
        logger.warning("Reranker falhou (%s); mantendo a ordem da fusão", type(exc).__name__)
        return list(candidatos)
    ordem = sorted(range(len(cabeca)), key=lambda i: (-notas.get(f"c{i + 1}", -1.0), i))
    return [cabeca[i] for i in ordem] + cauda
