"""Orçamento de contexto e falhas explícitas da análise (specs/003-rag-ingestao-lgpd, FR-004, SC-001, research D6)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.generation import GenerationConfig
from app.schemas.llm_output import AnalysisOutput
from app.services import lgpd_compliance_service, lgpd_retrieval
from app.services.lgpd_retrieval import (
    AnswerTruncated,
    ContextOverflow,
    LawNotIngested,
    PromptTruncated,
    RetrievedProvision,
    check_generation,
    estimate_tokens,
    fit_to_budget,
    format_legal_context,
)


def _hit(i: int, size: int) -> RetrievedProvision:
    return RetrievedProvision(f"Art. {i}", i, str(i), i, "x" * size, 1.0 - i / 100)


def test_estimativa_conservadora() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abc") == 1
    assert estimate_tokens("abcd") == 2


def test_trechos_entram_ate_o_orcamento() -> None:
    hits = [_hit(i, 300) for i in range(1, 11)]  # cada linha "[Art. i] xxx..." ≈ 104 tokens

    escolhidos = fit_to_budget(hits, budget_tokens=350, max_items=60)

    assert [h.reference for h in escolhidos] == ["Art. 1", "Art. 2", "Art. 3"]
    assert estimate_tokens(format_legal_context(escolhidos)) <= 350


def test_trechos_respeitam_o_teto() -> None:
    hits = [_hit(i, 10) for i in range(1, 100)]

    assert len(fit_to_budget(hits, budget_tokens=100_000, max_items=60)) == 60


def test_contexto_formatado_com_referencias() -> None:
    contexto = format_legal_context([RetrievedProvision("Art. 7º, V", 7, "7", 1, "Art. 7º caput\nV - contrato", 0.9)])
    assert contexto == "[Art. 7º, V]\nArt. 7º caput\nV - contrato"


def test_schema_e_termo_acima_do_contexto_falham_com_estimativa(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lgpd_retrieval, "count_ingested", lambda session: 10)
    gigante = "x" * (settings.llm_num_ctx * 3)

    with pytest.raises(ContextOverflow, match=rf"estimado \d+ de {settings.llm_num_ctx} tokens"):
        lgpd_retrieval.build_legal_context(object(), schema_sql=gigante, terms_text="termo", fixed_prompt="p")


def test_lei_nao_ingerida_falha_antes_de_chamar_o_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lgpd_retrieval, "count_ingested", lambda session: 0)
    monkeypatch.setattr(lgpd_retrieval, "request_embeddings_batch", lambda texts: pytest.fail("não deveria embedar"))

    with pytest.raises(LawNotIngested, match="ingerir-lgpd"):
        lgpd_retrieval.build_legal_context(
            object(), schema_sql="CREATE TABLE a (b int);", terms_text="t", fixed_prompt="p"
        )


def test_conferencia_exata_pos_geracao() -> None:
    check_generation({"prompt_eval_count": settings.llm_num_ctx - 300, "eval_count": 300, "done_reason": "stop"})
    check_generation({})  # sem contagens: nada a conferir

    # Ollama deslocou o contexto durante a geração (medido: 16155 + 249 > 16384, done_reason "stop").
    with pytest.raises(PromptTruncated, match="excedido durante a geração") as exc:
        check_generation({"prompt_eval_count": settings.llm_num_ctx - 229, "eval_count": 249, "done_reason": "stop"})
    assert exc.value.prompt_tokens == settings.llm_num_ctx - 229

    with pytest.raises(AnswerTruncated, match="limite"):
        check_generation({"prompt_eval_count": 1000, "eval_count": 2048, "done_reason": "length"})


@pytest.mark.parametrize(
    "erro",
    [
        LawNotIngested("lei não ingerida: rode ingerir-lgpd"),
        ContextOverflow("excede o contexto"),
        PromptTruncated("prompt truncado"),
    ],
)
def test_falhas_viram_failed_sem_relatorio_parcial(monkeypatch: pytest.MonkeyPatch, erro: Exception) -> None:
    registros: dict[str, object] = {}

    class _Db:
        def close(self) -> None: ...

        def rollback(self) -> None: ...

    class _Engine:
        def dispose(self) -> None: ...

    monkeypatch.setattr(lgpd_compliance_service, "create_engine", lambda *a, **k: _Engine())
    monkeypatch.setattr(lgpd_compliance_service, "sessionmaker", lambda **k: _Db)

    def falha(*args, **kwargs):
        raise erro

    monkeypatch.setattr(lgpd_compliance_service, "build_legal_context", falha)
    monkeypatch.setattr(lgpd_compliance_service, "check_generation", falha)
    monkeypatch.setattr(lgpd_compliance_service, "ingested_index", lambda db: {})
    monkeypatch.setattr(lgpd_compliance_service, "call_ollama_json", lambda *a, **k: {"response": "{}"})
    monkeypatch.setattr(
        lgpd_compliance_service,
        "mark_report_failed",
        lambda db, legal_document_id, error_message: registros.update(erro=error_message),
    )
    monkeypatch.setattr(
        lgpd_compliance_service, "_finalize_completed_report", lambda *a, **k: pytest.fail("não deveria concluir")
    )

    lgpd_compliance_service.run_lgpd_compliance_analysis(
        "postgresql://fake", legal_document_id=uuid4(), schema_sql="s", terms_text="t", knowledge_base_id=uuid4()
    )

    assert registros["erro"] == str(erro)


def test_orcamento_usa_o_contexto_da_configuracao_da_analise() -> None:
    """specs/005-rag-modelo-llm, FR-003."""
    config = GenerationConfig(model="m", num_ctx=1000, temperature=0.2, num_predict=200)

    lgpd_retrieval.check_prompt_fits("x" * 2000, config=config)
    with pytest.raises(ContextOverflow, match="de 1000 tokens"):
        lgpd_retrieval.check_prompt_fits("x" * 2700, config=config)
    with pytest.raises(PromptTruncated, match="> 1000"):
        check_generation({"prompt_eval_count": 900, "eval_count": 150}, config)
    with pytest.raises(AnswerTruncated, match="limite de 200 tokens"):
        check_generation({"prompt_eval_count": 10, "eval_count": 200, "done_reason": "length"}, config)


def test_raciocinio_nao_vai_para_log_nem_relatorio(analise, monkeypatch, caplog) -> None:
    """specs/005-rag-modelo-llm, FR-004."""
    import logging

    relatorios: list[object] = []
    monkeypatch.setattr(
        lgpd_compliance_service, "call_ollama_json", lambda *a, **k: {**RESPOSTA_OK, "thinking": "raciocinio-secreto"}
    )
    monkeypatch.setattr(
        lgpd_compliance_service, "_finalize_completed_report", lambda db, report, **k: relatorios.append(report)
    )
    with caplog.at_level(logging.DEBUG):
        _rodar()

    assert len(relatorios) == 1
    assert "raciocinio-secreto" not in caplog.text + relatorios[0].model_dump_json()


def test_prompt_final_conferido_antes_da_chamada() -> None:
    lgpd_retrieval.check_prompt_fits("x" * 300)
    with pytest.raises(ContextOverflow, match="estimado"):
        lgpd_retrieval.check_prompt_fits("x" * (settings.llm_num_ctx * 3))


def test_transacao_encerrada_antes_da_geracao(monkeypatch: pytest.MonkeyPatch) -> None:
    eventos: list[str] = []

    class _Db:
        def close(self) -> None: ...

        def rollback(self) -> None:
            eventos.append("rollback")

    class _Engine:
        def dispose(self) -> None: ...

    monkeypatch.setattr(lgpd_compliance_service, "create_engine", lambda *a, **k: _Engine())
    monkeypatch.setattr(lgpd_compliance_service, "sessionmaker", lambda **k: _Db)
    monkeypatch.setattr(lgpd_compliance_service, "build_legal_context", lambda *a, **k: ("[Art. 7º, I]\nx", []))
    monkeypatch.setattr(lgpd_compliance_service, "ingested_index", lambda db: eventos.append("labels") or {"7": {"I"}})

    def fake_ollama(path, payload, **kwargs):
        eventos.append("ollama")
        return {"response": "{}"}

    monkeypatch.setattr(lgpd_compliance_service, "call_ollama_json", fake_ollama)
    monkeypatch.setattr(lgpd_compliance_service, "mark_report_failed", lambda *a, **k: None)

    lgpd_compliance_service.run_lgpd_compliance_analysis(
        "postgresql://fake", legal_document_id=uuid4(), schema_sql="s", terms_text="t", knowledge_base_id=uuid4()
    )

    assert eventos[:3] == ["labels", "rollback", "ollama"]


# --- contagem exata do modelo e nova tentativa ---------------------------------------------------------


class _Db:
    def close(self) -> None: ...

    def rollback(self) -> None: ...


class _Engine:
    def dispose(self) -> None: ...


@pytest.fixture
def analise(monkeypatch: pytest.MonkeyPatch):
    """Análise com banco e recuperação simulados; registra razões usadas, chamadas e o desfecho."""
    estado: dict[str, list] = {"razoes": [], "chamadas": [], "falha": [], "concluido": []}

    def fake_context(db, *, schema_sql, terms_text, fixed_prompt, chars_per_token, config):
        estado["razoes"].append(chars_per_token)
        return "[Art. 7º, I]\n" + "x" * 300, []

    monkeypatch.setattr(lgpd_compliance_service, "create_engine", lambda *a, **k: _Engine())
    monkeypatch.setattr(lgpd_compliance_service, "sessionmaker", lambda **k: _Db)
    monkeypatch.setattr(lgpd_compliance_service, "build_legal_context", fake_context)
    monkeypatch.setattr(lgpd_compliance_service, "ingested_index", lambda db: {"7": {"I"}})
    monkeypatch.setattr(
        lgpd_compliance_service,
        "mark_report_failed",
        lambda db, legal_document_id, error_message: estado["falha"].append(error_message),
    )
    monkeypatch.setattr(
        lgpd_compliance_service, "_finalize_completed_report", lambda *a, **k: estado["concluido"].append(True)
    )
    return estado


RESPOSTA_OK = {
    "response": '{"overall_status": "PARTIAL", "summary": "s", "points_correct": [], "points_outside_law": [], '
    '"applicable_articles": [], "risks": [], "recommendations": []}',
    "prompt_eval_count": 5000,
    "eval_count": 500,
    "done_reason": "stop",
}


def _rodar() -> None:
    lgpd_compliance_service.run_lgpd_compliance_analysis(
        "postgresql://fake", legal_document_id=uuid4(), schema_sql="s", terms_text="t", knowledge_base_id=uuid4()
    )


def test_geracao_envia_teto_de_resposta_e_sem_truncar(analise, monkeypatch: pytest.MonkeyPatch) -> None:
    enviados: list[dict] = []

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self.body = body

        def read(self) -> bytes:
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

    import json

    from app.services import document_processing

    def fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        enviados.append(json.loads(request.data))
        return _Resp(json.dumps(RESPOSTA_OK).encode())

    monkeypatch.setattr(document_processing.urllib_request, "urlopen", fake_urlopen)

    _rodar()

    assert analise["concluido"] == [True]
    assert enviados[0]["truncate"] is False
    assert enviados[0]["options"]["num_predict"] == settings.llm_answer_reserve_tokens
    assert enviados[0]["format"] == AnalysisOutput.model_json_schema()
    assert enviados[0]["options"]["temperature"] == settings.analysis_temperature
    assert enviados[0]["options"]["num_ctx"] == settings.analysis_num_ctx


def test_recusa_do_modelo_vira_erro_com_contagem_exata(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import urllib.error

    from app.services import document_processing
    from app.services.document_processing import ContextLimitExceeded, call_ollama_json

    def fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        corpo = (
            b'{"error":"request (90005 tokens) exceeds the available context size (16384 tokens), try increasing it"}'
        )
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(corpo))

    monkeypatch.setattr(document_processing.urllib_request, "urlopen", fake_urlopen)

    with pytest.raises(ContextLimitExceeded, match="90005 de 16384") as exc:
        call_ollama_json("/api/generate", {"model": "m", "prompt": "p"})
    assert (exc.value.requested_tokens, exc.value.context_tokens) == (90005, 16384)


def test_estimativa_baixa_refaz_com_a_razao_real(analise, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.document_processing import ContextLimitExceeded

    def fake_ollama(path, payload, **kwargs):
        analise["chamadas"].append(len(payload["prompt"]))
        if len(analise["chamadas"]) == 1:  # modelo conta 2 caracteres/token, não 3
            raise ContextLimitExceeded(len(payload["prompt"]) // 2, settings.llm_num_ctx)
        return RESPOSTA_OK

    monkeypatch.setattr(lgpd_compliance_service, "call_ollama_json", fake_ollama)

    _rodar()

    assert analise["concluido"] == [True] and analise["falha"] == []
    primeira, segunda = analise["razoes"]
    assert primeira == lgpd_retrieval.DEFAULT_CHARS_PER_TOKEN
    assert segunda == pytest.approx(analise["chamadas"][0] / (analise["chamadas"][0] // 2) * 0.95)


def test_segunda_recusa_falha_com_a_contagem_do_modelo(analise, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.document_processing import ContextLimitExceeded

    def fake_ollama(path, payload, **kwargs):
        raise ContextLimitExceeded(len(payload["prompt"]) // 2, settings.llm_num_ctx)

    monkeypatch.setattr(lgpd_compliance_service, "call_ollama_json", fake_ollama)

    _rodar()

    assert analise["concluido"] == []
    assert len(analise["falha"]) == 1
    assert analise["falha"][0].endswith(f"de {settings.llm_num_ctx} tokens, contagem do modelo)")
    assert len(analise["razoes"]) == 2


def test_resposta_no_teto_falha(analise, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        lgpd_compliance_service,
        "call_ollama_json",
        lambda path, payload, **kwargs: {**RESPOSTA_OK, "eval_count": 2048, "done_reason": "length"},
    )

    _rodar()

    assert analise["concluido"] == [] and "limite de" in analise["falha"][0]


def test_truncate_false_so_com_strict_context(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from app.services import document_processing
    from app.services.document_processing import call_ollama_json

    enviados: list[dict] = []

    class _Resp:
        def read(self) -> bytes:
            return b'{"response": "ok"}'

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

    def fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        enviados.append(json.loads(request.data))
        return _Resp()

    monkeypatch.setattr(document_processing.urllib_request, "urlopen", fake_urlopen)

    call_ollama_json("/api/generate", {"model": "m", "prompt": "chat"})
    call_ollama_json("/api/generate", {"model": "m", "prompt": "análise"}, strict_context=True)

    assert "truncate" not in enviados[0]  # golden: comportamento anterior
    assert enviados[1]["truncate"] is False
    assert enviados[0]["options"]["num_ctx"] == enviados[1]["options"]["num_ctx"] == settings.llm_num_ctx


@pytest.mark.parametrize(
    ("strict", "esperado"),
    [(True, "ContextLimitExceeded"), (False, "RuntimeError")],
)
def test_recusa_com_outra_redacao(monkeypatch: pytest.MonkeyPatch, strict: bool, esperado: str) -> None:
    import io
    import urllib.error

    from app.services import document_processing
    from app.services.document_processing import ContextLimitExceeded, call_ollama_json

    def fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        corpo = b'{"error":"input length exceeds the context length"}'
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(corpo))

    monkeypatch.setattr(document_processing.urllib_request, "urlopen", fake_urlopen)

    with pytest.raises(Exception) as exc:
        call_ollama_json("/api/generate", {"model": "m", "prompt": "p"}, strict_context=strict)

    assert type(exc.value).__name__ == esperado
    if isinstance(exc.value, ContextLimitExceeded):
        assert exc.value.requested_tokens is None and "excede o contexto" in str(exc.value)


def test_logs_da_analise_nao_tem_conteudo_do_cliente(analise, monkeypatch, caplog) -> None:
    """FR-012: só contagens nos logs — nada do schema, do termo nem do relatório."""
    import logging

    segredo_schema, segredo_termo, segredo_relatorio = "tabela_paciente_xyz", "Cláusula sigilosa 42", "achado_sigiloso"
    resposta = {
        **RESPOSTA_OK,
        "response": RESPOSTA_OK["response"].replace('"summary": "s"', f'"summary": "{segredo_relatorio}"'),
    }
    monkeypatch.setattr(lgpd_compliance_service, "call_ollama_json", lambda path, payload, **kwargs: resposta)

    with caplog.at_level(logging.DEBUG):
        lgpd_compliance_service.run_lgpd_compliance_analysis(
            "postgresql://fake",
            legal_document_id=uuid4(),
            schema_sql=f"CREATE TABLE {segredo_schema} (id int);",
            terms_text=segredo_termo,
            knowledge_base_id=uuid4(),
        )

    assert analise["concluido"] == [True]
    assert "Geração da análise" in caplog.text
    for segredo in (segredo_schema, segredo_termo, segredo_relatorio):
        assert segredo not in caplog.text


def test_texto_longo_demais_para_o_embedding_tem_erro_proprio(monkeypatch: pytest.MonkeyPatch) -> None:
    """Corpo e status reais do Ollama 0.40: a pergunta do chat passa primeiro pelo modelo de embeddings."""
    import io
    import urllib.error

    from app.services import document_processing
    from app.services.document_processing import ContextLimitExceeded, request_embedding

    def fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        corpo = b'{"error":"the input length exceeds the context length"}'
        raise urllib.error.HTTPError(request.full_url, 500, "Internal Server Error", {}, io.BytesIO(corpo))

    monkeypatch.setattr(document_processing.urllib_request, "urlopen", fake_urlopen)

    with pytest.raises(ContextLimitExceeded, match="modelo de embeddings"):
        request_embedding("pergunta")
