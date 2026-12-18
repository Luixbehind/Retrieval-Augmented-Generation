"""Busca legada congelada (specs/004-rag-busca-hibrida, T001/T002, FR-018).

O resultado esperado foi conferido contra o `RetrievalService.retrieve_lgpd` da develop (`10fac83`) antes
de a busca ser reescrita: a cópia em `app.evaluation.busca_legada` precisa reproduzir exatamente a busca
antiga para a comparação antes/depois do `medir-busca` ser justa.
"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from app.evaluation.busca_legada import buscar_legada
from app.models.content_environment import ContentEnvironmentEnum
from tests.test_retrieval_db import FILLERS, QUERY, QUERY_VECTOR, _chunk, _knowledge_base, _vector

pytestmark = pytest.mark.db

# (conteúdo, score) na ordem devolvida pela busca antiga para o corpus de `_corpus`.
ESPERADO = [
    ("Consentimento específico para dados de saúde do paciente.", 0.9528443),
    ("Consentimento para envio de marketing.", 0.4064131),
    ("Prazo de retenção de prontuários.", 0.0862044),
]


def _corpus(db: Session):  # noqa: ANN202
    kb = _knowledge_base(db, "kb-legada")
    _chunk(db, kb, "Consentimento específico para dados de saúde do paciente.", _vector(e0=1.0))
    _chunk(db, kb, "Consentimento para envio de marketing.", _vector(e0=1.0, e1=1.0))
    _chunk(db, kb, "Prazo de retenção de prontuários.", _vector(e0=0.3, e2=1.0))
    _chunk(db, kb, "Dados de saúde e consentimento do titular.", _vector(e1=1.0))
    for i, filler in enumerate(FILLERS, start=3):
        _chunk(db, kb, filler, _vector(**{f"e{i}": 1.0}))
    _chunk(db, kb, "Consentimento em edição.", QUERY_VECTOR, ContentEnvironmentEnum.EDIT)
    return kb


def test_busca_legada_reproduz_a_busca_antiga(db_session: Session) -> None:
    kb = _corpus(db_session)

    resultado = buscar_legada(
        db_session, QUERY_VECTOR, QUERY, environment=ContentEnvironmentEnum.PUBLISHED, knowledge_base_id=kb
    )

    assert [(item["content"], round(item["score"], 7)) for item in resultado] == ESPERADO
    assert {item["source"] for item in resultado} == {"LGPD"}
