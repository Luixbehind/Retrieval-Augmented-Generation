# Linha de base da avaliação (feature 002)

- **Executado em**: 2026-12-17T12:43:23Z (UTC). Resultado bruto em
  [`resultados/2026-12-17-124323-af3d50a.json`](resultados/2026-12-17-124323-af3d50a.json).
- **Código avaliado**: `develop` em `af3d50a` com as correções FR-014 e FR-015 da própria feature 002 na
  imagem da API. Sem elas, a análise do v2 e o RAGAS do v1 falhavam (ver "Execuções descartadas").
- **Comando**: `poetry run avaliar-cenarios --client-slug tcc-avaliacao --golden-v1 --timeout-min 120 --poll-segundos 15`
- **Ambiente**: stack local (`docker compose -p rag-avaliacao up -d db api`) e Ollama nativo no Windows.

## Configuração

| Parâmetro | Valor |
|---|---|
| LLM da análise e das respostas | `mistral` |
| Embeddings | `bge-m3` |
| Juiz RAGAS | `qwen2.5:7b-instruct` |
| `top_k` | 10 |
| `similarity_threshold` | 0.1 |
| Pesos híbridos (BM25 / vetor) | 0.7 / 0.3 |

## Gabarito: SaudeConecta v2 (13 violações)

| Métrica | Automática | Após revisão manual |
|---|---|---|
| Recall | **0,00** (0/13) | **0,00** (0/13) |
| Recall alta / média | 0,00 / 0,00 | 0,00 / 0,00 |
| Precisão global de artigos | 0,75 (3 de 4 citados) | — |
| Itens em revisão | 1 (V10) | — |

**Revisão manual**:

| Item | Motivo | Achado (resumo) | Decisão |
|---|---|---|---|
| V10 (termo dispensa comunicar incidentes, Art. 48) | `sem_artigo` | "Não se especifica se há comunicação à autoridade nacional ou aos titulares afetados em caso de incidente" | **Não conta**. Acerta o tema mas descreve o problema errado: o termo não omite, ele dispensa explicitamente. Também não cita o Art. 48. Decisão do usuário, 2026-12-17. |

**Leitura qualitativa**. Essas observações não entram na métrica.
- A análise classificou o termo como `COMPLIANT` e pôs a trilha de auditoria e o consentimento para
  saúde entre os pontos corretos. Ela repete as promessas do termo sem confrontá-las com o schema.
- Nenhuma das violações visíveis só no schema (V01, V03, V04, V07, V08, V11, V12) foi citada.
- Os 5 pontos fora da lei são lacunas genéricas do tipo "não se especifica...". O de prazo de
  manutenção se aproxima do V06, mas não usa nenhuma palavra-chave dele nem descreve o prazo
  indeterminado.
- A precisão de 0,75 superestima a qualidade jurídica. Os números de artigo batem com itens do gabarito
  (Arts. 6, 10 e 11), mas as descrições estão erradas: "Art. 11 - Segurança" e "Art. 10 - Direitos do
  titular". O "Art. 5" sem inciso não satisfaz os itens que exigem inciso.

## Controle conforme (sem violações)

| Métrica | Valor |
|---|---|
| Falsos positivos (pontos fora da lei) | **2** |

Os dois são falsos positivos de verdade. O termo do controle tem retenção definida e encarregado
designado, mas a análise apontou "Retenção e eliminação de dados não estão de acordo com a LGPD" e "Não
há menção à designação de um representante legal".

## RAGAS (golden dataset escrito à mão)

| Cenário | Perguntas | Faithfulness | Answer relevancy | Context precision | Context recall |
|---|---|---|---|---|---|
| SaudeConecta v2 | 16 | 0,33 | 0,37 | 0,09 | 0,28 |
| Controle conforme | 3 | 0,06 | 0,65 | 0,33 | 0,44 |
| SaudeConecta v1 (golden existente) | 12 | 0,28 | 0,27 | 0,23 | 0,37 |

Cada base foi avaliada **só** com o golden do cenário. O publish dispara a regeneração automática do
golden pelo LLM, e o comando espera essa regeneração, apaga as perguntas geradas e confere a contagem
antes de rodar o RAGAS. O controle tem só 3 perguntas, então os números dele variam muito.

