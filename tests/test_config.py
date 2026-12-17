"""Configurações removidas não quebram a inicialização (specs/001-rag-higiene-codigo, FR-005)."""

from __future__ import annotations

import pytest

from app.core.config import Settings


def test_settings_ignora_chaves_obsoletas_no_ambiente(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql+psycopg://antigo:antigo@localhost:5432/antigo")
    monkeypatch.setenv("REPORT_STORAGE_DIR", "data/reports")

    settings = Settings(_env_file=None)

    assert not hasattr(settings, "supabase_db_url")
    assert not hasattr(settings, "report_storage_dir")


def test_get_database_url_exige_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql+psycopg://antigo:antigo@localhost:5432/antigo")

    settings = Settings(_env_file=None)

    with pytest.raises(ValueError, match="DATABASE_URL"):
        settings.get_database_url()


def test_get_database_url_usa_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "postgresql+psycopg://usuario:senha@localhost:5433/banco"
    monkeypatch.setenv("DATABASE_URL", url)

    assert Settings(_env_file=None).get_database_url() == url
