"""Relatório indexado por item para o chat (specs/003-rag-ingestao-lgpd, FR-007, SC-005, research D8)."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.content_environment import ContentEnvironmentEnum
from app.models.knowledge_base import KnowledgeBase
from app.models.legal_chunk import LegalChunk
from app.repositories.legal_documents_repository import start_compliance_report
from app.schemas.lgpd_compliance import LgpdComplianceResponse
from app.services import lgpd_compliance_service
from app.services.lgpd_compliance_service import (
    _finalize_completed_report,
    build_report_items,
    build_report_sections,
    get_report_sections_by_id,
)
from app.services.retrieval_service import RetrievalService

DIMENSION = 1536


def _report() -> LgpdComplianceResponse:
    return LgpdComplianceResponse(
        overall_status="PARTIAL",
        summary="Há lacunas de consentimento e de segurança.",
        points_correct=["Finalidade do cadastro descrita no termo."],
        points_outside_law=[
            "Compartilhamento de dados de saúde com parceiros comerciais sem base legal.",
            "Retenção indefinida de prontuários.",
        ],
        applicable_articles=[
            {"article": "Art. 11", "description": "Dados sensíveis", "fundamentos": ["Art. 11, I", "Art. 11, II"]},
            {"article": "Art. 16", "description": "Eliminação", "fundamentos": []},
        ],
        risks=["Sanção da ANPD."],
        recommendations=[],
    )


def test_um_item_por_achado_com_secao_e_artigo() -> None:
    itens = build_report_items(_report())

    assert [(secao, artigo) for secao, artigo, _ in itens] == [
        ("Resumo executivo", None),
        ("Pontos corretos", None),
        ("Pontos fora da lei", None),
        ("Pontos fora da lei", None),
        ("Artigos da LGPD aplicáveis", "Art. 11"),
        ("Artigos da LGPD aplicáveis", "Art. 16"),
        ("Riscos", None),
        ("Recomendações", None),
    ]
    assert itens[4][2] == "Art. 11: Dados sensíveis (fundamentos: Art. 11, I; Art. 11, II)"
    assert itens[5][2] == "Art. 16: Eliminação"
    assert itens[7][2] == "Nenhuma recomendação identificada."


def test_secoes_do_download_sao_os_itens_agrupados() -> None:
    secoes = build_report_sections(_report())

    assert [titulo for titulo, _ in secoes] == [
        "Resumo executivo",
        "Pontos corretos",
        "Pontos fora da lei",
        "Artigos da LGPD aplicáveis",
        "Riscos",
        "Recomendações",
    ]
    assert secoes[2][1] == (
        "Compartilhamento de dados de saúde com parceiros comerciais sem base legal.\nRetenção indefinida de prontuários."
    )


# --- banco real ------------------------------------------------------------------------------------


def _vector(index: int) -> list[float]:
    vector = [0.0] * DIMENSION
    vector[index] = 1.0
    return vector


@pytest.fixture
def relatorio_finalizado(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    chamadas: list[list[str]] = []

    def fake_embeddings(texts: list[str]) -> list[list[float]]:
        chamadas.append(texts)
        return [_vector(i) for i in range(len(texts))]  # um eixo por item, na ordem

    monkeypatch.setattr(lgpd_compliance_service, "request_embeddings_batch", fake_embeddings)
    knowledge_base = KnowledgeBase(name="kb-itens")
    db_session.add(knowledge_base)
    db_session.flush()
    documento = start_compliance_report(
        db_session, knowledge_base_id=knowledge_base.id, title="Relatório", version="report-v1"
    )
    _finalize_completed_report(
        db_session, _report(), legal_document_id=documento.id, knowledge_base_id=knowledge_base.id
    )
    return db_session, documento, knowledge_base, chamadas


@pytest.mark.db
def test_chunks_por_item_em_ordem_com_uma_chamada_de_embeddings(relatorio_finalizado) -> None:
    db, documento, _, chamadas = relatorio_finalizado

    chunks = db.scalars(
        select(LegalChunk).where(LegalChunk.document_id == documento.id).order_by(LegalChunk.created_at, LegalChunk.id)
    ).all()

    assert len(chamadas) == 1
    assert [c.content for c in chunks] == [conteudo for _, _, conteudo in build_report_items(_report())]
    assert [c.section for c in chunks][:3] == ["Resumo executivo", "Pontos corretos", "Pontos fora da lei"]
    assert all(c.embedding is not None for c in chunks)


@pytest.mark.db
def test_download_reagrupa_os_itens_nas_secoes(relatorio_finalizado) -> None:
    db, documento, _, _ = relatorio_finalizado

    _, secoes = get_report_sections_by_id(db, documento.id)

    assert secoes == build_report_sections(_report())


@pytest.mark.db
def test_pergunta_sobre_um_item_recupera_o_item_primeiro(relatorio_finalizado) -> None:
    db, _, knowledge_base, _ = relatorio_finalizado

    resultados = asyncio.run(
        RetrievalService(db).retrieve_lgpd(
            _vector(2),  # eixo do 1º item de "Pontos fora da lei"
            "compartilhamento de dados de saúde com parceiros",
            environment=ContentEnvironmentEnum.EDIT,
            knowledge_base_id=knowledge_base.id,
        )
    )

    assert resultados[0]["content"].startswith("Compartilhamento de dados de saúde com parceiros")
    assert resultados[0]["section"] == "Pontos fora da lei"
    assert "Retenção indefinida" not in resultados[0]["content"]
