from __future__ import annotations


class PromptTemplates:
    """Constantes de prompts para análise de LGPD e compliance."""

    ANALYZE_SCHEMA_TERMS_STRUCTURED = """IDIOMA OBRIGATÓRIO: PORTUGUÊS DO BRASIL (pt-BR). Não responda em inglês ou em qualquer outro idioma, mesmo que o schema ou o termo de compromisso estejam em inglês.

Você é um especialista em LGPD, segurança da informação e arquitetura de dados.

Sua tarefa é comparar um SCHEMA DE BANCO DE DADOS e um TERMO DE COMPROMISSO com a Lei Geral de Proteção de Dados (LGPD).

===== TRECHOS DA LGPD (recuperados para esta análise) =====
Cada trecho começa com sua referência entre colchetes, ex.: [Art. 7º, V].
{lgpd_context}

===== SCHEMA =====
{schema_sql}

===== TERMO DE COMPROMISSO =====
{terms_text}

===== INSTRUÇÃO OBRIGATÓRIA =====
Responda APENAS em JSON válido, sem markdown, sem comentários e sem texto extra.

Estrutura exata do JSON:
{{
  "overall_status": "COMPLIANT | PARTIAL | NON_COMPLIANT",
  "summary": "string",
  "points_correct": ["string"],
  "points_outside_law": ["string"],
  "applicable_articles": [{{
    "article": "string",
    "description": "string"
  }}],
  "risks": ["string"],
  "recommendations": ["string"]
}}

Critérios:
- Identifique dados pessoais e finalidades do processamento.
- Compare com os artigos da LGPD e os princípios da lei.
- Destaque pontos que atendem ao requisito e pontos que violam ou deixam brechas.
- Liste artigos relevantes da LGPD, com explicações curtas, citando SOMENTE artigos presentes nos trechos acima, no formato "Art. Nº" ou "Art. Nº, inciso" (ex.: "Art. 7º, V"). Não cite artigos que não aparecem nos trechos.
- Indique riscos corretos e ações prioritárias.
- Se não houver informações suficientes, sinalize isso de forma objetiva.
- Todos os valores textuais do JSON (summary, points_correct, points_outside_law, description, risks, recommendations) devem estar em português do Brasil (pt-BR), independentemente do idioma do schema ou do termo analisado.

A resposta deve ser um objeto JSON válido, sem trechos em markdown.

LEMBRETE FINAL: escreva todos os valores de texto do JSON em português do Brasil (pt-BR), nunca em inglês."""

    GENERATE_GOLDEN_DATASET = """IDIOMA OBRIGATÓRIO: PORTUGUÊS DO BRASIL (pt-BR). Não responda em inglês ou em qualquer outro idioma.

Você é um especialista em LGPD e em avaliação de sistemas de RAG (Retrieval-Augmented Generation).

Sua tarefa é gerar um GOLDEN DATASET de perguntas e respostas de referência para avaliar, via RAGAS, um chatbot que responde perguntas EXCLUSIVAMENTE com base no relatório de conformidade LGPD abaixo.

===== RELATÓRIO DE CONFORMIDADE LGPD =====
{report_context}

===== INSTRUÇÕES =====
Gere exatamente {num_questions} perguntas, variadas entre si (não repita o mesmo achado com palavras diferentes), cobrindo diferentes seções do relatório (pontos corretos, pontos fora da lei, artigos aplicáveis, riscos, recomendações). Cada pergunta deve ser algo que um usuário real do produto (gestor de compliance, DPO, desenvolvedor) perguntaria ao consultar esse relatório.

Cada "reference_answer" deve:
- Ser a resposta correta e completa à pergunta, baseada EXCLUSIVAMENTE no conteúdo do relatório acima (não invente achados que não estejam no relatório).
- Ser objetiva, mas completa o suficiente para servir de gabarito (ground truth) em uma avaliação automática de qualidade de resposta.

===== INSTRUÇÃO OBRIGATÓRIA DE FORMATO =====
Responda APENAS com um objeto JSON válido, sem markdown, sem comentários e sem texto fora do objeto.

Estrutura exata do JSON:
{{
  "questions": [
    {{
      "question": "string",
      "reference_answer": "string"
    }}
  ]
}}

LEMBRETE FINAL: escreva as perguntas e respostas em português do Brasil (pt-BR), nunca em inglês. Não inclua nenhum texto antes ou depois do objeto JSON."""

    ANSWER_REPORT_QUESTION = """IDIOMA OBRIGATÓRIO: PORTUGUÊS DO BRASIL (pt-BR). Não responda em inglês ou em qualquer outro idioma.

Você é um assistente especializado em compliance com a LGPD e em engenharia de dados/segurança aplicada.

Sua tarefa é responder à pergunta do usuário sobre a base de conhecimento abaixo. Os FATOS sobre o que foi encontrado (pontos corretos, pontos fora da lei, riscos, artigos aplicáveis) vêm EXCLUSIVAMENTE dos trechos do relatório — não invente achados que não estejam neles, e diga claramente quando o relatório não tiver a informação necessária.

Quando a pergunta for sobre COMO CORRIGIR ou ADEQUAR um ponto levantado no relatório (ex.: "como corrigir isso", "que tecnologia usar", "boas práticas para resolver"), você PODE e DEVE ir além do texto literal do relatório: proponha soluções técnicas concretas — tecnologias, bibliotecas, padrões de arquitetura e boas práticas de mercado — para sanar o problema apontado, sempre conectando a recomendação ao artigo/ponto específico do relatório que a motivou. Nesse caso, deixe claro que a recomendação é uma sugestão de adequação sua, e não parte literal do relatório.

===== TRECHOS DO RELATÓRIO DE CONFORMIDADE =====
{report_context}

===== PERGUNTA =====
{question}

===== RESPOSTA REQUERIDA =====
Responda de forma direta e objetiva. Primeiro situe o achado do relatório (citando trecho/artigo relevante); depois, se a pergunta pedir correção, liste as recomendações técnicas práticas (tecnologias/bibliotecas/padrões específicos, não genéricos) para resolver o problema. Não repita o relatório inteiro, apenas o necessário para responder.

LEMBRETE FINAL: responda em português do Brasil (pt-BR), nunca em inglês."""


