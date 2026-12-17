from __future__ import annotations

import html
import logging
import re
from io import BytesIO
from pathlib import Path
from uuid import UUID

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.models.legal_chunk import LegalChunk
from app.models.legal_document import LegalDocument, LegalDocumentProcessingStatusEnum
from app.prompts.lgpd_analysis import build_structured_schema_terms_prompt
from app.repositories.knowledge_bases_repository import mark_edited_if_published
from app.repositories.legal_documents_repository import (
    archive_active_reports_for_knowledge_base,
    mark_report_completed,
    mark_report_failed,
    save_compliance_report_chunks,
    start_compliance_report,
)
from app.legal.articles import parse_citations
from app.schemas.lgpd_compliance import ApplicableArticle, CitacaoDescartada, LgpdComplianceResponse
from app.services.document_processing import ContextLimitExceeded, call_ollama_json, request_embeddings_batch
from app.services.lgpd_retrieval import (
    PromptTruncated,
    RetrievedProvision,
    DEFAULT_CHARS_PER_TOKEN,
    build_legal_context,
    check_generation,
    check_prompt_fits,
    ingested_index,
)
from app.services.llm_json import extract_json_object

logger = logging.getLogger(__name__)

# Campos que o serviço calcula (feature 003): ignorados se vierem do LLM.
_COMPUTED_REPORT_FIELDS = {"report_id", "citacoes_descartadas"}
_COMPUTED_ARTICLE_FIELDS = {"fundamentos"}


def parse_llm_report(payload: dict) -> LgpdComplianceResponse:
    """Valida o JSON do LLM descartando campos que o schema não conhece (FR-014 da 002).

    Modelos locais às vezes acrescentam chaves (ex.: `additional_information`); o schema público continua
    com extra="forbid", então os extras são removidos aqui. Campo obrigatório ausente ou de tipo errado
    continua falhando. `report_id` nunca vem do LLM: é definido ao persistir o relatório.
    """
    known = set(LgpdComplianceResponse.model_fields) - _COMPUTED_REPORT_FIELDS
    cleaned = {key: value for key, value in payload.items() if key in known}
    articles = cleaned.get("applicable_articles")
    if isinstance(articles, list):
        article_fields = set(ApplicableArticle.model_fields) - _COMPUTED_ARTICLE_FIELDS
        cleaned["applicable_articles"] = [
            {key: value for key, value in item.items() if key in article_fields} if isinstance(item, dict) else item
            for item in articles
        ]
    return LgpdComplianceResponse.model_validate(cleaned)


def validate_applicable_articles(
    report: LgpdComplianceResponse,
    retrieved: list[RetrievedProvision],
    ingested: dict[str, set[str]],
) -> LgpdComplianceResponse:
    """Mantém só artigos vigentes e recuperados, com os trechos que os fundamentam; registra os demais
    em `citacoes_descartadas` (FR-005, FR-006, research D7). Pontos, riscos e recomendações não mudam.

    `ingested`: rótulo do artigo → incisos do caput ingeridos. Citação com inciso só fica se aquele
    inciso foi recuperado (decisão do usuário no review: não fundamentar um inciso com outro)."""
    by_article: dict[str, list[RetrievedProvision]] = {}
    for provision in sorted(retrieved, key=lambda p: p.position):
        by_article.setdefault(provision.article_label, []).append(provision)

    kept: list[ApplicableArticle] = []
    discarded: list[CitacaoDescartada] = list(report.citacoes_descartadas)
    for item in report.applicable_articles:
        # Citação com vários dispositivos ("Art. 7º, I e V"): fica se algum existe e foi recuperado, e os
        # fundamentos são os de todos os recuperados.
        existing = [
            (label, inciso)
            for label, inciso in parse_citations(item.article)
            if label in ingested and (inciso is None or inciso in ingested[label])
        ]
        if not existing:
            discarded.append(
                CitacaoDescartada(article=item.article, description=item.description, motivo="inexistente")
            )
            continue
        fundamentos: list[str] = []
        for label, inciso in existing:
            provisions = by_article.get(label, [])
            if inciso:
                # Só o inciso do caput ("Art. 52, I"), não o de mesmo número num § ("Art. 52, § 1º, I").
                provisions = [p for p in provisions if p.reference.split(", ")[1:] == [inciso]]
            fundamentos.extend(p.reference for p in provisions if p.reference not in fundamentos)
        if not fundamentos:
            discarded.append(
                CitacaoDescartada(article=item.article, description=item.description, motivo="nao_recuperado")
            )
            continue
        kept.append(item.model_copy(update={"fundamentos": fundamentos}))

    return report.model_copy(update={"applicable_articles": kept, "citacoes_descartadas": discarded})