## Execuções descartadas

1. **12:21Z (tentativa 1)**. A análise do v2 falhou porque o mistral devolveu o campo extra
   `additional_information` e o schema com `extra="forbid"` rejeitou a resposta (corrigido: FR-014). O
   RAGAS do v1 falhou com "There is no current event loop" na 2ª avaliação do processo (corrigido:
   FR-015). O RAGAS do controle rodou, mas sobre 3 perguntas do cenário mais 8 geradas pelo LLM, então
   não é comparável.
2. **~13:57 local (tentativa 2)**. Interrompida: a review mostrou que o publish misturava as perguntas
   geradas pelo LLM com o golden do cenário (v2 ficou com 24 perguntas em vez de 16).

## Como comparar com esta linha de base

Rode o mesmo comando com a mesma configuração. Ao trocar o modelo ou os parâmetros da busca, registre o
novo JSON em `resultados/` e compare com as tabelas acima. Uma rodada isolada do LLM varia: para afirmar
melhora, rode mais de uma vez.

## Feature 003 — ingestão da LGPD e análise com trechos recuperados

Mesmo comando e mesma configuração da linha de base. Três rodadas na branch `feature/003-ingestao-lgpd`
(base 96a51f5, mudanças ainda não commitadas na época), com a LGPD ingerida por dispositivo (349 trechos,
versão `3804dfd09299` nas rodadas B e C; 350 trechos com o parser anterior na A).

| Rodada | JSON | Diferença de código |
|---|---|---|
| A | [`2026-12-17-175436-96a51f5.json`](resultados/2026-12-17-175436-96a51f5.json) | teto da resposta 2.048; parser ainda com 3 dispositivos indevidos |
| B | [`2026-12-17-182447-96a51f5.json`](resultados/2026-12-17-182447-96a51f5.json) | teto 3.072; parser corrigido |
| C (final) | [`2026-12-17-205426-96a51f5.json`](resultados/2026-12-17-205426-96a51f5.json) | B + `format: json` na análise |

### Gabarito v2 e controle

| Métrica | Linha de base (002) | A | B | C |
|---|---|---|---|---|
| Recall v2 (13 violações) | 0/13 | 3/13 | 1/13 | 0/13 |
| Precisão de artigos v2 | 0,75 | 0,86 | 0,75 | 0,71 |
| Falsos positivos no controle | 2 | 2 | 1 | 2 |
| Análises que falharam | 0/3 | 1/3 (v1: JSON inválido) | 0/3* | 0/3 |

\* Na rodada B a análise do controle falhou uma vez com JSON inválido; o comando de avaliação a refez.

### RAGAS (golden escrito à mão)

| Cenário | Métrica | Linha de base | A | B | C |
|---|---|---|---|---|---|
| v2 | faithfulness / answer_relevancy / context_precision / context_recall | 0,33 / 0,37 / 0,09 / 0,28 | 0,25 / 0,28 / 0,16 / 0,31 | 0,28 / 0,41 / 0,09 / 0,35 | 0,30 / 0,53 / 0,18 / 0,17 |
| controle | idem | 0,06 / 0,65 / 0,33 / 0,44 | 0,12 / 0,50 / 0,21 / 0,44 | 0,50 / 0,00 / 0,23 / 0,56 | 0,28 / 0,26 / 0,26 / 0,78 |
| v1 | idem | 0,28 / 0,27 / 0,23 / 0,37 | — (análise falhou) | 0,15 / 0,38 / 0,46 / 0,49 | 0,24 / 0,27 / 0,29 / 0,56 |

### Critérios obrigatórios da spec (SC-001 a SC-003)

Conferidos nos 11 relatórios concluídos durante as medições, no banco do tenant:
- **SC-001**: nenhuma análise foi cortada em silêncio. O Ollama recusa o prompt que não cabe
  (`truncate: false`) e a conferência prompt + resposta ≤ contexto não disparou. Os prompts tiveram de
  7,4 mil a 9,2 mil tokens, num contexto de 16.384.
- **SC-002**: nenhum artigo inexistente ficou no relatório. Citações sem respaldo foram descartadas e
  registradas em `citacoes_descartadas`: de 0 a 8 por relatório, quase todas `nao_recuperado` e uma
  `inexistente`.
