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
