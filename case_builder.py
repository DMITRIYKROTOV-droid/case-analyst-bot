"""LLM-powered legal case generator and .docx builder."""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import requests
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
from docx.shared import Pt, RGBColor, Cm

from config import Settings

logger = logging.getLogger("case_analyst_bot.case_builder")

# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

CASE_SYSTEM_PROMPT = (
    "Ты — опытный юрист-аналитик. Твоя задача — по описанию правовой проблемы "
    "заполнить шаблон нормативной цепочки (A → B → C) и полный шаблон кейса "
    "(11 разделов). Ответ — строго валидный JSON без markdown-обёрток."
)

CASE_USER_TEMPLATE = """По описанию правовой проблемы заполни оба шаблона.

=== ОПИСАНИЕ ПРОБЛЕМЫ ===
{problem}

Верни ответ СТРОГО в следующем JSON-формате (без пояснений, без markdown, без ```):

{{
  "case_name": "Название кейса",
  "regulation_area": "Сфера регулирования",
  "sub_area": "Подсфера / тип вопроса",
  "target_question": "Целевой вопрос: какой потенциальный разрыв проверяется",

  "chain": {{
    "level_a": {{
      "document": "Документ (напр. Конституция РФ)",
      "norm": "Норма / статья",
      "content": "Краткое содержание",
      "function": "Функция в цепочке"
    }},
    "level_b": {{
      "document": "Документ (напр. ГК РФ)",
      "norms": "Нормы / статьи",
      "content": "Краткое содержание",
      "function": "Функция в цепочке"
    }},
    "level_c": {{
      "document": "Документ / акт / правила",
      "points": "Пункты / формулировки",
      "establishes": "Что устанавливает",
      "function": "Функция в цепочке"
    }}
  }},

  "subject_of_analysis": "Краткое описание проблемы (2–3 предложения)",

  "semantic_hierarchy": {{
    "level_a_protects": "Уровень А охраняет:",
    "level_b_fixes": "Уровень В закрепляет:",
    "level_c_defines": "Уровень С определяет:",
    "gap_result": "Итог (потенциальный разрыв):"
  }},

  "entities": {{
    "subjects": "Субъекты",
    "object": "Объект регулирования",
    "right": "Право (интерес)",
    "obligations": "Обязанности",
    "procedure": "Процедура",
    "conditions": "Условия",
    "restrictions": "Ограничения"
  }},

  "relations": [
    "Связь 1",
    "Связь 2",
    "Связь 3",
    "Потенциальный разрыв возникает между…"
  ],

  "hypothesis": "Гипотеза о наличии несоразмерного ограничения (2–3 предложения)",

  "analytical_comparison": {{
    "level_b_provides": "На уровне В предусмотрено:",
    "level_c_establishes": "На уровне С установлено:",
    "comparison": "Сопоставление:"
  }},

  "gap_character": {{
    "gap_type": "компенсационный | информационный | процедурный",
    "risk": "Описание риска"
  }},

  "conclusion": {{
    "gap_possible_if": "Потенциальный разрыв возможен, если…",
    "restrictions_allowed_if": "Применение ограничений допустимо, если…",
    "result_depends_on": "Итог зависит от…"
  }},

  "final_formulation": [
    "…уровень направлен на…",
    "…уровень допускает…",
    "Потенциальная проблема возникает, если…",
    "Это может нарушать…"
  ]
}}

Требования:
- Все нормы должны быть реальными (реальные статьи, реальные документы).
- Весь текст — на русском языке.
- Ответ должен быть валидным JSON."""


# ---------------------------------------------------------------------------
# LLM call
# ---------------------------------------------------------------------------

def _extract_json(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", raw, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(raw[start:end + 1])
    raise ValueError("LLM response did not contain valid JSON:\n" + raw[:500])


def generate_case_data(problem: str, settings: Settings) -> dict[str, Any]:
    """Call the LLM to fill in the case and chain templates."""
    url = settings.llm_url
    headers = {
        "Authorization": f"Bearer {settings.routerai_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.llm_model,
        "messages": [
            {"role": "system", "content": CASE_SYSTEM_PROMPT},
            {"role": "user", "content": CASE_USER_TEMPLATE.format(problem=problem)},
        ],
        "temperature": 0.3,
    }
    proxies = None
    if settings.llm_proxy:
        proxies = {"http": settings.llm_proxy, "https": settings.llm_proxy}

    max_attempts = 3
    response: requests.Response | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            response = requests.post(
                url, headers=headers, json=payload,
                timeout=settings.llm_timeout, proxies=proxies,
            )
            response.raise_for_status()
            break
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
                requests.exceptions.SSLError) as exc:
            if attempt == max_attempts:
                raise RuntimeError(f"LLM request failed after {max_attempts} attempts: {exc}") from exc
            backoff = 2 ** attempt
            logger.warning("Attempt %d/%d failed (%s). Retry in %ds…", attempt, max_attempts, exc, backoff)
            time.sleep(backoff)
        except requests.exceptions.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status and (status >= 500 or status == 429) and attempt < max_attempts:
                backoff = 2 ** attempt
                logger.warning("HTTP %s attempt %d/%d. Retry in %ds…", status, attempt, max_attempts, backoff)
                time.sleep(backoff)
                continue
            raise

    assert response is not None
    result = response.json()
    try:
        content = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected LLM response: {json.dumps(result)[:500]}") from exc

    return _extract_json(content)


