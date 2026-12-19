"""Testes de higiene do repositório: pipeline de CI, ausência de código morto e de arquivos pessoais.

Cobrem requisitos que não são comportamento de runtime da API, mas precisam de teste automatizado
(constituição, princípio III): specs/001-rag-higiene-codigo, FR-001, FR-002, FR-005 e FR-007.
"""

from __future__ import annotations

import subprocess
from fnmatch import fnmatch
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"


def _load_workflow() -> dict:
    return yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))


def _workflow_triggers(workflow: dict) -> object:
    # O YAML 1.1 lê a chave `on` como booleano True.
    return workflow.get("on", workflow.get(True))


def _all_steps(workflow: dict) -> list[dict]:
    return [step for job in workflow.get("jobs", {}).values() for step in job.get("steps", [])]


def _run_commands(workflow: dict) -> list[str]:
    return [step["run"] for step in _all_steps(workflow) if "run" in step]


@pytest.fixture(scope="module")
def workflow() -> dict:
    assert CI_WORKFLOW.exists(), f"Workflow de CI não encontrado em {CI_WORKFLOW}"
    return _load_workflow()


def test_ci_dispara_em_push_e_pull_request(workflow: dict) -> None:
    triggers = _workflow_triggers(workflow)
    trigger_names = set(triggers) if isinstance(triggers, (dict, list)) else {triggers}

    assert {"push", "pull_request"} <= trigger_names


def test_ci_usa_python_3_12(workflow: dict) -> None:
    setup_python_steps = [step for step in _all_steps(workflow) if "actions/setup-python" in str(step.get("uses", ""))]

    assert setup_python_steps, "O CI precisa configurar o Python com actions/setup-python"
    assert all(str(step.get("with", {}).get("python-version")) == "3.12" for step in setup_python_steps)


@pytest.mark.parametrize("command", ["ruff check", "ruff format --check", "pytest"])
def test_ci_roda_lint_formatacao_e_testes(workflow: dict, command: str) -> None:
    assert any(command in run for run in _run_commands(workflow)), f"Nenhum passo do CI roda `{command}`"


def test_ci_so_tem_o_servico_pgvector_e_nao_gera_env(workflow: dict) -> None:
    # Revisão do FR-002 da 001 pela feature 002 (decisão do usuário): o CI pode ter um PostgreSQL + pgvector
    # para os testes de banco, mas nunca LLM/Ollama nem arquivo .env.
    services = [service for job in workflow.get("jobs", {}).values() for service in job.get("services", {}).values()]
    images = [str(service.get("image", "")) for service in services]

    assert len(services) <= 1, f"o CI só pode ter o serviço de banco: {images}"
    assert all(image.startswith("pgvector/pgvector:") for image in images), images
    assert not any("ollama" in str(service).lower() for service in services)
    assert not any(".env" in run for run in _run_commands(workflow)), "O CI não deve gerar arquivo .env"


def test_ci_define_banco_dos_testes_db(workflow: dict) -> None:
    job = workflow["jobs"]["quality"]

    assert "postgres" in job.get("services", {}), "o job quality precisa do serviço postgres (FR-009 da 002)"
    assert job.get("env", {}).get("TEST_DATABASE_URL", "").startswith("postgresql+psycopg://")


# --- Código morto (FR-005) e parser único de JSON (FR-006) ---

SRC_DIR = PROJECT_ROOT / "src"
REMOVED_IDENTIFIERS = [
    "ANALYZE_SCHEMA_COMPLIANCE",
    "ANALYZE_TERMS_COMPLIANCE",
    "GENERATE_COMPLIANCE_REPORT",
    "build_schema_analysis_prompt",
    "build_terms_analysis_prompt",
    "build_compliance_report_prompt",
    "persist_report_files",
    "list_report_metadata",
    "supabase_db_url",
    "report_storage_dir",
    "_slugify_report_name",
]


def _source_files() -> dict[Path, str]:
    return {path: path.read_text(encoding="utf-8") for path in SRC_DIR.rglob("*.py")}


@pytest.mark.parametrize("identifier", REMOVED_IDENTIFIERS)
def test_codigo_morto_removido(identifier: str) -> None:
    occurrences = [str(path.relative_to(PROJECT_ROOT)) for path, text in _source_files().items() if identifier in text]

    assert not occurrences, f"`{identifier}` ainda aparece em: {occurrences}"


def test_nao_ha_conserto_heuristico_de_json() -> None:
    """A 001 concentrou a sanitização num módulo; a 005 (FR-006) a removeu: a saída é pedida por schema."""
    heuristicas = ("_INVALID_JSON_ESCAPE", "extract_json_object", "extract_json_array")
    occurrences = [path.name for path, text in _source_files().items() if any(h in text for h in heuristicas)]

    assert not occurrences


def test_nltk_nao_e_dependencia() -> None:
    import tomllib

    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    poetry = pyproject["tool"]["poetry"]
    groups = [poetry.get("dependencies", {})] + [
        group.get("dependencies", {}) for group in poetry.get("group", {}).values()
    ]

    assert all("nltk" not in {name.lower() for name in deps} for deps in groups)


# --- Arquivos pessoais fora do repositório (FR-007) ---

PERSONAL_FILE_PATTERNS = ["/*.docx", "/scratch_*.txt"]


def _tracked_files() -> list[str]:
    # -z e quotepath=false: nomes com acento vêm literais, sem aspas nem escapes octais.
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "-z"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return [name for name in result.stdout.split("\0") if name]


def test_arquivos_pessoais_nao_sao_rastreados() -> None:
    root_files = [name for name in _tracked_files() if "/" not in name]
    personal = [name for name in root_files if name.lower().endswith(".docx") or fnmatch(name, "scratch_*.txt")]

    assert not personal, f"Arquivos pessoais ainda rastreados: {personal}"


@pytest.mark.parametrize("pattern", PERSONAL_FILE_PATTERNS)
def test_arquivos_pessoais_estao_no_gitignore(pattern: str) -> None:
    ignore_lines = {line.strip() for line in (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()}

    assert pattern in ignore_lines
