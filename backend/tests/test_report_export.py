"""Test real file bytes from synthetic report snapshots, never a live database."""

import csv
import io
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

from app.schemas.analytics import ChartPayload, ChartSeries, MetricItem, WarningItem
from app.schemas.chat import CitationItem, ReportPayload, ReportSection, TablePayload
from app.services import report_export
from app.services.report_export import ExportError, render_report

FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


@pytest.fixture
def report():
    return ReportPayload(
        title="تقرير بيان", summary="نتائج تجريبية فقط.",
        sections=[ReportSection(title="النطاق", text="الصفوف المسترجعة فقط")],
        metrics=[MetricItem(
            id="amount", label="المبلغ", value="9007199254740993.123456789",
            operation="sum", scope="صفوف الاختبار", status="computed", unit="ريال",
        )],
        tables=[TablePayload(
            columns=["name", "amount", "count"],
            rows=[
                ["=1+1", "9007199254740993.123456789", 9007199254740991],
                ["\t=SUM(A1)", "-0.01", 2],
                ["\u200b@SUM(A1)", None, 3],
                ["＋SUM(A1)", "", 4],
                ["https://example.invalid/", 10.25, 5],
            ], truncated=True,
        )],
        charts=[ChartPayload(
            id="chart-1", type="bar", title="رسم البيانات", categories=["أ", "ب"],
            series=[ChartSeries(name="المبلغ", values=[10.0, 20.0])],
        )],
        citations=[CitationItem(
            doc_id="test", doc_title="لائحة تجريبية", excerpt="الحد الأعلى 25%",
            page=1,
        )],
        warnings=[WarningItem(code="preview", message="التقرير معاينة فقط")],
    )


def test_csv_has_utf8_bom_and_all_report_blocks(report):
    file = render_report(report, "csv")
    assert file.content.startswith(b"\xef\xbb\xbf")
    assert file.media_type == "text/csv; charset=utf-8"
    rows = list(csv.DictReader(io.StringIO(file.content.decode("utf-8-sig"))))
    assert {r["sheet"] for r in rows} == {
        "Summary", "Sections", "Metrics", "Table_01", "Chart_01", "Sources", "Warnings",
    }
    table = [r for r in rows if r["sheet"] == "Table_01"]
    names = [r["value"] for r in table if r["column"] == "name"]
    assert names[:4] == ["'=1+1", "'\t=SUM(A1)", "'\u200b@SUM(A1)", "'＋SUM(A1)"]
    amounts = [r for r in table if r["column"] == "amount"]
    assert amounts[0]["value"] == "9007199254740993.123456789"
    assert amounts[1]["value"] == "'-0.01"
    assert amounts[2]["value_type"] == "null"
    assert amounts[3]["value_type"] == "text"


def test_xlsx_retains_precision_and_never_writes_formulas(report):
    file = render_report(report, "xlsx")
    assert file.content.startswith(b"PK")
    book = load_workbook(io.BytesIO(file.content), data_only=False)
    assert set(book.sheetnames) == {
        "Summary", "Sections", "Metrics", "Table_01", "Chart_01", "Sources", "Warnings",
    }
    sheet = book["Table_01"]
    assert sheet["A3"].value == "=1+1" and sheet["A3"].data_type == "s"
    assert sheet["B3"].value == "9007199254740993.123456789"
    assert sheet["C3"].value == "9007199254740991" and sheet["C3"].data_type == "s"
    assert sheet["B4"].value == "-0.01" and sheet["B4"].data_type == "s"
    assert sheet["B7"].value == 10.25
    assert sheet["A7"].hyperlink is None
    assert sheet.sheet_view.rightToLeft
    assert sheet.freeze_panes == "A3"
    assert all(cell.data_type != "f" for ws in book for row in ws for cell in row)
    with ZipFile(io.BytesIO(file.content)) as archive:
        assert not any("externalLinks" in name for name in archive.namelist())


def test_pdf_has_pages_and_embedded_font(report):
    # Actual generation in CI; don't replace with a mocked PDF header.
    clean = report.model_copy(update={"tables": [
        TablePayload(columns=["name", "amount"], rows=[["بند", "9007199254740993.123"]])
    ]})
    file = render_report(clean, "pdf", pdf_font=FONT)
    assert file.content.startswith(b"%PDF-")
    assert file.media_type == "application/pdf"
    reader = PdfReader(io.BytesIO(file.content))
    assert len(reader.pages) >= 7
    texts = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "9007199254740993.123" in texts
    assert b"/FontFile2" in file.content
    # Arabic visual glyph order requires a separate rendered-page review.


def test_pdf_long_text_and_wide_tables_paginate_without_dropping_final_value():
    report = ReportPayload(
        title="تقرير", summary="اختبار",
        tables=[TablePayload(
            columns=["first", "second", "third", "fourth"],
            rows=[["word " * 350, "بند", "قيمة", "FINALVALUE"] for _ in range(5)],
        )],
    )
    file = render_report(report, "pdf", pdf_font=FONT)
    reader = PdfReader(io.BytesIO(file.content))
    assert len(reader.pages) > 3
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert text.count("FINALVALUE") == 5
    assert text.count("word") == 1750


@pytest.mark.parametrize("fmt", ["csv", "xlsx", "pdf"])
def test_invalid_table_shape_fails_instead_of_losing_values(fmt):
    report = ReportPayload(
        title="Report", summary="test",
        tables=[TablePayload(columns=["one"], rows=[[1, 2]])],
    )
    with pytest.raises(ExportError, match="shape"):
        render_report(report, fmt, pdf_font=FONT)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "\x00bad", {"x": 1}])
def test_invalid_export_cells_fail_closed(value):
    report = ReportPayload(
        title="Report", summary="test",
        tables=[TablePayload(columns=["value"], rows=[[value]])],
    )
    with pytest.raises(ExportError):
        render_report(report, "csv")


def test_pdf_requires_explicit_trusted_font(report):
    with pytest.raises(ExportError, match="TTF"):
        render_report(report, "pdf")


def test_no_client_file_name_or_unsupported_format(report):
    with pytest.raises(ExportError, match="Unsupported"):
        render_report(report, "html")
    assert render_report(report, "csv").filename == "bayan-report.csv"


def test_cell_limit_does_not_silently_truncate(report, monkeypatch):
    monkeypatch.setattr(report_export, "MAX_CELLS", 5)
    with pytest.raises(ExportError, match="cell limit"):
        render_report(report, "csv")


def test_byte_limit_does_not_return_partial_file(report, monkeypatch):
    monkeypatch.setattr(report_export, "MAX_FILE_BYTES", 10)
    with pytest.raises(ExportError, match="file exceeds"):
        render_report(report, "csv")


def test_duplicate_columns_are_rejected():
    report = ReportPayload(
        title="Report", summary="test",
        tables=[TablePayload(columns=["x", "x"], rows=[[1, 2]])],
    )
    with pytest.raises(ExportError, match="Duplicate"):
        render_report(report, "xlsx")


def test_formula_like_headers_are_safe_in_both_formats():
    report = ReportPayload(
        title="Report", summary="test",
        tables=[TablePayload(columns=["=1+1"], rows=[["#REF!"]])],
    )
    raw = render_report(report, "csv").content.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(raw)))
    assert next(row for row in rows if row["sheet"] == "Table_01")["column"] == "'=1+1"
    book = load_workbook(io.BytesIO(render_report(report, "xlsx").content))
    assert book["Table_01"]["A2"].data_type == "s"
    assert book["Table_01"]["A3"].data_type == "s"