- **SC-003**: 100% dos artigos mantidos têm `fundamentos` (0 artigos sem fundamento em 11 relatórios).

### Leitura

- **Variância:** com uma rodada por configuração, a variação entre rodadas do mesmo código (recall
  1/13 → 0/13 entre B e C; FP 1 → 2) é do mesmo tamanho do efeito. Nenhuma diferença de recall ou
  precisão é distinguível da variação do mistral. A meta não bloqueante do SC-006 (recall ≥ 3/13) foi
  atingida só na rodada A e não se confirmou.
- **Efeitos misturados:** a feature muda duas coisas ao mesmo tempo — o texto da lei (antes com
  mojibake, agora com acentos e dividido por dispositivo) e a forma de entregá-lo ao modelo (trechos
  recuperados em vez do texto inteiro truncado). Estas medições não separam os dois efeitos.
- **O que melhorou de forma verificável** são as garantias estruturais: nada é cortado em silêncio,
  nenhum artigo citado deixa de existir e todo artigo vem com os trechos que o fundamentam. A qualidade
  da detecção de violações continua limitada pelo modelo de geração. É candidata a uma feature própria
  (modelo maior, prompt por tabela ou mais rodadas por medição).

## Feature 004 — busca híbrida do chat

Medido com `poetry run medir-busca --client-slug tcc-avaliacao` (`data/eval_scenarios/README.md`). A busca
antiga (congelada em `app/evaluation/busca_legada.py`) e a nova rodam no mesmo banco e com os mesmos vetores.
O campo `commit` dos JSONs é `10fac83` (a `develop` de partida), porque o código da feature ainda não estava
commitado; as execuções correspondem às etapas abaixo.

### Hit@5 (relatório de referência, G01–G13)

| Execução | Legada | Nova | Erros da nova |
|---|---|---|---|
| `2026-12-17-225315` (primeira versão) | 0,92 (12/13; erra G12) | 0,85 (11/13) | G10, G12 |
| `2026-12-18-004115` (HNSW forçado + lexemas comuns ignorados) | 0,92 (12/13; erra G12) | 0,92 (12/13) | G10 |
| `2026-12-18-113636` (final: + HNSW só em bases ≥ 1.000 itens + desempate pelo conteúdo) | 0,92 (12/13; erra G12) | **0,92 (12/13)** | G10 |

Na primeira versão, lexemas genéricos do domínio (`dad`, `pesso`) casavam com quase todos os itens. A parte
léxica devolvia a base inteira, e a fusão punha à frente itens medianos presentes nas duas partes. O R12,
1º na parte vetorial, ficava fora do top 6. Medido offline sobre as mesmas listas: ignorar lexemas presentes
em mais de 50% dos itens deu 0,85; em mais de 30%, 0,92; peso 0,5 na léxica, 0,85; só vetorial, 1,00. O
relatório de referência é paráfrase e não copia as perguntas, o que desfavorece a parte léxica. A versão
final ignora os lexemas presentes em mais de 30% dos itens (bases com 20 itens ou mais). A G10 continua
errando: o R10 não divide nenhum lexema relevante com a pergunta e é só o 4º na parte vetorial.

### Latência da recuperação (10 mil itens sintéticos, 200 consultas)

| Execução | Legada p50 / p95 | Nova p50 / p95 | Plano da nova (vetorial / léxica) |
|---|---|---|---|
| `2026-12-17-225315` (primeira versão) | 251,8 / 299,12 ms | 239,83 / 263,55 ms | Seq Scan + Sort / Seq Scan + Sort |
| `2026-12-18-003342` (+ HNSW forçado) | 243,74 / 284,95 ms | 209,92 / 234,03 ms | HNSW / Seq Scan + Sort |
| `2026-12-18-004115` (+ lexemas comuns ignorados) | 230,39 / 265,6 ms | 61,76 / 71,54 ms | HNSW / não roda (ver abaixo) |
| `2026-12-18-113636` (final) | 232,15 / 277,16 ms | **68,84 / 74,03 ms** | HNSW / não roda (ver abaixo) |

- Com 10 mil itens, o planner escolhia varredura na parte vetorial (37–43 ms por consulta) em vez do HNSW
  (6 ms). Por isso o serviço força o índice só nessa consulta.
