from __future__ import annotations

import importlib
import json
import re
import zipfile
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from urllib import error as urllib_error
from urllib import request as urllib_request
from xml.etree import ElementTree

from app.core.config import settings

MAX_EMBEDDING_DIMENSION = 1536


def extract_document_text(file_bytes: bytes, file_name: str, mime_type: str | None) -> str:
    extension = Path(file_name).suffix.lower()

    if extension == ".json" or mime_type == "application/json":
        payload = json.loads(file_bytes.decode("utf-8-sig"))
        return json.dumps(payload, ensure_ascii=False, indent=2)

    if extension in {".sql", ".md", ".txt", ".csv"}:
        return file_bytes.decode("utf-8-sig", errors="replace").strip()

    if extension == ".pdf" or mime_type == "application/pdf":
        pypdf_module = importlib.import_module("pypdf")
        pdf_reader_cls = getattr(pypdf_module, "PdfReader")
        reader = pdf_reader_cls(BytesIO(file_bytes))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n\n".join(pages).strip()

    if extension == ".docx" or mime_type in {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/msword",
    }:
        try:
            return extract_docx_text(file_bytes)
        except Exception:
            return file_bytes.decode("utf-8-sig", errors="replace").strip()

    return file_bytes.decode("utf-8-sig", errors="replace").strip()


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_ROMAN = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]  # fmt: skip


def _roman(value: int) -> str:
    result = ""
    for amount, symbol in _ROMAN:
        while value >= amount:
            result += symbol
            value -= amount
    return result


def _letter(value: int) -> str:
    result = ""
    while value > 0:
        value, remainder = divmod(value - 1, 26)
        result = chr(ord("a") + remainder) + result
    return result


def _format_counter(value: int, num_fmt: str) -> str:
    if num_fmt == "lowerLetter":
        return _letter(value)
    if num_fmt == "upperLetter":
        return _letter(value).upper()
    if num_fmt == "lowerRoman":
        return _roman(value).lower()
    if num_fmt == "upperRoman":
        return _roman(value)
    return str(value)  # decimal e formatos não suportados


def _attr(element: ElementTree.Element | None, name: str = "val") -> str | None:
    return None if element is None else element.get(f"{_W}{name}")


class _DocxNumbering:
    """Reconstrói os prefixos da numeração automática do Word (`numbering.xml`), research D9 da 003."""

    def __init__(self, numbering_xml: bytes | None, styles_xml: bytes | None) -> None:
        self.levels: dict[str, dict[int, tuple[str, str, int]]] = {}  # numId → ilvl → (numFmt, lvlText, start)
        self.style_num: dict[str, tuple[str | None, int | None]] = {}
        self.counters: dict[str, dict[int, int]] = {}
        if numbering_xml:
            root = ElementTree.fromstring(numbering_xml)
            abstract: dict[str, dict[int, tuple[str, str, int]]] = {}
            for node in root.iter(f"{_W}abstractNum"):
                abstract[_attr(node, "abstractNumId") or ""] = {
                    int(_attr(lvl, "ilvl") or 0): (
                        _attr(lvl.find(f"{_W}numFmt")) or "decimal",
                        _attr(lvl.find(f"{_W}lvlText")) or "",
                        int(_attr(lvl.find(f"{_W}start")) or 1),
                    )
                    for lvl in node.iter(f"{_W}lvl")
                }
            for node in root.iter(f"{_W}num"):
                self.levels[_attr(node, "numId") or ""] = abstract.get(_attr(node.find(f"{_W}abstractNumId")) or "", {})
        if styles_xml:
            raw: dict[str, tuple[str | None, str | None, int | None]] = {}
            for style in ElementTree.fromstring(styles_xml).iter(f"{_W}style"):
                num_pr = style.find(f"{_W}pPr/{_W}numPr")
                ilvl = _attr(num_pr.find(f"{_W}ilvl")) if num_pr is not None else None
                raw[_attr(style, "styleId") or ""] = (
                    _attr(style.find(f"{_W}basedOn")),
                    _attr(num_pr.find(f"{_W}numId")) if num_pr is not None else None,
                    int(ilvl) if ilvl is not None else None,
                )
            for style_id in raw:
                num_id, ilvl, current, seen = None, None, style_id, set()
                while current in raw and current not in seen:
                    seen.add(current)
                    based_on, style_num, style_ilvl = raw[current]
                    num_id = num_id or style_num
                    ilvl = ilvl if ilvl is not None else style_ilvl
                    current = based_on
                self.style_num[style_id] = (num_id, ilvl)

    def prefix(self, paragraph: ElementTree.Element) -> str:
        style_num_id, style_ilvl = self.style_num.get(_attr(paragraph.find(f"{_W}pPr/{_W}pStyle")) or "", (None, None))
        num_pr = paragraph.find(f"{_W}pPr/{_W}numPr")
        num_id = (_attr(num_pr.find(f"{_W}numId")) if num_pr is not None else None) or style_num_id
        ilvl_raw = _attr(num_pr.find(f"{_W}ilvl")) if num_pr is not None else None
        ilvl = int(ilvl_raw) if ilvl_raw is not None else (style_ilvl or 0)
        levels = self.levels.get(num_id or "")
        if not levels or num_id == "0" or ilvl not in levels:
            return ""
        num_fmt, lvl_text, start = levels[ilvl]
        if num_fmt == "bullet":
            return "• "
        counters = self.counters.setdefault(num_id, {})
        counters[ilvl] = counters[ilvl] + 1 if ilvl in counters else start
        for deeper in [level for level in counters if level > ilvl]:
            del counters[deeper]  # voltar a um nível reinicia os subníveis

        def replace(match: re.Match[str]) -> str:
            level = int(match.group(1)) - 1
            fmt, _, level_start = levels.get(level, ("decimal", "", 1))
            return _format_counter(counters.get(level, level_start), fmt)

        label = re.sub(r"%(\d)", replace, lvl_text).strip()
        return f"{label} " if label else ""


