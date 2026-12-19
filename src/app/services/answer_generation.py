from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

import httpx

from app.core.config import settings
from app.core.generation import GenerationConfig, chat_generation
from app.prompts.lgpd_analysis import build_report_answer_prompt
from app.services.document_processing import call_ollama_json, context_error, model_error
from app.services.lgpd_retrieval import check_generation


# Teto de uma resposta em streaming, igual à espera máxima da chamada sem streaming. O timeout do httpx vale por
# leitura e não para uma resposta que se repete sem fim.
MAX_SECONDS = 600


def _report_prompt(query: str, chunks: list[dict[str, Any]]) -> str | None:
    report_context = "\n\n".join(
        f"[{chunk.get('article') or chunk.get('section') or 'Trecho'}] {chunk.get('content') or ''}".strip()
        for chunk in chunks
        if chunk.get("content")
    ).strip()

    if not report_context:
        return None

    return build_report_answer_prompt(report_context=report_context, question=query)


def generate_report_answer(
    query: str, chunks: list[dict[str, Any]], config: GenerationConfig | None = None
) -> str | None:
    """Gera uma resposta em linguagem natural para a pergunta, usando os trechos do relatório recuperados como contexto.
    O que não cabe no contexto do modelo falha, nunca é cortado em silêncio."""
    prompt = _report_prompt(query, chunks)
    if prompt is None:
        return None
    config = config or chat_generation()
    response = call_ollama_json("/api/generate", config.payload(prompt), strict_context=True)
    check_generation(response, config)
    answer = str(response.get("response", "")).strip()
    return answer or None


def _async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=settings.ollama_base_url, timeout=httpx.Timeout(MAX_SECONDS, connect=10))


async def _ndjson(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Um JSON por linha. Não usa `aiter_lines`, que também corta em separadores Unicode (U+0085, U+2028)
    que podem vir dentro do texto."""
    buffer = b""
    async with aclosing(response.aiter_bytes()) as blocks:
        async for data in blocks:
            *lines, buffer = (buffer + data).split(b"\n")
            for line in lines:
                if line.strip():
                    yield json.loads(line)
    if buffer.strip():
        yield json.loads(buffer)


async def stream_report_answer(
    query: str, chunks: list[dict[str, Any]], config: GenerationConfig | None = None
) -> AsyncIterator[str]:
    """Como `generate_report_answer`, em pedaços. Fechar o gerador fecha a conexão, e o Ollama para de gerar."""
    prompt = _report_prompt(query, chunks)
    if prompt is None:
        return
    config = config or chat_generation()
    payload = {**config.payload(prompt, stream=True), "truncate": False}
    deadline = time.monotonic() + MAX_SECONDS
    async with _async_client() as client, client.stream("POST", "/api/generate", json=payload) as response:
        if response.status_code != 200:
            body = (await response.aread()).decode("utf-8", errors="replace")
            raise (
                model_error(response.status_code, body, config.model)
                or context_error(response.status_code, body)
                or RuntimeError(f"Ollama respondeu HTTP {response.status_code}")
            )
        started = False
        async with aclosing(_ndjson(response)) as events:
            async for event in events:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"a resposta passou de {MAX_SECONDS} s")
                if event.get("error"):
                    raise RuntimeError("o Ollama interrompeu a geração")
                text = str(event.get("response") or "")
                if not started:
                    text = text.lstrip()  # alguns modelos começam com espaços ou linhas em branco
                if text:
                    started = True
                    yield text
                if event.get("done"):
                    check_generation(event, config)
                    return
    raise RuntimeError("o streaming do Ollama terminou antes do fim da resposta")
