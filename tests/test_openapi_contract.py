"""Contrato da API intacto (specs/001-rag-higiene-codigo, SC-005).

O snapshot foi gerado do `develop` antes de qualquer mudança da feature 001, com Python 3.12. Se uma
mudança alterar o contrato de propósito, regenere o snapshot e trate a mudança como contrato
(constituição, princípio VI).
"""

from __future__ import annotations

import json
from pathlib import Path

from app.main import app

SNAPSHOT = Path(__file__).resolve().parent / "snapshots" / "openapi.json"


def test_schema_openapi_igual_ao_snapshot() -> None:
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    assert app.openapi() == expected
