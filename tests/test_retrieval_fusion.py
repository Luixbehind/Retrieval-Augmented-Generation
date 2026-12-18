"""Fusão por posição (RRF) e limiar consistente (specs/004-rag-busca-hibrida, FR-003, FR-004, FR-005)."""

from __future__ import annotations

from app.services.retrieval_service import RRF_K, Candidate, fuse


def _c(cid: str, similarity: float = 0.5) -> Candidate:
    return Candidate(id=cid, content=f"conteúdo {cid}", article=None, section=None, similarity=similarity)


def test_rrf_soma_o_inverso_da_posicao_em_cada_parte() -> None:
    assert RRF_K == 60
    resultado = fuse([_c("a"), _c("b")], [_c("b"), _c("c")], similarity_threshold=0.0, top_k=10)
    por_id = {c.id: c for c in resultado}

    assert por_id["a"].fusion_score == 1 / 61
    assert por_id["b"].fusion_score == 1 / 62 + 1 / 61
    assert por_id["c"].fusion_score == 1 / 62
    assert [c.id for c in resultado] == ["b", "a", "c"]


def test_item_nas_duas_partes_supera_item_numa_so_nas_mesmas_posicoes() -> None:
    resultado = fuse([_c("x"), _c("ambos")], [_c("y"), _c("ambos")], similarity_threshold=0.0, top_k=10)

    assert resultado[0].id == "ambos"
    assert resultado[0].origem == "ambas"


def test_origem_e_posicoes() -> None:
    resultado = fuse([_c("v"), _c("a")], [_c("a"), _c("l")], similarity_threshold=0.0, top_k=10)
    por_id = {c.id: c for c in resultado}

    assert (por_id["v"].origem, por_id["v"].rank_vetorial, por_id["v"].rank_lexico) == ("vetorial", 1, None)
    assert (por_id["l"].origem, por_id["l"].rank_vetorial, por_id["l"].rank_lexico) == ("lexica", None, 2)
    assert (por_id["a"].origem, por_id["a"].rank_vetorial, por_id["a"].rank_lexico) == ("ambas", 2, 1)


def test_independe_da_escala_dos_scores_de_cada_parte() -> None:
    """A fusão só recebe a ordem de cada parte: scores brutos em escalas diferentes não entram no cálculo."""
    bm25 = {"p": 812.0, "q": 3.1, "r": 0.2}
    cosseno = {"r": 0.91, "p": 0.40, "q": 0.39}

    def _ordem(scores: dict[str, float], fator: float) -> list[Candidate]:
        return [_c(cid) for cid, _ in sorted(scores.items(), key=lambda kv: -kv[1] * fator)]

    base = fuse(_ordem(cosseno, 1), _ordem(bm25, 1), similarity_threshold=0.0, top_k=10)
    escalado = fuse(_ordem(cosseno, 1000), _ordem(bm25, 0.001), similarity_threshold=0.0, top_k=10)

    assert [(c.id, c.fusion_score) for c in base] == [(c.id, c.fusion_score) for c in escalado]


def test_limiar_descarta_so_candidato_apenas_vetorial() -> None:
    resultado = fuse(
        [_c("v_baixo", 0.05), _c("ambos_baixo", 0.02), _c("v_ok", 0.3)],
        [_c("l_baixo", 0.01), _c("ambos_baixo", 0.02)],
        similarity_threshold=0.1,
        top_k=10,
    )
    ids = {c.id for c in resultado}

    assert "v_baixo" not in ids
    assert {"v_ok", "l_baixo", "ambos_baixo"} <= ids


def test_corta_em_top_k() -> None:
    vetoriais = [_c(f"v{i}") for i in range(20)]

    assert len(fuse(vetoriais, [], similarity_threshold=0.0, top_k=10)) == 10


def test_desempate_por_similaridade_e_depois_por_id() -> None:
    # Mesma posição em partes diferentes = mesmo fusion_score.
    resultado = fuse([_c("b", 0.2), _c("z", 0.5)], [_c("a", 0.2), _c("y", 0.9)], similarity_threshold=0.0, top_k=10)

    assert [c.id for c in resultado] == ["a", "b", "y", "z"]


def test_partes_vazias() -> None:
    assert fuse([], [], similarity_threshold=0.1, top_k=10) == []
