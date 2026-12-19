"""Comando `avaliar-cenarios` contra uma API falsa (specs/002-rag-cenario-avaliacao, US2).

Contrato: specs/002-rag-cenario-avaliacao/contracts/cli-avaliar-cenarios.md e resultado.schema.md.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import httpx
import pytest

from app.core.generation import analysis_generation, chat_generation
from app.evaluation.cli import run

ACHADO_SECRETO = "TEXTO-DO-ACHADO-QUE-NAO-PODE-IR-PARA-O-TERMINAL"


class FakeApi:
    modelo_da_api = "modelo-da-api"

    """API mínima em memória que segue o fluxo da research D1."""

    GERADAS = [f"gerada-{i}" for i in range(1, 9)]

    def __init__(
        self,
        *,
        report_status: str = "COMPLETED",
        client_exists: bool = True,
        analyze_falha_na: int | None = None,
        publish_status: int = 200,
        result_nulo: bool = False,
        timeouts_no_status: int = 0,
    ) -> None:
        self.timeouts_no_status = timeouts_no_status
        self.publish_status = publish_status
        self.result_nulo = result_nulo
        self.report_status = report_status
        self.client_exists = client_exists
        self.analyze_falha_na = analyze_falha_na
        self.analyzes = 0
        self.calls: list[str] = []
        self.golden_posted = 0
        self.analyzed_files: list[str] = []
        # Simula a regeneração do golden no publish: fica PENDING por um poll e então cria 8 perguntas.
        self.golden_status = "IDLE"
        self.polls_pendentes = 0
        self.ativas: list[str] = []
        self.apagadas: list[str] = []
        self.ativas_no_run: list[str] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        self.calls.append(f"{request.method} {path}")
        if path.startswith("/clients/by-slug/"):
            if not self.client_exists:
                return httpx.Response(404, json={"detail": "Client not found"})
            return httpx.Response(200, json={"slug": "tcc"})
        assert request.headers.get("X-Client-Slug") == "tcc"
        if request.method == "POST" and path == "/knowledge-bases":
            return httpx.Response(201, json={"id": "kb-1", "name": json.loads(request.content)["name"]})
        if request.method == "POST" and path == "/lgpd-compliance/analyze":
            self.analyzes += 1
            if self.analyze_falha_na == self.analyzes:
                return httpx.Response(500, json={"detail": "Internal Server Error"})
            body = request.content.decode("latin-1")
            self.analyzed_files += [n for n in ("termo_compromisso.pdf", "termo_compromisso.docx") if n in body]
            return httpx.Response(202, json={"report_id": "r-1", "processing_status": "PENDING"})
        if path == "/lgpd-compliance/report/r-1/status":
            if self.timeouts_no_status:
                self.timeouts_no_status -= 1
                raise httpx.ReadTimeout("lento", request=request)
            return httpx.Response(200, json=self._report())
        if path == "/knowledge-bases/kb-1/publish":
            if self.publish_status != 200:
                return httpx.Response(self.publish_status, json={"detail": "Knowledge base has no pending changes"})
            self.golden_status, self.polls_pendentes = "PENDING", 1
            return httpx.Response(200, json={"id": "kb-1", "golden_dataset_status": "PENDING"})
        if request.method == "GET" and path == "/knowledge-bases":
            if self.golden_status == "PENDING":
                if self.polls_pendentes == 0:
                    self.golden_status = "COMPLETED"
                    self.ativas += self.GERADAS
                self.polls_pendentes -= 1
            return httpx.Response(200, json={"bases": [{"id": "kb-1", "golden_dataset_status": self.golden_status}]})
        if request.method == "GET" and path == "/knowledge-bases/kb-1/golden-questions":
            return httpx.Response(200, json={"questions": [{"id": q} for q in self.ativas]})
        if request.method == "DELETE" and path.startswith("/knowledge-bases/kb-1/golden-questions/"):
            question_id = path.rsplit("/", 1)[1]
            self.ativas.remove(question_id)
            self.apagadas.append(question_id)
            return httpx.Response(204)
        if request.method == "POST" and path == "/knowledge-bases/kb-1/golden-questions":
            self.golden_posted += 1
            self.ativas.append(f"g-{self.golden_posted}")
            return httpx.Response(201, json={"id": f"g-{self.golden_posted}"})
        if request.method == "POST" and path == "/knowledge-bases/kb-1/evaluations/runs":
            self.ativas_no_run = list(self.ativas)
            return httpx.Response(202, json={"id": "run-1", "status": "PENDING"})
        if path == "/knowledge-bases/kb-1/evaluations/runs/run-1":
            return httpx.Response(200, json=self._run())
        return httpx.Response(500, json={"detail": f"rota inesperada {request.method} {path}"})

    def _report(self) -> dict:
        if self.report_status == "FAILED":
            return {
                "report_id": "r-1",
                "processing_status": "FAILED",
                "error_message": "LLM fora do ar",
                "result": None,
            }
        if self.result_nulo:
            return {"report_id": "r-1", "processing_status": "COMPLETED", "error_message": None, "result": None}
        result = {
            "overall_status": "nao_conforme",
            "summary": "resumo",
            "points_correct": [],
            "points_outside_law": [
                f"{ACHADO_SECRETO}: a trilha de auditoria não registra leitura de dados sensíveis (Art. 46)."
            ],
            "applicable_articles": [{"article": "Art. 46", "description": "segurança"}],
            "risks": [],
            "recommendations": [],
            "report_id": "r-1",
        }
        return {
            "report_id": "r-1", "processing_status": "COMPLETED", "error_message": None, "result": result,
            "model_name": self.modelo_da_api,
        }  # fmt: skip

    @staticmethod
    def _run() -> dict:
        return {
            "id": "run-1",
            "status": "COMPLETED",
            "judge_model": "qwen2.5:7b-instruct",
            "embedding_model": "bge-m3",
            "avg_faithfulness": 0.7,
            "avg_answer_relevancy": 0.8,
            "avg_context_precision": None,
            "avg_context_recall": 0.5,
        }


def _run_cli(api: FakeApi, tmp_path: Path, *extra: str) -> tuple[int, str, list[Path]]:
    out = io.StringIO()
    code = run(
        ["--client-slug", "tcc", "--saida", str(tmp_path), "--poll-segundos", "0", *extra],
        transport=httpx.MockTransport(api),
        out=out,
        commit="abc1234",
    )
    return code, out.getvalue(), sorted(tmp_path.glob("*.json"))


def test_fluxo_completo_de_um_cenario(tmp_path: Path) -> None:
    api = FakeApi()
    code, _, arquivos = _run_cli(api, tmp_path, "--cenarios", "saudeconecta_v2")

    assert code == 0
    assert api.calls[:5] == [
        "GET /clients/by-slug/tcc",
        "POST /knowledge-bases",
        "POST /lgpd-compliance/analyze",
        "GET /lgpd-compliance/report/r-1/status",
        "POST /knowledge-bases/kb-1/publish",
    ]
    assert api.golden_posted == 16
    # As perguntas geradas pelo publish são apagadas antes da avaliação: o RAGAS mede só o golden do cenário.
    assert sorted(api.apagadas) == sorted(FakeApi.GERADAS)
    assert api.ativas_no_run == [f"g-{i}" for i in range(1, 17)]
    assert api.calls[-2:] == [
        "POST /knowledge-bases/kb-1/evaluations/runs",
        "GET /knowledge-bases/kb-1/evaluations/runs/run-1",
    ]
    assert api.analyzed_files == ["termo_compromisso.pdf"]

    resultado = json.loads(arquivos[0].read_text(encoding="utf-8"))
    cenario = resultado["cenarios"][0]
    assert resultado["commit"] == "abc1234"
    assert cenario["status"] == "ok"
    assert "V09" in cenario["encontrados"]
    assert cenario["recall"] == pytest.approx(1 / 13)
    assert cenario["ragas"] == {
        "faithfulness": 0.7,
        "answer_relevancy": 0.8,
        "context_precision": None,
        "context_recall": 0.5,
    }


def test_controle_usa_docx_e_conta_falsos_positivos(tmp_path: Path) -> None:
    api = FakeApi()
    code, _, arquivos = _run_cli(api, tmp_path, "--cenarios", "controle_conforme", "--sem-ragas")

    cenario = json.loads(arquivos[0].read_text(encoding="utf-8"))["cenarios"][0]
    assert code == 0
    assert api.analyzed_files == ["termo_compromisso.docx"]
    assert cenario["falsos_positivos"] == 1
    assert cenario["recall"] is None
    assert cenario["ragas"] is None
    assert "POST /knowledge-bases/kb-1/publish" not in api.calls


def test_analise_falha_marca_cenario_falhou_sem_metricas(tmp_path: Path) -> None:
    code, _, arquivos = _run_cli(FakeApi(report_status="FAILED"), tmp_path, "--cenarios", "saudeconecta_v2")

    cenario = json.loads(arquivos[0].read_text(encoding="utf-8"))["cenarios"][0]
    assert code == 1
    assert cenario["status"] == "falhou"
    assert cenario["erro"] == "LLM fora do ar"
    assert cenario["recall"] is None
    assert cenario["encontrados"] == []


def test_cliente_inexistente_retorna_codigo_2_sem_gravar(tmp_path: Path) -> None:
    code, saida, arquivos = _run_cli(FakeApi(client_exists=False), tmp_path)

    assert code == 2
    assert "tcc" in saida
    assert arquivos == []


def test_config_registrada_sem_valores_inventados(tmp_path: Path) -> None:
    _, _, arquivos = _run_cli(FakeApi(), tmp_path, "--cenarios", "saudeconecta_v2")

    config = json.loads(arquivos[0].read_text(encoding="utf-8"))["config"]
    assert config["judge_model"] == "qwen2.5:7b-instruct"
    assert config["embedding_model"] == "bge-m3"
    assert set(config) >= {
        "llm_model",
        "analysis_model",
        "chat_model",
        "top_k",
        "similarity_threshold",
        "candidates_per_part",
        "rerank_enabled",
    }
    assert "hybrid_weight_bm25" not in config and "hybrid_weight_vector" not in config  # obsoletas (004, FR-010)


def test_modelo_da_analise_vem_da_api_e_divergencia_e_avisada(tmp_path: Path) -> None:
    """Quem gera é a API, que pode ter outro ambiente: o modelo local não pode ser gravado como se fosse o dela."""
    _, saida, arquivos = _run_cli(FakeApi(), tmp_path, "--cenarios", "saudeconecta_v2")

    config = json.loads(arquivos[0].read_text(encoding="utf-8"))["config"]
    assert config["analysis_model"] == "modelo-da-api"
    assert config["chat_model"] is None
    assert "modelo-da-api" in saida and "CHAT_MODEL" in saida


def test_mesmo_modelo_na_api_mantem_o_do_chat(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(FakeApi, "modelo_da_api", analysis_generation().model)
    _, saida, arquivos = _run_cli(FakeApi(), tmp_path, "--cenarios", "saudeconecta_v2")

    config = json.loads(arquivos[0].read_text(encoding="utf-8"))["config"]
    assert config["chat_model"] == chat_generation().model
    assert "CHAT_MODEL" not in saida


def test_terminal_nao_mostra_texto_dos_achados(tmp_path: Path) -> None:
    _, saida, arquivos = _run_cli(FakeApi(), tmp_path, "--cenarios", "saudeconecta_v2")

    assert ACHADO_SECRETO not in saida
    assert "saudeconecta_v2" in saida
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{6}-abc1234\.json", arquivos[0].name)


def test_duas_execucoes_nao_sobrescrevem_resultado(tmp_path: Path) -> None:
    _run_cli(FakeApi(), tmp_path, "--cenarios", "controle_conforme", "--sem-ragas")
    _, _, arquivos = _run_cli(FakeApi(), tmp_path, "--cenarios", "controle_conforme", "--sem-ragas")

    assert len(arquivos) == 2


def test_erro_http_num_cenario_nao_perde_os_outros(tmp_path: Path) -> None:
    code, _, arquivos = _run_cli(
        FakeApi(analyze_falha_na=2), tmp_path, "--cenarios", "saudeconecta_v2,controle_conforme", "--sem-ragas"
    )

    cenarios = {c["cenario"]: c for c in json.loads(arquivos[0].read_text(encoding="utf-8"))["cenarios"]}
    assert code == 1
    assert cenarios["saudeconecta_v2"]["status"] == "ok"
    assert cenarios["controle_conforme"]["status"] == "falhou"
    assert "HTTP 500" in cenarios["controle_conforme"]["erro"]


def test_cenario_desconhecido_retorna_codigo_2_sem_traceback(tmp_path: Path) -> None:
    api = FakeApi()
    code, saida, arquivos = _run_cli(api, tmp_path, "--cenarios", "saudeconecta")

    assert code == 2
    assert "saudeconecta" in saida
    assert arquivos == []
    assert api.calls == []


def test_falha_no_ragas_mantem_metricas_do_gabarito(tmp_path: Path) -> None:
    code, _, arquivos = _run_cli(FakeApi(publish_status=409), tmp_path, "--cenarios", "saudeconecta_v2")

    cenario = json.loads(arquivos[0].read_text(encoding="utf-8"))["cenarios"][0]
    assert code == 1
    assert cenario["status"] == "falhou"
    assert "HTTP 409" in cenario["erro"]
    assert cenario["recall"] == pytest.approx(1 / 13)
    assert "V09" in cenario["encontrados"]
    assert cenario["ragas"] is None


def test_resposta_inesperada_da_api_nao_derruba_o_comando(tmp_path: Path) -> None:
    code, _, arquivos = _run_cli(
        FakeApi(result_nulo=True), tmp_path, "--cenarios", "saudeconecta_v2,controle_conforme", "--sem-ragas"
    )

    cenarios = json.loads(arquivos[0].read_text(encoding="utf-8"))["cenarios"]
    assert code == 1
    assert [c["status"] for c in cenarios] == ["falhou", "falhou"]
    assert all(c["erro"] for c in cenarios)


def test_timeout_transitorio_no_polling_e_tolerado(tmp_path: Path) -> None:
    code, _, arquivos = _run_cli(
        FakeApi(timeouts_no_status=2), tmp_path, "--cenarios", "controle_conforme", "--sem-ragas"
    )

    assert code == 0
    assert json.loads(arquivos[0].read_text(encoding="utf-8"))["cenarios"][0]["status"] == "ok"
