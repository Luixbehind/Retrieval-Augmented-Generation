"""Cenários de avaliação: termo + schema + gabarito de violações + golden dataset.

Formato descrito em specs/002-rag-cenario-avaliacao/data-model.md. Todos os dados são fictícios.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCENARIOS_DIR = Path(__file__).resolve().parents[3] / "data" / "eval_scenarios"


class Tema(StrEnum):
    DADO_SENSIVEL = "dado_sensivel"
    BASE_LEGAL = "base_legal"
    CONSENTIMENTO = "consentimento"
    RETENCAO_ELIMINACAO = "retencao_eliminacao"
    DIREITOS_TITULAR = "direitos_titular"
    SEGURANCA = "seguranca"
    COMPARTILHAMENTO_TERCEIROS = "compartilhamento_terceiros"
    TRANSFERENCIA_INTERNACIONAL = "transferencia_internacional"
    ENCARREGADO_DPO = "encarregado_dpo"


class Origem(StrEnum):
    SCHEMA = "schema"
    TERMO = "termo"
    DIVERGENCIA = "divergencia"


class Severidade(StrEnum):
    ALTA = "alta"
    MEDIA = "media"
    BAIXA = "baixa"


class ItemGabarito(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^V\d{2}$")
    tema: Tema
    descricao: str = Field(min_length=1)
    origem: Origem
    evidencias: list[str] = Field(min_length=1)
    artigos_esperados: list[str] = Field(min_length=1)
    severidade: Severidade
    palavras_chave: list[str] = Field(min_length=1)


class Gabarito(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cenario: str = Field(min_length=1)
    versao: str = Field(min_length=1)
    violations: list[ItemGabarito]

    @field_validator("violations")
    @classmethod
    def _ids_unicos(cls, violations: list[ItemGabarito]) -> list[ItemGabarito]:
        ids = [item.id for item in violations]
        if len(ids) != len(set(ids)):
            raise ValueError("ids de violação repetidos no gabarito")
        return violations


class GoldenQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    violation_id: str | None = None
    question: str = Field(min_length=1)
    reference_answer: str = Field(min_length=1)


class GoldenDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cenario: str = Field(min_length=1)
    questions: list[GoldenQuestion]

    @model_validator(mode="after")
    def _ids_unicos(self) -> GoldenDataset:
        ids = [question.id for question in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("ids de pergunta repetidos no golden dataset")
        return self


@dataclass(frozen=True)
class Scenario:
    name: str
    path: Path
    gabarito: Gabarito
    golden: GoldenDataset

    @property
    def schema_path(self) -> Path:
        return self.path / "schema.sql"

    @property
    def termo_md_path(self) -> Path:
        return self.path / "termo.md"

    @property
    def termo_pdf_path(self) -> Path:
        return self.path / "termo_compromisso.pdf"

    @property
    def termo_docx_path(self) -> Path:
        return self.path / "termo_compromisso.docx"


def load_scenario(path: Path) -> Scenario:
    """Carrega e valida a pasta de um cenário; levanta erro se o gabarito/golden não baterem com a pasta."""
    gabarito = Gabarito.model_validate(json.loads((path / "gabarito.json").read_text(encoding="utf-8")))
    golden = GoldenDataset.model_validate(json.loads((path / "golden_dataset.json").read_text(encoding="utf-8")))
    for name in (gabarito.cenario, golden.cenario):
        if name != path.name:
            raise ValueError(f"cenário {name!r} não corresponde à pasta {path.name!r}")
    return Scenario(name=path.name, path=path, gabarito=gabarito, golden=golden)


def list_scenarios(base_dir: Path = SCENARIOS_DIR) -> list[Path]:
    return sorted(p for p in base_dir.iterdir() if p.is_dir() and (p / "gabarito.json").exists())
