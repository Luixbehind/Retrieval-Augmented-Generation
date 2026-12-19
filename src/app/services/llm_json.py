"""Leitura estrita da saída estruturada do LLM (specs/005-rag-modelo-llm, FR-006).

A saída é pedida ao Ollama por schema JSON. O que não for JSON válido ou não seguir o schema falha: nada é
recortado nem consertado. A mensagem cita só campo e tipo do erro, nunca o conteúdo.
"""

from __future__ import annotations

from typing import TypeVar

from pydantic import BaseModel, ValidationError

ModelT = TypeVar("ModelT", bound=BaseModel)


class InvalidLlmOutput(ValueError):
    """A resposta do modelo não é JSON válido ou não segue o schema pedido."""


def parse_structured(raw: str, schema: type[ModelT]) -> ModelT:
    try:
        return schema.model_validate_json(raw)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
    # Fora do `except`: o ValidationError original carrega a resposta do modelo e não deve ir no traceback.
    if any(error["type"] == "json_invalid" for error in errors):
        raise InvalidLlmOutput("a resposta do modelo não é JSON válido; refaça a operação")
    fields = ", ".join(
        f"{'.'.join(str(part) for part in error['loc']) or 'raiz'} ({error['type']})" for error in errors
    )
    raise InvalidLlmOutput(f"a resposta do modelo não segue o formato esperado: {fields}")
