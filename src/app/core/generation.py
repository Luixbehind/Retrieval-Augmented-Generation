"""Modelo e parâmetros de geração de cada tarefa (specs/005-rag-modelo-llm, FR-001 a FR-004).

Único lugar que resolve o fallback para `LLM_MODEL`: variável de modelo vazia usa o modelo geral.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.config import settings


@dataclass(frozen=True)
class GenerationConfig:
    model: str
    num_ctx: int
    temperature: float
    num_predict: int | None = None
    think: bool = False

    def payload(self, prompt: str, *, stream: bool = False, schema: dict[str, Any] | None = None) -> dict[str, object]:
        """Corpo de `/api/generate`. `think` vai sempre: omitido, alguns modelos raciocinam por padrão."""
        options: dict[str, object] = {"num_ctx": self.num_ctx, "temperature": self.temperature}
        if self.num_predict is not None:
            options["num_predict"] = self.num_predict
        payload: dict[str, object] = {
            "model": self.model,
            "prompt": prompt,
            "stream": stream,
            "think": self.think,
            "options": options,
        }
        if schema is not None:
            payload["format"] = schema
        return payload


def _model(name: str | None) -> str:
    return (name or "").strip() or settings.llm_model


def analysis_generation(*, model: str | None = None, think: bool | None = None) -> GenerationConfig:
    """Configuração da análise; `model` e `think` só são passados pelo comparativo de modelos."""
    think = settings.analysis_think if think is None else think
    return GenerationConfig(
        model=model or _model(settings.analysis_model),
        num_ctx=settings.analysis_num_ctx,
        temperature=settings.analysis_temperature,
        # O raciocínio conta no limite da resposta.
        num_predict=settings.analysis_think_reserve_tokens if think else settings.llm_answer_reserve_tokens,
        think=think,
    )


def chat_generation(*, model: str | None = None) -> GenerationConfig:
    return GenerationConfig(
        model=model or _model(settings.chat_model),
        num_ctx=settings.chat_num_ctx,
        temperature=settings.chat_temperature,
    )


def golden_generation() -> GenerationConfig:
    return GenerationConfig(
        model=_model(settings.golden_model),
        num_ctx=settings.golden_num_ctx,
        temperature=settings.golden_temperature,
    )


def judge_model() -> str:
    return _model(settings.ragas_judge_model)
