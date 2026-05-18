"""PDF report builder for gap-analysis output."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    LongTable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    TableStyle,
)

_FONT_REGULAR = "ReportFont"
_FONT_BOLD = "ReportFont-Bold"
_FONTS_REGISTERED = False


def _register_fonts() -> None:
    """Register Cyrillic-capable fonts, falling back to built-ins if unavailable."""
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return

    # Common locations for DejaVu Sans (ships with many Linux / Python distros
    # and is often shipped alongside matplotlib). We also try Windows fonts.
    candidates_regular = [
        r"C:\Windows\Fonts\DejaVuSans.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\ARIAL.TTF",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/Library/Fonts/Arial.ttf",
    ]
    candidates_bold = [
        r"C:\Windows\Fonts\DejaVuSans-Bold.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\ARIALBD.TTF",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/Library/Fonts/Arial Bold.ttf",
    ]

    regular_path = next((p for p in candidates_regular if Path(p).exists()), None)
    bold_path = next((p for p in candidates_bold if Path(p).exists()), None)

    if not regular_path:
        raise RuntimeError(
            "Не найден TTF-шрифт с поддержкой кириллицы. "
            "Установите DejaVu Sans или Arial и перезапустите бота."
        )

    pdfmetrics.registerFont(TTFont(_FONT_REGULAR, regular_path))
    pdfmetrics.registerFont(TTFont(_FONT_BOLD, bold_path or regular_path))

    _FONTS_REGISTERED = True


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    normal = ParagraphStyle(
        "RuNormal",
        parent=base["Normal"],
        fontName=_FONT_REGULAR,
        fontSize=10,
        leading=13,
        alignment=TA_LEFT,
    )
    small = ParagraphStyle(
        "RuSmall",
        parent=normal,
        fontSize=9,
        leading=11,
    )
    title = ParagraphStyle(
        "RuTitle",
        parent=base["Title"],
        fontName=_FONT_BOLD,
        fontSize=18,
        leading=22,
        spaceAfter=12,
    )
    h2 = ParagraphStyle(
        "RuH2",
        parent=base["Heading2"],
        fontName=_FONT_BOLD,
        fontSize=13,
        leading=16,
        spaceBefore=10,
        spaceAfter=6,
        textColor=colors.HexColor("#1f3b73"),
    )
    meta = ParagraphStyle(
        "RuMeta",
        parent=normal,
        fontSize=9,
        leading=11,
        textColor=colors.grey,
    )
    return {"normal": normal, "small": small, "title": title, "h2": h2, "meta": meta}


def _severity_color(severity: str) -> colors.Color:
    s = (severity or "").strip().lower()
    if s.startswith("выс") or s == "high":
        return colors.HexColor("#d9534f")
    if s.startswith("сред") or s == "medium":
        return colors.HexColor("#f0ad4e")
    if s.startswith("низ") or s == "low":
        return colors.HexColor("#5cb85c")
    return colors.grey


def build_report(
    analysis: dict[str, Any],
    output_path: str | Path,
    case_filename: str = "",
    contract_filename: str = "",
) -> Path:
    """Render the analysis dict into a PDF file and return its path."""
    _register_fonts()
    styles = _styles()
    output_path = Path(output_path)

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=1.8 * cm,
        rightMargin=1.8 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        title="Отчёт: разрывы между договором и кейсом",
    )

    story: list[Any] = []

    story.append(Paragraph("Отчёт о разрывах между договором и юридическим кейсом", styles["title"]))
    meta_lines = [
        f"Дата формирования: {datetime.now().strftime('%d.%m.%Y %H:%M')}",
    ]
    if case_filename:
        meta_lines.append(f"Кейс: {case_filename}")
    if contract_filename:
        meta_lines.append(f"Договор: {contract_filename}")
    story.append(Paragraph("<br/>".join(meta_lines), styles["meta"]))
    story.append(Spacer(1, 0.6 * cm))

    case_summary = (analysis.get("case_summary") or "").strip() or "—"
    contract_summary = (analysis.get("contract_summary") or "").strip() or "—"

    story.append(Paragraph("Резюме кейса", styles["h2"]))
    story.append(Paragraph(case_summary, styles["normal"]))
    story.append(Spacer(1, 0.3 * cm))

    story.append(Paragraph("Резюме договора", styles["h2"]))
    story.append(Paragraph(contract_summary, styles["normal"]))
    story.append(Spacer(1, 0.3 * cm))

    story.append(Paragraph("Чек-лист разрывов", styles["h2"]))

    checklist = analysis.get("checklist") or []
    if not checklist:
        story.append(Paragraph("LLM не вернул ни одного пункта для чек-листа.", styles["normal"]))
    else:
        header = [
            Paragraph("<b>№</b>", styles["small"]),
            Paragraph("<b>Пункт кейса</b>", styles["small"]),
            Paragraph("<b>Пункт договора</b>", styles["small"]),
            Paragraph("<b>Разрыв</b>", styles["small"]),
            Paragraph("<b>Риск</b>", styles["small"]),
            Paragraph("<b>Рекомендация</b>", styles["small"]),
        ]
        rows: list[list[Any]] = [header]
        severities: list[str] = []

        for idx, item in enumerate(checklist, start=1):
            case_point = str(item.get("case_point", "") or "—")
            contract_point = str(item.get("contract_point", "") or "—")
            gap = str(item.get("gap", "") or "—")
            severity = str(item.get("severity", "") or "—")
            recommendation = str(item.get("recommendation", "") or "—")
            severities.append(severity)

            rows.append(
                [
                    Paragraph(str(idx), styles["small"]),
                    Paragraph(case_point, styles["small"]),
                    Paragraph(contract_point, styles["small"]),
                    Paragraph(gap, styles["small"]),
                    Paragraph(severity, styles["small"]),
                    Paragraph(recommendation, styles["small"]),
                ]
            )

        col_widths = [0.8 * cm, 3.6 * cm, 3.6 * cm, 3.6 * cm, 1.8 * cm, 3.6 * cm]
        table = LongTable(rows, colWidths=col_widths, repeatRows=1)

        table_style = TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f3b73")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, -1), _FONT_REGULAR),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7fb")]),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )

        # Tint severity column by risk level.
        for row_idx, sev in enumerate(severities, start=1):
            table_style.add("BACKGROUND", (4, row_idx), (4, row_idx), _severity_color(sev))
            table_style.add("TEXTCOLOR", (4, row_idx), (4, row_idx), colors.white)

        table.setStyle(table_style)
        story.append(table)

    story.append(Spacer(1, 0.5 * cm))
    story.append(PageBreak())

    story.append(Paragraph("Общий вывод", styles["h2"]))
    conclusion = (analysis.get("overall_conclusion") or "").strip() or "—"
    story.append(Paragraph(conclusion, styles["normal"]))

    doc.build(story)
    return output_path