_EMPTY_SECTION_TEXT = {
    "Resumo executivo": "Resumo não informado.",
    "Pontos corretos": "Nenhum ponto correto identificado.",
    "Pontos fora da lei": "Nenhum ponto fora da lei identificado.",
    "Artigos da LGPD aplicáveis": "Nenhum artigo aplicável identificado.",
    "Riscos": "Nenhum risco identificado.",
    "Recomendações": "Nenhuma recomendação identificada.",
}

ReportItem = tuple[str, str | None, str]  # (seção, artigo, conteúdo)


def _article_item_text(item: ApplicableArticle) -> str:
    text = f"{item.article}: {item.description}"
    if item.fundamentos:
        text += f" (fundamentos: {'; '.join(item.fundamentos)})"
    return text


def build_report_items(report: LgpdComplianceResponse) -> list[ReportItem]:
    """Um item por achado, na ordem do relatório (FR-007 da 003): é a unidade indexada para o chat.
    Seção vazia vira um item com o texto padrão, para o chat saber que não há achados ali."""
    by_section: list[tuple[str, list[tuple[str | None, str]]]] = [
        ("Resumo executivo", [(None, report.summary.strip())] if report.summary.strip() else []),
        ("Pontos corretos", [(None, text) for text in report.points_correct]),
        ("Pontos fora da lei", [(None, text) for text in report.points_outside_law]),
        (
            "Artigos da LGPD aplicáveis",
            [(item.article, _article_item_text(item)) for item in report.applicable_articles],
        ),
        ("Riscos", [(None, text) for text in report.risks]),
        ("Recomendações", [(None, text) for text in report.recommendations]),
    ]
    items: list[ReportItem] = []
    for section, entries in by_section:
        entries = [(article, text.strip()) for article, text in entries if text and text.strip()]
        if not entries:
            entries = [(None, _EMPTY_SECTION_TEXT[section])]
        items.extend((section, article, text) for article, text in entries)
    return items


