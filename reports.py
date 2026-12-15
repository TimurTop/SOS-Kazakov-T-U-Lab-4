"""reports.py — генерация отчётов в PDF / DOCX / XLSX / ODT.

Принципы:
    * Никаких зависимостей от БД / FastAPI — только чистые данные.
    * Report/ReportSection/ReportRow — иммутабельные dataclass'ы.
    * Каждый writer возвращает bytes; формат и MIME выбираются в render().
"""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from typing import Iterable, Mapping, Sequence
from xml.sax.saxutils import escape as xml_escape


# ============================================================
# Иммутабельные модели
# ============================================================
@dataclass(frozen=True)
class ReportRow:
    cells: tuple[str, ...]


@dataclass(frozen=True)
class ReportSection:
    title: str
    headers: tuple[str, ...]
    rows: tuple[ReportRow, ...]
    footers: tuple[ReportRow, ...] = ()


@dataclass(frozen=True)
class Report:
    title: str
    subtitle: str
    sections: tuple[ReportSection, ...]


# ============================================================
# Билдеры (чистые функции: data → Report)
# ============================================================
def build_orders_report(
    orders: Iterable[Mapping], *, from_date: str, to_date: str
) -> Report:
    rows = []
    total = 0.0
    for o in orders:
        customer = o["customer_name"] or o["customer_email"] or f"#{o['customer_id']}"
        rows.append(ReportRow(cells=(
            str(o["id"]),
            customer,
            str(o["created_at"]),
            str(o["status"]),
            f'{o["total_amount"]:.2f} {o["currency"]}',
        )))
        total += o["total_amount"]
    return Report(
        title="Отчёт по заказам",
        subtitle=f"Период: {from_date} — {to_date}",
        sections=(ReportSection(
            title="Заказы",
            headers=("ID", "Покупатель", "Дата", "Статус", "Сумма"),
            rows=tuple(rows),
            footers=(ReportRow(cells=("", "", "", "Итого:", f"{total:.2f}")),),
        ),),
    )


def build_sales_report(
    *, period: str, from_date: str, to_date: str,
    by_status: Sequence[Mapping],
    by_day: Sequence[Mapping],
    top_games: Sequence[Mapping],
) -> Report:
    status_rows = tuple(
        ReportRow(cells=(str(r["status"]), str(r["cnt"]), f'{r["total"] or 0:.2f}'))
        for r in by_status
    )
    day_rows = tuple(
        ReportRow(cells=(str(r["day"]), str(r["cnt"]), f'{r["total"] or 0:.2f}'))
        for r in by_day
    )
    top_rows = tuple(
        ReportRow(cells=(str(i + 1), str(r["name"]), str(r["sold"]), f'{r["total"] or 0:.2f}'))
        for i, r in enumerate(top_games)
    )
    paid_revenue = sum((r["total"] or 0) for r in by_status if r["status"] == "paid")
    return Report(
        title="Отчёт по продажам",
        subtitle=f"Период ({period}): {from_date} — {to_date}",
        sections=(
            ReportSection(
                title="Сводка по статусам",
                headers=("Статус", "Кол-во", "Сумма"),
                rows=status_rows,
                footers=(ReportRow(cells=("Оплачено (итого)", "", f"{paid_revenue:.2f}")),),
            ),
            ReportSection(
                title="Динамика по дням",
                headers=("Дата", "Кол-во", "Сумма"),
                rows=day_rows,
            ),
            ReportSection(
                title="Топ-10 игр",
                headers=("#", "Игра", "Продано", "Сумма"),
                rows=top_rows,
            ),
        ),
    )


