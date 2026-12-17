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
