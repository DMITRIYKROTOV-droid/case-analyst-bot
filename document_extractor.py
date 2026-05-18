"""Text extraction from DOCX (legal case) and PDF (contract)."""
from __future__ import annotations

from pathlib import Path

import pdfplumber
from docx import Document


def extract_docx_text(path: str | Path) -> str:
    """Extract plain text from a .docx file, preserving paragraph and table content."""
    doc = Document(str(path))
    parts: list[str] = []

    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if text:
            parts.append(text)

    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
            if row_text:
                parts.append(row_text)

    return "\n".join(parts).strip()


def extract_pdf_text(path: str | Path) -> str:
    """Extract plain text from a .pdf file page by page."""
    parts: list[str] = []
    with pdfplumber.open(str(path)) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            page_text = page.extract_text() or ""
            page_text = page_text.strip()
            if page_text:
                parts.append(f"[Страница {i}]\n{page_text}")
    return "\n\n".join(parts).strip()


def truncate(text: str, max_chars: int) -> str:
    """Trim text to a maximum size to keep LLM context manageable."""
    if len(text) <= max_chars:
        return text
    head = max_chars - 200
    return text[:head] + "\n\n[... текст обрезан из-за ограничения длины ...]"
