""".docx com parágrafos e numeração automática (specs/003-rag-ingestao-lgpd, FR-008, research D9).

Os documentos são montados no próprio teste (zip com document.xml, numbering.xml e styles.xml).
"""

from __future__ import annotations

import zipfile
from io import BytesIO

from app.services.document_processing import extract_document_text

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

NUMBERING = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering {W}>
  <w:abstractNum w:abstractNumId="0">
    <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>
    <w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1.%2."/></w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="%1)"/></w:lvl>
    <w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="upperRoman"/><w:lvlText w:val="%2 -"/></w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="2">
    <w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/><w:lvlText w:val="\uf0b7"/></w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="3">
    <w:lvl w:ilvl="0"><w:start w:val="3"/><w:numFmt w:val="ordinal"/><w:lvlText w:val="%1."/></w:lvl>
  </w:abstractNum>
  <w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
  <w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>
  <w:num w:numId="3"><w:abstractNumId w:val="2"/></w:num>
  <w:num w:numId="4"><w:abstractNumId w:val="3"/></w:num>
</w:numbering>"""

STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles {W}>
  <w:style w:type="paragraph" w:styleId="ListaNumerada">
    <w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="ListaFilha"><w:basedOn w:val="ListaNumerada"/></w:style>
</w:styles>"""


def _p(text: str, num: tuple[int, int] | None = None, style: str | None = None) -> str:
    props = ""
    if style or num:
        inner = f'<w:pStyle w:val="{style}"/>' if style else ""
        if num:
            inner += f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>'
        props = f"<w:pPr>{inner}</w:pPr>"
    return f'<w:p>{props}<w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def _docx(body: str, *, numbering: bool = True, styles: bool = True) -> bytes:
    document = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body>{body}</w:body></w:document>'
    )
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as docx:
        docx.writestr("word/document.xml", document)
        if numbering:
            docx.writestr("word/numbering.xml", NUMBERING)
        if styles:
            docx.writestr("word/styles.xml", STYLES)
    return buffer.getvalue()


def _extract(body: str, **kwargs: bool) -> list[str]:
    return extract_document_text(_docx(body, **kwargs), "termo.docx", None).split("\n")


def test_paragrafos_em_linhas_proprias_e_em_ordem() -> None:
    linhas = _extract(_p("Termo de Uso") + _p("") + _p("Primeiro parágrafo.") + _p("Segundo parágrafo."))

    assert linhas == ["Termo de Uso", "Primeiro parágrafo.", "Segundo parágrafo."]


def test_runs_tabulacao_e_quebra_de_linha() -> None:
    body = "<w:p><w:r><w:t>Nome:</w:t></w:r><w:r><w:tab/><w:t>CPF</w:t><w:br/><w:t>linha 2</w:t></w:r></w:p>"

    assert _extract(body) == ["Nome:\tCPF", "linha 2"]


def test_entidades_decodificadas() -> None:
    assert _extract(_p("Dados &amp; finalidades &lt;sensíveis&gt; &quot;ok&quot;")) == [
        'Dados & finalidades <sensíveis> "ok"'
    ]


def test_lista_decimal_multinivel() -> None:
    body = (
        _p("Dados coletados", (1, 0))
        + _p("Cadastro", (1, 1))
        + _p("Saúde", (1, 1))
        + _p("Compartilhamento", (1, 0))
        + _p("Parceiros", (1, 1))
    )

    assert _extract(body) == [
        "1. Dados coletados",
        "1.1. Cadastro",
        "1.2. Saúde",
        "2. Compartilhamento",
        "2.1. Parceiros",  # subnível reinicia ao voltar ao nível de cima
    ]


def test_letras_romanos_e_marcadores() -> None:
    body = (
        _p("primeira", (2, 0))
        + _p("item", (2, 1))
        + _p("item", (2, 1))
        + _p("segunda", (2, 0))
        + _p("marcador", (3, 0))
    )

    assert _extract(body) == ["a) primeira", "I - item", "II - item", "b) segunda", "• marcador"]


def test_formato_desconhecido_sai_como_decimal_respeitando_o_inicio() -> None:
    assert _extract(_p("x", (4, 0)) + _p("y", (4, 0))) == ["3. x", "4. y"]


def test_numeracao_herdada_do_estilo() -> None:
    body = _p("Primeiro", style="ListaNumerada") + _p("Segundo", style="ListaFilha")

    assert _extract(body) == ["1. Primeiro", "2. Segundo"]


def test_paragrafos_dentro_de_tabela() -> None:
    body = (
        _p("Antes")
        + f"<w:tbl><w:tr><w:tc>{_p('Célula A')}</w:tc><w:tc>{_p('Célula B')}</w:tc></w:tr></w:tbl>"
        + _p("Depois")
    )

    assert _extract(body) == ["Antes", "Célula A", "Célula B", "Depois"]


def test_sem_numbering_xml_o_texto_sai_sem_prefixo() -> None:
    assert _extract(_p("Item", (1, 0)), numbering=False, styles=False) == ["Item"]


def test_caixa_de_texto_nao_duplica() -> None:
    mc = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
    caixa = f"<w:txbxContent>{_p('Cláusula na caixa')}</w:txbxContent>"
    body = (
        f"<w:p><w:r><w:t>Antes da caixa</w:t></w:r><w:r><mc:AlternateContent {mc}>"
        f"<mc:Choice><w:drawing>{caixa}</w:drawing></mc:Choice>"
        f"<mc:Fallback><w:pict>{caixa}</w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r></w:p>"
    )

    assert _extract(body) == ["Antes da caixa", "Cláusula na caixa"]