def _group_items(items: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Agrupa (seção, texto) consecutivos da mesma seção, preservando a ordem."""
    sections: list[tuple[str, str]] = []
    for section, text in items:
        if sections and sections[-1][0] == section:
            sections[-1] = (section, f"{sections[-1][1]}\n{text}")
        else:
            sections.append((section, text))
    return sections


def build_report_sections(report: LgpdComplianceResponse) -> list[tuple[str, str]]:
    """Seções do relatório para HTML/PDF: os itens agrupados por seção."""
    return _group_items([(section, text) for section, _, text in build_report_items(report)])


def _finalize_completed_report(
    db: Session,
    report: LgpdComplianceResponse,
    *,
    legal_document_id: UUID,
    knowledge_base_id: UUID,
) -> None:
    """Grava as seções/embeddings do relatório já gerado pelo LLM no LegalDocument PENDING
    criado antecipadamente, arquiva o relatório COMPLETED anterior (se houver) e marca este
    como COMPLETED. Se qualquer etapa falhar, nada é persistido (rollback) e o relatório
    anterior, se existia, permanece intacto e ativo."""
    try:
        archive_active_reports_for_knowledge_base(db, knowledge_base_id=knowledge_base_id)
        mark_edited_if_published(db, knowledge_base_id=knowledge_base_id)
        items = build_report_items(report)
        embeddings = request_embeddings_batch([text for _, _, text in items])
        save_compliance_report_chunks(
            db,
            legal_document_id=legal_document_id,
            items=[
                (section, article, text, vector)
                for (section, article, text), vector in zip(items, embeddings, strict=True)
            ],
        )

        result_payload = report.model_dump(mode="json")
        result_payload["report_id"] = str(legal_document_id)
        mark_report_completed(db, legal_document_id=legal_document_id, result=result_payload)
    except Exception:
        db.rollback()
        raise


def _render_section_body(section_content: str) -> str:
    if not section_content or not section_content.strip():
        return "<p>Nenhum conteúdo informado.</p>"

    lines = [line.strip() for line in section_content.splitlines()]
    bullets: list[str] = []
    paragraphs: list[str] = []

    for line in lines:
        if not line:
            continue
        if line.startswith("- ") or line.startswith("* "):
            bullets.append(f"<li>{html.escape(line[2:])}</li>")
        else:
            paragraphs.append(f"<p>{html.escape(line).replace(chr(10), '<br/>')}</p>")

    if bullets:
        paragraphs.append(f"<ul>{''.join(bullets)}</ul>")

    return "\n".join(paragraphs) if paragraphs else "<p>Nenhum conteúdo informado.</p>"


def build_readable_report_html(report_title: str, sections: list[tuple[str, str]]) -> str:
    safe_title = html.escape(report_title)
    rendered_sections = "\n".join(
        (
            f"<section><h2>{html.escape(section_title)}</h2>{_render_section_body(section_content)}</section>"
            for section_title, section_content in sections
        )
    )
    return f"""<!doctype html>
<html lang=\"pt-BR\">
  <head>
    <meta charset=\"utf-8\" />
    <title>{safe_title}</title>
    <style>
      body {{ font-family: Arial, sans-serif; color: #1f2937; margin: 32px; line-height: 1.6; }}
      h1 {{ font-size: 2rem; margin-bottom: 16px; }}
      h2 {{ font-size: 1.2rem; color: #0f172a; margin-top: 24px; }}
      section {{ border-bottom: 1px solid #e5e7eb; padding-bottom: 16px; margin-bottom: 16px; }}
      p {{ margin: 8px 0; }}
      ul {{ margin: 8px 0 8px 20px; padding-left: 20px; }}
      li {{ margin-bottom: 6px; }}
    </style>
  </head>
  <body>
    <h1>{safe_title}</h1>
    {rendered_sections}
  </body>
</html>"""


def build_readable_report_pdf(report_title: str, sections: list[tuple[str, str]]) -> bytes:
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, title=report_title, author="RAG LGPD")
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="SectionTitle", parent=styles["Heading2"], textColor=colors.HexColor("#0f172a"), spaceAfter=10
        )
    )
    styles.add(ParagraphStyle(name="SimpleBody", parent=styles["BodyText"], fontSize=10, leading=14, spaceAfter=6))

    story = [Paragraph(report_title, styles["Title"]), Spacer(1, 20)]

    for section_title, section_content in sections:
        story.append(Paragraph(f"<b>{html.escape(section_title)}</b>", styles["SectionTitle"]))
        for line in section_content.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            story.append(Paragraph(html.escape(stripped).replace("- ", "• "), styles["SimpleBody"]))
        story.append(Spacer(1, 12))

    doc.build(story)
    return buffer.getvalue()


def get_report_sections_by_id(db: Session, report_id: str | UUID) -> tuple[str, list[tuple[str, str]]]:
    legal_document = db.get(LegalDocument, report_id)
    if legal_document is None:
        raise LookupError(f"Relatório não encontrado: {report_id}")
    if legal_document.processing_status != LegalDocumentProcessingStatusEnum.COMPLETED:
        raise LookupError(f"Relatório ainda não está pronto (status: {legal_document.processing_status.value})")

    rows = (
        db.execute(
            select(LegalChunk)
            .where(LegalChunk.document_id == legal_document.id)
            .order_by(LegalChunk.created_at.asc(), LegalChunk.id.asc())
        )
        .scalars()
        .all()
    )
    # Relatórios da 003 em diante: um chunk por item, com a seção em `section` (reagrupados aqui).
    # Relatórios anteriores: um chunk por seção, com o título em `article` e `section` vazio.
    items = [(row.section or row.article or "Relatório", row.content or "") for row in rows]
    return legal_document.title, _group_items(items)


def slugify_report_name(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return normalized[:80] or "relatorio-lgpd"


def start_lgpd_compliance_analysis(
    db: Session,
    *,
    knowledge_base_id: UUID,
    schema_file_name: str,
    terms_file_name: str,
) -> LegalDocument:
    """Cria (síncrono, rápido, sem chamar o LLM) o registro PENDING que rastreia a análise.
    Chame isso na própria requisição HTTP, depois dispare `run_lgpd_compliance_analysis`
    em background com o id retornado. O título vem dos nomes dos arquivos enviados, não de um
    campo digitado à parte."""
    schema_stem = Path(schema_file_name).stem
    terms_stem = Path(terms_file_name).stem
    title = f"Relatório de Compliance LGPD - {schema_stem} + {terms_stem}"
    return start_compliance_report(
        db,
        knowledge_base_id=knowledge_base_id,
        title=title,
        version="report-v1",
        schema_file_name=schema_file_name,
        terms_file_name=terms_file_name,
    )


# Margem sobre a razão real medida, na nova tentativa depois de uma contagem exata do modelo.
_RATIO_SAFETY = 0.95


def _generate_report_response(
    db: Session, *, schema_sql: str, terms_text: str
) -> tuple[dict, list[RetrievedProvision], dict[str, set[str]]]:
    """Monta o prompt com os trechos recuperados e gera a resposta sem nenhum corte silencioso (FR-004).

    O orçamento é dividido por estimativa; o modelo dá a contagem exata (recusa com `truncate: false` ou
    `prompt_eval_count`). Se a estimativa errou para menos (ex.: SQL denso), refaz uma vez com a razão
    caracteres/token real; se ainda não couber, a análise falha com a contagem do modelo."""
    template = build_structured_schema_terms_prompt(lgpd_context="", schema_sql="", terms_text="")
    ingested = ingested_index(db)
    chars_per_token = DEFAULT_CHARS_PER_TOKEN
    for attempt in (1, 2):
        lgpd_context, retrieved = build_legal_context(
            db, schema_sql=schema_sql, terms_text=terms_text, fixed_prompt=template, chars_per_token=chars_per_token
        )
        prompt = build_structured_schema_terms_prompt(
            lgpd_context=lgpd_context, schema_sql=schema_sql, terms_text=terms_text
        )
        check_prompt_fits(prompt, chars_per_token)
        db.rollback()  # não segura transação (nem lock em lgpd_provisions) durante a geração, que leva minutos
        try:
            response = call_ollama_json(
                "/api/generate",
                {
                    "model": settings.llm_model,
                    "prompt": prompt,
                    "stream": False,
                    # JSON garantido pelo Ollama: sem isso o mistral às vezes devolve JSON inválido (medido).
                    "format": "json",
                    "options": {"num_predict": settings.llm_answer_reserve_tokens},
                },
                strict_context=True,
            )
            check_generation(response)
            logger.info(
                "Geração da análise: %s tokens de prompt, %s de resposta (teto %d), contexto %d",
                response.get("prompt_eval_count"),
                response.get("eval_count"),
                settings.llm_answer_reserve_tokens,
                settings.llm_num_ctx,
            )
            return response, retrieved, ingested
        except (ContextLimitExceeded, PromptTruncated) as exc:
            real_tokens = exc.requested_tokens if isinstance(exc, ContextLimitExceeded) else exc.prompt_tokens
            if attempt == 2 or not real_tokens:
                raise
            chars_per_token = len(prompt) / real_tokens * _RATIO_SAFETY
            logger.info("Contagem real acima da estimativa; nova tentativa com %.2f caracteres/token", chars_per_token)
    raise AssertionError("inalcançável")


def run_lgpd_compliance_analysis(
    database_url: str,
    *,
    legal_document_id: UUID,
    schema_sql: str,
    terms_text: str,
    knowledge_base_id: UUID,
) -> None:
    """Executa a chamada bloqueante ao LLM e finaliza o LegalDocument PENDING. Roda via
    BackgroundTasks com sua própria engine/sessão, já que a sessão da requisição HTTP não
    existe mais quando esta função é chamada."""
    engine = create_engine(database_url, pool_pre_ping=True)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = session_factory()
    try:
        response, retrieved, ingested = _generate_report_response(db, schema_sql=schema_sql, terms_text=terms_text)
        llm_text = str(response.get("response", "")).strip()
        payload = extract_json_object(llm_text)
        report = validate_applicable_articles(parse_llm_report(payload), retrieved, ingested)
        logger.info(
            "Análise LGPD: %d artigos mantidos, %d citações descartadas",
            len(report.applicable_articles),
            len(report.citacoes_descartadas),
        )
        _finalize_completed_report(db, report, legal_document_id=legal_document_id, knowledge_base_id=knowledge_base_id)
    except Exception as exc:  # noqa: BLE001 - background task must capture any processing failure
        try:
            mark_report_failed(db, legal_document_id=legal_document_id, error_message=str(exc))
        except Exception:
            db.rollback()
    finally:
        db.close()
        engine.dispose()
