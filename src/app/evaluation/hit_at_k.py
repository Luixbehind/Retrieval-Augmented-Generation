"""Hit@k da busca do chat sobre o relatório de referência (specs/004-rag-busca-hibrida, FR-014).

Uma pergunta anotada com a violação V0x acerta quando algum dos `k` primeiros trechos recuperados é o item do
relatório de referência anotado com V0x. Perguntas sem violação (pontos conformes) ficam fora do cálculo.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def hit_at_k(
    perguntas: Sequence[Mapping[str, Any]],
    resultados: Mapping[str, Sequence[str | None]],
    *,
    k: int = 5,
) -> dict[str, Any]:
    """`resultados[id da pergunta]` = `violation_id` de cada trecho recuperado, na ordem da busca."""
    por_pergunta: dict[str, bool] = {}
    for pergunta in perguntas:
        violacao = pergunta.get("violation_id")
        if violacao is None:
            continue
        por_pergunta[pergunta["id"]] = violacao in list(resultados.get(pergunta["id"], []))[:k]
    acertos = sum(por_pergunta.values())
    total = len(por_pergunta)
    return {
        "valor": acertos / total if total else None,
        "acertos": acertos,
        "total": total,
        "por_pergunta": por_pergunta,
    }
