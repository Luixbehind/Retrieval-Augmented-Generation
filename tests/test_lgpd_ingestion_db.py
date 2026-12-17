"""Ingestão idempotente da LGPD contra PostgreSQL + pgvector real (specs/003-rag-ingestao-lgpd, FR-002, FR-010).

Usa poucos dispositivos sintéticos e vetores determinísticos: o que se testa é a gravação, não o parser.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.legal.lgpd_parser import Provision
from app.models.lgpd_provision import LgpdProvision
from app.services.lgpd_ingestion import ingest_into_tenant, replace_provisions

pytestmark = pytest.mark.db

DIMENSION = 1536


def _provisions(prefix: str, n: int = 3) -> list[Provision]:
    return [Provision(f"Art. {i + 1}º", i + 1, str(i + 1), i, f"{prefix} dispositivo {i + 1}") for i in range(n)]


def _vectors(n: int) -> list[list[float]]:
    return [[float(i + 1)] + [0.0] * (DIMENSION - 1) for i in range(n)]


def _versions(session: Session) -> dict[str, int]:
    rows = session.execute(select(LgpdProvision.law_version, func.count()).group_by(LgpdProvision.law_version))
    return dict(rows.all())


def test_primeira_ingestao_e_repeticao_sem_mudanca(db_session: Session) -> None:
    provisions = _provisions("v1")

    assert ingest_into_tenant(db_session, provisions, _vectors(3), "v1") == "ingerido"
    assert ingest_into_tenant(db_session, provisions, _vectors(3), "v1") == "sem mudança"

    assert _versions(db_session) == {"v1": 3}
    gravado = db_session.scalars(select(LgpdProvision).order_by(LgpdProvision.position)).first()
    assert (gravado.reference, gravado.article_number, gravado.content) == ("Art. 1º", 1, "v1 dispositivo 1")


def test_versao_nova_substitui_por_completo(db_session: Session) -> None:
    ingest_into_tenant(db_session, _provisions("v1", 3), _vectors(3), "v1")

    assert ingest_into_tenant(db_session, _provisions("v2", 2), _vectors(2), "v2") == "substituido"

    assert _versions(db_session) == {"v2": 2}


def test_versao_incompleta_e_regravada(db_session: Session) -> None:
    ingest_into_tenant(db_session, _provisions("v1", 3), _vectors(3), "v1")
    db_session.execute(delete(LgpdProvision).where(LgpdProvision.position == 2))

    assert ingest_into_tenant(db_session, _provisions("v1", 3), _vectors(3), "v1") == "substituido"
    assert _versions(db_session) == {"v1": 3}


def test_falha_na_gravacao_preserva_a_versao_anterior(db_session: Session) -> None:
    ingest_into_tenant(db_session, _provisions("v1", 3), _vectors(3), "v1")
    vetores_invalidos = _vectors(2) + [[1.0, 2.0]]  # dimensão errada: o banco recusa no meio da gravação

    with pytest.raises(Exception):  # noqa: B017 - qualquer erro do banco serve; o que importa é o rollback
        ingest_into_tenant(db_session, _provisions("v2", 3), vetores_invalidos, "v2")

    assert _versions(db_session) == {"v1": 3}


def test_quantidade_de_vetores_divergente_nao_grava(db_session: Session) -> None:
    ingest_into_tenant(db_session, _provisions("v1", 3), _vectors(3), "v1")

    with pytest.raises(ValueError, match="embeddings"):
        ingest_into_tenant(db_session, _provisions("v2", 3), _vectors(2), "v2")

    assert _versions(db_session) == {"v1": 3}


@pytest.fixture
def committed_v1(db_engine: Engine) -> Iterator[None]:
    """Versão v1 gravada de fato (commit), para observar a substituição a partir de outra conexão."""
    with Session(db_engine) as session:
        session.execute(delete(LgpdProvision))
        ingest_into_tenant(session, _provisions("v1", 3), _vectors(3), "v1")
    yield
    with Session(db_engine) as session:
        session.execute(delete(LgpdProvision))
        session.commit()


def test_leitura_concorrente_ve_uma_versao_inteira(db_engine: Engine, committed_v1: None) -> None:
    with Session(db_engine) as escritor, Session(db_engine) as leitor:
        replace_provisions(escritor, _provisions("v2", 2), _vectors(2), "v2")  # sem commit ainda

        assert _versions(leitor) == {"v1": 3}
        leitor.rollback()

        escritor.commit()
        assert _versions(leitor) == {"v2": 2}