def build_customer_orders_report(
    *, customer: Mapping, orders: Sequence[Mapping],
    order_items_by_order: Mapping[int, Sequence[Mapping]],
) -> Report:
    order_rows = []
    total = 0.0
    for o in orders:
        order_rows.append(ReportRow(cells=(
            str(o["id"]),
            str(o["created_at"]),
            str(o["status"]),
            f'{o["total_amount"]:.2f} {o["currency"]}',
        )))
        total += o["total_amount"]

    item_sections = []
    for o in orders:
        items = order_items_by_order.get(o["id"], ())
        if not items:
            continue
        item_sections.append(ReportSection(
            title=f"Заказ #{o['id']} ({o['status']})",
            headers=("Игра", "Цена"),
            rows=tuple(
                ReportRow(cells=(str(it["game_name_snapshot"]),
                                 f'{it["price_snapshot"]:.2f}'))
                for it in items
            ),
        ))

    return Report(
        title=f"Отчёт по заказам клиента #{customer['id']}",
        subtitle=f"{customer['username']} <{customer['email']}> — заказов: {len(orders)}",
        sections=(
            ReportSection(
                title="Заказы",
                headers=("ID", "Дата", "Статус", "Сумма"),
                rows=tuple(order_rows),
                footers=(ReportRow(cells=("", "", "Итого:", f"{total:.2f}")),),
            ),
            *item_sections,
        ),
    )


# ============================================================
# PDF
# ============================================================
def _pdf_font() -> str:
    """Пытается зарегистрировать TTF-шрифт с поддержкой кириллицы."""
    import os
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    env = os.environ.get("REPORT_PDF_FONT")
    candidates: list[str] = [env] if env else []
    candidates += [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "C:/Windows/Fonts/Arial.ttf",
        "C:/Windows/Fonts/DejaVuSans.ttf",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont("ReportFont", path))
                return "ReportFont"
            except Exception:
                continue
    return "Helvetica"  # без кириллицы — но хотя бы работает


def to_pdf(report: Report) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer, Table,
                                    TableStyle)

    font = _pdf_font()
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("RT", parent=styles["Title"], fontName=font, fontSize=18)
    sub_style = ParagraphStyle("RS", parent=styles["Normal"], fontName=font, fontSize=10)
    sec_style = ParagraphStyle("RH", parent=styles["Heading2"], fontName=font, fontSize=13)
    cell_style = ParagraphStyle("RC", parent=styles["Normal"], fontName=font, fontSize=8)
    hdr_style = ParagraphStyle("RHc", parent=styles["Normal"], fontName=font, fontSize=9)

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=report.title)
    story = [
        Paragraph(xml_escape(report.title), title_style),
        Paragraph(xml_escape(report.subtitle), sub_style),
        Spacer(1, 14),
    ]

    for sec in report.sections:
        if sec.title:
            story.append(Paragraph(xml_escape(sec.title), sec_style))
            story.append(Spacer(1, 6))

        data = [[Paragraph(xml_escape(str(h)), hdr_style) for h in sec.headers]]
        for r in sec.rows:
            data.append([Paragraph(xml_escape(str(c)), cell_style) for c in r.cells])
        for f in sec.footers:
            data.append([Paragraph(xml_escape(str(c)), cell_style) for c in f.cells])

        tbl = Table(data, repeatRows=1)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#3a3a3a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f2f2")]),
        ]))
        story.append(tbl)
        story.append(Spacer(1, 14))

    doc.build(story)
    return buf.getvalue()


# ============================================================
# XLSX
# ============================================================
def _safe_sheet_name(name: str) -> str:
    for ch in '[]:*?/\\':
        name = name.replace(ch, "_")
    return (name or "Report")[:31]


def to_xlsx(report: Report) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = _safe_sheet_name(report.title)

    ws.cell(row=1, column=1, value=report.title).font = Font(bold=True, size=14)
    ws.cell(row=2, column=1, value=report.subtitle).font = Font(italic=True, size=10)

    row = 4
    for sec in report.sections:
        if sec.title:
            ws.cell(row=row, column=1, value=sec.title).font = Font(bold=True, size=12)
            row += 1
        for i, h in enumerate(sec.headers, 1):
            c = ws.cell(row=row, column=i, value=str(h))
            c.font = Font(bold=True, color="FFFFFFFF")
            c.fill = PatternFill("solid", fgColor="FF3A3A3A")
            c.alignment = Alignment(horizontal="center")
        row += 1
        for r in sec.rows:
            for i, v in enumerate(r.cells, 1):
                ws.cell(row=row, column=i, value=str(v))
            row += 1
        for f in sec.footers:
            for i, v in enumerate(f.cells, 1):
                c = ws.cell(row=row, column=i, value=str(v))
                c.font = Font(bold=True)
            row += 1
        row += 1  # пустая строка между секциями

    for col_idx in range(1, ws.max_column + 1):
        max_len = 0
        for row_idx in range(1, ws.max_row + 1):
            v = ws.cell(row=row_idx, column=col_idx).value
            if v is not None:
                max_len = max(max_len, len(str(v)))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 2, 45)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ============================================================
