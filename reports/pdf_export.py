"""PDF files for the reports (changes request 7, decision D75).

Landscape A4. Every page has the institute name and address, the report title, the filters that were
applied, the date range and when the file was made and by whom; each table repeats its header row on
every page, totals are bold, and the footer shows "Page x of y". The figures are the same ones the CSV
file holds, formatted the way the page shows them (``formats.format_value``).

reportlab's built-in fonts cover Western European text. If a TrueType font with wider coverage is found
on the machine (DejaVu Sans or Arial) it is used instead, so names with other accents print correctly.
"""
import io
import os
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table as PdfTable, TableStyle

from .formats import format_value

TEAL = colors.HexColor("#17707a")
LIGHT = colors.HexColor("#e9f3f4")
LINE = colors.HexColor("#c9d6da")
MARGIN = 12 * mm
MAX_CELL = 600  # characters kept in one cell, so one long reason cannot swallow a page

FONT_CANDIDATES = [
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
]
_fonts = None


def fonts():
    """``(regular, bold)`` font names: a wide-coverage TrueType pair when available, else Helvetica."""
    global _fonts
    if _fonts is None:
        _fonts = ("Helvetica", "Helvetica-Bold")
        for regular, bold in FONT_CANDIDATES:
            if os.path.exists(regular) and os.path.exists(bold):
                try:
                    pdfmetrics.registerFont(TTFont("VS-Regular", regular))
                    pdfmetrics.registerFont(TTFont("VS-Bold", bold))
                    _fonts = ("VS-Regular", "VS-Bold")
                    break
                except Exception:  # a broken font file must not break reports
                    continue
    return _fonts


class NumberedCanvas(pdfcanvas.Canvas):
    """Draws the footer after the page count is known ("Page 2 of 5")."""

    footer = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self._footer(total)
            super().showPage()
        super().save()

    def _footer(self, total):
        regular = fonts()[0]
        width, _ = landscape(A4)
        self.setStrokeColor(LINE)
        self.line(MARGIN, 11 * mm, width - MARGIN, 11 * mm)
        self.setFont(regular, 7.5)
        self.setFillColor(colors.HexColor("#51646d"))
        self.drawString(MARGIN, 7 * mm, self.footer)
        self.drawRightString(width - MARGIN, 7 * mm, f"Page {self._pageNumber} of {total}")


def _text(value):
    text = "" if value is None else str(value)
    return escape(text if len(text) <= MAX_CELL else text[:MAX_CELL] + "...")


def _widths(table, available, size=7):
    """Column widths measured with the real font. Every column first gets room for its longest unbreakable
    word (so "Approved" never splits; dates, numbers stay on one line), then the space left is shared in
    proportion to how much more text each column would like."""
    regular, bold = fonts()
    width = lambda text, font: pdfmetrics.stringWidth(text, font, size) + 7
    minimum, wanted = [], []
    for column in table.columns:
        texts = [str(format_value(column.kind, r.get(column.key))) for r in table.rows[:300]]
        head_words = [width(w, bold) for w in column.label.split()]
        if column.kind in ("date", "month", "days", "int", "pct", "hours"):
            cells = [width(t, regular) for t in texts]  # never wrapped
        else:
            cells = [width(w[:26], regular) for t in texts for w in t.split()]
        need = max(head_words + cells + [20])
        full = max([width(t[:70], regular) for t in texts] + [width(column.label, bold) * 0.6, need])
        minimum.append(need)
        wanted.append(max(full, need))
    if sum(wanted) <= available:
        return [w * available / sum(wanted) for w in wanted]
    spare = max(available - sum(minimum), 0)
    extra = [w - m for w, m in zip(wanted, minimum)]
    total = sum(extra) or 1
    widths = [m + spare * e / total for m, e in zip(minimum, extra)]
    return [w * available / sum(widths) for w in widths] if sum(widths) > available else widths


def _table_flowables(table, regular, bold, size, available):
    head = ParagraphStyle("h", fontName=bold, fontSize=size, leading=size + 1.5, textColor=colors.white)
    body = ParagraphStyle("b", fontName=regular, fontSize=size, leading=size + 1.5)
    right = ParagraphStyle("r", parent=body, alignment=2)
    right_bold = ParagraphStyle("rb", parent=right, fontName=bold)
    bold_style = ParagraphStyle("bb", parent=body, fontName=bold)

    def cell(column, value, *, total=False):
        style = (right_bold if total else right) if column.numeric else (bold_style if total else body)
        return Paragraph(_text(format_value(column.kind, value)), style)

    data = [[Paragraph(_text(c.label), ParagraphStyle("hh", parent=head, alignment=2 if c.numeric else 0)) for c in table.columns]]
    for row in table.rows:
        data.append([cell(c, row.get(c.key)) for c in table.columns])
    if table.totals:
        data.append([
            Paragraph("Total", bold_style) if i == 0 else cell(c, table.totals.get(c.key), total=True)
            for i, c in enumerate(table.columns)
        ])
    pdf = PdfTable(data, colWidths=_widths(table, available, size), repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), TEAL), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.25, LINE), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f6f9fa")]),
    ]
    if table.totals:
        style.append(("BACKGROUND", (0, len(data) - 1), (-1, len(data) - 1), LIGHT))
    pdf.setStyle(TableStyle(style))
    return pdf


def render(*, title, tables, institute, address, filter_lines, date_line, generated_by, generated_at, notes=()):
    """The finished PDF as bytes. ``tables`` are ``services.Table`` objects."""
    regular, bold = fonts()
    buffer = io.BytesIO()
    page = landscape(A4)
    available = page[0] - 2 * MARGIN
    doc = SimpleDocTemplate(
        buffer, pagesize=page, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=16 * mm,
        title=title, author=institute,
    )
    name = ParagraphStyle("name", fontName=bold, fontSize=15, leading=18, textColor=TEAL)
    small = ParagraphStyle("small", fontName=regular, fontSize=8, leading=10.5, textColor=colors.HexColor("#33454d"))
    h1 = ParagraphStyle("h1", fontName=bold, fontSize=13, leading=16, spaceBefore=4)
    h2 = ParagraphStyle("h2", fontName=bold, fontSize=10, leading=13, spaceBefore=8, spaceAfter=3)
    story = [Paragraph(_text(institute), name)]
    if address:
        story.append(Paragraph(_text(address), small))
    story += [Spacer(1, 3), Paragraph(_text(title), h1), Spacer(1, 2)]
    story.append(Paragraph(f"<b>Date range:</b> {_text(date_line)}", small))
    for line in filter_lines:
        story.append(Paragraph(_text(line), small))
    story.append(Paragraph(
        f"<b>Generated:</b> {generated_at:%d %b %Y, %H:%M} by {_text(generated_by)}", small))
    for note in notes:
        story.append(Paragraph(_text(note), small))
    story.append(Spacer(1, 4))
    for table in tables:
        size = 6.3 if len(table.columns) > 13 else 7 if len(table.columns) > 9 else 8
        if len(tables) > 1 or table.title != title:
            story.append(Paragraph(_text(table.title), h2))
        if table.note:
            story.append(Paragraph(_text(table.note), small))
            story.append(Spacer(1, 2))
        if table.rows:
            story.append(_table_flowables(table, regular, bold, size, available))
        else:
            story.append(Paragraph("Nothing to show for these choices.", small))
        story.append(Spacer(1, 6))

    class Canvas(NumberedCanvas):
        footer = f"{institute}  |  {title}"

    doc.build(story, canvasmaker=Canvas)
    return buffer.getvalue()
