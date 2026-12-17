"""Ingestão da LGPD por dispositivo em cada banco de tenant (specs/003-rag-ingestao-lgpd, research D3).

Comando `ingerir-lgpd` (contracts/cli-ingerir-lgpd.md): lê e valida o texto, calcula os embeddings em
lote uma única vez e grava em todos os tenants ativos (ou em `--tenant`). Por tenant a gravação é
idempotente e atômica: a mesma versão completa é pulada; outra versão é substituída numa transação.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import sys
import time
from pathlib import Path

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.tenant_db import get_tenant_session_factory
from app.legal.lgpd_parser import InvalidLawText, Provision, parse_lgpd
from app.models.lgpd_provision import LgpdProvision
from app.services.document_processing import request_embeddings_batch

logger = logging.getLogger(__name__)

DEFAULT_LGPD_PATH = Path("data/legal/lgpd/lgpd_clean.txt")

ACTION_INGESTED = "ingerido"
ACTION_REPLACED = "substituido"
ACTION_UNCHANGED = "sem mudança"
ACTION_FAILED = "falhou"

EXIT_OK = 0
EXIT_TENANT_FAILED = 1
EXIT_BEFORE_WRITE = 2


def ingestion_version(provisions: list[Provision], embedding_model: str) -> str:
    """Versão da base gravada: SHA-256 do modelo de embedding e dos dispositivos (referência + texto).

    Muda quando o texto da lei, o parser ou o modelo de embedding mudam; assim a reingestão nunca deixa
    vetores de outro modelo ou trechos de um parser antigo como "sem mudança"."""
    digest = hashlib.sha256(f"embedding_model={embedding_model}\n".encode())
    for provision in provisions:
        digest.update(f"{provision.position}\x1f{provision.reference}\x1f{provision.content}\x1e".encode())
    return digest.hexdigest()


def replace_provisions(
    session: Session, provisions: list[Provision], embeddings: list[list[float]], version: str
) -> None:
    """Apaga a base atual e grava `provisions` na transação corrente, sem commit."""
    if len(embeddings) != len(provisions):
        raise ValueError(f"{len(embeddings)} embeddings para {len(provisions)} dispositivos")
    session.execute(delete(LgpdProvision))
    if provisions:
        session.execute(
            insert(LgpdProvision),
            [
                {
                    "reference": p.reference,
                    "article_number": p.article_number,
                    "article_label": p.article_label,
                    "position": p.position,
                    "content": p.content,
                    "embedding": vector,
                    "law_version": version,
                }
                for p, vector in zip(provisions, embeddings, strict=True)
            ],
        )


def ingest_into_tenant(
    session: Session, provisions: list[Provision], embeddings: list[list[float]], version: str
) -> str:
    """Grava a versão `version` no banco do tenant; devolve a ação executada."""
    if len(embeddings) != len(provisions):
        raise ValueError(f"{len(embeddings)} embeddings para {len(provisions)} dispositivos")
    current = dict(
        session.execute(select(LgpdProvision.law_version, func.count()).group_by(LgpdProvision.law_version)).all()
    )
    if current == {version: len(provisions)}:
        session.rollback()  # encerra a transação de leitura
        return ACTION_UNCHANGED
    try:
        replace_provisions(session, provisions, embeddings, version)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return ACTION_REPLACED if current else ACTION_INGESTED


def _list_active_clients() -> list[dict]:
    from app.core.control_db import ControlSessionLocal
    from app.repositories.clients_repository import list_clients

    with ControlSessionLocal() as control:
        return list_clients(control)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ingerir-lgpd", description="Ingere a LGPD por dispositivo nos bancos dos tenants"
    )
    parser.add_argument("--arquivo", default=str(DEFAULT_LGPD_PATH), help="texto oficial da LGPD")
    parser.add_argument("--tenant", help="slug de um tenant (padrão: todos os ativos)")
    return parser


def _error(message: str) -> int:
    print(f"erro: {message}", file=sys.stderr)
    return EXIT_BEFORE_WRITE


def run(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    started = time.monotonic()

    path = Path(args.arquivo)
    if not path.is_file():
        return _error(f"arquivo da lei não encontrado: {path}")
    text = path.read_text(encoding="utf-8")
    try:
        provisions = parse_lgpd(text)
    except InvalidLawText as exc:
        return _error(str(exc))
    if not provisions:
        return _error("nenhum dispositivo reconhecido no texto da lei")
    version = ingestion_version(provisions, settings.embedding_model)

    try:
        clients = _list_active_clients()
    except Exception as exc:  # noqa: BLE001 - qualquer falha do banco de controle encerra antes de gravar
        return _error(f"banco de controle indisponível: {exc}")
    if args.tenant:
        clients = [c for c in clients if c["slug"] == args.tenant]
        if not clients:
            return _error(f"tenant não encontrado: {args.tenant}")
    if not clients:
        return _error("nenhum tenant ativo no banco de controle")

    try:
        embeddings = request_embeddings_batch([p.content for p in provisions])
    except Exception as exc:  # noqa: BLE001 - Ollama fora do ar, modelo ausente etc.
        return _error(f"falha ao calcular embeddings: {exc}")

    failed = False
    for client in clients:
        session = get_tenant_session_factory(client["db_name"])()
        try:
            action = ingest_into_tenant(session, provisions, embeddings, version)
        except Exception as exc:  # noqa: BLE001 - um tenant com problema não impede os outros
            failed = True
            action = ACTION_FAILED
            if "lgpd_provisions" in str(exc) and "does not exist" in str(exc):
                action += " (tabela lgpd_provisions ausente: aplique as migrations no banco do tenant)"
            logger.warning("Ingestão da LGPD falhou no tenant %s: %s", client["slug"], type(exc).__name__)
        finally:
            session.close()
        print(f"{client['slug']}: {action} ({len(provisions)} trechos)")

    print(f"versão {version[:12]} · {len(provisions)} trechos · {time.monotonic() - started:.1f}s")
    return EXIT_TENANT_FAILED if failed else EXIT_OK


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    sys.exit(run())
