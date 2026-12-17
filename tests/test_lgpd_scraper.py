"""O scraper não pode descartar acentos de texto já correto (specs/003-rag-ingestao-lgpd, FR-015)."""

from __future__ import annotations

from app.services.lgpd_scraper import decode_with_best_effort, try_mojibake_repair

TEXTO = (
    "CAPÍTULO I\nDISPOSIÇÕES PRELIMINARES\nArt. 7º O tratamento de dados pessoais somente poderá ser "
    "realizado nas seguintes hipóteses: obrigação legal; PROTEÇÃO DE DADOS; não; ação; informações."
)


def test_texto_utf8_correto_passa_intacto() -> None:
    assert decode_with_best_effort(TEXTO.encode("utf-8"), ["utf-8", "latin-1"]) == TEXTO


def test_texto_latin1_correto_passa_intacto() -> None:
    assert decode_with_best_effort(TEXTO.encode("latin-1"), ["iso-8859-1", "utf-8"]) == TEXTO


def test_mojibake_e_corrigido() -> None:
    mojibake = TEXTO.encode("utf-8").decode("latin-1")  # "Ã§", "Ã£"... como num HTML mal declarado

    assert try_mojibake_repair(mojibake) == TEXTO
    assert decode_with_best_effort(mojibake.encode("utf-8"), ["utf-8"]) == TEXTO


def test_reparo_nunca_descarta_letras_de_texto_correto() -> None:
    assert try_mojibake_repair(TEXTO) == TEXTO