# Cópia alternativa (VML) do mesmo conteúdo de uma caixa de texto: lida só a versão principal (Choice).
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _docx_paragraphs(element: ElementTree.Element) -> Iterator[ElementTree.Element]:
    """Parágrafos em ordem de documento, inclusive os de tabelas e caixas de texto, sem `mc:Fallback`."""
    for child in element:
        if child.tag == _MC_FALLBACK:
            continue
        if child.tag == f"{_W}p":
            yield child
        yield from _docx_paragraphs(child)


def _docx_paragraph_text(element: ElementTree.Element) -> Iterator[str]:
    """Texto do próprio parágrafo: não desce em parágrafos aninhados (caixas de texto) nem em `mc:Fallback`."""
    for child in element:
        if child.tag in (f"{_W}p", _MC_FALLBACK):
            continue
        if child.tag == f"{_W}t":
            yield child.text or ""
        elif child.tag == f"{_W}tab":
            yield "\t"
        elif child.tag in (f"{_W}br", f"{_W}cr"):
            yield "\n"
        else:
            yield from _docx_paragraph_text(child)


def extract_docx_text(file_bytes: bytes) -> str:
    """Texto do .docx, um parágrafo por linha (inclui tabelas), com a numeração automática reconstruída
    e entidades XML decodificadas (FR-008 da 003)."""
    with zipfile.ZipFile(BytesIO(file_bytes)) as docx_zip:
        names = set(docx_zip.namelist())
        document = ElementTree.fromstring(docx_zip.read("word/document.xml"))
        numbering = _DocxNumbering(
            docx_zip.read("word/numbering.xml") if "word/numbering.xml" in names else None,
            docx_zip.read("word/styles.xml") if "word/styles.xml" in names else None,
        )
    lines: list[str] = []
    for paragraph in _docx_paragraphs(document):
        text = "".join(_docx_paragraph_text(paragraph))
        if not text.strip():
            continue
        lines.append(numbering.prefix(paragraph) + text.strip(" "))
    return "\n".join(lines).strip()


def request_embedding(text: str) -> list[float]:
    try:
        response = call_ollama_json(
            "/api/embeddings", {"model": settings.embedding_model, "prompt": text}, strict_context=True
        )
    except ContextLimitExceeded as exc:
        raise ContextLimitExceeded(None, None, "texto longo demais para o modelo de embeddings") from exc
    embedding = response.get("embedding")
    if not isinstance(embedding, list) or not embedding:
        raise RuntimeError("LLM returned an empty embedding")
    return [float(value) for value in embedding]


EMBED_BATCH_SIZE = 32


