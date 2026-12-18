"""Hit@k por violação anotada (specs/004-rag-busca-hibrida, FR-014)."""

from __future__ import annotations

from app.evaluation.hit_at_k import hit_at_k

PERGUNTAS = [
    {"id": "G01", "violation_id": "V01"},
    {"id": "G02", "violation_id": "V02"},
    {"id": "G14", "violation_id": None},
]


def test_acerto_no_top_5_e_erro_na_sexta_posicao() -> None:
    resultados = {
        "G01": [None, "V07", "V01", None, None, "V02"],  # V01 na 3ª posição
        "G02": [None, None, None, None, None, "V02"],  # V02 só na 6ª
        "G14": [None],
    }

    r = hit_at_k(PERGUNTAS, resultados, k=5)

    assert r["por_pergunta"] == {"G01": True, "G02": False}
    assert (r["acertos"], r["total"], r["valor"]) == (1, 2, 0.5)


def test_perguntas_sem_violacao_ficam_fora_do_denominador() -> None:
    r = hit_at_k([{"id": "G14", "violation_id": None}, {"id": "G01", "violation_id": "V01"}], {"G01": ["V01"]})

    assert (r["acertos"], r["total"], r["valor"]) == (1, 1, 1.0)
    assert "G14" not in r["por_pergunta"]


def test_pergunta_sem_resultado_conta_como_erro() -> None:
    r = hit_at_k([{"id": "G01", "violation_id": "V01"}], {})

    assert (r["acertos"], r["total"], r["valor"]) == (0, 1, 0.0)


def test_k_configuravel() -> None:
    r = hit_at_k([{"id": "G01", "violation_id": "V01"}], {"G01": [None, "V01"]}, k=1)

    assert r["valor"] == 0.0


def test_sem_perguntas_anotadas() -> None:
    assert hit_at_k([{"id": "G14", "violation_id": None}], {})["valor"] is None
