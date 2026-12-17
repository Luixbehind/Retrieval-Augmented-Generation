"""Recuperação de trechos da LGPD por parte da entrada (specs/003-rag-ingestao-lgpd, FR-003, research D5)."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from app.services import lgpd_retrieval
from app.services.lgpd_retrieval import (
    LawNotIngested,
    RetrievedProvision,
    merge_ranked,
    search_provisions,
    split_schema,
    split_terms,
)

DIMENSION = 1536


def _hit(reference: str, score: float, position: int) -> RetrievedProvision:
    label = reference.split(",")[0].removeprefix("Art. ").rstrip("º")
    number = int(label.split("-")[0])
    return RetrievedProvision(reference, number, label, position, f"texto {reference}", score)


def test_termo_dividido_por_paragrafo_com_titulos_unidos() -> None:
    termo = "TERMO DE USO\n\n1. Coletamos nome, CPF e dados de saúde para o cadastro.\n\n\n2. Os dados são compartilhados com parceiros.\n"

    partes = split_terms(termo)

    assert partes == [
        "TERMO DE USO\n1. Coletamos nome, CPF e dados de saúde para o cadastro.",
        "2. Os dados são compartilhados com parceiros.",
    ]


def test_termo_vazio_nao_gera_partes() -> None:
    assert split_terms("  \n\n ") == []


def test_schema_dividido_por_tabela_com_seus_comentarios() -> None:
    schema = """
