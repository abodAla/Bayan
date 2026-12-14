"""Optional, offline Arabic PDF renderer for the report snapshot.

Arabic text is reshaped and reordered per wrapped line for visual RTL output.
This is not a tagged PDF and visual-order extraction may differ from logical
Arabic text. The trusted font path is set by deployment, never by HTTP input.
"""

import hashlib
import io
import unicodedata
from pathlib import Path

from app.services.report_export import ExportError, ExportSheet

MAX_PAGES = 200
MARGIN = 38
FONT_SIZE = 10
LEADING = 15
MAX_COLUMNS_PER_BAND = 3


def render_pdf(sheets: list[ExportSheet], font_path: Path) -> bytes:
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        from reportlab.lib.colors import HexColor
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas
    except ImportError as exc:
        raise ExportError("Optional PDF exporter dependencies are unavailable") from exc

    path = Path(font_path)
    if not path.is_file() or path.suffix.lower() != ".ttf":
        raise ExportError("A trusted Arabic-capable TTF font is required")
    if path.stat().st_size > 10 * 1024 * 1024:
        raise ExportError("PDF font exceeds size limit")
    font = "Bayan-" + hashlib.sha256(path.read_bytes()).hexdigest()[:20]
    pdfmetrics.registerFont(TTFont(font, str(path)))
    cmap = pdfmetrics.getFont(font).face.charWidths
    reshaper = arabic_reshaper.ArabicReshaper(configuration={
        "delete_harakat": False,
        "shift_harakat_position": True,
        "support_ligatures": False,
    })

    def visual(text: str) -> str:
        # Prevent unsupported explicit direction/control characters from being
        # interpreted as visual commands. Do not silently change source values.
        if any(unicodedata.category(c) in ("Cc", "Cf") for c in text):
            raise ExportError("Unsupported control character in PDF text")
        rtl = any(unicodedata.bidirectional(c) in ("R", "AL") for c in text)
        shaped = get_display(reshaper.reshape(text), base_dir="R" if rtl else "L")
        if any(ord(c) not in cmap for c in shaped):
            raise ExportError("Configured PDF font lacks required glyphs")
        return shaped

    def measure(text: str, size: float) -> float:
        return pdfmetrics.stringWidth(visual(text), font, size)

    def wrap(text: str, width: float, size: float = FONT_SIZE) -> list[str]:
        """Wrap in logical order before Arabic shaping; never clip a long cell."""
        lines = []
        for paragraph in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            paragraph = paragraph.replace("\t", "    ")
            current = ""
            for word in paragraph.split(" "):
                candidate = f"{current} {word}" if current else word
                if measure(candidate, size) <= width:
                    current = candidate
                    continue
                if current:
                    lines.append(current)
                    current = ""
                # Long uninterrupted strings (IDs or exact decimals) wrap
                # rather than being truncated or rendered outside the margin.
                chunk = ""
                for char in word:
                    if chunk and measure(chunk + char, size) > width:
                        lines.append(chunk)
                        chunk = char
                    else:
                        chunk += char
                current = chunk
            lines.append(current)
        return lines or [""]

    output = io.BytesIO()
    width, height = landscape(A4)
    pdf = canvas.Canvas(output, pagesize=(width, height), pageCompression=1)
    pdf.setTitle("BAYAN report")
    pdf.setAuthor("BAYAN")
    content_width = width - 2 * MARGIN
    page = 0
    y = 0.0

    def new_page() -> None:
        nonlocal page, y
        if page:
            pdf.showPage()
        page += 1
        if page > MAX_PAGES:
            raise ExportError("Report exceeds PDF page limit")
        pdf.setFont(font, 14)
        pdf.setFillColor(HexColor("#17354A"))
        pdf.drawRightString(width - MARGIN, height - MARGIN, visual("بيان | التقرير المؤسسي"))
        pdf.setStrokeColor(HexColor("#CBD5E1"))
        pdf.line(MARGIN, height - MARGIN - 12, width - MARGIN, height - MARGIN - 12)
        pdf.setFont(font, 9)
        pdf.drawRightString(width - MARGIN, 21, visual(f"صفحة {page}"))
        y = height - MARGIN - 31

    def text_line(text: str, right: float, baseline: float, size: float = FONT_SIZE) -> None:
        pdf.setFont(font, size)
        pdf.drawRightString(right, baseline, visual(text))

    def heading(title: str) -> None:
        nonlocal y
        pdf.setFillColor(HexColor("#17354A"))
        for line in wrap(title, content_width, 13):
            if y < MARGIN + 25:
                new_page()
            text_line(line, width - MARGIN, y, 13)
            y -= 19
        y -= 6

    def printable(value) -> str:
        if value is None:
            return "—"
        if isinstance(value, bool):
            return "نعم" if value else "لا"
        return str(value)

    new_page()
    for sheet_index, sheet in enumerate(sheets):
        if sheet_index:
            new_page()
        heading(sheet.title)
        # Wide tables are split horizontally into bands of three data columns.
        # The same row number is repeated in each band, preserving alignment.
        for start in range(0, len(sheet.columns), MAX_COLUMNS_PER_BAND):
            if start:
                new_page()
                heading(sheet.title)
            stop = min(start + MAX_COLUMNS_PER_BAND, len(sheet.columns))
            headings = ("صف", *sheet.columns[start:stop])
            index_width = 52
            cell_width = (content_width - index_width) / (stop - start)
            widths = [index_width] + [cell_width] * (stop - start)
            rights = [width - MARGIN - sum(widths[:i]) for i in range(len(widths))]

            def cell_lines(row) -> list[list[str]]:
                return [wrap(printable(v), w - 12)
                        for v, w in zip(row, widths, strict=True)]

            headers = cell_lines(headings)
            header_height = max(map(len, headers)) * LEADING + 10
            if header_height > (height - 2 * MARGIN) / 3:
                raise ExportError("PDF table header is too tall")

            def draw_chunk(lines: list[list[str]], count: int, header: bool, shade: bool):
                nonlocal y
                row_height = count * LEADING + 10
                pdf.setFillColor(HexColor(
                    "#17354A" if header else "#F1F5F9" if shade else "#FFFFFF"
                ))
                pdf.rect(MARGIN, y - row_height, content_width, row_height,
                         fill=1, stroke=0)
                pdf.setFillColor(HexColor("#FFFFFF" if header else "#172B3A"))
                for right, column in zip(rights, lines, strict=True):
                    for i, line in enumerate(column):
                        text_line(line, right - 6, y - 14 - i * LEADING)
                y -= row_height

            def table_header() -> None:
                if y - header_height < MARGIN + 25:
                    new_page()
                draw_chunk(headers, max(map(len, headers)), True, False)

            table_header()
            for number, row in enumerate(sheet.rows, 1):
                lines = cell_lines((str(number), *row[start:stop]))
                total = max(map(len, lines))
                cursor = 0
                while cursor < total:
                    capacity = int((y - MARGIN - 10) // LEADING)
                    if capacity <= 0:
                        new_page()
                        table_header()
                        capacity = int((y - MARGIN - 10) // LEADING)
                    count = min(total - cursor, capacity)
                    chunk = [column[cursor:cursor + count] for column in lines]
                    if cursor and not chunk[0]:
                        chunk[0] = [str(number)]
                    draw_chunk(chunk, count, False, number % 2 == 0)
                    cursor += count
                    if cursor < total:
                        new_page()
                        table_header()
    pdf.save()
    return output.getvalue()
