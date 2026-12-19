"""Modelo e parâmetros de geração por tarefa (specs/005-rag-modelo-llm, FR-001 a FR-004)."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from app.core import generation
from app.core.config import Settings
from app.core.generation import GenerationConfig
from app.services import answer_generation, document_processing, golden_dataset_service
from app.services.document_processing import OllamaModelError, call_ollama_json
from app.services.lgpd_retrieval import AnswerTruncated

VARIAVEIS = ("LLM_MODEL", "ANALYSIS_MODEL", "CHAT_MODEL", "GOLDEN_MODEL", "RAGAS_JUDGE_MODEL", "ANALYSIS_THINK")


@pytest.fixture
def ambiente(monkeypatch: pytest.MonkeyPatch):
    for nome in VARIAVEIS:
        monkeypatch.delenv(nome, raising=False)

    def aplicar(**variaveis: str) -> None:
        for nome, valor in variaveis.items():
            monkeypatch.setenv(nome, valor)
        monkeypatch.setattr(generation, "settings", Settings(_env_file=None))

    return aplicar


def test_cada_tarefa_usa_o_seu_modelo(ambiente) -> None:
    ambiente(LLM_MODEL="base", ANALYSIS_MODEL="a", CHAT_MODEL="c", GOLDEN_MODEL="g", RAGAS_JUDGE_MODEL="j")

    assert generation.analysis_generation().model == "a"
    assert generation.chat_generation().model == "c"
    assert generation.golden_generation().model == "g"
    assert generation.judge_model() == "j"


def test_variavel_vazia_usa_llm_model(ambiente) -> None:
    ambiente(LLM_MODEL="base", ANALYSIS_MODEL="", CHAT_MODEL=" ", GOLDEN_MODEL="", RAGAS_JUDGE_MODEL="")

    assert generation.analysis_generation().model == "base"
    assert generation.chat_generation().model == "base"
    assert generation.golden_generation().model == "base"
    assert generation.judge_model() == "base"


def test_golden_e_juiz_usam_llm_model_por_padrao(ambiente) -> None:
    ambiente(LLM_MODEL="base")

    assert generation.golden_generation().model == "base"
    assert generation.judge_model() == "base"


def test_modelos_padrao_sao_os_vencedores_do_comparativo(ambiente) -> None:
    """Ver docs/avaliacao/baseline.md, feature 005. O LLM_MODEL não muda a análise nem o chat."""
    ambiente(LLM_MODEL="base")

    analise = generation.analysis_generation()
    assert (analise.model, analise.think) == ("qwen3.5:9b", False)
    assert generation.chat_generation().model == "qwen3.5:9b"


def test_parametros_padrao(ambiente) -> None:
    ambiente()

    analise, chat, golden = (
        generation.analysis_generation(),
        generation.chat_generation(),
        generation.golden_generation(),
    )
    assert (analise.temperature, chat.temperature, golden.temperature) == (0.2, 0.2, 0.2)
    assert (analise.num_ctx, chat.num_ctx, golden.num_ctx) == (16384, 8192, 16384)
    assert chat.think is False and golden.think is False


def test_parametros_configuraveis_por_tarefa(ambiente) -> None:
    ambiente(
        ANALYSIS_NUM_CTX="12000", ANALYSIS_TEMPERATURE="0.1", CHAT_NUM_CTX="4096", CHAT_TEMPERATURE="0.5",
        GOLDEN_NUM_CTX="6000", GOLDEN_TEMPERATURE="0.9",
    )  # fmt: skip

    assert (generation.analysis_generation().num_ctx, generation.analysis_generation().temperature) == (12000, 0.1)
    assert (generation.chat_generation().num_ctx, generation.chat_generation().temperature) == (4096, 0.5)
    assert (generation.golden_generation().num_ctx, generation.golden_generation().temperature) == (6000, 0.9)


@pytest.mark.parametrize(("think", "limite"), [("false", 3072), ("true", 6144)])
def test_raciocinio_da_analise_muda_o_limite_da_resposta(ambiente, think: str, limite: int) -> None:
    ambiente(ANALYSIS_THINK=think)

    config = generation.analysis_generation()

    assert config.think is (think == "true")
    assert config.num_predict == limite


def test_payload_leva_todos_os_parametros() -> None:
    config = GenerationConfig(model="m", num_ctx=100, temperature=0.2, num_predict=10, think=True)

    assert config.payload("p", schema={"type": "object"}) == {
        "model": "m",
        "prompt": "p",
        "stream": False,
        "think": True,
        "format": {"type": "object"},
        "options": {"num_ctx": 100, "temperature": 0.2, "num_predict": 10},
    }
    sem_opcionais = GenerationConfig(model="m", num_ctx=100, temperature=0.2).payload("p", stream=True)
    assert "format" not in sem_opcionais and "num_predict" not in sem_opcionais["options"]
    assert sem_opcionais["think"] is False and sem_opcionais["stream"] is True


class _Resp:
    def __init__(self, corpo: dict) -> None:
        self.corpo = corpo

    def read(self) -> bytes:
        return json.dumps(self.corpo).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


@pytest.fixture
def enviados(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    lista: list[dict] = []

    def fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        lista.append(json.loads(request.data))
        return _Resp({"response": "resposta", "done_reason": "stop"})

    monkeypatch.setattr(document_processing.urllib_request, "urlopen", fake_urlopen)
    return lista


def test_chat_envia_a_configuracao_do_chat(ambiente, enviados: list[dict]) -> None:
    ambiente(LLM_MODEL="base", CHAT_MODEL="modelo-chat")

    assert answer_generation.generate_report_answer("q", [{"content": "trecho"}]) == "resposta"

    assert enviados[0]["model"] == "modelo-chat"
    assert enviados[0]["truncate"] is False
    assert enviados[0]["options"] == {"num_ctx": 8192, "temperature": 0.2}
    assert enviados[0]["think"] is False


def test_chat_sem_streaming_rejeita_resposta_cortada(monkeypatch: pytest.MonkeyPatch) -> None:
    corpo = {"response": "pela metade", "done_reason": "length"}
    monkeypatch.setattr(document_processing.urllib_request, "urlopen", lambda request, timeout: _Resp(corpo))

    with pytest.raises(AnswerTruncated):
        answer_generation.generate_report_answer("q", [{"content": "trecho"}])


def test_golden_envia_a_configuracao_do_golden(ambiente, enviados: list[dict], monkeypatch: pytest.MonkeyPatch) -> None:
    ambiente(LLM_MODEL="base", GOLDEN_MODEL="modelo-golden")
    monkeypatch.setattr(golden_dataset_service, "_load_published_report_context", lambda db, knowledge_base_id: "ctx")

    with pytest.raises(ValueError):  # "resposta" não é JSON; aqui só importa o envio
        golden_dataset_service.generate_golden_dataset(object(), knowledge_base_id=None, num_questions=2)

    assert enviados[0]["model"] == "modelo-golden"
    assert enviados[0]["options"] == {"num_ctx": 16384, "temperature": 0.2}


@pytest.mark.parametrize(
    ("codigo", "corpo", "mensagem"),
    [
        (404, b'{"error":"model \'x:1b\' not found"}', "x:1b.*não está instalado"),
        (400, b'{"error":"\\"x:1b\\" does not support thinking"}', "x:1b.*não tem modo de raciocínio"),
    ],
)
def test_modelo_indisponivel_tem_mensagem_clara(
    monkeypatch: pytest.MonkeyPatch, codigo: int, corpo: bytes, mensagem: str
) -> None:
    def fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        raise urllib.error.HTTPError(request.full_url, codigo, "erro", {}, io.BytesIO(corpo))

    monkeypatch.setattr(document_processing.urllib_request, "urlopen", fake_urlopen)

    with pytest.raises(OllamaModelError, match=mensagem):
        call_ollama_json("/api/generate", {"model": "x:1b", "prompt": "p"}, strict_context=True)
