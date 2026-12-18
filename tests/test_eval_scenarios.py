"""Cenários de avaliação (specs/002-rag-cenario-avaliacao, US1): estrutura, cobertura e coerência.

Cobre FR-001, FR-002, FR-003, FR-004, FR-007, FR-011 e FR-013.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path

import pytest

from app.evaluation.scenario import SCENARIOS_DIR, Origem, Scenario, Tema, load_scenario
from app.services.document_processing import extract_document_text

PROJECT_ROOT = Path(__file__).resolve().parents[1]
V2 = "saudeconecta_v2"
CONTROLE = "controle_conforme"
CENARIOS = [V2, CONTROLE]

# SHA-256 dos arquivos do cenário v1 na develop antes da feature 002, com quebras de linha normalizadas
# para LF (o git converte para CRLF no checkout do Windows). FR-013: o v1 não pode mudar.
V1_SHA256 = {
    "_gen_termo_pdf.py": "554e89ad8db9c57b38089028dab8c3743054ae45471eed6ada748750c5a783ba",
    "ddl_schema.json": "970255c9ecf6dfe07112a983ea5332526ec41203b968c7e0c8ec7c73b2d8bf57",
    "ddl_schema.sql": "dd9ce15eab8d4a841667708843b3ae341a82333cc2b76d5dd4e6fdf19516fdbc",
    "golden_dataset_ragas.json": "4e6a88058ef5b9c1ed0dfc0e614c50ba7bcd70c643893d3558613db83495799b",
    "termo_compromisso.pdf": "5a977b8b9362bbffa09ad585e435746b8c7b0deccbdf8533eedec63f7a46f55e",
}

_CPF = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@([\w-]+(?:\.[\w-]+)+)\b")


def _scenario(name: str) -> Scenario:
    return load_scenario(SCENARIOS_DIR / name)


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _cpf_valido(cpf: str) -> bool:
    digits = [int(d) for d in re.sub(r"\D", "", cpf)]
    if len(set(digits)) == 1:
        return False
    for size in (9, 10):
        total = sum(d * w for d, w in zip(digits[:size], range(size + 1, 1, -1)))
        check = (total * 10) % 11 % 10
        if check != digits[size]:
            return False
    return True


def _schema_columns(schema_sql: str) -> set[str]:
    columns: set[str] = set()
    for table, body in re.findall(r"CREATE TABLE\s+(\w+)\s*\((.*?)\n\);", schema_sql, flags=re.S | re.I):
        for line in body.splitlines():
            match = re.match(r"\s*(\w+)\s+\w+", line)
            if match and match.group(1).upper() not in {"CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK"}:
                columns.add(f"{table.lower()}.{match.group(1).lower()}")
    return columns


# --- Gabarito (FR-002, FR-003, FR-004) ---


def test_gabarito_v2_tem_ao_menos_10_violacoes() -> None:
    assert len(_scenario(V2).gabarito.violations) >= 10


def test_gabarito_v2_cobre_os_9_temas() -> None:
    temas = {item.tema for item in _scenario(V2).gabarito.violations}

    assert temas == set(Tema)


def test_evidencias_de_schema_existem_no_schema_sql() -> None:
    scenario = _scenario(V2)
    columns = _schema_columns(scenario.schema_path.read_text(encoding="utf-8"))
    faltando = []
    for item in scenario.gabarito.violations:
        refs = [e.lower() for e in item.evidencias if re.fullmatch(r"\w+\.\w+", e)]
        if item.origem in {Origem.SCHEMA, Origem.DIVERGENCIA}:
            assert refs, f"{item.id} ({item.origem}) precisa citar ao menos uma tabela.coluna"
        faltando += [f"{item.id}: {ref}" for ref in refs if ref not in columns]

    assert not faltando, f"evidências sem coluna correspondente no schema: {faltando}"


def test_controle_conforme_nao_tem_violacoes() -> None:
    assert _scenario(CONTROLE).gabarito.violations == []


# --- Golden dataset (FR-007) ---


def test_golden_v2_tem_uma_pergunta_por_violacao_e_perguntas_de_conformidade() -> None:
    scenario = _scenario(V2)
    ids = [item.id for item in scenario.gabarito.violations]
    por_violacao = [q.violation_id for q in scenario.golden.questions if q.violation_id is not None]
    conformes = [q for q in scenario.golden.questions if q.violation_id is None]

    assert sorted(por_violacao) == sorted(ids)
    assert 2 <= len(conformes) <= 3


# --- Termo em PDF e .docx (FR-001) ---


@pytest.mark.parametrize("cenario", CENARIOS)
@pytest.mark.parametrize("arquivo", ["termo_compromisso.pdf", "termo_compromisso.docx"])
def test_termo_extraido_tem_o_mesmo_conteudo_do_texto_fonte(cenario: str, arquivo: str) -> None:
    scenario = _scenario(cenario)
    fonte = _normalize(scenario.termo_md_path.read_text(encoding="utf-8").replace("#", ""))
    path = scenario.path / arquivo

    extraido = _normalize(extract_document_text(path.read_bytes(), path.name, None))

    assert extraido == fonte


# --- Dados fictícios (FR-011) ---


@pytest.mark.parametrize("cenario", CENARIOS)
def test_dados_sao_ficticios(cenario: str) -> None:
    scenario = _scenario(cenario)
    textos = [scenario.termo_md_path.read_text(encoding="utf-8"), scenario.schema_path.read_text(encoding="utf-8")]
    for texto in textos:
        cpfs_validos = [cpf for cpf in _CPF.findall(texto) if _cpf_valido(cpf)]
        dominios = {m.group(1).lower() for m in _EMAIL.finditer(texto)}

        assert not cpfs_validos, f"CPF com dígitos verificadores válidos: {cpfs_validos}"
        assert all(d.endswith(".invalid") or d.endswith("exemplo.com.br") for d in dominios), dominios


# --- Cenário v1 preservado (FR-013) ---


@pytest.mark.parametrize("arquivo", sorted(V1_SHA256))
def test_cenario_v1_inalterado(arquivo: str) -> None:
    conteudo = (PROJECT_ROOT / "data" / "production_scenario" / arquivo).read_bytes().replace(b"\r\n", b"\n")

    assert hashlib.sha256(conteudo).hexdigest() == V1_SHA256[arquivo]


# --- specs/004-rag-busca-hibrida, FR-014: relatório de referência para o Hit@5 --------------------------


def _normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", sem_acento.lower()).strip()


def _relatorio_referencia() -> dict:
    return json.loads((SCENARIOS_DIR / V2 / "relatorio_referencia.json").read_text(encoding="utf-8"))


def test_relatorio_referencia_cobre_cada_violacao_uma_vez() -> None:
    relatorio = _relatorio_referencia()
    itens = relatorio["itens"]
    gabarito = load_scenario(SCENARIOS_DIR / V2).gabarito
    violacoes = [item["violation_id"] for item in itens if item["violation_id"] is not None]

    assert relatorio["cenario"] == V2
    assert len({item["id"] for item in itens}) == len(itens)
    assert sorted(violacoes) == sorted(v.id for v in gabarito.violations)  # V01–V13, cada uma uma vez
    assert sum(item["violation_id"] is None for item in itens) >= 8
    assert all(item["content"].strip() and item["section"].strip() for item in itens)


def test_relatorio_referencia_nao_copia_as_perguntas_do_golden() -> None:
    """O texto dos itens não reproduz as perguntas (não inflar o casamento léxico, research D9)."""
    perguntas = [_normalizar(q.question).rstrip("?") for q in load_scenario(SCENARIOS_DIR / V2).golden.questions]
    conteudos = [_normalizar(item["content"]) for item in _relatorio_referencia()["itens"]]

    for pergunta in perguntas:
        assert not any(pergunta in conteudo for conteudo in conteudos), pergunta
