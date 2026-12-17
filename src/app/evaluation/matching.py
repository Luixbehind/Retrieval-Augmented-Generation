"""Casamento determinístico entre a resposta da análise e o gabarito (research D2 da feature 002).

Achados = textos de `points_outside_law` e `risks`. Um item do gabarito é *encontrado* quando um achado
contém uma de suas palavras-chave e um de seus artigos esperados aparece no próprio achado ou na lista
geral `applicable_articles`. Casamentos parciais (sem artigo) ou ambíguos (um achado, vários itens) não
contam no recall automático: vão para a lista de revisão manual.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any

from app.evaluation.scenario import Gabarito, ItemGabarito, Severidade
from app.schemas.lgpd_compliance import LgpdComplianceResponse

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


def _article_satisfies(cited: Article, expected: Article) -> bool:
    number, inciso = expected
    return cited[0] == number and (inciso is None or cited[1] == inciso)


def _keyword_in(keyword: str, folded_text: str) -> bool:
    """Palavra-chave casa a partir do início de uma palavra ("dpo" não casa em "endpoint"; o radical
    "genétic" casa em "genéticos"). `folded_text` já vem normalizado por `_fold`."""
    return re.search(r"(?<!\w)" + re.escape(_fold(keyword)), folded_text) is not None


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


@dataclass(frozen=True)
class ReviewCase:
    violation_id: str
    motivo: str  # "sem_artigo" ou "ambiguo"
    achado: str


@dataclass
class MatchResult:
    encontrados: list[str] = field(default_factory=list)
    nao_encontrados: list[str] = field(default_factory=list)
    revisao: list[ReviewCase] = field(default_factory=list)
    recall: float | None = None
    recall_por_severidade: dict[str, float] = field(default_factory=dict)
    precisao_artigos: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _findings(analysis: LgpdComplianceResponse) -> list[str]:
    return [text for text in [*analysis.points_outside_law, *analysis.risks] if text.strip()]


def _expected_articles(item: ItemGabarito) -> list[Article]:
    return [article for raw in item.artigos_esperados if (article := normalize_article(raw)) is not None]


def compare(gabarito: Gabarito, analysis: LgpdComplianceResponse | dict[str, Any]) -> MatchResult:
    report = LgpdComplianceResponse.model_validate(analysis)
    global_articles = {a for item in report.applicable_articles for a in extract_articles(item.article)}
    cited_articles = set(global_articles)

    found: set[str] = set()
    review: dict[str, ReviewCase] = {}
    for finding in _findings(report):
        finding_articles = extract_articles(finding)
        cited_articles |= finding_articles
        folded = _fold(finding)
        matched = [i for i in gabarito.violations if any(_keyword_in(k, folded) for k in i.palavras_chave)]
        if len(matched) > 1:
            # Desempate pelo artigo citado no próprio achado (não pela lista geral, que costuma cobrir
            # vários itens): se exatamente um item tem artigo satisfeito, o achado é dele.
            by_article = [
                i
                for i in matched
                if any(_article_satisfies(c, e) for c in finding_articles for e in _expected_articles(i))
            ]
            if len(by_article) == 1:
                found.add(by_article[0].id)
                continue
            for item in matched:
                review.setdefault(item.id, ReviewCase(item.id, "ambiguo", finding))
            continue
        if not matched:
            continue
        item = matched[0]
        available = finding_articles | global_articles
        if any(_article_satisfies(c, e) for c in available for e in _expected_articles(item)):
            found.add(item.id)
        else:
            review.setdefault(item.id, ReviewCase(item.id, "sem_artigo", finding))

    ids = [item.id for item in gabarito.violations]
    result = MatchResult(
        encontrados=sorted(found),
        nao_encontrados=sorted(i for i in ids if i not in found and i not in review),
        revisao=sorted((case for i, case in review.items() if i not in found), key=lambda c: c.violation_id),
    )
    if ids:
        result.recall = len(found) / len(ids)
        for severidade in Severidade:
            do_nivel = [item.id for item in gabarito.violations if item.severidade == severidade]
            if do_nivel:
                result.recall_por_severidade[severidade.value] = sum(i in found for i in do_nivel) / len(do_nivel)

    expected = [e for item in gabarito.violations for e in _expected_articles(item)]
    if cited_articles:
        corretos = [c for c in cited_articles if any(_article_satisfies(c, e) for e in expected)]
        result.precisao_artigos = len(corretos) / len(cited_articles)
    return result


def count_false_positives(analysis: LgpdComplianceResponse | dict[str, Any]) -> int:
    """No cenário de controle conforme, todo ponto apontado como fora da lei é falso positivo."""
    report = LgpdComplianceResponse.model_validate(analysis)
    return sum(1 for text in report.points_outside_law if text.strip())
