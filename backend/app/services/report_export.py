"""Internal report file renderers. NOT an HTTP endpoint or authorization check.

Call only after a server-owned report has been loaded and its resource grants,
ownership and export permission have been revalidated. Do not accept client
ReportPayloads as authorization. Export exactly the report snapshot, not hidden
rows or a new SQL query. Optional PDF/XLSX dependencies are loaded on demand.
"""

import csv
import io
import math
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from app.schemas.chat import ReportPayload

ExportFormat = Literal["csv", "xlsx", "pdf"]
CellValue = str | bool | int | float | None
MAX_CELLS = 25_000
MAX_CELL_CHARS = 16_000
MAX_TEXT_CHARS = 750_000
MAX_FILE_BYTES = 12 * 1024 * 1024
MAX_SHEETS = 24
_MEDIA = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}
_XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


class ExportError(ValueError):
    """A controlled export failure; never return a partial/corrupt file."""


@dataclass(frozen=True, slots=True)
class ExportFile:
    content: bytes
    media_type: str
    filename: str


@dataclass(frozen=True, slots=True)
class ExportSheet:
    name: str
    title: str
    columns: tuple[str, ...]
    rows: tuple[tuple[CellValue, ...], ...]


def _sheet(name: str, title: str, columns, rows) -> ExportSheet:
    return ExportSheet(name, title, tuple(columns), tuple(tuple(row) for row in rows))


def _validate_sheets(sheets: list[ExportSheet]) -> None:
    if not 1 <= len(sheets) <= MAX_SHEETS:
        raise ExportError("Report exceeds sheet limit")
    cells = characters = 0
    for sheet in sheets:
        if not sheet.columns or len(sheet.columns) > 64:
            raise ExportError("Report exceeds column limit")
        if len(set(sheet.columns)) != len(sheet.columns):
            raise ExportError("Duplicate report table columns")
        if len(sheet.title) > MAX_CELL_CHARS or _XML_INVALID.search(sheet.title):
            raise ExportError("Report title is too long or contains invalid characters")
        characters += len(sheet.title)
        for row in (sheet.columns, *sheet.rows):
            if len(row) != len(sheet.columns):
                raise ExportError("Report table shape is inconsistent")
            cells += len(row)
            if cells > MAX_CELLS:
                raise ExportError("Report exceeds cell limit")
            for cell in row:
                if cell is None or type(cell) is bool:
                    continue
                if type(cell) is int:
                    if cell.bit_length() > 6000:
                        raise ExportError("Integer exceeds export limit")
                    text = str(cell)
                elif type(cell) is float:
                    if not math.isfinite(cell):
                        raise ExportError("Nonfinite report value")
                    text = str(cell)
                elif isinstance(cell, str):
                    text = cell
                else:
                    raise ExportError("Unsupported report cell")
                if len(text) > MAX_CELL_CHARS or _XML_INVALID.search(text):
                    raise ExportError("Report cell is too long or contains invalid characters")
                characters += len(text)
                if characters > MAX_TEXT_CHARS:
                    raise ExportError("Report exceeds text limit")


def report_sheets(report: ReportPayload) -> list[ExportSheet]:
    """Single loss-aware export layout shared by every renderer.

    The snapshot includes only the bounded report tables. In particular the
    report's truncated flag and all warnings survive conversion.
    """
    summary = [
        ("العنوان", report.title),
        ("الملخص", report.summary),
        ("الفترة", report.period),
        ("معرّف التقرير", report.report_id),
        ("النطاق", "هذا الملف يعكس محتوى التقرير فقط؛ لا يسترجع صفوفًا إضافية."),
    ]
    summary.extend(
        (f"جدول {i} — مقتطع أو معاينة", table.truncated)
        for i, table in enumerate(report.tables, 1)
    )
    sheets = [_sheet("Summary", "الملخص", ("البند", "القيمة"), summary)]
    if report.sections:
        sheets.append(_sheet(
            "Sections", "أقسام التقرير", ("العنوان", "النص"),
            [(section.title, section.text) for section in report.sections],
        ))
    if report.metrics:
        sheets.append(_sheet(
            "Metrics", "المؤشرات الدقيقة",
            ("المؤشر", "القيمة", "الوحدة", "العملية", "الحالة", "النطاق",
             "الفترة السابقة", "القيمة السابقة", "الفترة الحالية", "القيمة الحالية"),
            [
                (m.label, m.value, m.unit, m.operation, m.status, m.scope,
                 m.comparison.previous_label if m.comparison else None,
                 m.comparison.previous_value if m.comparison else None,
                 m.comparison.current_label if m.comparison else None,
                 m.comparison.current_value if m.comparison else None)
                for m in report.metrics
            ],
        ))
    for i, table in enumerate(report.tables, 1):
        if not table.columns:
            if table.rows:
                raise ExportError("Report table has rows without columns")
            continue
        sheets.append(_sheet(f"Table_{i:02d}", f"جدول {i}", table.columns, table.rows))
    for i, chart in enumerate(report.charts, 1):
        if chart.type == "scatter":
            rows = [
                (chart.id, chart.type, chart.x_label, chart.y_label, chart.unit,
                 series.name, point.x, point.y)
                for series in chart.series for point in (series.points or [])
            ]
            columns = ("معرّف الرسم", "النوع", "المحور س", "المحور ص", "الوحدة",
                       "السلسلة", "س", "ص")
        else:
            rows = [
                (chart.id, chart.type, chart.x_label, chart.y_label, chart.unit,
                 series.name, category, value)
                for series in chart.series
                for category, value in zip(chart.categories, series.values or [], strict=True)
            ]
            columns = ("معرّف الرسم", "النوع", "المحور س", "المحور ص", "الوحدة",
                       "السلسلة", "الفئة", "القيمة")
        sheets.append(_sheet(f"Chart_{i:02d}", chart.title, columns, rows))
    if report.citations:
        sheets.append(_sheet(
            "Sources", "المصادر",
            ("المستند", "المعرّف", "القسم", "الصفحة", "المقتطف", "التطابق"),
            [(c.doc_title, c.doc_id, c.section, c.page, c.excerpt, c.score)
             for c in report.citations],
        ))
    if report.warnings:
        sheets.append(_sheet(
            "Warnings", "القيود والتنبيهات", ("الرمز", "التنبيه"),
            [(w.code, w.message) for w in report.warnings],
        ))
    _validate_sheets(sheets)
    return sheets