# DOCX
# ============================================================
def to_docx(report: Report) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading(report.title, level=1)
    doc.add_paragraph(report.subtitle)

    for sec in report.sections:
        if sec.title:
            doc.add_heading(sec.title, level=2)
        tbl = doc.add_table(rows=1, cols=len(sec.headers))
        try:
            tbl.style = "Light Grid Accent 1"
        except KeyError:
            tbl.style = "Table Grid"

        hdr = tbl.rows[0].cells
        for i, h in enumerate(sec.headers):
            hdr[i].text = str(h)

        for r in sec.rows:
            cells = tbl.add_row().cells
            for i, v in enumerate(r.cells):
                cells[i].text = str(v)

        for f in sec.footers:
            cells = tbl.add_row().cells
            for i, v in enumerate(f.cells):
                cells[i].text = str(v)

        doc.add_paragraph()

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ============================================================
# ODT
# ============================================================
def to_odt(report: Report) -> bytes:
    from odf.opendocument import OpenDocumentText
    from odf.style import Style, TableCellProperties, TextProperties
    from odf.table import Table, TableCell, TableRow
    from odf.text import H, P

    doc = OpenDocumentText()

    hdr_cell_style = Style(name="HdrCell", family="table-cell")
    hdr_cell_style.addElement(TableCellProperties(backgroundcolor="#333333"))
    doc.automaticstyles.addElement(hdr_cell_style)

    hdr_text_style = Style(name="HdrText", family="text")
    hdr_text_style.addElement(TextProperties(fontweight="bold", color="#ffffff"))
    doc.automaticstyles.addElement(hdr_text_style)

    bold_style = Style(name="BoldText", family="text")
    bold_style.addElement(TextProperties(fontweight="bold"))
    doc.automaticstyles.addElement(bold_style)

    doc.text.addElement(H(outlinelevel=1, text=report.title))
    doc.text.addElement(P(text=report.subtitle))

    for idx, sec in enumerate(report.sections):
        if sec.title:
            doc.text.addElement(H(outlinelevel=2, text=sec.title))

        tbl = Table(name=f"Table{idx}")

        tr = TableRow()
        for h in sec.headers:
            tc = TableCell(stylename=hdr_cell_style)
            tc.addElement(P(text=str(h), stylename=hdr_text_style))
            tr.addElement(tc)
        tbl.addElement(tr)

        for r in sec.rows:
            tr = TableRow()
            for v in r.cells:
                tc = TableCell()
                tc.addElement(P(text=str(v)))
                tr.addElement(tc)
            tbl.addElement(tr)

        for f in sec.footers:
            tr = TableRow()
            for v in f.cells:
                tc = TableCell()
                tc.addElement(P(text=str(v), stylename=bold_style))
                tr.addElement(tc)
            tbl.addElement(tr)

        doc.text.addElement(tbl)
        doc.text.addElement(P(text=""))

    buf = BytesIO()
    doc.save(buf)  # odfpy поддерживает file-like объекты
    return buf.getvalue()


# ============================================================
# Роутер форматов
# ============================================================
FORMATTERS = {
    "xlsx": (to_xlsx,
             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    "docx": (to_docx,
             "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
    "pdf":  (to_pdf, "application/pdf", "pdf"),
    "odt":  (to_odt, "application/vnd.oasis.opendocument.text", "odt"),
}


def render(report: Report, fmt: str) -> tuple[bytes, str, str]:
    """Возвращает (bytes, mime, ext) для указанного формата."""
    if fmt not in FORMATTERS:
        raise ValueError(f"Unsupported format: {fmt!r}")
    fn, mime, ext = FORMATTERS[fmt]
    return fn(report), mime, ext