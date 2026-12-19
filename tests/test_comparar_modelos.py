"""Comparativo de modelos: regras de escolha, retomada e privacidade (specs/005-rag-modelo-llm, FR-013 a FR-016)."""

from __future__ import annotations

import json
import re
import urllib.error
from pathlib import Path

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app.evaluation import comparar_modelos as cm
from app.evaluation.scenario import SCENARIOS_DIR, list_scenarios, load_scenario
from app.prompts.lgpd_analysis import _METODO, ANALYSIS_PROMPTS, build_structured_schema_terms_prompt


def _analises(
    modelo: str,
    recalls: list[float],
    fps: list[int],
    *,
    segundos: float = 100.0,
    think: bool = False,
    prompt: str = "atual",
    falhas: int = 0,
) -> list[dict]:
    comum = {
        "modelo": modelo,
        "think": think,
        "prompt": prompt,
        "segundos": segundos,
        "status": "ok",
        "memoria": {"total": 8_000_000_000, "gpu": 6_000_000_000},
    }
    v2 = [{**comum, "cenario": cm.CENARIO_VIOLACOES, "recall": r} for r in recalls]
    controle = [{**comum, "cenario": cm.CENARIO_CONTROLE, "falsos_positivos": f} for f in fps]
    falhou = {**comum, "cenario": cm.CENARIO_VIOLACOES, "status": "falhou", "memoria": None}
    return v2 + controle + [falhou] * falhas


def _escolher(*grupos: list[dict]) -> cm.Escolha:
    return cm.escolher_analise(cm.resumir_analise([r for g in grupos for r in g]))


BASE = _analises("mistral", [0.0, 0.1, 0.2], [2, 1, 3])


def test_resumo_tem_media_faixa_tempo_e_memoria() -> None:
    (resumo,) = cm.resumir_analise(BASE)

    assert resumo.recall == pytest.approx(0.1) and resumo.recall_faixa == (0.0, 0.2)
    assert resumo.falsos_positivos == 2 and resumo.fp_faixa == (1, 3)
    assert (resumo.segundos, resumo.segundos_max, resumo.rodadas) == (100.0, 100.0, 3)
    assert (resumo.memoria_gb, resumo.gpu) == (8.0, 0.75)


def test_vence_o_maior_recall_e_eliminados_tem_motivo() -> None:
    escolha = _escolher(
        BASE,
        _analises("bom", [0.3] * 3, [2, 2, 2]),
        _analises("alarmista", [0.9] * 3, [3, 3, 3]),
        _analises("lento", [0.9] * 3, [0, 0, 0], segundos=600.0),
        _analises("instavel", [0.9] * 3, [0, 0, 0], falhas=1),
        _analises("incompleto", [0.9] * 2, [0, 0]),
    )

    assert escolha.vencedor.modelo == "bom"
    assert "falsos positivos" in escolha.eliminados["alarmista"]
    assert "600 s" in escolha.eliminados["lento"]
    assert "falha" in escolha.eliminados["instavel"]
    assert "2 de 3" in escolha.eliminados["incompleto"]
    assert set(escolha.eliminados) == {"alarmista", "lento", "instavel", "incompleto"}


def test_desempate_por_falsos_positivos_e_depois_tempo() -> None:
    escolha = _escolher(BASE, _analises("a", [0.3] * 3, [1] * 3), _analises("b", [0.3] * 3, [0] * 3, segundos=300))
    assert escolha.vencedor.modelo == "b"

    escolha = _escolher(BASE, _analises("a", [0.3] * 3, [1] * 3), _analises("b", [0.3] * 3, [1] * 3, segundos=300))
    assert escolha.vencedor.modelo == "a"


def test_raciocinio_e_configuracao_separada_e_prompt_novo_nao_disputa() -> None:
    escolha = _escolher(
        BASE,
        _analises("m", [0.2] * 3, [1] * 3),
        _analises("m", [0.4] * 3, [1] * 3, think=True),
        _analises("m", [0.9] * 3, [1] * 3, prompt="novo"),
    )

    vencedor = escolha.vencedor
    assert (vencedor.modelo, vencedor.think, vencedor.prompt) == ("m", True, "atual")


def test_ninguem_passa_nas_regras() -> None:
    assert _escolher(_analises("mistral", [0.1] * 3, [1] * 3, falhas=1)).vencedor is None