CREATE TABLE pacientes (
    id uuid PRIMARY KEY,
    cpf text NOT NULL
);
CREATE TABLE consultas (id uuid, paciente_id uuid);
COMMENT ON COLUMN pacientes.cpf IS 'CPF do titular';
COMMENT ON TABLE consultas IS 'agenda';
"""
    partes = split_schema(schema)

    assert len(partes) == 2
    assert partes[0].startswith("CREATE TABLE pacientes") and "COMMENT ON COLUMN pacientes.cpf" in partes[0]
    assert partes[1].startswith("CREATE TABLE consultas") and "COMMENT ON TABLE consultas" in partes[1]


def test_schema_sem_create_table_vira_uma_parte() -> None:
    assert split_schema('{ "pacientes": ["cpf"] }') == ['{ "pacientes": ["cpf"] }']


def test_uniao_sem_repeticao_mantendo_a_melhor_similaridade() -> None:
    hits = [
        _hit("Art. 7º, I", 0.40, 10),
        _hit("Art. 11, II", 0.70, 50),
        _hit("Art. 7º, I", 0.90, 10),
        _hit("Art. 6º, III", 0.40, 5),
    ]

    ranked = merge_ranked(hits)

    assert [(h.reference, h.score) for h in ranked] == [
        ("Art. 7º, I", 0.90),
        ("Art. 11, II", 0.70),
        ("Art. 6º, III", 0.40),  # empate de score: ordem na lei
    ]


class _FakeEmbeddings:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(texts)
        return [[1.0] + [0.0] * (DIMENSION - 1) for _ in texts]


def test_partes_longas_sao_cortadas_so_para_a_consulta(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeEmbeddings()
    monkeypatch.setattr(lgpd_retrieval, "request_embeddings_batch", fake)

    vetores = lgpd_retrieval.embed_parts(["x" * 5000, "curta"])

    assert len(fake.calls) == 1  # uma chamada em lote
    assert [len(t) for t in fake.calls[0]] == [2000, 5]
    assert len(vetores) == 2


# --- banco real ------------------------------------------------------------------------------------


def _vector(*weights: float) -> list[float]:
    vector = [0.0] * DIMENSION
    for index, value in enumerate(weights):
        vector[index] = value
    return vector


@pytest.fixture
def lei_ingerida(db_session: Session) -> Session:
    from app.legal.lgpd_parser import Provision
    from app.services.lgpd_ingestion import ingest_into_tenant

    provisions = [
        Provision("Art. 7º, I", 7, "7", 0, "consentimento"),
        Provision("Art. 7º, II", 7, "7", 1, "obrigação legal"),
        Provision("Art. 11, I", 11, "11", 2, "dados sensíveis"),
        Provision("Art. 46", 46, "46", 3, "segurança"),
        Provision("Art. 48", 48, "48", 4, "incidente"),
    ]
    embeddings = [
        _vector(1.0, 0.0, 0.0),
        _vector(0.9, 0.1, 0.0),
        _vector(0.0, 1.0, 0.0),
        _vector(0.0, 0.0, 1.0),
        _vector(0.1, 0.0, 0.9),
    ]
    ingest_into_tenant(db_session, provisions, embeddings, "v-teste")
    return db_session


@pytest.mark.db
def test_os_k_mais_proximos_por_parte(lei_ingerida: Session) -> None:
    hits = search_provisions(lei_ingerida, [_vector(1.0, 0.0, 0.0), _vector(0.0, 0.0, 1.0)], per_part=2)

    assert [h.reference for h in hits[:2]] == ["Art. 7º, I", "Art. 7º, II"]
    assert [h.reference for h in hits[2:]] == ["Art. 46", "Art. 48"]
    assert hits[0].score == pytest.approx(1.0)


@pytest.mark.db
def test_nunca_vazio_mesmo_com_similaridade_baixa(lei_ingerida: Session) -> None:
    hits = search_provisions(lei_ingerida, [_vector(0.0, 0.0, 0.0, 1.0)], per_part=3)  # ortogonal a tudo

    assert len(hits) == 3


@pytest.mark.db
def test_lei_nao_ingerida(db_session: Session) -> None:
    with pytest.raises(LawNotIngested, match="ingerir-lgpd"):
        search_provisions(db_session, [_vector(1.0)], per_part=3)


def test_termo_docx_sem_linhas_em_branco_e_subdividido() -> None:
    """Termo extraído de .docx: um parágrafo por linha, sem linha em branco entre eles."""
    linhas = [f"{i}. Cláusula {i}: " + ("texto da cláusula " * 20).strip() for i in range(1, 41)]
    termo = "\n".join(linhas)

    partes = split_terms(termo)

    assert len(partes) > 1
    assert all(len(p) <= 2000 for p in partes)
    assert "\n".join(partes) == termo  # nada fica de fora das consultas


def test_schema_nao_sql_longo_e_subdividido() -> None:
    import json

    schema = json.dumps({f"tabela_{i}": [f"coluna_{j}" for j in range(30)] for i in range(40)}, indent=2)

    partes = split_schema(schema)

    assert len(partes) > 1 and all(len(p) <= 2000 for p in partes)
    assert "tabela_39" in partes[-1]


def test_linha_unica_gigante_e_cortada_em_pedacos() -> None:
    partes = lgpd_retrieval.cap_parts(["x" * 4500])
    assert [len(p) for p in partes] == [2000, 2000, 500]


def test_comandos_fora_de_create_table_tambem_viram_consulta() -> None:
    schema = (
        "CREATE TABLE users (id int, obs text DEFAULT 'a;b');\n"
        "ALTER TABLE users ADD COLUMN cpf text, ADD COLUMN biometria bytea;\n"
        "CREATE VIEW v_users AS SELECT cpf FROM users;"
    )

    partes = split_schema(schema)

    assert partes[0] == "CREATE TABLE users (id int, obs text DEFAULT 'a;b');"  # ';' entre aspas não corta
    assert "biometria" in partes[1] and "CREATE VIEW" in partes[1]


def test_comentarios_sql_nao_quebram_a_divisao() -> None:
    schema = (
        "--\n-- Name: users; Type: TABLE; Schema: public\n-- user's email abaixo\n--\n"
        "CREATE TABLE public.users (id int, email text); /* fim; */\n"
        "-- Tabela de saúde\nCREATE TABLE health (id int, cid text);\n"
        "COMMENT ON COLUMN public.users.email IS 'e-mail; do titular';"
    )

    partes = split_schema(schema)

    assert len(partes) == 2
    assert "CREATE TABLE public.users" in partes[0] and "COMMENT ON COLUMN public.users.email" in partes[0]
    assert "user's email" in partes[0]  # comentário anterior fica com a tabela
    assert "-- Tabela de saúde\nCREATE TABLE health" in partes[1]  # comentário após o ';' vai com o próximo


@pytest.mark.parametrize("cenario", ["saudeconecta_v2", "controle_conforme"])
def test_schemas_dos_cenarios_viram_uma_parte_por_tabela(cenario: str) -> None:
    from pathlib import Path

    schema = (Path(__file__).resolve().parents[1] / "data" / "eval_scenarios" / cenario / "schema.sql").read_text(
        encoding="utf-8"
    )

    partes = split_schema(schema)

    tabelas = [p for p in partes if "CREATE TABLE" in _strip_comments(p)]
    assert len(tabelas) == schema.count("CREATE TABLE") - _commented_creates(schema)


def _strip_comments(text: str) -> str:
    import re

    return re.sub(r"--[^\n]*", "", text)


def _commented_creates(schema: str) -> int:
    return sum(1 for line in schema.splitlines() if line.lstrip().startswith("--") and "CREATE TABLE" in line)
