import io

from openpyxl import load_workbook

from extractor.export import to_csv_bytes, to_xlsx_bytes
from extractor.models import Record


def test_csv_bom():
    recs = [Record(name="Test", phone_e164="+8801")]
    data = to_csv_bytes(recs, ["name", "phone_e164"])
    assert data[:3] == b"\xef\xbb\xbf"


def test_csv_formula_injection():
    recs = [Record(name="=SUM(A1)")]
    data = to_csv_bytes(recs, ["name"])
    text = data.decode("utf-8-sig")
    assert "'=SUM(A1)" in text


def test_xlsx_sheets_and_header():
    recs = [Record(name="Bangla বাংলা", website="https://example.com")]
    data = to_xlsx_bytes(recs, ["name", "website"], duplicates_removed=2)
    wb = load_workbook(io.BytesIO(data))
    assert "Results" in wb.sheetnames
    assert "Summary" in wb.sheetnames
    ws = wb["Results"]
    assert ws["A1"].value == "name"
    assert ws["A1"].font.bold is True
    assert ws.freeze_panes == "A2"


def test_xlsx_chosen_columns_only():
    recs = [Record(name="X", email="a@b.com")]
    data = to_xlsx_bytes(recs, ["name"])
    wb = load_workbook(io.BytesIO(data))
    ws = wb["Results"]
    assert ws.max_column == 1


def test_bangla_roundtrip():
    recs = [Record(name="বাংলা")]
    data = to_csv_bytes(recs, ["name"])
    assert "বাংলা" in data.decode("utf-8-sig")
    x = to_xlsx_bytes(recs, ["name"])
    wb = load_workbook(io.BytesIO(x))
    assert wb["Results"]["A2"].value == "বাংলা"
