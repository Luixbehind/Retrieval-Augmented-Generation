"""Leitura tolerante da configuração da base pela busca (specs/004-rag-busca-hibrida, FR-010, data-model RetrievalParams)."""

from __future__ import annotations

import pytest

from app.services.retrieval_service import RetrievalParams, retrieval_params

PADRAO = RetrievalParams(similarity_threshold=0.1, candidates_per_part=50, rerank_enabled=False, top_k=10)


@pytest.mark.parametrize("config", [None, {}])
def test_sem_config_usa_os_padroes(config: dict | None) -> None:
    assert retrieval_params(config) == PADRAO


def test_valores_validos_sao_usados() -> None:
    params = retrieval_params({"similarity_threshold": 0.25, "candidates_per_part": 80, "rerank_enabled": True})

    assert params == RetrievalParams(similarity_threshold=0.25, candidates_per_part=80, rerank_enabled=True, top_k=10)


@pytest.mark.parametrize(
    ("chave", "valor"),
    [
        ("similarity_threshold", "0.2"),
        ("similarity_threshold", -0.1),
        ("similarity_threshold", 1.5),
        ("similarity_threshold", None),
        ("similarity_threshold", True),
        ("candidates_per_part", 0),
        ("candidates_per_part", 201),
        ("candidates_per_part", 10.5),
        ("candidates_per_part", "50"),
        ("candidates_per_part", True),
        ("rerank_enabled", "true"),
        ("rerank_enabled", 1),
        ("rerank_enabled", None),
    ],
)
def test_valor_invalido_volta_ao_padrao(chave: str, valor: object) -> None:
    assert retrieval_params({chave: valor}) == PADRAO


def test_limites_do_intervalo_sao_aceitos() -> None:
    assert retrieval_params({"similarity_threshold": 0, "candidates_per_part": 1}).candidates_per_part == 1
    assert retrieval_params({"similarity_threshold": 1, "candidates_per_part": 200}).similarity_threshold == 1.0


def test_pesos_obsoletos_e_chaves_desconhecidas_sao_ignorados() -> None:
    config = {
        "hybrid_weight_bm25": 0.9,
        "hybrid_weight_vector": 0.1,
        "qualquer_coisa": [1, 2],
        "golden_dataset_size": 8,
    }

    assert retrieval_params(config) == PADRAO


def test_top_k_da_base_nao_tem_efeito() -> None:
    """A busca usa 10 fixo, como antes da feature (decisão do usuário no plano)."""
    assert retrieval_params({"top_k": 3}).top_k == 10
