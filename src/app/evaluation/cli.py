"""`poetry run avaliar-cenarios`: analisa os cenários pela API, compara com o gabarito e roda o RAGAS.

Contrato: specs/002-rag-cenario-avaliacao/contracts/cli-avaliar-cenarios.md. Exige API, banco e Ollama no
ar; não roda no CI. Por privacidade, o terminal mostra só métricas e ids — nunca o texto da análise.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import httpx

from app.core.config import settings
from app.core.generation import analysis_generation, chat_generation
from app.evaluation.api_client import ApiError, ApiUnavailableError, RagApiClient
from app.evaluation.matching import compare, count_false_positives
from app.evaluation.scenario import SCENARIOS_DIR, GoldenQuestion, list_scenarios, load_scenario
from app.services import retrieval_service

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SAIDA = PROJECT_ROOT / "docs" / "avaliacao" / "resultados"
V1_DIR = PROJECT_ROOT / "data" / "production_scenario"
DEFAULT_CENARIOS = "saudeconecta_v2,controle_conforme"
# O v2 manda o termo em PDF e o controle em .docx, para exercitar os dois caminhos de extração da API.
TERMO_POR_CENARIO = {"controle_conforme": "termo_compromisso.docx"}


@dataclass(frozen=True)
class Target:
    name: str
    schema_path: Path
    terms_path: Path
    questions: list[GoldenQuestion]
    gabarito: Any | None  # Gabarito; None no v1, que não tem gabarito estruturado


def _targets(names: list[str], golden_v1: bool) -> list[Target]:
    available = [path.name for path in list_scenarios()]
    unknown = [name for name in names if name not in available]
    if unknown:
        raise ValueError(f"cenário(s) desconhecido(s): {', '.join(unknown)}; disponíveis: {', '.join(available)}")
    targets = []
    for name in names:
        scenario = load_scenario(SCENARIOS_DIR / name)
        terms = scenario.path / TERMO_POR_CENARIO.get(name, "termo_compromisso.pdf")
        targets.append(Target(name, scenario.schema_path, terms, scenario.golden.questions, scenario.gabarito))
    if golden_v1:
        raw = json.loads((V1_DIR / "golden_dataset_ragas.json").read_text(encoding="utf-8"))
        questions = [
            GoldenQuestion(id=f"v1-{i:02d}", question=q["question"], reference_answer=q["reference_answer"])
            for i, q in enumerate(raw["golden_questions"], start=1)
        ]
        targets.append(
            Target("saudeconecta_v1", V1_DIR / "ddl_schema.sql", V1_DIR / "termo_compromisso.pdf", questions, None)
        )
    return targets


def _retrieval_config() -> dict[str, Any]:
    """Parâmetros da busca que a avaliação RAGAS usa: as bases criadas por este comando têm o `config` padrão,
    lido pela busca como `retrieval_params(None)` (specs/004-rag-busca-hibrida)."""
    return asdict(retrieval_service.retrieval_params(None))


def _empty_result(name: str) -> dict[str, Any]:
    return {
        "cenario": name,
        "status": "ok",
        "erro": None,
        "recall": None,
        "recall_por_severidade": {},
        "precisao_artigos": None,
        "encontrados": [],
        "nao_encontrados": [],
        "revisao": [],
        "falsos_positivos": None,
        "ragas": None,
        "modelo_analise": None,  # o que a API usou de fato
    }


def _evaluate(api: RagApiClient, target: Target, *, with_ragas: bool, stamp: str) -> tuple[dict, dict | None]:
    result = _empty_result(target.name)
    knowledge_base = api.create_knowledge_base(f"aval-{target.name}-{stamp}")
    kb_id = str(knowledge_base["id"])
    report = api.wait_report(api.analyze(kb_id, target.schema_path, target.terms_path))
    result["modelo_analise"] = report.get("model_name")
    if report["processing_status"] != "COMPLETED":
        result.update(status="falhou", erro=report.get("error_message") or "análise não concluída")
        return result, None

    analysis = report["result"]
    if target.gabarito is not None:
        if target.gabarito.violations:
            result.update(compare(target.gabarito, analysis).to_dict())
        else:
            result["falsos_positivos"] = count_false_positives(analysis)

    run = None
    if with_ragas and target.questions:
        try:
            run = _run_ragas(api, kb_id, target)
        except ApiUnavailableError:
            raise
        except (ApiError, TimeoutError, KeyError, ValueError) as exc:
            # As métricas do gabarito já calculadas ficam no resultado; só o RAGAS falhou.
            result.update(status="falhou", erro=f"RAGAS: {exc}")
            return result, None
        if run.get("status") != "COMPLETED":
            result.update(status="falhou", erro=run.get("error_message") or "avaliação RAGAS não concluída")
        else:
            result["ragas"] = {
                m: run.get(f"avg_{m}")
                for m in ("faithfulness", "answer_relevancy", "context_precision", "context_recall")
            }
    return result, run


def _run_ragas(api: RagApiClient, kb_id: str, target: Target) -> dict[str, Any]:
    api.publish(kb_id)
    # O publish regenera o golden dataset pelo LLM; a avaliação deve medir só o golden do cenário.
    api.wait_golden_regeneration(kb_id)
    for question_id in api.list_golden_question_ids(kb_id):
        api.delete_golden_question(kb_id, question_id)
    for question in target.questions:
        api.add_golden_question(kb_id, question.question, question.reference_answer)
    active = len(api.list_golden_question_ids(kb_id))
    if active != len(target.questions):
        raise ApiError(f"golden dataset com {active} perguntas, esperado {len(target.questions)}")
    return api.run_evaluation(kb_id)


def _git_commit() -> str | None:
    try:
        output = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return output.stdout.strip() or None


def _fmt(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}" if isinstance(value, float) else str(value)


def _print_summary(results: list[dict], out: TextIO) -> None:
    out.write(f"{'cenário':<20} {'status':<8} {'recall':>7} {'prec.art':>9} {'revisão':>8} {'f.pos':>6}\n")
    for r in results:
        out.write(
            f"{r['cenario']:<20} {r['status']:<8} {_fmt(r['recall']):>7} {_fmt(r['precisao_artigos']):>9} "
            f"{len(r['revisao']):>8} {_fmt(r['falsos_positivos']):>6}\n"
        )
        if r["ragas"]:
            out.write("    RAGAS: " + ", ".join(f"{k}={_fmt(v)}" for k, v in r["ragas"].items()) + "\n")
        if r["erro"]:
            out.write("    erro: análise ou avaliação falhou (detalhes no JSON)\n")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="avaliar-cenarios", description=__doc__.splitlines()[0])
    parser.add_argument("--client-slug", required=True, help="slug de um cliente (tenant) já existente")
    parser.add_argument("--api-url", default="http://localhost:8000/api/v1")
    parser.add_argument("--cenarios", default=DEFAULT_CENARIOS, help="lista separada por vírgula")
    parser.add_argument("--sem-ragas", action="store_true", help="só compara a análise com o gabarito")
    parser.add_argument("--golden-v1", action="store_true", help="também roda o golden do cenário v1")
    parser.add_argument("--timeout-min", type=float, default=30.0)
    parser.add_argument("--poll-segundos", type=float, default=5.0)
    parser.add_argument("--saida", type=Path, default=DEFAULT_SAIDA)
    return parser


def run(
    argv: list[str],
    *,
    transport: httpx.BaseTransport | None = None,
    out: TextIO = sys.stdout,
    commit: str | None = None,
) -> int:
    args = _parser().parse_args(argv)
    names = [name.strip() for name in args.cenarios.split(",") if name.strip()]
    api = RagApiClient(
        args.api_url,
        args.client_slug,
        transport=transport,
        poll_seconds=args.poll_segundos,
        timeout_seconds=args.timeout_min * 60,
    )
    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%d%H%M%S")
    results: list[dict] = []
    run_metadata: dict[str, Any] = {}
    try:
        targets = _targets(names, args.golden_v1)
    except (OSError, ValueError) as exc:  # ValidationError do pydantic é ValueError
        out.write(f"erro: {exc}\n")
        api.close()
        return 2
    try:
        api.ensure_client_exists()
        for target in targets:
            try:
                result, ragas_run = _evaluate(api, target, with_ragas=not args.sem_ragas, stamp=stamp)
            except ApiUnavailableError:
                raise
            except (ApiError, TimeoutError, KeyError, ValueError) as exc:  # resposta inesperada também
                result, ragas_run = _empty_result(target.name), None
                result.update(status="falhou", erro=str(exc))
            results.append(result)
            if ragas_run:
                run_metadata = ragas_run
    except ApiUnavailableError as exc:
        out.write(f"erro: {exc}\n")
        return 2
    finally:
        api.close()

    # Quem gera é a API, que pode ter outro ambiente. Ela informa o modelo da análise, mas não o do chat; se o da
    # análise já difere do local, o do chat também não é confiável e fica vazio.
    modelo_analise = next((r["modelo_analise"] for r in results if r["modelo_analise"]), None)
    mesmo_ambiente = modelo_analise == analysis_generation().model
    if modelo_analise and not mesmo_ambiente:
        out.write(
            f"aviso: a API analisou com {modelo_analise}, diferente do ambiente local; confira o CHAT_MODEL dela\n"
        )

    commit = commit or _git_commit()
    payload = {
        "executado_em": now.isoformat().replace("+00:00", "Z"),
        "commit": commit,
        "config": {
            "llm_model": settings.llm_model,
            "analysis_model": modelo_analise,
            "chat_model": chat_generation().model if mesmo_ambiente else None,
            "embedding_model": run_metadata.get("embedding_model") or settings.embedding_model,
            "judge_model": run_metadata.get("judge_model"),
            **_retrieval_config(),
        },
        "cenarios": results,
    }
    args.saida.mkdir(parents=True, exist_ok=True)
    base_name = f"{now:%Y-%m-%d-%H%M%S}-{commit or 'sem-commit'}"
    target_file = args.saida / f"{base_name}.json"
    suffix = 2
    while target_file.exists():  # nunca sobrescreve um resultado anterior
        target_file = args.saida / f"{base_name}-{suffix}.json"
        suffix += 1
    target_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    _print_summary(results, out)
    out.write(f"resultado gravado em {target_file}\n")
    return 0 if all(r["status"] == "ok" for r in results) else 1


def main() -> None:
    sys.exit(run(sys.argv[1:]))