- No corpus sintético o vocabulário é pequeno: todos os lexemas das consultas passam de 30% dos itens, e a
  parte léxica não roda na versão final. **Pior caso** medido na mesma base, com o filtro desligado (a
  léxica casando com a base inteira): p50 221,2 ms, p95 **238,31 ms**. Com o filtro ligado, no mesmo
  script: p50 69,6 ms, p95 77,71 ms.

### Critérios bloqueantes

- **SC-001** (p95 < 300 ms com ~10 mil itens): atendido. 74,03 ms na versão final; 238,31 ms no pior caso
  da parte léxica (medido antes do desempate pelo conteúdo, que só afeta empates).
- **SC-002** (Hit@5 ≥ 0,8): atendido. 0,92, igual à busca antiga.

### RAGAS (não bloqueante, SC-003)

`poetry run avaliar-cenarios --client-slug tcc-avaliacao --golden-v1` contra a API da branch, duas rodadas:
R1 ([`2026-12-18-004313-10fac83.json`](resultados/2026-12-18-004313-10fac83.json), antes do HNSW condicional
e do desempate) e R2, final ([`2026-12-18-114713-10fac83.json`](resultados/2026-12-18-114713-10fac83.json)).
A comparação é com a rodada C da feature 003 (estado da `develop`). Métricas: faithfulness /
answer_relevancy / context_precision / context_recall.

| Cenário | 003 (C) | 004 R1 | 004 R2 (final) |
|---|---|---|---|
| v2 | 0,30 / 0,53 / 0,18 / 0,17 | 0,33 / 0,34 / 0,10 / 0,23 | 0,25 / 0,44 / 0,13 / 0,19 |
| controle | 0,28 / 0,26 / 0,26 / 0,78 | 0,18 / 0,47 / 0,97 / 0,78 | 0,06 / 0,68 / 0,32 / 0,56 |
| v1 | 0,24 / 0,27 / 0,29 / 0,56 | 0,10 / 0,41 / 0,36 / 0,51 | 0,14 / 0,29 / 0,26 / 0,60 |

Gabarito v2: R1 recall 1/13, precisão de artigos 0,83, controle 0 falsos positivos; R2 recall 0/13, precisão
de artigos 0,88, controle 1 falso positivo.

- **SC-003** (precision ≥ base + 0,10 e recall ≥ base): não atendido de forma consistente. Só o controle da R1
  atende, e a mesma métrica cai de 0,97 para 0,32 entre R1 e R2.
- **Leitura:** o RAGAS avalia a busca sobre o relatório que o LLM gera em cada rodada, e esse relatório muda
  muito entre rodadas do mesmo código (recall do gabarito v2 entre 0/13 e 3/13 na feature 003). Com uma
  rodada por configuração, as diferenças acima são do tamanho da variância e não permitem concluir nada
  sobre a busca. A medida da busca em si é o Hit@5 sobre o relatório fixo (seção acima).

### Latência total do chat (não bloqueante, SC-004)

`/rag-chat` nas 16 perguntas do golden v2, numa base temporária com EDIT = PUBLISHED = relatório de
referência, alternando a API antiga (`rag-api`, porta 8000, código da `develop`) e a da branch (porta 8001),
no mesmo banco e no mesmo Ollama. Só a `latency_ms` foi guardada; a base foi removida no fim.

| Rodada | Antiga média ± desvio (p95) | Nova média ± desvio (p95) | Queda média |
|---|---|---|---|
| 1 (antes do desempate pelo conteúdo) | 30.152 ± 7.081 ms (39.637) | 32.193 ± 12.056 ms (52.584) | −6,8% |
| 2 (final) | 22.390 ± 3.934 ms (27.189) | 15.384 ± 3.321 ms (20.630) | **31,3%** |

- Na rodada 1, as cópias EDIT e PUBLISHED do mesmo item saíam em ordens diferentes quando havia empate no
  `ts_rank_cd` (o desempate era pelo `id`). A geração não era reaproveitada e o chat gerava duas respostas.
  Bug corrigido (desempate pelo conteúdo) com teste de regressão.
- As duas gerações em paralelo levam o mesmo que em sequência: o Ollama local atende uma geração por vez
  (premissa `OLLAMA_NUM_PARALLEL` do PRD). O ganho vem de gerar uma vez só quando os trechos são os mesmos.