# ---------------------------------------------------------------------------
# DOCX builder helpers
# ---------------------------------------------------------------------------

def _set_heading(doc: Document, text: str, level: int = 1) -> None:
    p = doc.add_heading(text, level=level)
    run = p.runs[0] if p.runs else p.add_run(text)
    run.font.color.rgb = RGBColor(0x1F, 0x3B, 0x73)


def _add_table_row(table, label: str, value: str) -> None:
    row = table.add_row()
    row.cells[0].text = label
    row.cells[0].paragraphs[0].runs[0].bold = True
    row.cells[1].text = value or "—"


def _shade_header(table) -> None:
    """Apply blue background to first row of table."""
    for cell in table.rows[0].cells:
        tc = cell._tc
        tcPr = tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), "1F3B73")
        tcPr.append(shd)
        for para in cell.paragraphs:
            for run in para.runs:
                run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                run.bold = True


# ---------------------------------------------------------------------------
# Main builder
# ---------------------------------------------------------------------------

def build_case_docx(data: dict[str, Any], output_path: str | Path) -> Path:
    """Render the LLM-generated case data into a .docx file."""
    output_path = Path(output_path)
    doc = Document()

    # Page margins
    for section in doc.sections:
        section.top_margin = Cm(2)
        section.bottom_margin = Cm(2)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(2.5)

    # ---- Title ----
    title = doc.add_heading(data.get("case_name", "Юридический кейс"), 0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if title.runs:
        title.runs[0].font.color.rgb = RGBColor(0x1F, 0x3B, 0x73)

    doc.add_paragraph(
        f"Дата формирования: {datetime.now().strftime('%d.%m.%Y %H:%M')}"
    ).runs[0].font.color.rgb = RGBColor(0x80, 0x80, 0x80)
    doc.add_paragraph()

    # ---- 1. Идентификационные данные ----
    _set_heading(doc, "1. Идентификационные данные")
    tbl = doc.add_table(rows=1, cols=2)
    tbl.style = "Table Grid"
    tbl.rows[0].cells[0].text = "Поле"
    tbl.rows[0].cells[1].text = "Значение"
    _shade_header(tbl)
    tbl.columns[0].width = Cm(5)
    tbl.columns[1].width = Cm(11)
    for label, key in [
        ("Название кейса", "case_name"),
        ("Сфера регулирования", "regulation_area"),
        ("Подсфера / тип вопроса", "sub_area"),
    ]:
        _add_table_row(tbl, label, data.get(key, "—"))
    doc.add_paragraph()

    # ---- 2. Предмет анализа ----
    _set_heading(doc, "2. Предмет анализа")
    doc.add_paragraph(data.get("subject_of_analysis", "—"))
    doc.add_paragraph()

    # ---- 3. Нормативная цепочка (A → B → C) ----
    _set_heading(doc, "3. Нормативная цепочка (A → B → C)")
    doc.add_paragraph(
        "Целевой вопрос: " + data.get("target_question", "—")
    ).runs[0].italic = True
    doc.add_paragraph()

    chain = data.get("chain", {})
    chain_table = doc.add_table(rows=1, cols=4)
    chain_table.style = "Table Grid"
    for i, h in enumerate(["Уровень", "Документ / Норма", "Краткое содержание", "Функция"]):
        cell = chain_table.rows[0].cells[i]
        cell.text = h
    _shade_header(chain_table)

    level_a = chain.get("level_a", {})
    row = chain_table.add_row()
    row.cells[0].text = "A — Верхний принцип"
    row.cells[0].paragraphs[0].runs[0].bold = True
    row.cells[1].text = f"{level_a.get('document','—')}\n{level_a.get('norm','—')}"
    row.cells[2].text = level_a.get("content", "—")
    row.cells[3].text = level_a.get("function", "—")

    level_b = chain.get("level_b", {})
    row = chain_table.add_row()
    row.cells[0].text = "B — Средний механизм"
    row.cells[0].paragraphs[0].runs[0].bold = True
    row.cells[1].text = f"{level_b.get('document','—')}\n{level_b.get('norms','—')}"
    row.cells[2].text = level_b.get("content", "—")
    row.cells[3].text = level_b.get("function", "—")

    level_c = chain.get("level_c", {})
    row = chain_table.add_row()
    row.cells[0].text = "C — Нижняя конкретизация"
    row.cells[0].paragraphs[0].runs[0].bold = True
    row.cells[1].text = f"{level_c.get('document','—')}\n{level_c.get('points','—')}"
    row.cells[2].text = level_c.get("establishes", "—")
    row.cells[3].text = level_c.get("function", "—")

    doc.add_paragraph()

    # ---- 4. Смысловая иерархия ----
    _set_heading(doc, "4. Смысловая иерархия")
    hier = data.get("semantic_hierarchy", {})
    for label, key in [
        ("Уровень А охраняет", "level_a_protects"),
        ("Уровень В закрепляет", "level_b_fixes"),
        ("Уровень С определяет", "level_c_defines"),
        ("Итог (потенциальный разрыв)", "gap_result"),
    ]:
        p = doc.add_paragraph(style="List Bullet")
        run = p.add_run(label + ": ")
        run.bold = True
        p.add_run(hier.get(key, "—"))
    doc.add_paragraph()

    # ---- 5. Выделение сущностей ----
    _set_heading(doc, "5. Выделение сущностей")
    entities = data.get("entities", {})
    ent_table = doc.add_table(rows=1, cols=2)
    ent_table.style = "Table Grid"
    ent_table.rows[0].cells[0].text = "Категория"
    ent_table.rows[0].cells[1].text = "Содержание"
    _shade_header(ent_table)
    for label, key in [
        ("Субъекты", "subjects"),
        ("Объект регулирования", "object"),
        ("Право (интерес)", "right"),
        ("Обязанности", "obligations"),
        ("Процедура", "procedure"),
        ("Условия", "conditions"),
        ("Ограничения", "restrictions"),
    ]:
        _add_table_row(ent_table, label, entities.get(key, "—"))
    doc.add_paragraph()

    # ---- 6. Формализация связей ----
    _set_heading(doc, "6. Формализация связей")
    for i, rel in enumerate(data.get("relations", []), start=1):
        p = doc.add_paragraph(style="List Number")
        p.add_run(rel or "—")
    doc.add_paragraph()

    # ---- 7. Гипотеза ----
    _set_heading(doc, "7. Гипотеза о наличии несоразмерного ограничения")
    doc.add_paragraph(data.get("hypothesis", "—"))
    doc.add_paragraph()

    # ---- 8. Аналитическое сравнение ----
    _set_heading(doc, "8. Аналитическое сравнение")
    comp = data.get("analytical_comparison", {})
    for label, key in [
        ("На уровне В предусмотрено", "level_b_provides"),
        ("На уровне С установлено", "level_c_establishes"),
        ("Сопоставление", "comparison"),
    ]:
        p = doc.add_paragraph(style="List Bullet")
        run = p.add_run(label + ": ")
        run.bold = True
        p.add_run(comp.get(key, "—"))
    doc.add_paragraph()

    # ---- 9. Характер возможного несоответствия ----
    _set_heading(doc, "9. Характер возможного несоответствия")
    gap_char = data.get("gap_character", {})
    p = doc.add_paragraph(style="List Bullet")
    p.add_run("Тип разрыва: ").bold = True
    p.add_run(gap_char.get("gap_type", "—"))
    p = doc.add_paragraph(style="List Bullet")
    p.add_run("Риск: ").bold = True
    p.add_run(gap_char.get("risk", "—"))
    doc.add_paragraph()

    # ---- 10. Вывод ----
    _set_heading(doc, "10. Вывод (с учётом оговорок)")
    conc = data.get("conclusion", {})
    for label, key in [
        ("Потенциальный разрыв возможен, если", "gap_possible_if"),
        ("Применение ограничений допустимо, если", "restrictions_allowed_if"),
        ("Итог зависит от", "result_depends_on"),
    ]:
        p = doc.add_paragraph(style="List Bullet")
        run = p.add_run(label + ": ")
        run.bold = True
        p.add_run(conc.get(key, "—"))
    doc.add_paragraph()

    # ---- 11. Итоговая формулировка ----
    _set_heading(doc, "11. Итоговая формулировка")
    for item in data.get("final_formulation", []):
        p = doc.add_paragraph(style="List Bullet")
        p.add_run(item or "—")

    doc.save(str(output_path))
    return output_path
