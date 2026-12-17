"""Nome de arquivo do relatório para download (specs/001-rag-higiene-codigo, FR-009)."""

from __future__ import annotations

from app.services.lgpd_compliance_service import slugify_report_name


def test_slugify_troca_caracteres_nao_alfanumericos_por_hifen() -> None:
    assert slugify_report_name("Relatório de Compliance LGPD - schema + termo") == (
        "relat-rio-de-compliance-lgpd-schema-termo"
    )


def test_slugify_corta_em_80_caracteres() -> None:
    assert len(slugify_report_name("a" * 200)) == 80


def test_slugify_usa_nome_padrao_quando_vazio() -> None:
    assert slugify_report_name("") == "relatorio-lgpd"
    assert slugify_report_name("---") == "relatorio-lgpd"