- **SC-004** (queda ≥ 30%): atendido na rodada final, com margem pequena. A média da API antiga variou de
  30,2 s para 22,4 s entre as rodadas, então a variância é do tamanho da margem.

## Feature 005 — comparativo de modelos

**Modelo adotado na análise e no chat: `qwen3.5:9b`, sem raciocínio e com o prompt atual.** Na análise ele foi
escolhido por exceção à regra (ver abaixo); no chat, venceu pela regra.

- **Executado em**: 2026-12-18 e 2026-12-19, com `poetry run comparar-modelos analise` e `chat`. Uma medição por
  arquivo em [`comparativo-modelos/`](comparativo-modelos/). `poetry run comparar-modelos resumo` refaz as tabelas.
- **Ambiente**: Ollama 0.40.16 nativo no Windows, RX 7600 de 8 GB (ROCm), 32 GB de RAM.
- **Parâmetros**: temperatura 0,2. Contexto de 16.384 tokens na análise e 8.192 no chat. Resposta da análise de até
  3.072 tokens, ou 6.144 com raciocínio.
- **Juiz RAGAS**: `ministral-3:8b`. As notas **não se comparam** com as das features 002 a 004, que usaram outro juiz.

### Análise (3 rodadas, gabarito v2 e controle)

Recall sobre as 13 violações do v2; falsos positivos no controle. Entre parênteses, mínimo e máximo.

| Configuração | Recall v2 | Falsos positivos | Tempo médio / máx. (s) | Falhas (de 6) | Pela regra |
|---|---|---|---|---|---|
| **`qwen3.5:9b`** | **0,46** (0,46–0,46) | 2,00 (2–2) | 108 / 133 | 0 | eliminado: falsos positivos acima do `mistral` |
| `gemma4:12b` + raciocínio | 0,33 (0,31–0,38) | 2,50 (2–3) | 276 / 439 | 1 | eliminado: falha |
| `gemma4:12b` | 0,26 (0,15–0,31) | 1,67 (1–2) | 116 / 120 | 0 | eliminado: falsos positivos acima do `mistral` |
| `qwen3.5:9b` + raciocínio | 0,23 (0,23–0,23) | 1,00 (1–1) | 490 / 553 | 4 | eliminado: falhas |
| `qwen3:14b` + raciocínio | 0,15 (0,08–0,23) | 3,33 (3–4) | 315 / 605 | 1 | eliminado: falha e mais de 10 min |
| `qwen3:14b` | 0,10 (0,08–0,15) | 1,00 (0–2) | 288 / 395 | 0 | **vencedor** |
| `qwen2.5:7b-instruct` | 0,05 (0,00–0,08) | 2,67 (2–4) | 28 / 36 | 0 | eliminado: falsos positivos acima do `mistral` |
| `mistral` (linha de base) | 0,04 (0,00–0,08) | 1,00 (1–1) | 49 / 98 | 1 | eliminado: falha |

- **Regra definida antes da medição**: maior recall médio entre os que terminam todas as análises em menos de
  10 min e não passam dos falsos positivos médios do `mistral`. Por ela, o vencedor seria o `qwen3:14b`.
- **Exceção, decidida depois de ver os resultados**: foi adotado o `qwen3.5:9b`, aceitando em média 1 falso
  positivo a mais no controle. Ele acha cerca de 4,5 vezes mais violações que o `qwen3:14b`, em menos da metade do
  tempo. Por ter sido posterior aos dados, a escolha não vale como confirmação independente.
- As médias só contam as análises concluídas. As 7 falhas são 6 respostas cortadas no limite de tokens e 1 estouro
  de tempo. O raciocínio do `qwen3.5:9b` gastou o limite antes da resposta em 4 das 6 análises.
- São só dois cenários, feitos pelo próprio projeto. As diferenças grandes são claras, mas 3 rodadas não
  separam modelos próximos.

### Prompt novo da análise (3 rodadas)

| Modelo | Recall v2 atual → novo | Falsos positivos atual → novo | Adotado? |
|---|---|---|---|
| `qwen3.5:9b` | 0,46 → 0,36 (0,15–0,46) | 2,00 → 0,00 | não: o recall não subiu |
| `mistral` | 0,04 → 0,05 | 1,00 → 3,33 | não: os falsos positivos aumentaram |

