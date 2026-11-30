"""Export records to XLSX and CSV."""

from __future__ import annotations

import csv
import io
from datetime import UTC
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import Record

FORMULA_PREFIXES = ("=", "+", "-", "@")


def _sanitize(value: Any) -> Any:
    if isinstance(value, str) and value and value[0] in FORMULA_PREFIXES:
        return "'" + value
    return value


def _record_to_row(record: Record, columns: list[str]) -> list[Any]:
    d = record.to_dict()
    # map scraped_at etc
    row = []
    for col in columns:
        val = d.get(col, "")
        if col == "scraped_at" and not val:
            val = record.scraped_at
        row.append(_sanitize(val))
    return row


def to_csv_bytes(records: list[Record], columns: list[str]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    for rec in records:
        writer.writerow(_record_to_row(rec, columns))
    text = buf.getvalue()
    # BOM
    return ("\ufeff" + text).encode("utf-8")


def _counts_by(records: list[Record], field: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in records:
        key = getattr(r, field, "") or "(blank)"
        out[key] = out.get(key, 0) + 1
    return out


def to_xlsx_bytes(
    records: list[Record],
    columns: list[str],
    job_params: dict[str, Any] | None = None,
    duplicates_removed: int = 0,
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"

    # header
    for idx, col in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=idx, value=col)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="D9E2F3")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}1" if columns else "A1"

    link_cols = {
        "website",
        "google_maps_url",
        "facebook",
        "instagram",
        "linkedin",
        "twitter_x",
        "youtube",
        "tiktok",
        "whatsapp",
    }
    for ridx, rec in enumerate(records, start=2):
        row = _record_to_row(rec, columns)
        for cidx, val in enumerate(row, start=1):
            cell = ws.cell(row=ridx, column=cidx, value=val)
            col_name = columns[cidx - 1]
            if col_name in link_cols and isinstance(val, str) and val.startswith("http"):
                cell.hyperlink = val
                cell.font = Font(color="0563C1", underline="single")

    # column widths
    for cidx, col in enumerate(columns, start=1):
        max_len = len(col)
        for rec in records:
            v = getattr(rec, col, "")
            if v is not None:
                max_len = max(max_len, min(40, len(str(v))))
        ws.column_dimensions[get_column_letter(cidx)].width = max(10, min(45, max_len + 2))

    # Summary sheet
    summary = wb.create_sheet("Summary")
    summary["A1"] = "Job Summary"
    summary["A1"].font = Font(bold=True, size=14)
    srow = 3
    params = job_params or {}
    summary.cell(row=srow, column=1, value="Run date").font = Font(bold=True)
    summary.cell(row=srow, column=2, value=_now_str())
    srow += 1
    summary.cell(row=srow, column=1, value="Total records").font = Font(bold=True)
    summary.cell(row=srow, column=2, value=len(records))
    srow += 1
    summary.cell(row=srow, column=1, value="Duplicates removed").font = Font(bold=True)
    summary.cell(row=srow, column=2, value=duplicates_removed)
    srow += 2
    summary.cell(row=srow, column=1, value="Parameters").font = Font(bold=True)
    srow += 1
    for k, v in params.items():
        summary.cell(row=srow, column=1, value=str(k))
        summary.cell(row=srow, column=2, value=_sanitize(v))
        srow += 1
    srow += 1
    summary.cell(row=srow, column=1, value="Counts by keyword").font = Font(bold=True)
    srow += 1
    for k, v in _counts_by(records, "keyword").items():
        summary.cell(row=srow, column=1, value=str(k))
        summary.cell(row=srow, column=2, value=v)
        srow += 1
    srow += 1
    summary.cell(row=srow, column=1, value="Counts by source").font = Font(bold=True)
    srow += 1
    for k, v in _counts_by(records, "source").items():
        summary.cell(row=srow, column=1, value=str(k))
        summary.cell(row=srow, column=2, value=v)
        srow += 1

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _now_str() -> str:
    from datetime import datetime

    return datetime.now(UTC).isoformat()


def write_csv(path: str, records: list[Record], columns: list[str]) -> None:
    with open(path, "wb") as f:
        f.write(to_csv_bytes(records, columns))


def write_xlsx(path: str, records: list[Record], columns: list[str], **kwargs: Any) -> None:
    with open(path, "wb") as f:
        f.write(to_xlsx_bytes(records, columns, **kwargs))
