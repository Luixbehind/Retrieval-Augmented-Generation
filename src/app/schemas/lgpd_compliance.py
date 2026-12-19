from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ApplicableArticle(BaseModel):
    article: str
    description: str
    fundamentos: list[str] = Field(
        default_factory=list,
        description="Referências dos trechos da LGPD recuperados na análise que fundamentam o artigo "
        "(ex.: 'Art. 7º, V'). Vazio em relatórios anteriores à feature 003.",
    )


class CitacaoDescartada(BaseModel):
    """Artigo citado pelo modelo e removido de `applicable_articles` na validação."""

    article: str
    description: str
    motivo: Literal["inexistente", "nao_recuperado"] = Field(
        description="`inexistente`: não é artigo vigente da LGPD; `nao_recuperado`: existe, mas nenhum trecho "
        "dele foi recuperado para a análise."
    )


class LgpdComplianceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overall_status: str
    summary: str
    points_correct: list[str]
    points_outside_law: list[str]
    applicable_articles: list[ApplicableArticle]
    risks: list[str]
    recommendations: list[str]
    citacoes_descartadas: list[CitacaoDescartada] = Field(
        default_factory=list,
        description="Citações de artigos removidas na validação. Vazio em relatórios anteriores à feature 003.",
    )
    report_id: str | None = Field(default=None, description="Identificador do relatório persistido para download.")


class LgpdComplianceStatusResponse(BaseModel):
    """Status de uma análise de conformidade LGPD, rodando em background."""

    model_config = ConfigDict(extra="forbid")

    report_id: str
    processing_status: Literal["PENDING", "COMPLETED", "FAILED"]
    error_message: str | None = Field(default=None, description="Preenchido apenas quando processing_status é FAILED.")
    result: LgpdComplianceResponse | None = Field(
        default=None, description="Preenchido apenas quando processing_status é COMPLETED."
    )
    schema_file_name: str | None = Field(default=None, description="Nome do arquivo de schema enviado nesta análise.")
    terms_file_name: str | None = Field(
        default=None, description="Nome do arquivo de termo de compromisso enviado nesta análise."
    )
    model_name: str | None = Field(
        default=None, description="Modelo usado na análise. Vazio em relatórios anteriores à feature 005."
    )