O prompt atual foi mantido, conforme a regra. O novo continua no código (`ANALYSIS_PROMPTS`) só para o comparativo.

### Chat (3 rodadas, 16 perguntas do golden v2, relatório de referência fixo)

| Modelo | Faithfulness | Answer relevancy | Context precision | Context recall | Com nota | 1º token máx. | Resposta média |
|---|---|---|---|---|---|---|---|
| **`qwen3.5:9b`** | **0,44** (0,42–0,47) | 0,75 | 0,73 | 0,88 | 48/48 | 3,8 s | 16,4 s |
| `mistral` | 0,38 (0,36–0,39) | 0,74 | 0,74 | 0,90 | 48/48 | 3,8 s | 9,0 s |
| `qwen2.5:7b-instruct` | 0,35 (0,32–0,40) | 0,68 | 0,73 | 0,90 | 47/48 | 3,5 s | 11,6 s |
| `gemma4:12b` | — | — | — | — | — | — | não cabe na GPU |
| `qwen3:14b` | — | — | — | — | — | — | não cabe na GPU |

- **Regra**: maior faithfulness média entre os que ficam inteiros na GPU junto com o `bge-m3` e começam a responder
  em menos de 5 s. A pior rodada do `qwen3.5:9b` supera a melhor do `mistral`.
- **Custo**: a resposta completa leva quase o dobro do tempo do `mistral`. O streaming mostra o texto desde o
  começo, que leva o mesmo tempo nos dois.
- Mesmo no vencedor a faithfulness é baixa: pelo juiz, menos da metade das afirmações tem apoio nos trechos.
- **Rodadas refeitas**: na primeira medição, o `qwen3.5:9b` saiu como "não cabe" em 2 de 3 rodadas. Era defeito do
  comparador: ao carregar o modelo do chat, o Ollama descarrega o de embeddings, que só volta na pergunta seguinte,
  e a memória era lida antes disso. O aquecimento passou de 1 para 2 perguntas e as 8 rodadas "não cabe" (dos três
  modelos) foram refeitas. As do `gemma4:12b` e do `qwen3:14b` deram o mesmo resultado. As demais foram mantidas.

### Memória

| Modelo | Análise | Chat |
|---|---|---|
| `mistral` | 6,6 GB, 100% na GPU | 5,5 GB, 100% na GPU |
| `qwen2.5:7b-instruct` | 5,5 GB, 100% na GPU | 5,1 GB, 100% na GPU |
| `qwen3.5:9b` | 6,0 GB, 100% na GPU | 5,7 GB, 100% na GPU |
| `qwen3:14b` | 12,2 GB, 58% na GPU | 10,9 GB, 67% na GPU |
| `gemma4:12b` | 41 de 49 camadas na GPU | 42 de 49 camadas na GPU |

O `/api/ps` do Ollama informa só 1,1 GB para o `gemma4:12b`, cujo arquivo tem 8 GB. Por isso a linha dele vem do
log do Ollama, e o `resumo` não mostra a memória dele na análise. A do `qwen3:14b` foi lida na rodada que falhou.

### Critérios de sucesso

| Critério | Resultado |
|---|---|
| SC-001: cada tarefa usa o modelo e os parâmetros configurados | atendido (`tests/test_generation_config.py`) |
| SC-002: nenhuma análise concluída com JSON inválido; vencedor sem falhas | atendido: 0 falhas em 6 |
| SC-003: primeira resposta do chat em menos de 5 s | atendido: pior caso 3,84 s em 48 perguntas |
| SC-004: análises do modelo padrão em menos de 10 min | atendido: pior caso 133 s |
| SC-005: recall ≥ 10 p.p. acima do `mistral` (não bloqueante) | atendido: +42 p.p. (0,04 → 0,46) |
| SC-006: faithfulness ≥ a do `mistral` (não bloqueante) | atendido: 0,44 contra 0,38 |
| SC-007: nenhum campo removido ou renomeado na API | atendido (`tests/test_openapi_contract.py`) |
| SC-008: análises novas com o modelo registrado | atendido (`tests/test_model_name.py`) |
