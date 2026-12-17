"""Comando `ingerir-lgpd` (specs/003-rag-ingestao-lgpd, contracts/cli-ingerir-lgpd.md; FR-002, FR-009, FR-010).

Tenants e Ollama simulados: verifica que os embeddings são calculados uma vez, que cada tenant grava na
sua própria sessão, que a falha de um tenant não para os outros e os códigos de saída.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import lgpd_ingestion

LGPD_PATH = Path(__file__).resolve().parents[1] / "data" / "legal" / "lgpd" / "lgpd_clean.txt"
CLIENTES = [
    {"slug": "clinica-a", "db_name": "tenant_clinica_a"},
    {"slug": "clinica-b", "db_name": "tenant_clinica_b"},
]


class _FakeSession:
    def __init__(self, db_name: str) -> None:
        self.db_name = db_name
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def ambiente(monkeypatch: pytest.MonkeyPatch):
    estado = {"embed_calls": 0, "gravacoes": [], "sessoes": [], "falhar_em": None}

    def fake_embeddings(texts: list[str]) -> list[list[float]]:
        estado["embed_calls"] += 1
        return [[0.0] for _ in texts]

    def fake_session_factory(db_name: str):
        def factory() -> _FakeSession:
            session = _FakeSession(db_name)
            estado["sessoes"].append(session)
            return session

        return factory

    def fake_ingest(session, provisions, embeddings, version) -> str:
        if session.db_name == estado["falhar_em"]:
            raise RuntimeError("banco indisponível")
        estado["gravacoes"].append((session.db_name, len(provisions), len(embeddings), version))
        return "ingerido"

    monkeypatch.setattr(lgpd_ingestion, "request_embeddings_batch", fake_embeddings)
    monkeypatch.setattr(lgpd_ingestion, "get_tenant_session_factory", fake_session_factory)
    monkeypatch.setattr(lgpd_ingestion, "ingest_into_tenant", fake_ingest)
    monkeypatch.setattr(lgpd_ingestion, "_list_active_clients", lambda: list(CLIENTES))
    return estado


def test_ingere_em_todos_os_tenants_com_um_calculo_de_embeddings(ambiente, capsys) -> None:
    codigo = lgpd_ingestion.run(["--arquivo", str(LGPD_PATH)])

    assert codigo == 0
    assert ambiente["embed_calls"] == 1
    assert [g[0] for g in ambiente["gravacoes"]] == ["tenant_clinica_a", "tenant_clinica_b"]
    assert len({g[3] for g in ambiente["gravacoes"]}) == 1  # mesma versão em todos
    assert all(g[1] == g[2] > 300 for g in ambiente["gravacoes"])
    assert all(s.closed for s in ambiente["sessoes"])
    saida = capsys.readouterr().out
    assert "clinica-a" in saida and "ingerido" in saida and "versão" in saida


def test_tenant_especifico(ambiente) -> None:
    assert lgpd_ingestion.run(["--arquivo", str(LGPD_PATH), "--tenant", "clinica-b"]) == 0
    assert [g[0] for g in ambiente["gravacoes"]] == ["tenant_clinica_b"]


def test_tenant_inexistente_e_erro_antes_de_gravar(ambiente) -> None:
    assert lgpd_ingestion.run(["--arquivo", str(LGPD_PATH), "--tenant", "nao-existe"]) == 2
    assert ambiente["gravacoes"] == [] and ambiente["embed_calls"] == 0


def test_falha_de_um_tenant_nao_para_os_outros(ambiente, capsys) -> None:
    ambiente["falhar_em"] = "tenant_clinica_a"

    assert lgpd_ingestion.run(["--arquivo", str(LGPD_PATH)]) == 1
    assert [g[0] for g in ambiente["gravacoes"]] == ["tenant_clinica_b"]
    assert "falhou" in capsys.readouterr().out


def test_texto_sem_acentos_e_recusado_antes_de_gravar(ambiente, tmp_path: Path, capsys) -> None:
    arquivo = tmp_path / "lgpd.txt"
    arquivo.write_text("Art. 1o Esta Lei dispoe sobre o tratamento de dados pessoais.", encoding="utf-8")

    assert lgpd_ingestion.run(["--arquivo", str(arquivo)]) == 2
    assert ambiente["embed_calls"] == 0 and ambiente["gravacoes"] == []
    assert "acentos" in capsys.readouterr().err


def test_arquivo_ausente(ambiente, tmp_path: Path) -> None:
    assert lgpd_ingestion.run(["--arquivo", str(tmp_path / "nao-existe.txt")]) == 2


def test_ollama_indisponivel_e_erro_antes_de_gravar(ambiente, monkeypatch: pytest.MonkeyPatch) -> None:
    def falha(texts):
        raise RuntimeError("Failed to call Ollama")

    monkeypatch.setattr(lgpd_ingestion, "request_embeddings_batch", falha)

    assert lgpd_ingestion.run(["--arquivo", str(LGPD_PATH)]) == 2
    assert ambiente["gravacoes"] == []


def test_versao_muda_com_modelo_ou_dispositivos() -> None:
    from app.legal.lgpd_parser import Provision

    base = [Provision("Art. 1º", 1, "1", 0, "texto")]
    versao = lgpd_ingestion.ingestion_version(base, "bge-m3")

    assert versao == lgpd_ingestion.ingestion_version(list(base), "bge-m3")
    assert versao != lgpd_ingestion.ingestion_version(base, "outro-modelo")
    assert versao != lgpd_ingestion.ingestion_version([Provision("Art. 1º", 1, "1", 0, "texto corrigido")], "bge-m3")
