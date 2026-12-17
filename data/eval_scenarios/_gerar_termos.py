"""Gera termo_compromisso.pdf e termo_compromisso.docx de cada cenário a partir do termo.md (fonte única).

Uso (em projects/rag): poetry run python data/eval_scenarios/_gerar_termos.py
Requer o grupo dev do Poetry (python-docx). O texto extraído dos dois arquivos deve bater com o termo.md
(verificado em tests/test_eval_scenarios.py).
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime
from pathlib import Path

from docx import Document
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate

SCENARIOS_DIR = Path(__file__).resolve().parent
# Data fixa nos metadados e nas entradas do zip do .docx: o arquivo regenerado é idêntico byte a byte.
FIXED_DATE = datetime(2026, 1, 1)


def _blocks(markdown: str) -> list[tuple[str, str]]:
    """Divide o termo.md em blocos (título, seção ou parágrafo), um por linha não vazia."""
    blocks: list[tuple[str, str]] = []
    for line in markdown.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("## "):
            blocks.append(("h2", line[3:]))
        elif line.startswith("# "):
            blocks.append(("h1", line[2:]))
        else:
            blocks.append(("p", line))
    return blocks


def _write_pdf(blocks: list[tuple[str, str]], target: Path, title: str) -> None:
    styles = getSampleStyleSheet()
    style_by_kind = {
        "h1": ParagraphStyle("T", parent=styles["Title"], fontSize=14, spaceAfter=14),
        "h2": ParagraphStyle("H2", parent=styles["Heading2"], fontSize=11, spaceBefore=12, spaceAfter=6),
        "p": ParagraphStyle(
            "B", parent=styles["BodyText"], fontSize=10, leading=14, alignment=TA_JUSTIFY, spaceAfter=8
        ),
    }
    doc = SimpleDocTemplate(
        str(target),
        pagesize=A4,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        title=title,
        invariant=True,  # sem data de criação nem id aleatório: o PDF regenerado é idêntico
    )
    doc.build([Paragraph(text, style_by_kind[kind]) for kind, text in blocks])


def _write_docx(blocks: list[tuple[str, str]], target: Path) -> None:
    document = Document()
    for kind, text in blocks:
        if kind == "h1":
            document.add_heading(text, level=0)
        elif kind == "h2":
            document.add_heading(text, level=1)
        else:
            document.add_paragraph(text)
    document.core_properties.created = FIXED_DATE
    document.core_properties.modified = FIXED_DATE
    document.core_properties.last_modified_by = ""
    document.core_properties.revision = 1

    buffer = io.BytesIO()
    document.save(buffer)
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as source, zipfile.ZipFile(target, "w") as output:
        for entry in source.infolist():
            fixed = zipfile.ZipInfo(entry.filename, date_time=FIXED_DATE.timetuple()[:6])
            fixed.compress_type = zipfile.ZIP_DEFLATED
            output.writestr(fixed, source.read(entry.filename))


def main() -> None:
    for termo_md in sorted(SCENARIOS_DIR.glob("*/termo.md")):
        blocks = _blocks(termo_md.read_text(encoding="utf-8"))
        title = next(text for kind, text in blocks if kind == "h1")
        _write_pdf(blocks, termo_md.parent / "termo_compromisso.pdf", title)
        _write_docx(blocks, termo_md.parent / "termo_compromisso.docx")
        print(f"gerados: {termo_md.parent.name}/termo_compromisso.pdf e .docx")


if __name__ == "__main__":
    main()
