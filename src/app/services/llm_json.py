"""Interpretação de JSON vindo de respostas em texto livre do LLM.

O LLM às vezes envolve o JSON em texto ou markdown e às vezes emite barras invertidas soltas (caminhos,
"R$\\d", LaTeX-like) que não formam uma sequência de escape JSON válida (\\", \\\\, \\/, \\b, \\f, \\n,
\\r, \\t, \\uXXXX) e quebram `json.loads` com "Invalid \\escape". Por isso tentamos o texto como veio,
depois com as barras soltas escapadas, e por fim recortando entre o primeiro e o último delimitador.
"""

from __future__ import annotations

import json
import re

_INVALID_JSON_ESCAPE = re.compile(r'\\(?!["\\/bfnrtu])')


def _sanitize_json_escapes(text: str) -> str:
    return _INVALID_JSON_ESCAPE.sub(r"\\\\", text)


def _parse_as(candidate: str, expected_type: type) -> object | None:
    for text_to_try in (candidate, _sanitize_json_escapes(candidate)):
        try:
            parsed = json.loads(text_to_try)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, expected_type):
            return parsed
    return None


def _extract(raw: str, expected_type: type, opening: str, closing: str, error_message: str) -> object:
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("LLM returned empty response")

    parsed = _parse_as(cleaned, expected_type)
    if parsed is not None:
        return parsed

    start = cleaned.find(opening)
    end = cleaned.rfind(closing)
    if start != -1 and end != -1 and end > start:
        parsed = _parse_as(cleaned[start : end + 1], expected_type)
        if parsed is not None:
            return parsed

    raise ValueError(error_message)


def extract_json_object(raw: str) -> dict:
    """Extrai um objeto JSON da resposta do LLM; levanta `ValueError` se não houver um válido."""
    return _extract(raw, dict, "{", "}", "LLM response was not valid JSON")


def extract_json_array(raw: str) -> list:
    """Extrai um array JSON da resposta do LLM; levanta `ValueError` se não houver um válido."""
    return _extract(raw, list, "[", "]", "LLM response was not a valid JSON array")
