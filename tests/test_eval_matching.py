"""Casamento análise × gabarito e métricas (specs/002-rag-cenario-avaliacao, US2: FR-005, FR-006, SC-002)."""

from __future__ import annotations

import pytest

from app.evaluation.matching import compare, count_false_positives, extract_articles, normalize_article
from app.evaluation.scenario import Gabarito


def _item(id_: str, palavras: list[str], artigos: list[str], severidade: str = "alta") -> dict:
    return {
        "id": id_,
        "tema": "seguranca",
        "descricao": "x",
        "origem": "termo",
        "evidencias": ["termo §1"],
        "artigos_esperados": artigos,
        "severidade": severidade,
        "palavras_chave": palavras,
    }


GABARITO = Gabarito.model_validate(
    {
        "cenario": "teste",
        "versao": "1",
        "violations": [
            _item("V01", ["criptografia"], ["Art. 46"], "alta"),
            _item("V02", ["portabilidade"], ["Art. 18"], "alta"),
            _item("V03", ["encarregado", "DPO"], ["Art. 41"], "media"),
            _item("V04", ["legítimo interesse"], ["Art. 11, I"], "baixa"),
        ],
    }
)


def _analysis(fora: list[str], riscos: list[str] | None = None, artigos: list[str] | None = None) -> dict:
    return {
        "overall_status": "nao_conforme",
        "summary": "resumo",
        "points_correct": [],
        "points_outside_law": fora,
        "applicable_articles": [{"article": a, "description": "d"} for a in (artigos or [])],
        "risks": riscos or [],
        "recommendations": [],
        "report_id": None,
    }


# --- Normalização de artigos ---


@pytest.mark.parametrize(
    ("bruto", "esperado"),
    [
        ("Art. 7º, I", (7, "I")),
        ("art. 7, inciso I", (7, "I")),
        ("artigo 7", (7, None)),
        ("Art. 11, § 4º", (11, None)),
        ("ART 46", (46, None)),
        ("Art. 5°, II", (5, "II")),
        ("art. 11, inciso ii", (11, "II")),
        ("art. 7º, inciso iv", (7, "IV")),
        ("Art. 7º, iv", (7, None)),
    ],
)
def test_normaliza_formatos_de_artigo(bruto: str, esperado: tuple[int, str | None]) -> None:
    assert normalize_article(bruto) == esperado


def test_extrai_varios_artigos_do_texto() -> None:
    texto = "Viola os Arts. 15 e 16, além do art. 6º, III e do artigo 46 da LGPD."

    assert extract_articles(texto) == {(15, None), (16, None), (6, "III"), (46, None)}


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("viola o Art. 7º, I e 11", {(7, "I"), (11, None)}),
        ("Arts. 15, 16, e 18", {(15, None), (16, None), (18, None)}),
        ("Art. 11, II e Art. 46", {(11, "II"), (46, None)}),
        ("viola o Art. 16, 5 anos após o término", {(16, None)}),
        ("Art. 48, 72 horas depois", {(48, None)}),
        ("Art. 18 e 2019", {(18, None)}),
        ("viola o Art. 5º, II e XII", {(5, "II"), (5, "XII")}),
        ("Art. 18, incisos I e II", {(18, "I"), (18, "II")}),
        ("Art. 11, c/c Art. 7º", {(11, None), (7, None)}),
        ("Art. 18, 15 de março", {(18, None)}),
        ("Art. 52, 50 mil reais", {(52, None)}),
    ],
)
def test_lista_continua_depois_de_inciso_e_virgula_e(texto: str, esperado: set) -> None:
    assert extract_articles(texto) == esperado


def test_lista_geral_conta_todos_os_artigos_da_entrada() -> None:
    gabarito = Gabarito.model_validate(
        {"cenario": "t", "versao": "1", "violations": [_item("V01", ["genétic"], ["Art. 11"])]}
    )

    resultado = compare(gabarito, _analysis(["Coleta dados genéticos."], artigos=["Arts. 7º e 11"]))

    assert resultado.encontrados == ["V01"]


def test_texto_sem_artigo_nao_gera_artigos() -> None:
    assert extract_articles("O CPF está em texto plano, sem criptografia.") == set()


# --- Casamento ---


def test_encontra_item_com_palavra_chave_e_artigo_no_achado() -> None:
    resultado = compare(GABARITO, _analysis(["CPF sem criptografia, contrariando o Art. 46."]))

    assert resultado.encontrados == ["V01"]


def test_encontra_item_com_artigo_so_na_lista_geral() -> None:
    resultado = compare(GABARITO, _analysis(["CPF armazenado sem criptografia."], artigos=["Art. 46"]))

    assert resultado.encontrados == ["V01"]


