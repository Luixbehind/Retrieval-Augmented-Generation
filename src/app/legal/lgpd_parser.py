"""Texto oficial da LGPD → dispositivos com referência canônica (specs/003-rag-ingestao-lgpd, research D2).

Trecho = inciso ou parágrafo, com o texto do caput do artigo (e do parágrafo, se o inciso pertence a
um §) como prefixo; alíneas ficam no inciso. Artigo sem inciso nem parágrafo é um trecho só. Dispositivos
só com "(VETADO)"/"(Revogado)" não viram trecho, e anotações de redação ("(Redação dada pela ...)",
"Vigência") são removidas.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

_ART = re.compile(r"^Art\.\s*(\d+)(?:-([A-Z]))?\s*[º°o]?\.?\s*(.*)$")
# O traço pode terminar a linha ("XII - " com o texto na linha seguinte).
_INCISO = re.compile(r"^([IVXLC]+(?:-[A-Z])?)\s*[-–](?:\s+|$)(.*)$")
_PARAGRAFO = re.compile(r"^§\s*(\d+)\s*[º°o]?\.?\s*(.*)$")
_PARAGRAFO_UNICO = re.compile(r"^Parágrafo único\.?\s*(.*)$")
_ALINEA = re.compile(r"^([a-z])\)\s*(.*)$")
_HEADING = re.compile(r"^(?:CAPÍTULO|Seção)(?:\s+[IVXLC]+)?$")
# "Art. 5" + "7." em linhas separadas (número partido no HTML do Planalto).
_SPLIT_ARTICLE_NUMBER = re.compile(r"^(Art\.\s*\d+)\n(\d+)\s*\.", re.MULTILINE)
# "V-A" + "-" + "Procuradoria;" em linhas separadas.
_SPLIT_INCISO = re.compile(r"^([IVXLC]+(?:-[A-Z])?)\n[-–]\n", re.MULTILINE)
_ANNOTATION = re.compile(
    r"\((?:Redação dada|Incluíd[oa]|Revogad[oa] pel[oa]|Vide|Renumerad[oa]|Promulgação|Produção de efeito|Vigência|Convertid[oa])[^)]*\)",
    re.IGNORECASE,
)
_ANNOTATION_LINES = {"Vigência", "Produção de efeitos", "Produção de efeito", "Vigência encerrada"}
_ONLY_REMOVED = re.compile(r"^\(?\s*(?:VETADO|Revogad[oa])\s*\)?\s*[.;,]*\s*(?:e|ou)?\s*$", re.IGNORECASE)


class InvalidLawText(ValueError):
    """Texto da lei inutilizável para ingestão (ex.: sem acentos)."""


@dataclass(frozen=True)
class Provision:
    reference: str
    article_number: int
    article_label: str
    position: int
    content: str


@dataclass
class _Node:
    label: str  # "caput", "I", "§ 1º", "parágrafo único", "a"
    text: str
    children: list[_Node] = field(default_factory=list)


@dataclass
class _Article:
    number: int
    label: str
    caput: str
    units: list[_Node] = field(default_factory=list)  # incisos do caput e parágrafos, em ordem


def validate_law_text(text: str) -> None:
    if "\ufffd" in text:
        raise InvalidLawText("texto da lei contém caractere de substituição (U+FFFD): codificação corrompida")
    if not all(letter in text for letter in "çãõ"):
        raise InvalidLawText(
            "texto da lei sem acentos (ç, ã, õ): provavelmente corrompido; regere com `poetry run scrape-lgpd`"
        )


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def law_version(text: str) -> str:
    """SHA-256 do texto normalizado (quebras de linha LF, sem espaços à direita)."""
    return hashlib.sha256(_normalize(text).encode("utf-8")).hexdigest()


def _clean(text: str) -> str:
    text = _ANNOTATION.sub("", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([.,;:)])", r"\1", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"([.;:])(?:\s*\.)+", r"\1", text)  # "(Revogado) ." → "(Revogado)."
    return text.strip()


def _ordinal(number: int) -> str:
    return f"{number}º" if number < 10 else str(number)


def _is_removed(body: str) -> bool:
    return not body or bool(_ONLY_REMOVED.match(body))


def _split_lines(text: str) -> list[str]:
    text = _SPLIT_ARTICLE_NUMBER.sub(r"\1\2.", _normalize(text))
    text = _SPLIT_INCISO.sub(r"\1 - ", text)
    return [line.strip() for line in text.split("\n") if line.strip() not in _ANNOTATION_LINES]


# Fecho da lei ("Brasília, 14 de agosto de 2018 ...", assinaturas): fim do texto normativo.
_CLOSING = re.compile(r"^Brasília\b")


def _ends_sentence(text: str) -> bool:
    """O texto acumulado termina um dispositivo? Só então "§ ..." ou "IV - ..." na linha seguinte abre um
    novo; senão é continuação (ex.: "... disposto no" + "§ 2º do art. 9º da Lei nº 9.394")."""
    cleaned = _clean(text)
    return cleaned.endswith((".", ";", ":")) or bool(re.search(r"[;,.]\s*(?:e|ou)$", cleaned))


def _parse_articles(text: str) -> list[_Article]:
    articles: list[_Article] = []
    article: _Article | None = None
    paragraph: _Node | None = None  # parágrafo corrente (recebe incisos)
    inciso: _Node | None = None  # inciso corrente (recebe alíneas)
    current: _Node | None = None  # nó que recebe as linhas de continuação (None = caput)
    in_heading = False
    in_quote = False  # texto de outra lei alterada pela LGPD: “Art. 7º ... ” (NR)

    for line in _split_lines(text):
        if not line:
            continue
        if _CLOSING.match(line):
            break
        if in_quote or line.startswith("“"):
            in_quote = "”" not in line
            continue
        if _HEADING.match(line):
            in_heading = True
            continue
        if match := _ART.match(line):
            in_heading = False
            number, suffix = int(match.group(1)), match.group(2)
            article = _Article(number, f"{number}-{suffix}" if suffix else str(number), line)
            articles.append(article)
            paragraph = inciso = current = None
            continue
        if article is None or in_heading:
            continue  # preâmbulo e títulos de capítulo/seção
        if not _ends_sentence(current.text if current is not None else article.caput):
            if current is not None:
                current.text += " " + line
            else:
                article.caput += " " + line
            continue
        if match := _PARAGRAFO.match(line):
            paragraph = current = _Node(f"§ {_ordinal(int(match.group(1)))}", line)
            inciso = None
            article.units.append(paragraph)
        elif _PARAGRAFO_UNICO.match(line):
            paragraph = current = _Node("parágrafo único", line)
            inciso = None
            article.units.append(paragraph)
        elif match := _INCISO.match(line):
            inciso = current = _Node(match.group(1), line)
            (paragraph.children if paragraph else article.units).append(inciso)
        elif (match := _ALINEA.match(line)) and inciso is not None:
            current = _Node(match.group(1), line)
            inciso.children.append(current)
        elif current is not None:
            current.text += " " + line
        else:
            article.caput += " " + line
    return articles


def _render(node: _Node) -> str:
    parts = [_clean(node.text)]
    parts += [_clean(child.text) for child in node.children if not _is_removed(_body(child))]
    return "\n".join(parts)


def _body(node: _Node) -> str:
    """Texto do dispositivo sem o rótulo ("V - ", "§ 1º", "a) ")."""
    text = _clean(node.text)
    for pattern in (_INCISO, _PARAGRAFO, _ALINEA):
        if match := pattern.match(text):
            return match.group(match.lastindex or 1).strip()
    if match := _PARAGRAFO_UNICO.match(text):
        return match.group(1).strip()
    return text


def parse_lgpd(text: str) -> list[Provision]:
    validate_law_text(text)
    provisions: list[Provision] = []

    def add(article: _Article, label_parts: list[str], content: list[str]) -> None:
        reference = ", ".join(
            [f"Art. {_ordinal(article.number) if '-' not in article.label else article.label}"] + label_parts
        )
        provisions.append(Provision(reference, article.number, article.label, len(provisions), "\n".join(content)))

    for article in _parse_articles(text):
        caput = _clean(article.caput)
        caput_body = _ART.match(caput).group(3) if _ART.match(caput) else caput
        live_units = [
            u for u in article.units if not _is_removed(_body(u)) or any(not _is_removed(_body(c)) for c in u.children)
        ]
        if not live_units:
            if not _is_removed(caput_body):
                add(article, [], [caput])
            continue
        for unit in live_units:
            incisos = [c for c in unit.children if _INCISO.match(_clean(c.text))]
            if unit.label.startswith("§") or unit.label == "parágrafo único":
                live_incisos = [c for c in incisos if not _is_removed(_body(c))]
                if live_incisos:
                    for inciso in live_incisos:
                        add(article, [unit.label, inciso.label], [caput, _clean(unit.text), _render(inciso)])
                elif not _is_removed(_body(unit)):
                    add(article, [unit.label], [caput, _render(unit)])
            elif not _is_removed(_body(unit)):
                add(article, [unit.label], [caput, _render(unit)])
    return provisions