@pytest.mark.parametrize(
    ("recall", "fp", "falhas", "adota"),
    [(0.4, 1, 0, True), (0.3, 1, 0, False), (0.4, 2, 0, False), (0.4, 1, 1, False)],
)
def test_prompt_novo_so_com_ganho_de_recall(recall: float, fp: int, falhas: int, adota: bool) -> None:
    (atual,) = cm.resumir_analise(_analises("m", [0.3] * 3, [1] * 3))
    (novo,) = cm.resumir_analise(_analises("m", [recall] * 3, [fp] * 3, prompt="novo", falhas=falhas))

    assert cm.adotar_prompt_novo(atual, novo)[0] is adota


@pytest.mark.parametrize(("recalls", "fps"), [([], [1] * 3), ([0.3] * 3, [])])
def test_prompt_novo_sem_medida_do_atual_nao_e_adotado(recalls: list[float], fps: list[int]) -> None:
    (atual,) = cm.resumir_analise(_analises("m", recalls, fps, falhas=3))
    (novo,) = cm.resumir_analise(_analises("m", [0.4] * 3, [1] * 3, prompt="novo"))

    adota, motivo = cm.adotar_prompt_novo(atual, novo)

    assert adota is False and "prompt atual" in motivo


def _chat(
    modelo: str, faith: float | None, relevancy: float = 0.5, *, token: float = 1.0, status: str = "ok"
) -> list[dict]:
    rodada = {
        "modelo": modelo,
        "status": status,
        "ragas": {
            "faithfulness": faith,
            "answer_relevancy": relevancy,
            "context_precision": 0.5,
            "context_recall": 0.5,
        },
        "primeiro_token_s": [0.5, token],
        "resposta_s": [10.0, 10.0],
        "perguntas_com_nota": {"faithfulness": 1},
        "memoria": {"total": 6_000_000_000, "gpu": 6_000_000_000},
    }
    return [rodada] * 3


def test_chat_vence_a_maior_faithfulness_entre_os_que_cabem_e_sao_rapidos() -> None:
    escolha = cm.escolher_chat(
        cm.resumir_chat(
            [
                *_chat("mistral", 0.5),
                *_chat("bom", 0.7, 0.3),
                *_chat("empate", 0.7, 0.2),
                *_chat("lento", 0.9, token=5.0),
                *_chat("grande", 0.9, status="nao_cabe"),
                *_chat("falho", 0.9, status="falhou"),
            ]
        )
    )

    assert escolha.vencedor.modelo == "bom"
    assert set(escolha.eliminados) == {"lento", "grande", "falho"}
    assert "GPU" in escolha.eliminados["grande"] and "primeiro token" in escolha.eliminados["lento"]


