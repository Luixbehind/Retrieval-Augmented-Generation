"""Normalização de referências a artigos da LGPD em texto livre ("Art. 7º, I", "Arts. 15 e 16").

Usada pela avaliação (casamento com o gabarito, feature 002) e pela validação de artigos citados na
análise (feature 003).
"""

from __future__ import annotations

import re

Article = tuple[int, str | None]

# "Art. 7º, I", "art. 7, inciso i", "artigo 46", "Art. 18, incisos I e II", "Arts. 15 e 16".
# Inciso solto (sem a palavra "inciso") só em romano maiúsculo: evita ler "c/c" ou "e" como inciso.
_ROMAN_CS = r"(?-i:([IVXLC]+))\b"
_ROMAN_CI = r"([IVXLC]+)\b"
_INCISO = rf"(?:\s*,\s*incisos?\s+{_ROMAN_CI}|\s*,\s*{_ROMAN_CS}|\s+incisos?\s+{_ROMAN_CI})"
_ARTICLE = re.compile(rf"\bart(?:igo)?s?\b\.?\s*(\d+)[º°o]?{_INCISO}?", re.IGNORECASE)
_SEPARATOR = r"\s*(?:,\s*e\b|,|\be\b)\s*"
# Número que não é artigo: seguido de unidade, data ou valor ("5 anos", "15 de março", "50 mil reais").
_NOT_ARTICLE = r"(?!\s*\d)(?!\s*(?:%|anos?\b|dias?\b|horas?\b|meses\b|m[eê]s\b|semanas?\b|de\b|mil\b|reais\b))"
# Continuação de lista: outro artigo ("Arts. 15, 16, e 18", "Art. 7º, I e 11") ou outro inciso do
# mesmo artigo ("Art. 5º, II e XII", "Art. 18, incisos I e II").
_CONTINUATION_ARTICLE = re.compile(rf"{_SEPARATOR}(\d+)[º°o]?{_NOT_ARTICLE}{_INCISO}?", re.IGNORECASE)
_CONTINUATION_INCISO = re.compile(rf"{_SEPARATOR}{_ROMAN_CS}", re.IGNORECASE)

LGPD_ARTICLES = 65  # números de uma lista fora de 1–65 não são artigos da LGPD (ex.: "Art. 18 e 2019")


def _inciso(*groups: str | None) -> str | None:
    value = next((g for g in groups if g), None)
    return value.upper() if value else None


def normalize_article(raw: str) -> Article | None:
    """Forma canônica (número, inciso) do primeiro artigo citado em `raw`, ou None."""
    match = _ARTICLE.search(raw)
    if match is None:
        return None
    return int(match.group(1)), _inciso(*match.groups()[1:])


def extract_articles(text: str) -> set[Article]:
    """Todos os artigos citados num texto livre, incluindo listas como "Arts. 15 e 16"."""
    articles: set[Article] = set()
    for match in _ARTICLE.finditer(text):
        number = int(match.group(1))
        articles.add((number, _inciso(*match.groups()[1:])))
        position = match.end()
        while True:
            if inciso := _CONTINUATION_INCISO.match(text, position):
                articles.add((number, _inciso(inciso.group(1))))
                position = inciso.end()
                continue
            article = _CONTINUATION_ARTICLE.match(text, position)
            if article is None or not 1 <= int(article.group(1)) <= LGPD_ARTICLES:
                break
            number = int(article.group(1))
            articles.add((number, _inciso(*article.groups()[1:])))
            position = article.end()
    return articles


# Citação com rótulo do artigo, inclusive sufixo ("Art. 55-J, XIII"), para validar contra a base ingerida.
# Sufixo só com hífen colado e letra maiúscula ("55-J"); "Art. 7º - I" ou "Art. 46 - a segurança" não são sufixo.
_CITATION = re.compile(r"\bart(?:igo)?s?\b\.?\s*(\d+)[º°o]?(?:-((?-i:[A-Z]))\b)?", re.IGNORECASE)
_CITATION_INCISO = re.compile(r"\s*,?\s*(?:(?i:incisos?)\s+)?([IVXLC]+(?:-[A-Z])?)\b(?!\s*[º°])")
_CITATION_INCISO_CI = re.compile(r"\s*,?\s*(?i:incisos?)\s+([ivxlc]+)\b", re.IGNORECASE)


def parse_citation(raw: str) -> tuple[str, str | None] | None:
    """(rótulo do artigo, inciso) da primeira citação em `raw` — ex.: ("55-J", "XIII") —, ou None."""
    match = _CITATION.search(raw)
    if match is None:
        return None
    label = f"{int(match.group(1))}-{match.group(2).upper()}" if match.group(2) else str(int(match.group(1)))
    rest = raw[match.end() :]
    if inciso := _CITATION_INCISO_CI.match(rest):
        return label, inciso.group(1).upper()
    if inciso := _CITATION_INCISO.match(rest):
        return label, inciso.group(1)
    return label, None


def parse_citations(raw: str) -> list[tuple[str, str | None]]:
    """Todos os dispositivos de uma citação, em ordem: "Art. 7º, I e V" → [("7", "I"), ("7", "V")];
    "Arts. 37 e 38" → [("37", None), ("38", None)]. Artigo com sufixo ("55-J") usa a forma simples."""
    first = parse_citation(raw)
    if first is None:
        return []
    if "-" in first[0]:
        return [first]
    found = sorted(extract_articles(raw), key=lambda a: (a[0], a[1] or ""))
    return [(str(number), inciso) for number, inciso in found] or [first]
