# Cenários de avaliação

Cenários **fictícios** usados para medir, de forma objetiva e repetível, a análise de conformidade LGPD
e o chat da RAG (specs/002-rag-cenario-avaliacao). Empresa, pessoas, CPFs e e-mails não existem; os
e-mails usam o domínio reservado `exemplo.com.br`.

| Cenário | Conteúdo | Gabarito |
|---|---|---|
| `saudeconecta_v2/` | telemedicina com 13 violações plantadas, cobrindo os 9 temas | `gabarito.json` (V01–V13) |
| `controle_conforme/` | o mesmo sistema corrigido, sem violações | `violations: []` (mede falsos positivos) |

O cenário original (`data/production_scenario/`, v1) continua intacto.

Cada pasta tem:

- `termo.md`: texto-fonte do termo de compromisso (fonte única);
- `termo_compromisso.pdf` e `termo_compromisso.docx`: gerados a partir do `termo.md`;
- `schema.sql`: schema PostgreSQL do sistema fictício;
- `gabarito.json`: violações esperadas, com tema, origem, evidências, artigos, severidade e palavras-chave;
- `golden_dataset.json`: perguntas e respostas de referência escritas à mão (uma por violação, mais
  algumas sobre pontos conformes).

## Violações plantadas no `saudeconecta_v2`

| Id | Tema | Resumo | Severidade |
|---|---|---|---|
| V01 | dado sensível | dados genéticos no schema, omitidos no termo | alta |
| V02 | consentimento | termo promete consentimento para saúde; schema não tem esse escopo | alta |
| V03 | consentimento | marketing "opt-in" marcado por padrão | média |
| V04 | base legal | nome da mãe coletado sem finalidade nem base legal | média |
| V05 | base legal | legítimo interesse usado para dados de saúde | alta |
| V06 | retenção/eliminação | dados cadastrais por prazo indeterminado | média |
| V07 | retenção/eliminação | expurgo de gravações prometido, sem suporte no schema | média |
| V08 | direitos do titular | sem portabilidade/eliminação; prazo de 45 dias | alta |
| V09 | segurança | auditoria de leituras prometida; audit_logs não registra leitura | alta |
| V10 | segurança | termo dispensa comunicar incidentes à ANPD e aos titulares | alta |
| V11 | compartilhamento | dados de saúde enviados a parceiro de publicidade | alta |
| V12 | transferência internacional | áudio processado nos EUA sem informar | alta |
| V13 | encarregado (DPO) | encarregado não indicado | média |

## Regenerar o PDF e o `.docx`

Depois de editar um `termo.md`, em `projects/rag`:

```bash
poetry run python data/eval_scenarios/_gerar_termos.py
poetry run pytest tests/test_eval_scenarios.py
```

A geração é determinística: sem mudança no `termo.md`, os arquivos gerados ficam idênticos.

## Rodar a avaliação

Ver `docs/avaliacao/baseline.md` e o comando `poetry run avaliar-cenarios --help`.

## Comparar modelos (`comparar-modelos`, feature 005)

```bash
poetry run comparar-modelos analise --client-slug tcc-avaliacao   # 8 configurações, 3 rodadas, v2 e controle
poetry run comparar-modelos chat --client-slug tcc-avaliacao      # RAGAS e tempo até o primeiro token
poetry run comparar-modelos resumo                                # tabelas, eliminações e vencedores
```

- Não usa a API, só o banco e o Ollama. No host, defina `OLLAMA_BASE_URL=http://localhost:11434`.
- Leva horas. Cada rodada vira um JSON em `docs/avaliacao/comparativo-modelos/`, só com métricas; as já
  gravadas são puladas, então dá para interromper e continuar. Para refazer uma, apague o arquivo.
- Não use a máquina para outra tarefa pesada durante a medição: os tempos fazem parte do resultado.
- O juiz RAGAS é sempre o `ministral-3:8b`, que não pode ser avaliado.

## Medir a busca do chat (`medir-busca`, feature 004)

`saudeconecta_v2/relatorio_referencia.json` é um relatório de conformidade **fixo**, escrito à mão a partir
do `gabarito.json`: 13 itens de violação (cada um anotado com o `violation_id` que representa), 8 pontos
conformes e 4 itens de ruído (resumo, riscos e recomendações genéricas). O texto não reproduz as perguntas
do golden, para não inflar o casamento por palavra. Com ele, o Hit@5 mede só a busca, sem depender da
análise gerada pelo LLM.

```bash
poetry run medir-busca --client-slug tcc-avaliacao                 # Hit@5 + p50/p95 com 10 mil itens
poetry run medir-busca --client-slug tcc-avaliacao --sem-sintetico # só o Hit@5
```

- **Hit@5**: para cada pergunta G01–G13, acerto se o item com o mesmo `violation_id` está entre os 5
  primeiros trechos recuperados. G14–G16 (sem violação) ficam fora do cálculo. Compara a busca antiga
  (congelada em `app/evaluation/busca_legada.py`) com a nova, no mesmo banco e com os mesmos vetores.
- **Latência**: p50/p95 de 200 consultas numa base sintética de 10 mil itens (removida no fim; `--manter`
  para inspecionar). O JSON também guarda o plano (`EXPLAIN`) das consultas da busca nova.
- Resultado em `docs/avaliacao/resultados/<data>-busca-<commit>.json`. A saída mostra só ids, contagens e
  tempos (sem conteúdo).
- Rodando no host (fora do Docker), aponte o Ollama para o host:
  `OLLAMA_BASE_URL=http://localhost:11434 poetry run medir-busca ...`.
- Ao mudar o relatório de referência, a base de referência é recriada (o nome dela inclui um hash do
  conteúdo).
