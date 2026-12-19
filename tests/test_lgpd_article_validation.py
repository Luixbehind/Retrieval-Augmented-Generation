"""Validação dos artigos citados e fundamentos (specs/003-rag-ingestao-lgpd, FR-005, FR-006, FR-011, research D7)."""

from __future__ import annotations

import json

from app.legal.articles import parse_citation
from app.schemas.lgpd_compliance import LgpdComplianceResponse
from app.services.lgpd_compliance_service import parse_llm_report, validate_applicable_articles
from app.services.lgpd_retrieval import RetrievedProvision

INGERIDOS = {"6": set(), "7": {"I", "II", "V", "IX"}, "11": {"I", "II"}, "46": set(), "48": set(), "55-J": {"XIII"}}
RECUPERADOS = [
    RetrievedProvision("Art. 7º, I", 7, "7", 10, "...", 0.9),
    RetrievedProvision("Art. 7º, V", 7, "7", 14, "...", 0.8),
    RetrievedProvision("Art. 11, II", 11, "11", 40, "...", 0.7),
    RetrievedProvision("Art. 55-J, XIII", 55, "55-J", 300, "...", 0.6),
]


def _report(*articles: tuple[str, str]) -> LgpdComplianceResponse:
    return LgpdComplianceResponse(
        overall_status="PARTIAL",
        summary="s",
        points_correct=[],
        points_outside_law=["achado"],
        applicable_articles=[{"article": a, "description": d} for a, d in articles],
        risks=["risco"],
        recommendations=[],
    )


def test_leitura_de_citacoes() -> None:
    assert parse_citation("Art. 7º, I") == ("7", "I")
    assert parse_citation("art. 11, inciso ii") == ("11", "II")
    assert parse_citation("Artigo 46 da LGPD") == ("46", None)
    assert parse_citation("Art. 55-J, XIII") == ("55-J", "XIII")
    assert parse_citation("Art. 7º, § 3º") == ("7", None)
    assert parse_citation("Princípio da finalidade") is None


def test_artigo_recuperado_recebe_fundamentos() -> None:
    validado = validate_applicable_articles(_report(("Art. 7º", "bases legais")), RECUPERADOS, INGERIDOS)

    assert validado.applicable_articles[0].fundamentos == ["Art. 7º, I", "Art. 7º, V"]
    assert validado.citacoes_descartadas == []


def test_inciso_citado_e_recuperado_restringe_os_fundamentos() -> None:
    validado = validate_applicable_articles(
        _report(("Art. 7º, V", "contrato"), ("Art. 55-J, XIII", "ANPD")), RECUPERADOS, INGERIDOS
    )

    assert [a.fundamentos for a in validado.applicable_articles] == [["Art. 7º, V"], ["Art. 55-J, XIII"]]


def test_inciso_citado_nao_recuperado_e_descartado() -> None:
    """Decisão do usuário (review): um inciso não é fundamentado pelo texto de outro inciso do artigo."""
    validado = validate_applicable_articles(
        _report(("Art. 7º, IX", "legítimo interesse"), ("Art. 7º, XV", "inventado")), RECUPERADOS, INGERIDOS
    )

    assert validado.applicable_articles == []
    assert [(c.article, c.motivo) for c in validado.citacoes_descartadas] == [
        ("Art. 7º, IX", "nao_recuperado"),
        ("Art. 7º, XV", "inexistente"),
    ]


def test_artigo_inexistente_ou_vetado_e_descartado() -> None:
    validado = validate_applicable_articles(
        _report(("Art. 99", "não existe"), ("Art. 56", "vetado"), ("Princípios gerais", "sem artigo")),
        RECUPERADOS,
        INGERIDOS,
    )

    assert validado.applicable_articles == []
    assert [(c.article, c.motivo) for c in validado.citacoes_descartadas] == [
        ("Art. 99", "inexistente"),
        ("Art. 56", "inexistente"),
        ("Princípios gerais", "inexistente"),
    ]


def test_artigo_existente_nao_recuperado_e_descartado() -> None:
    validado = validate_applicable_articles(
        _report(("Art. 48", "incidente"), ("Art. 11", "sensíveis")), RECUPERADOS, INGERIDOS
    )

    assert [a.article for a in validado.applicable_articles] == ["Art. 11"]
    assert [(c.article, c.description, c.motivo) for c in validado.citacoes_descartadas] == [
        ("Art. 48", "incidente", "nao_recuperado")
    ]


def test_pontos_e_riscos_nao_sao_alterados() -> None:
    validado = validate_applicable_articles(_report(("Art. 99", "x")), RECUPERADOS, INGERIDOS)
    assert (validado.points_outside_law, validado.risks) == (["achado"], ["risco"])


def test_campos_aditivos_tem_padrao_vazio_para_relatorios_antigos() -> None:
    antigo = {
        "overall_status": "PARTIAL",
        "summary": "s",
        "points_correct": [],
        "points_outside_law": [],
        "applicable_articles": [{"article": "Art. 7", "description": "d"}],
        "risks": [],
        "recommendations": [],
        "report_id": "abc",
    }

    relatorio = LgpdComplianceResponse.model_validate(antigo)

    assert relatorio.applicable_articles[0].fundamentos == []
    assert relatorio.citacoes_descartadas == []


def test_campos_calculados_nao_vem_do_llm() -> None:
    payload = {
        "overall_status": "PARTIAL",
        "summary": "s",
        "points_correct": [],
        "points_outside_law": [],
        "applicable_articles": [{"article": "Art. 7", "description": "d", "fundamentos": ["Art. 99"]}],
        "risks": [],
        "recommendations": [],
        "citacoes_descartadas": [{"article": "x", "description": "y", "motivo": "inexistente"}],
    }

    relatorio = parse_llm_report(json.dumps(payload))

    assert relatorio.applicable_articles[0].fundamentos == []
    assert relatorio.citacoes_descartadas == []


def test_traco_apos_o_numero_nao_e_sufixo() -> None:
    assert parse_citation("Art. 7º - I") == ("7", None)
    assert parse_citation("Art. 46 - a segurança dos dados") == ("46", None)
    assert parse_citation("art. 55-j") == ("55", None)  # sufixo só em maiúscula, colado


def test_inciso_do_caput_nao_traz_inciso_de_paragrafo() -> None:
    recuperados = [
        RetrievedProvision("Art. 52, I", 52, "52", 1, "...", 0.9),
        RetrievedProvision("Art. 52, § 1º, I", 52, "52", 9, "...", 0.8),
    ]

    validado = validate_applicable_articles(_report(("Art. 52, I", "advertência")), recuperados, {"52": {"I"}})

    assert validado.applicable_articles[0].fundamentos == ["Art. 52, I"]


def test_citacao_com_varios_incisos_fica_se_algum_foi_recuperado() -> None:
    validado = validate_applicable_articles(
        _report(("Art. 7º, IX e V", "bases"), ("Arts. 6º e 11", "princípios e sensíveis")), RECUPERADOS, INGERIDOS
    )

    assert [a.fundamentos for a in validado.applicable_articles] == [["Art. 7º, V"], ["Art. 11, II"]]
    assert validado.citacoes_descartadas == []


def test_citacao_multipla_sem_nada_recuperado_e_descartada() -> None:
    validado = validate_applicable_articles(_report(("Arts. 46 e 48", "segurança")), RECUPERADOS, INGERIDOS)

    assert [(c.article, c.motivo) for c in validado.citacoes_descartadas] == [("Arts. 46 e 48", "nao_recuperado")]
