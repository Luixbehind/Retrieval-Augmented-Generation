"""Fixtures compartilhadas. Os testes marcados `db` usam um PostgreSQL + pgvector real (research D4 da 002)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parents[1]

MENSAGEM_SEM_BANCO = """TEST_DATABASE_URL não definida: os testes marcados `db` precisam de PostgreSQL + pgvector.
Localmente:
  docker compose up -d db
  docker compose exec db psql -U <usuario> -d <banco> -c "CREATE DATABASE rag_test"
  export TEST_DATABASE_URL=postgresql+psycopg://<usuario>:<senha>@localhost:5433/rag_test
Para rodar só os outros testes: pytest -m "not db"."""


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail(MENSAGEM_SEM_BANCO, pytrace=False)

    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))

    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.attributes["engine_url"] = url
    command.upgrade(config, "head")

    yield engine
    engine.dispose()


def _migrate(url: str) -> None:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.attributes["engine_url"] = url
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def second_tenant_engine(db_engine: Engine) -> Iterator[Engine]:
    """Banco de um segundo tenant (`<banco de teste>_t2`), para testes de isolamento entre tenants.

    Exige que o usuário do `TEST_DATABASE_URL` possa criar bancos (`CREATE DATABASE`).
    """
    url = make_url(os.environ["TEST_DATABASE_URL"])
    name = f"{url.database}_t2"
    try:
        with db_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            exists = connection.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}).scalar()
            if not exists:
                connection.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:  # noqa: BLE001
        pytest.fail(
            f"não foi possível criar o banco {name} para o teste de isolamento entre tenants ({type(exc).__name__}): "
            "dê permissão CREATEDB ao usuário do TEST_DATABASE_URL ou crie o banco à mão.",
            pytrace=False,
        )
    second_url = url.set(database=name).render_as_string(hide_password=False)
    engine = create_engine(second_url, pool_pre_ping=True)
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
    _migrate(second_url)
    yield engine
    engine.dispose()


@pytest.fixture
def second_tenant_session(second_tenant_engine: Engine) -> Iterator[Session]:
    connection = second_tenant_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    """Sessão dentro de uma transação desfeita ao final: cada teste começa com o banco limpo."""
    connection = db_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()