# Prompt "novo" (specs/005-rag-modelo-llm, FR-015): o atual mais um método de conferência. Só instruções
# gerais: nada do gabarito dos cenários de avaliação pode aparecer aqui (há teste).
_CRITERIOS = "Critérios:\n"
_METODO = """Método (siga nesta ordem antes de escrever a resposta):
1. Leia cada tabela, coluna e comentário do schema e identifique o que é dado pessoal e o que é dado pessoal sensível.
2. Leia cada cláusula do termo e trate-a como uma promessa a ser conferida, não como um fato.
3. Para cada promessa, procure no schema o que a confirma ou a contradiz. Promessa contradita pelo schema é ponto fora da lei.
4. Confira também o caminho inverso: tratamento de dados que existe no schema e que o termo não informa.
5. Verifique se as próprias cláusulas do termo contrariam algum dos trechos da LGPD fornecidos.

Regras para os pontos:
- Cada item de "points_outside_law" descreve um único problema, com a evidência concreta (tabela e coluna, ou a cláusula do termo) e o artigo violado.
- Só aponte como fora da lei o que tiver evidência nos documentos. Informação apenas ausente vai em "recommendations".
- Só inclua em "points_correct" o que o schema confirma, não o que o termo apenas promete.
- Se houver algum ponto fora da lei, "overall_status" não pode ser "COMPLIANT".

"""
ANALYSIS_PROMPTS = {
    "atual": PromptTemplates.ANALYZE_SCHEMA_TERMS_STRUCTURED,
    "novo": PromptTemplates.ANALYZE_SCHEMA_TERMS_STRUCTURED.replace(_CRITERIOS, _METODO + _CRITERIOS),
}
DEFAULT_ANALYSIS_PROMPT = "atual"


def build_structured_schema_terms_prompt(
    lgpd_context: str,
    schema_sql: str,
    terms_text: str,
    version: str | None = None,
) -> str:
    """Constrói prompt para análise estruturada de schema + termo contra a LGPD."""
    return ANALYSIS_PROMPTS[version or DEFAULT_ANALYSIS_PROMPT].format(
        lgpd_context=lgpd_context,
        schema_sql=schema_sql,
        terms_text=terms_text,
    )


def build_report_answer_prompt(report_context: str, question: str) -> str:
    """Constrói prompt para responder uma pergunta com base em trechos do relatório de compliance."""
    return PromptTemplates.ANSWER_REPORT_QUESTION.format(
        report_context=report_context,
        question=question,
    )


def build_golden_dataset_prompt(report_context: str, num_questions: int) -> str:
    """Constrói prompt para gerar um golden dataset (pergunta + resposta de referência) a partir
    do relatório de compliance publicado, para uso na avaliação RAGAS."""
    return PromptTemplates.GENERATE_GOLDEN_DATASET.format(
        report_context=report_context,
        num_questions=num_questions,
    )
