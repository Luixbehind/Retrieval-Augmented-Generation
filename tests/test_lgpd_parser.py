"""Divisão da LGPD por dispositivo (specs/003-rag-ingestao-lgpd, FR-001, FR-015)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.legal.lgpd_parser import InvalidLawText, law_version, parse_lgpd, validate_law_text

LGPD_PATH = Path(__file__).resolve().parents[1] / "data" / "legal" / "lgpd" / "lgpd_clean.txt"
VETADOS = {28, 55, 56, 57, 58, 59}  # artigos inteiramente vetados (58-A e 58-B existem)


@pytest.fixture(scope="module")
def provisions():
    return parse_lgpd(LGPD_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def by_reference(provisions):
    return {p.reference: p for p in provisions}


def test_todos_os_artigos_vigentes_presentes(provisions) -> None:
    rotulos = {p.article_label for p in provisions}
    sem_sufixo = {int(r) for r in rotulos if r.isdigit()}
    assert sem_sufixo == set(range(1, 66)) - VETADOS
    assert {f"55-{c}" for c in "ACDEFGHIJKLM"} <= rotulos  # 55-B foi revogado
    assert {"58-A", "58-B"} <= rotulos


def test_referencias_unicas_e_posicoes_em_ordem(provisions) -> None:
    referencias = [p.reference for p in provisions]
    assert len(referencias) == len(set(referencias))
    assert [p.position for p in provisions] == sorted(p.position for p in provisions)


def test_inciso_prefixado_pelo_caput(by_reference) -> None:
    inciso = by_reference["Art. 7º, V"]
    assert inciso.article_number == 7
    assert inciso.article_label == "7"
    assert inciso.content.startswith("Art. 7º O tratamento de dados pessoais somente poderá ser realizado")
    assert "V - quando necessário para a execução de contrato" in inciso.content
    assert "IV - para a realização de estudos" not in inciso.content


def test_paragrafo_e_paragrafo_unico(by_reference) -> None:
    assert "§ 3º O tratamento de dados pessoais cujo acesso é público" in by_reference["Art. 7º, § 3º"].content
    assert "Art. 16, parágrafo único" not in by_reference  # Art. 16 tem incisos e não tem parágrafo único
    unicos = [ref for ref in by_reference if ref.endswith("parágrafo único")]
    assert unicos, "a LGPD tem artigos com parágrafo único"
    assert "Parágrafo único." in by_reference[unicos[0]].content


def test_artigo_sem_incisos_nem_paragrafos_e_um_trecho(by_reference) -> None:
    art = by_reference["Art. 3º"] if "Art. 3º" in by_reference else None
    sem_divisao = [ref for ref in by_reference if ref in {"Art. 1º", "Art. 64"}]
    assert sem_divisao, "Art. 1º e Art. 64 não têm incisos nem parágrafos"
    for ref in sem_divisao:
        assert by_reference[ref].content.startswith(ref)
    assert art is None  # Art. 3º tem incisos: o caput não vira trecho próprio


def test_artigos_com_sufixo(by_reference) -> None:
    sufixados = {p.article_label for p in by_reference.values() if "-" in p.article_label}
    assert {"55-A", "55-J", "58-A", "58-B"} <= sufixados
    assert any(ref.startswith("Art. 55-J, ") for ref in by_reference)


def test_incisos_com_sufixo(by_reference) -> None:
    assert "Art. 65, I-A" in by_reference
    assert "Art. 55-C, V-A" in by_reference
    assert "V-A - Procuradoria;" in by_reference["Art. 55-C, V-A"].content
    assert "I-A" not in by_reference["Art. 65, I"].content


def test_alineas_ficam_no_inciso(by_reference) -> None:
    com_alinea = [p for p in by_reference.values() if "\na) " in p.content or " a) " in p.content]
    assert com_alinea
    assert not any(ref.split(", ")[-1].endswith(")") for ref in by_reference)


def test_vetados_revogados_e_anotacoes_nao_entram(provisions) -> None:
    for p in provisions:
        corpo = p.content.split("\n")[-1]
        assert corpo.strip(" .") not in {"(VETADO)", "(Revogado)"}
        assert "Redação dada pela" not in p.content
        assert "Incluído pela" not in p.content
        assert "Vigência" not in p.content
        assert "Convertida na" not in p.content
        assert "CAPÍTULO" not in p.content and "Seção I" not in p.content  # títulos não entram


def test_texto_sem_acentos_e_recusado() -> None:
    with pytest.raises(InvalidLawText, match="acentos"):
        validate_law_text("Art. 1o Esta Lei dispoe sobre o tratamento de dados pessoais, obrigacao")


def test_texto_com_caractere_de_substituicao_e_recusado() -> None:
    with pytest.raises(InvalidLawText, match="substituição"):
        validate_law_text("Art. 1º Esta Lei dispõe sobre proteção e informações \ufffd")


def test_versao_estavel_e_sensivel_ao_conteudo() -> None:
    texto = LGPD_PATH.read_text(encoding="utf-8")
    assert law_version(texto) == law_version(texto.replace("\n", "\r\n"))
    assert law_version(texto) != law_version(texto + "\nArt. 66. Novo.")
    assert len(law_version(texto)) == 64


def test_inciso_com_traco_no_fim_da_linha(by_reference) -> None:
    """ "XII - " com o texto na linha seguinte (Art. 52) não pode ser colado ao inciso anterior."""
    assert "Art. 52, XII" in by_reference
    assert "XII -" not in by_reference["Art. 52, XI"].content
    assert "proibição parcial ou total" in by_reference["Art. 52, XII"].content


def test_cada_trecho_tem_no_maximo_um_inciso(provisions) -> None:
    import re

    inciso = re.compile(r"^[IVXLC]+(?:-[A-Z])?\s*[-–](?:\s|$)", re.MULTILINE)
    colados = [p.reference for p in provisions if len(inciso.findall(p.content)) > 1]
    assert colados == []


def test_paragrafo_citado_de_outra_lei_nao_vira_dispositivo(by_reference) -> None:
    """Art. 62 cita "§ 2º do art. 9º da Lei nº 9.394" numa linha quebrada: não é um § do Art. 62."""
    assert "Art. 62, § 2º" not in by_reference
    assert "§ 2º do art. 9º da Lei nº 9.394" in by_reference["Art. 62"].content


def test_alteracoes_de_outra_lei_entre_aspas_sao_ignoradas(by_reference) -> None:
    """Art. 60 altera o Marco Civil: os incisos citados entre aspas não são incisos da LGPD."""
    assert [ref for ref in by_reference if ref.startswith("Art. 60")] == ["Art. 60"]
    assert "Marco Civil" in by_reference["Art. 60"].content
    assert "exclusão definitiva" not in by_reference["Art. 60"].content


def test_fecho_e_assinaturas_ficam_fora(provisions) -> None:
    assert not any("Brasília" in p.content or "MICHEL TEMER" in p.content for p in provisions)
