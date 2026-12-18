"""Comando `medir-busca` (specs/004-rag-busca-hibrida, FR-014, FR-015, FR-018)."""

from __future__ import annotations

import math

from app.evaluation import medir_busca


def test_corpus_sintetico_deterministico_e_normalizado() -> None:
    """FR-015: corpus repetível (mesma semente → mesmo corpus), vetores de norma 1 com 1536 posições."""
    a = medir_busca.gerar_corpus_sintetico(50, semente=7)
    b = medir_busca.gerar_corpus_sintetico(50, semente=7)
    c = medir_busca.gerar_corpus_sintetico(50, semente=8)

    assert len(a) == 50
    assert a == b
    assert a != c
    for texto, vetor in a:
        assert texto.strip()
        assert len(vetor) == 1536
        assert math.isclose(math.sqrt(sum(v * v for v in vetor)), 1.0, rel_tol=1e-6)


def test_percentis() -> None:
    valores = [float(v) for v in range(1, 101)]  # 1..100 ms

    assert medir_busca.percentil(valores, 50) == 50.5
    assert medir_busca.percentil(valores, 95) == 95.05
    assert medir_busca.percentil([7.0], 95) == 7.0


def test_medir_latencia_chama_uma_vez_por_consulta() -> None:
    chamadas: list[str] = []

    resultado = medir_busca.medir_latencia(chamadas.append, ["a", "b", "c"])

    assert chamadas == ["a", "b", "c"]
    assert resultado["n"] == 3
    assert 0 <= resultado["p50"] <= resultado["p95"]


# --- comando (FR-014, FR-015, FR-018) ------------------------------------------------------------------

import hashlib  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.evaluation.scenario import SCENARIOS_DIR, load_scenario  # noqa: E402
from app.models.knowledge_base import KnowledgeBase  # noqa: E402


def _fake_embed(textos: list[str]) -> list[list[float]]:
    """Vetor determinístico por texto (sem Ollama)."""
    vetores = []
    for texto in textos:
        semente = int(hashlib.sha256(texto.encode()).hexdigest()[:8], 16)
        vetores.append(medir_busca.gerar_corpus_sintetico(1, semente=semente)[0][1])
    return vetores


def _textos_sensiveis() -> list[str]:
    relatorio = json.loads(
        (SCENARIOS_DIR / "saudeconecta_v2" / "relatorio_referencia.json").read_text(encoding="utf-8")
    )
    perguntas = [q.question for q in load_scenario(SCENARIOS_DIR / "saudeconecta_v2").golden.questions]
    return [item["content"][:40] for item in relatorio["itens"]] + [p[:40] for p in perguntas]


@pytest.mark.db
def test_executar_mede_legada_e_nova_e_grava_o_resultado(
    db_session: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    deps = medir_busca.Dependencias(embed=_fake_embed, session=db_session)

    resultado = medir_busca.executar(
        deps, sintetico=40, consultas=5, semente=3, manter=False, saida=tmp_path, commit="abc1234"
    )

    arquivos = list(tmp_path.glob("*-busca-abc1234.json"))
    assert len(arquivos) == 1
    gravado = json.loads(arquivos[0].read_text(encoding="utf-8"))
    assert gravado == resultado
    assert gravado["commit"] == "abc1234"
    assert gravado["corpus_sintetico"] == 40
    assert set(gravado["config"]) >= {"top_k", "similarity_threshold", "candidates_per_part", "rerank_enabled"}
    for nome in ("legada", "nova"):
        hit = gravado["hit_at_5"][nome]
        assert hit["total"] == 13
        assert set(hit["por_pergunta"]) == {f"G{i:02d}" for i in range(1, 14)}
        assert 0 <= hit["valor"] <= 1
        latencia = gravado["latencia_ms"][nome]
        assert latencia["n"] == 5 and 0 <= latencia["p50"] <= latencia["p95"]
    assert set(gravado["plano"]["nova"]) == {"vetorial", "lexica"}
    assert gravado["plano"]["nova"]["vetorial"]["usa_hnsw"]

    # a base sintética é removida no fim (sem --manter); a de referência fica para ser reaproveitada
    nomes = set(db_session.execute(select(KnowledgeBase.name).where(KnowledgeBase.deleted_at.is_(None))).scalars())
    assert not any(n.startswith("medir-busca-sintetico") for n in nomes)
    assert any(n.startswith("medir-busca-referencia") for n in nomes)

    saida = capsys.readouterr().out + caplog.text
    assert "Hit@5" in saida and "p95" in saida
    for texto in _textos_sensiveis():
        assert texto not in saida


@pytest.mark.db
def test_base_de_referencia_e_reaproveitada(db_session: Session, tmp_path: Path) -> None:
    deps = medir_busca.Dependencias(embed=_fake_embed, session=db_session)

    for _ in range(2):
        medir_busca.executar(deps, sintetico=0, consultas=0, semente=3, manter=False, saida=tmp_path, commit="x")

    total = db_session.execute(
        select(func.count()).select_from(KnowledgeBase).where(KnowledgeBase.name.like("medir-busca-referencia%"))
    ).scalar()
    assert total == 1


def test_main_sem_tenant_sai_com_erro(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(medir_busca, "_tenant_session", lambda slug: None)

    assert medir_busca.main(["--client-slug", "nao-existe"]) == 1
    assert "tenant não encontrado: nao-existe" in capsys.readouterr().err


def test_main_sem_ollama_sai_com_erro(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    class _Sessao:
        """Banco do tenant sem a base de referência: o comando precisa dos embeddings para criá-la."""

        def execute(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202, ARG002
            return self

        def first(self) -> None:
            return None

        def close(self) -> None:
            pass

    def _sem_ollama(textos: list[str]) -> list[list[float]]:
        # o erro real: call_ollama_json embrulha URLError/HTTPError em RuntimeError
        raise RuntimeError("Failed to call Ollama at /api/embed: <urlopen error recusada>")

    monkeypatch.setattr(medir_busca, "_tenant_session", lambda slug: _Sessao())
    monkeypatch.setattr(medir_busca, "request_embeddings_batch", _sem_ollama)

    assert medir_busca.main(["--client-slug", "acme"]) == 1
    assert "Ollama indisponível" in capsys.readouterr().err


def test_main_sem_relatorio_de_referencia_sai_com_erro(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(medir_busca, "REFERENCIA", tmp_path / "nao-existe.json")

    assert medir_busca.main(["--client-slug", "acme"]) == 1
    assert "arquivo não encontrado: nao-existe.json" in capsys.readouterr().err
