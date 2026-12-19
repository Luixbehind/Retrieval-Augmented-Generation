"""Registro do modelo usado (specs/005-rag-modelo-llm, FR-012)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.api.v1.endpoints.lgpd_compliance import _legal_document_to_status_response
from app.core import generation
from app.core.config import Settings
from app.models.knowledge_base import KnowledgeBase
from app.models.legal_document import LegalDocument, LegalDocumentProcessingStatusEnum
from app.repositories.legal_documents_repository import mark_report_failed
from app.services.lgpd_compliance_service import start_lgpd_compliance_analysis


@pytest.mark.db
def test_modelo_da_analise_gravado_no_pending_e_mantido_na_falha(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANALYSIS_MODEL", "modelo-analise")
    monkeypatch.setattr(generation, "settings", Settings(_env_file=None))
    base = KnowledgeBase(name="kb-modelo")
    db_session.add(base)
    db_session.flush()

    documento = start_lgpd_compliance_analysis(
        db_session, knowledge_base_id=base.id, schema_file_name="s.sql", terms_file_name="t.pdf"
    )
    assert _legal_document_to_status_response(documento).model_name == "modelo-analise"

    mark_report_failed(db_session, legal_document_id=documento.id, error_message="falhou")
    db_session.expire_all()
    resposta = _legal_document_to_status_response(db_session.get(LegalDocument, documento.id))
    assert (resposta.processing_status, resposta.model_name) == ("FAILED", "modelo-analise")


def test_relatorio_antigo_tem_campo_vazio() -> None:
    antigo = SimpleNamespace(
        id=uuid4(),
        processing_status=LegalDocumentProcessingStatusEnum.PENDING,
        result_json=None,
        error_message=None,
        schema_file_name=None,
        terms_file_name=None,
        model_name=None,
    )

    assert _legal_document_to_status_response(antigo).model_name is None
