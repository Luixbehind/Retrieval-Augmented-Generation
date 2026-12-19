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


# RetrievedChunk antes da feature 004 (snapshot da develop 10fac83): tipo de cada campo e obrigatórios.
RETRIEVED_CHUNK_ANTES = {
    "id": {"type": "string"},
    "content": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    "title": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    "summary": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    "article": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    "section": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    "score": {"type": "number"},
    "source": {"type": "string"},
}


def _tipo(prop: dict) -> dict:
    return {k: v for k, v in prop.items() if k in ("type", "anyOf", "enum")}


def test_retrieved_chunk_so_ganha_campos_de_fusao() -> None:
    """specs/004-rag-busca-hibrida FR-009, FR-017, SC-005: mudança só aditiva no /rag-chat."""
    schema = app.openapi()["components"]["schemas"]["RetrievedChunk"]
    props = schema["properties"]

    for nome, tipo in RETRIEVED_CHUNK_ANTES.items():
        assert _tipo(props[nome]) == tipo, nome
    assert set(schema["required"]) == {"id", "score", "source"}

    assert _tipo(props["fusion_score"]) == {"anyOf": [{"type": "number"}, {"type": "null"}]}
    assert _tipo(props["origem"]) == {
        "anyOf": [{"enum": ["lexica", "vetorial", "ambas"], "type": "string"}, {"type": "null"}]
    }
    assert set(props) == set(RETRIEVED_CHUNK_ANTES) | {"fusion_score", "origem"}
    assert "similaridade" in props["score"]["description"].lower()


def test_feature_005_so_acrescenta_ao_contrato() -> None:
    """specs/005-rag-modelo-llm FR-008, FR-018, SC-007: endpoint de streaming e `model_name` são aditivos."""
    api = app.openapi()
    antes = json.loads(SNAPSHOT.with_name("openapi_antes_005.json").read_text(encoding="utf-8"))

    assert set(api["paths"]) - set(antes["paths"]) == {"/api/v1/knowledge-bases/{knowledge_base_id}/rag-chat/stream"}
    for caminho, operacoes in antes["paths"].items():
        atual = json.loads(json.dumps(api["paths"][caminho]))
        if caminho == "/api/v1/knowledge-bases/{knowledge_base_id}/rag-chat":
            # Única diferença aceita (decisão do review): erros que eram 500 genérico ou corte silencioso.
            for codigo in ("400", "503"):
                del atual["post"]["responses"][codigo]
        assert atual == operacoes, caminho
    for nome, schema in antes["components"]["schemas"].items():
        atual = json.loads(json.dumps(api["components"]["schemas"][nome]))
        if nome == "LgpdComplianceStatusResponse":
            assert "model_name" not in atual.get("required", [])
            del atual["properties"]["model_name"]
        assert atual == schema, nome


def test_patch_config_documenta_que_o_objeto_e_substituido() -> None:
    """Review (ciclo 2): o PATCH grava o `config` inteiro; um exemplo parcial apagaria as outras chaves."""
    from app.main import app

    campo = app.openapi()["components"]["schemas"]["KnowledgeBaseUpdate"]["properties"]["config"]

    assert "substitui" in campo["description"]
    (exemplo,) = campo["examples"]
    assert {"top_k", "similarity_threshold", "candidates_per_part", "rerank_enabled", "golden_dataset_size"} <= set(
        exemplo
    )