def request_embeddings_batch(texts: list[str]) -> list[list[float]]:
    """Embeddings de vários textos via `/api/embed`, em lotes de 32, na mesma ordem e já normalizados
    para a dimensão da coluna (FR-009 da 003)."""
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH_SIZE):
        batch = texts[start : start + EMBED_BATCH_SIZE]
        response = call_ollama_json("/api/embed", {"model": settings.embedding_model, "input": batch})
        embeddings = response.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(batch):
            received = len(embeddings) if isinstance(embeddings, list) else 0
            raise RuntimeError(f"Ollama devolveu {received} embeddings para {len(batch)} textos")
        vectors.extend(normalize_embedding([float(value) for value in vector]) for vector in embeddings)
    return vectors


def normalize_embedding(embedding: list[float], target_dimension: int = MAX_EMBEDDING_DIMENSION) -> list[float]:
    if len(embedding) == target_dimension:
        return embedding
    if len(embedding) > target_dimension:
        return embedding[:target_dimension]
    return embedding + [0.0] * (target_dimension - len(embedding))


class ContextLimitExceeded(RuntimeError):
    """O Ollama recusou o prompt por exceder o contexto (`truncate: false`), com a contagem exata."""

    def __init__(self, requested_tokens: int | None, context_tokens: int | None, detail: str = "") -> None:
        if requested_tokens is not None and context_tokens is not None:
            message = f"o prompt excede o contexto do modelo ({requested_tokens} de {context_tokens} tokens, contagem do modelo)"
        else:
            message = f"o prompt excede o contexto do modelo ({detail[:200]})"
        super().__init__(message)
        self.requested_tokens = requested_tokens
        self.context_tokens = context_tokens


class OllamaModelError(RuntimeError):
    """O modelo configurado não está instalado ou não tem o modo pedido. A mensagem pode ir ao usuário."""


def model_error(status: int, body: str, model: object) -> OllamaModelError | None:
    if status == 404 and "not found" in body:
        return OllamaModelError(f"o modelo '{model}' não está instalado no Ollama (rode `ollama pull {model}`)")
    if "does not support thinking" in body:
        return OllamaModelError(f"o modelo '{model}' não tem modo de raciocínio; desligue ANALYSIS_THINK")
    return None


_CONTEXT_EXCEEDED = re.compile(r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)")


def context_error(status: int, body: str, *, strict_context: bool = True) -> ContextLimitExceeded | None:
    if exceeded := _CONTEXT_EXCEEDED.search(body):
        return ContextLimitExceeded(int(exceeded.group(1)), int(exceeded.group(2)))
    # /api/generate recusa com 400; /api/embeddings, com 500.
    if strict_context and (status == 400 and "context" in body.lower() or "exceeds the context" in body):
        # Outra versão/redação do Ollama: ainda é recusa por contexto, só sem contagem legível.
        return ContextLimitExceeded(None, None, body)
    return None


def call_ollama_json(path: str, payload: dict[str, object], *, strict_context: bool = False) -> dict[str, object]:
    """POST ao Ollama. Em `/api/generate`, `num_ctx` vai sempre (o da tarefa ou `LLM_NUM_CTX`); com `strict_context`, também
    `truncate: false` — o Ollama recusa (ContextLimitExceeded) o prompt que não cabe, em vez de cortá-lo.
    A análise (feature 003) e o chat (feature 005) usam `strict_context`; o golden mantém o comportamento anterior."""
    url = f"{settings.ollama_base_url.rstrip('/')}" + path
    if path == "/api/generate":
        # Contexto explícito em toda geração: sem ele o Ollama usa o padrão e trunca em silêncio
        # (feature 003).
        options = dict(payload.get("options") or {})
        options.setdefault("num_ctx", settings.llm_num_ctx)
        payload = {**payload, "options": options}
        if strict_context:
            payload["truncate"] = False
    data = json.dumps(payload).encode("utf-8")
    http_request = urllib_request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib_request.urlopen(http_request, timeout=600) as response:
            raw_body = response.read().decode("utf-8")
            return json.loads(raw_body)
    except urllib_error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp is not None else ""
        if unavailable := model_error(exc.code, body, payload.get("model")):
            raise unavailable from exc
        if exceeded := context_error(exc.code, body, strict_context=strict_context):
            raise exceeded from exc
        raise RuntimeError(f"Failed to call Ollama at {path}: {exc} {body[:200]}".strip()) from exc
    except urllib_error.URLError as exc:  # noqa: BLE001 - propagate the precise failure to the caller
        raise RuntimeError(f"Failed to call Ollama at {path}: {exc}") from exc