def _csv_cell(value: CellValue) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if not isinstance(value, str):
        return str(value)
    # Account for leading whitespace, invisible controls and Unicode width
    # variants. Quoting alone does not prevent spreadsheet formula injection.
    normalized = unicodedata.normalize("NFKC", value)
    stripped = normalized.lstrip()
    stripped = "".join(
        char for char in stripped if unicodedata.category(char) not in ("Cf", "Cc")
    ).lstrip()
    if (
        stripped.startswith(("=", "+", "-", "@"))
        or normalized.startswith(("\t", "\r", "\n"))
        or normalized != normalized.lstrip()
        or (normalized and unicodedata.category(normalized[0]) in ("Cc", "Cf"))
    ):
        return "'" + value
    return value


def _value_type(value: CellValue) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "text"
    return "number"


def _csv(sheets: list[ExportSheet]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    # Long-form layout includes every report block without variable-width rows.
    # A separate type column distinguishes null from empty text.
    writer.writerow(["sheet", "title", "row", "column", "value_type", "value"])
    for sheet in sheets:
        for i, row in enumerate(sheet.rows, 1):
            for header, value in zip(sheet.columns, row, strict=True):
                writer.writerow([
                    sheet.name, _csv_cell(sheet.title), i, _csv_cell(header),
                    _value_type(value), _csv_cell(value),
                ])
    # BOM is an output encoding choice, not a tracked source file encoding.
    return output.getvalue().encode("utf-8-sig")


def _excel_value(value: CellValue) -> CellValue:
    """Excel's 15 significant digit limit is stricter than JSON's integer limit."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return str(value) if len(str(abs(value))) > 15 else value
    text = str(value)
    number = Decimal(text).normalize()
    if len(number.as_tuple().digits) > 15 or (
        number and (number.adjusted() < -307 or number.adjusted() > 307)
    ):
        return text
    return value


def _xlsx(sheets: list[ExportSheet]) -> bytes:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise ExportError("Optional XLSX exporter dependencies are unavailable") from exc

    workbook = Workbook()
    workbook.remove(workbook.active)
    for block in sheets:
        sheet = workbook.create_sheet(block.name)
        sheet.sheet_view.rightToLeft = True
        sheet.freeze_panes = "A3"
        for i, row in enumerate(((block.title,), block.columns, *block.rows), 1):
            for j, original in enumerate(row, 1):
                value = _excel_value(original)
                cell = sheet.cell(row=i, column=j, value=value)
                if isinstance(value, str):
                    # Explicit string type overrides formula/error inference, even
                    # for "=...", "#REF!", URL-like strings or long decimals.
                    cell.data_type = "s"
                    cell.number_format = "@"
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if i <= 2:
                    cell.fill = PatternFill("solid", fgColor="17354A")
                    cell.font = Font(bold=True, color="FFFFFF")
                elif i % 2 == 0:
                    cell.fill = PatternFill("solid", fgColor="F1F5F9")
            if i == 1:
                sheet.row_dimensions[i].height = 30
        if len(block.columns) > 1:
            sheet.merge_cells(start_row=1, start_column=1, end_row=1,
                              end_column=len(block.columns))
        sheet.auto_filter.ref = f"A2:{get_column_letter(len(block.columns))}{len(block.rows)+2}"
        for j, header in enumerate(block.columns, 1):
            longest = max(
                (len(str(row[j - 1])) for row in block.rows if row[j - 1] is not None),
                default=0,
            )
            sheet.column_dimensions[get_column_letter(j)].width = min(
                64, max(16, len(header) + 3, longest + 2)
            )
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def render_report(
    report: ReportPayload, output_format: ExportFormat, *,
    pdf_font: Path | None = None,
) -> ExportFile:
    """Return bytes only. No route, storage, authorization or client file path."""
    if output_format not in _MEDIA:
        raise ExportError("Unsupported report export format")
    # Revalidate a serialized snapshot, including nested model fields. This
    # validates shape, not ownership or whether a caller is entitled to export.
    if not isinstance(report, ReportPayload):
        raise ExportError("Expected server-side ReportPayload")
    report = ReportPayload.model_validate(report.model_dump())
    sheets = report_sheets(report)
    try:
        if output_format == "csv":
            content = _csv(sheets)
        elif output_format == "xlsx":
            content = _xlsx(sheets)
        else:
            from app.services.report_pdf import render_pdf

            if pdf_font is None:
                raise ExportError("A trusted Arabic-capable TTF font is required")
            content = render_pdf(sheets, pdf_font)
    except ExportError:
        raise
    except Exception as exc:  # noqa: BLE001 - normalize optional renderer failures
        raise ExportError("Unable to render report in the selected format") from exc
    if not content or len(content) > MAX_FILE_BYTES:
        raise ExportError("Report file exceeds export limit")
    return ExportFile(content, _MEDIA[output_format], f"bayan-report.{output_format}")