def test_inciso_esperado_precisa_bater() -> None:
    resultado = compare(GABARITO, _analysis(["Uso de legítimo interesse para dado de saúde (Art. 11, II)."]))

    assert resultado.encontrados == []
    assert [(r.violation_id, r.motivo) for r in resultado.revisao] == [("V04", "sem_artigo")]


def test_palavra_chave_sem_artigo_vai_para_revisao() -> None:
    resultado = compare(GABARITO, _analysis(["Não há encarregado indicado no termo."]))

    assert resultado.encontrados == []
    assert [(r.violation_id, r.motivo) for r in resultado.revisao] == [("V03", "sem_artigo")]
    assert "V03" not in resultado.nao_encontrados


def test_achado_que_casa_com_dois_itens_vai_para_revisao() -> None:
    achado = "Sem criptografia e sem portabilidade (Art. 46 e Art. 18)."
    resultado = compare(GABARITO, _analysis([achado]))

    assert resultado.encontrados == []
    assert sorted((r.violation_id, r.motivo) for r in resultado.revisao) == [("V01", "ambiguo"), ("V02", "ambiguo")]


def test_achado_com_dois_itens_e_desempatado_pelo_artigo_do_proprio_achado() -> None:
    achado = "Falta encarregado e não há portabilidade dos dados (Art. 41)."
    resultado = compare(GABARITO, _analysis([achado], artigos=["Art. 18"]))

    assert resultado.encontrados == ["V03"]
    assert resultado.revisao == []  # o achado já foi atribuído ao V03; o V02 segue não encontrado
    assert "V02" in resultado.nao_encontrados


def test_palavra_chave_casa_so_no_inicio_de_palavra() -> None:
    resultado = compare(GABARITO, _analysis(["O endpoint de exportação não tem autenticação (Art. 46)."]))

    assert resultado.encontrados == []
    assert resultado.revisao == []


def test_palavra_chave_aceita_radical() -> None:
    gabarito = Gabarito.model_validate(
        {"cenario": "t", "versao": "1", "violations": [_item("V01", ["genétic"], ["Art. 11"])]}
    )

    assert compare(gabarito, _analysis(["Coleta dados genéticos sem base legal (Art. 11)."])).encontrados == ["V01"]


def test_achados_vem_de_fora_da_lei_e_de_riscos() -> None:
    resultado = compare(
        GABARITO,
        _analysis(["CPF sem criptografia (Art. 46)."], riscos=["Titular não consegue portabilidade (Art. 18)."]),
    )

    assert resultado.encontrados == ["V01", "V02"]


def test_palavra_chave_ignora_acentos_e_maiusculas() -> None:
    resultado = compare(GABARITO, _analysis(["LEGITIMO INTERESSE aplicado a dado de saúde (art. 11, inciso I)."]))

    assert resultado.encontrados == ["V04"]


# --- Métricas ---


def test_recall_total_e_por_severidade() -> None:
    resultado = compare(
        GABARITO,
        _analysis(["Sem criptografia (Art. 46).", "Encarregado não indicado (Art. 41)."]),
    )

    assert resultado.recall == pytest.approx(0.5)
    assert resultado.recall_por_severidade == {"alta": 0.5, "media": 1.0, "baixa": 0.0}
    assert resultado.nao_encontrados == ["V02", "V04"]


def test_precisao_global_de_artigos() -> None:
    resultado = compare(
        GABARITO, _analysis(["Sem criptografia."], artigos=["Art. 46", "Art. 7º", "Art. 18", "Art. 99"])
    )

    assert resultado.precisao_artigos == pytest.approx(0.5)


def test_precisao_sem_artigos_citados_e_none() -> None:
    assert compare(GABARITO, _analysis(["Sem criptografia."])).precisao_artigos is None


def test_zero_achados_da_recall_zero_sem_erro() -> None:
    resultado = compare(GABARITO, _analysis([]))

    assert resultado.recall == 0.0
    assert resultado.nao_encontrados == ["V01", "V02", "V03", "V04"]


def test_gabarito_vazio_tem_recall_none() -> None:
    vazio = Gabarito.model_validate({"cenario": "controle", "versao": "1", "violations": []})

    assert compare(vazio, _analysis(["Algo fora da lei (Art. 46)."])).recall is None


def test_falsos_positivos_contam_so_pontos_fora_da_lei() -> None:
    analise = _analysis(["Problema A.", "Problema B.", "  "], riscos=["Risco genérico."])

    assert count_false_positives(analise) == 2


def test_comparacao_e_deterministica() -> None:
    analise = _analysis(
        ["Sem criptografia (Art. 46).", "Sem portabilidade.", "Encarregado e DPO ausentes (Art. 41)."],
        riscos=["Legítimo interesse."],
        artigos=["Art. 18", "Art. 6º, III"],
    )

    assert compare(GABARITO, analise).to_dict() == compare(GABARITO, analise).to_dict()
