"""Excel: one sheet for each tile, plus filters and definitions. Numbers and dates keep their type."""

import re
from datetime import date
from pathlib import Path

import xlsxwriter

from .build import ExportData, safe_text, table_of

FORMATS = {"percent": "0.0%", "currency": "#,##0", "hours": "#,##0.0", "days": "#,##0.0", "ratio": "0.0000"}


def _sheet_name(title: str, used: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\']", " ", title).strip()[:28] or "Tile"
    name, number = base, 2
    while name.lower() in used:
        name, number = f"{base[:25]} {number}", number + 1
    used.add(name.lower())
    return name


def write_xlsx(data: ExportData, target: Path) -> None:
    options = {"constant_memory": True, "strings_to_formulas": False, "strings_to_urls": False, "nan_inf_to_errors": True}
    with xlsxwriter.Workbook(str(target), options) as book:
        book.set_properties({"title": data.title, "author": data.user_name, "comments": data.footer, "category": data.label})
        heading = book.add_format({"bold": True, "font_color": "#0B3A75", "bg_color": "#E8F1FC", "bottom": 1, "bottom_color": "#C5D5EA"})
        title = book.add_format({"bold": True, "font_size": 14, "font_color": "#0B3A75"})
        bold, day = book.add_format({"bold": True}), book.add_format({"num_format": "yyyy-mm-dd"})
        wrap = book.add_format({"text_wrap": True, "valign": "top"})
        numbers = {unit: book.add_format({"num_format": pattern}) for unit, pattern in FORMATS.items()}
        plain = book.add_format({"num_format": "#,##0.##"})

        used = {"about"}
        about = book.add_worksheet("About")
        about.set_column(0, 0, 24)
        about.set_column(1, 4, 48)
        about.write_string(0, 0, data.title, title)
        lines = [("Exported by", data.user_name), ("Exported at", data.created), ("Sensitivity", data.label),
                 ("Data as of", data.as_of() or "Not recorded"), ("Filters", "; ".join(data.filters) or "None")]  # fmt: skip
        if data.truncated:
            lines.append(("Row limit", "At least one sheet stops at the row limit"))
        row = 2
        for name, value in lines:
            about.write_string(row, 0, name, bold)
            about.write_string(row, 1, value, wrap)
            row += 1
        row += 1
        for column, name in enumerate(("Definition", "Formula", "Meaning", "Version", "Source")):
            about.write_string(row, column, name, heading)
        for item in data.definitions():
            row += 1
            values = (item["name"], item["formula"], item["definition"], str(item["version"]), ", ".join(t["source"] for t in item["terms"]))
            for column, value in enumerate(values):
                about.write_string(row, column, value or "", wrap)

        for item in data.tiles:
            if not item.result and not item.error:
                continue
            sheet = book.add_worksheet(_sheet_name(item.title, used))
            if item.error:
                sheet.write_string(0, 0, item.error)
                continue
            columns, rows = table_of(item)
            sheet.set_column(0, len(columns) - 1, 20)
            sheet.freeze_panes(1, 0)
            for index, column in enumerate(columns):
                sheet.write_string(0, index, safe_text(column["label"]), heading)
            for number, values in enumerate(rows, start=1):
                for index, column in enumerate(columns):
                    value = values.get(column["key"])
                    if value is None:
                        continue
                    if isinstance(value, bool):
                        sheet.write_boolean(number, index, value)
                    elif isinstance(value, int | float):
                        sheet.write_number(number, index, value, numbers.get(column.get("unit"), plain))
                    elif column.get("type") in ("date", "datetime"):
                        sheet.write_datetime(number, index, date.fromisoformat(value[:10]), day)
                    else:
                        sheet.write_string(number, index, safe_text(value))
            sheet.set_footer(f"&L{data.footer}&RPage &P of &N")