def test_rodada_sem_nota_nao_conta_e_o_resumo_avisa(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rodadas = [*_chat("bom", 0.5), _chat("sem_nota", 0.9)[0], *_chat("sem_nota", None)[:2]]
    for i, rodada in enumerate(rodadas):
        (tmp_path / f"{i}.json").write_text(json.dumps({**rodada, "tipo": "chat"}), encoding="utf-8")

    cm.imprimir_resumo(tmp_path, 3)

    saida = capsys.readouterr().out
    assert "`sem_nota` eliminado: só 1 de 3 rodadas com nota" in saida
    assert "3/6" in saida and "Atenção" in saida
    assert "Vencedor (chat): bom" in saida


def test_sem_linha_de_base_nao_ha_vencedor() -> None:
    escolha = _escolher(_analises("alarmista", [0.9] * 3, [9] * 3))

    assert escolha.vencedor is None
    assert "mistral" in escolha.eliminados["todos"]


def test_queda_do_ollama_interrompe_sem_gravar(tmp_path: Path) -> None:
    def cair() -> dict:
        raise cm.OllamaIndisponivel

    with pytest.raises(cm.OllamaIndisponivel):
        cm.rodar_pendentes([(tmp_path / "a.json", {}, cair)])
    assert not list(tmp_path.iterdir())


def test_so_falha_de_conexao_e_queda_do_ollama() -> None:
    def embrulhada(causa: Exception) -> Exception:
        erro = RuntimeError("Failed to call Ollama")
        erro.__cause__ = causa
        return erro

    assert cm._queda_do_ollama(embrulhada(urllib.error.URLError(ConnectionRefusedError())))
    assert cm._queda_do_ollama(httpx.ConnectError("recusada"))
    assert not cm._queda_do_ollama(embrulhada(urllib.error.HTTPError("u", 500, "erro", None, None)))
    assert not cm._queda_do_ollama(httpx.ReadTimeout("lento"))
    assert cm._erro_de_conexao("Failed to call Ollama at /api/generate: <urlopen error [WinError 10061] recusou>")
    assert not cm._erro_de_conexao("<urlopen error timed out>")
    assert not cm._erro_de_conexao("Failed to call Ollama at /api/generate: HTTP Error 500: Internal Server Error")


class _Sessao:
    desfeitas = 0

    def rollback(self) -> None:
        self.desfeitas += 1


def test_erro_de_banco_na_rodada_de_chat_nao_vira_falha_do_modelo(monkeypatch: pytest.MonkeyPatch) -> None:
    def falhar(*args: object) -> None:
        raise OperationalError("select", {}, Exception("banco fora do ar"))

    monkeypatch.setattr(cm, "_descarregar_outros", lambda modelo: None)
    monkeypatch.setattr(cm, "_perguntar", falhar)
    sessao = _Sessao()

    with pytest.raises(OperationalError):
        cm._rodada_chat(sessao, "kb", "mistral", 1)
    assert sessao.desfeitas == 1


def test_rodada_de_chat_com_erro_desfaz_a_transacao(monkeypatch: pytest.MonkeyPatch) -> None:
    def falhar(*args: object) -> None:
        raise ValueError("consulta falhou")

    monkeypatch.setattr(cm, "_descarregar_outros", lambda modelo: None)
    monkeypatch.setattr(cm, "_perguntar", falhar)
    sessao = _Sessao()

    resultado = cm._rodada_chat(sessao, "kb", "mistral", 1)

    assert (resultado["status"], resultado["erro"], sessao.desfeitas) == ("falhou", "ValueError", 1)


@pytest.mark.parametrize(("volta", "status"), [(True, "ok"), (False, "nao_cabe")])
def test_memoria_so_e_medida_depois_que_o_embedding_pode_voltar(
    monkeypatch: pytest.MonkeyPatch, volta: bool, status: str
) -> None:
    """Carregar o modelo do chat descarrega o de embeddings, que volta na pergunta seguinte se couber."""
    chat, embeddings = cm._nome("mistral"), cm._nome(cm.settings.embedding_model)
    medida, feitas = {"total": 6_000, "gpu": 6_000}, []

    def perguntar(*args: object) -> tuple:
        feitas.append(args)
        return [{"content": "trecho"}], ("resposta", 1.0, 2.0)

    def carregados() -> dict:
        return {chat: medida, embeddings: medida} if volta and len(feitas) > 1 else {chat: medida}

    monkeypatch.setattr(cm, "_descarregar_outros", lambda modelo: None)
    monkeypatch.setattr(cm, "_perguntar", perguntar)
    monkeypatch.setattr(cm, "_carregados", carregados)
    monkeypatch.setattr(cm, "_instalados", lambda: {chat: 6_000, embeddings: 6_000})
    monkeypatch.setattr(cm, "_run_ragas", lambda linhas: [dict.fromkeys(cm.RAGAS_METRIC_NAMES, 0.5) for _ in linhas])

    assert cm._rodada_chat(_Sessao(), "kb", "mistral", 1)["status"] == status


@pytest.mark.parametrize(
    ("medida", "cabe"),
    [
        ({"total": 6_000, "gpu": 6_000}, True),
        ({"total": 6_000, "gpu": 5_000}, False),
        ({"total": 1_100, "gpu": 1_100}, False),  # gemma4: o Ollama informa só uma parte da memória
        (None, False),
    ],
)
def test_modelo_inteiro_na_gpu(medida: dict[str, int] | None, cabe: bool) -> None:
    assert cm._na_gpu(medida, 8_000) is cabe


def test_rodada_gravada_nao_e_refeita(tmp_path: Path) -> None:
    feitas: list[str] = []

    def tarefa(nome: str, status: str = "ok"):  # noqa: ANN202
        return tmp_path / f"{nome}.json", {}, lambda: feitas.append(nome) or {"status": status, "config": {}}

    assert cm.rodar_pendentes([tarefa("a"), tarefa("b", "falhou")]) == 1
    assert cm.rodar_pendentes([tarefa("a"), tarefa("b"), tarefa("c")]) == 1  # a falha gravada continua contando

    assert feitas == ["a", "b", "c"]
    assert not list(tmp_path.glob("*.tmp"))


def test_rodada_gravada_com_outra_configuracao_interrompe(tmp_path: Path) -> None:
    """Misturar contextos ou temperaturas na mesma média tornaria a comparação inválida."""
    (tmp_path / "b.json").write_text(json.dumps({"status": "ok", "config": {"num_ctx": 8192}}), encoding="utf-8")
    nova = (tmp_path / "a.json", {"num_ctx": 4096}, lambda: pytest.fail("não deveria medir nada"))
    gravada = (tmp_path / "b.json", {"num_ctx": 4096}, lambda: pytest.fail("não deveria refazer"))

    with pytest.raises(cm.ConfiguracaoDiferente, match="b"):
        cm.rodar_pendentes([nova, gravada])


def test_analise_sem_a_lgpd_ingerida_sai_com_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sem isto, todas as rodadas seriam gravadas como falha do modelo e nunca mais refeitas."""
    sessao = type("S", (), {"close": lambda self: None})()
    monkeypatch.setattr(cm, "_instalados", lambda: dict.fromkeys(["mistral:latest", "bge-m3:latest", cm.JUIZ], 1))
    monkeypatch.setattr(cm, "_tenant_session", lambda slug: sessao)
    monkeypatch.setattr(cm, "count_ingested", lambda session: 0)

    assert cm.main(["analise", "--client-slug", "x", "--modelos", "mistral", "--saida", str(tmp_path)]) == 2
    assert "ingerir-lgpd" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_juiz_nao_pode_ser_avaliado(capsys: pytest.CaptureFixture[str]) -> None:
    assert cm.main(["chat", "--client-slug", "x", "--modelos", f"mistral,{cm.JUIZ}"]) == 2
    assert "juiz" in capsys.readouterr().err


def test_modelo_nao_instalado_sai_com_2(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cm, "_instalados", lambda: dict.fromkeys(["mistral:latest", "bge-m3:latest", cm.JUIZ], 1))

    assert cm.main(["analise", "--client-slug", "x", "--modelos", "mistral,qwen3:14b"]) == 2
    assert "qwen3:14b" in capsys.readouterr().err


def test_configuracoes_do_comparativo() -> None:
    todas = cm.configuracoes(list(cm.MODELOS), "ambos")

    assert len(todas) == 8
    assert {m for m, ligado in todas if ligado} == cm.COM_RACIOCINIO
    assert cm.configuracoes(["mistral"], "sim") == []


def test_metricas_nao_levam_texto_da_analise() -> None:
    segredo = "Encarregado não informado SEGREDO"
    analise = {
        "overall_status": "PARTIAL",
        "summary": segredo,
        "points_correct": [segredo],
        "points_outside_law": [segredo],
        "applicable_articles": [{"article": "Art. 41", "description": segredo}],
        "risks": [segredo],
        "recommendations": [segredo],
    }

    for cenario in (cm.CENARIO_VIOLACOES, cm.CENARIO_CONTROLE):
        assert "SEGREDO" not in json.dumps(cm.metricas_analise(cenario, analise))


# --- prompt novo (FR-015) --------------------------------------------------------------------------------


def test_prompt_novo_so_acrescenta_o_metodo() -> None:
    assert ANALYSIS_PROMPTS["novo"] != ANALYSIS_PROMPTS["atual"]
    assert ANALYSIS_PROMPTS["novo"].replace(_METODO, "") == ANALYSIS_PROMPTS["atual"]
    assert _METODO in build_structured_schema_terms_prompt("lei", "schema", "termo", version="novo")


def test_prompt_novo_nao_cita_os_cenarios() -> None:
    """Nem tabelas, colunas, artigos ou expressões do gabarito: só instruções gerais."""
    metodo = _METODO.casefold()
    assert not re.search(r"art\.?\s*\d", metodo)
    for pasta in list_scenarios():
        cenario = load_scenario(SCENARIOS_DIR / pasta.name)
        identificadores = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", cenario.schema_path.read_text(encoding="utf-8")))
        expressoes = {p.casefold() for item in cenario.gabarito.violations for p in item.palavras_chave if " " in p}
        assert not {termo for termo in identificadores | expressoes if termo in metodo}


@pytest.mark.parametrize("comando", ["analise", "chat"])
def test_queda_do_ollama_fora_da_geracao_sai_com_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], comando: str
) -> None:
    def cair(*args: object) -> None:
        raise RuntimeError("Failed to call Ollama") from urllib.error.URLError(ConnectionRefusedError())

    sessao = type("S", (), {"close": lambda self: None})()
    monkeypatch.setattr(cm, "_instalados", lambda: dict.fromkeys(["mistral:latest", "bge-m3:latest", cm.JUIZ], 1))
    monkeypatch.setattr(cm, "_tenant_session", lambda slug: sessao)
    monkeypatch.setattr(cm, "count_ingested", lambda session: 1)
    monkeypatch.setattr(cm, "_rodada_analise", cair)
    monkeypatch.setattr(cm, "_indexar_referencia", cair)
    monkeypatch.setattr(cm.settings, "ragas_judge_model", None)

    assert cm.main([comando, "--client-slug", "x", "--modelos", "mistral", "--saida", str(tmp_path)]) == 2
    assert "o Ollama caiu" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
