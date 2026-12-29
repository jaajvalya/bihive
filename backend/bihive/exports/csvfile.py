"""CSV: one table or tile, UTF-8, with a header row."""

import csv
from pathlib import Path

from ..errors import Invalid
from .build import ExportData, safe_text, table_of


def write_csv(data: ExportData, target: Path) -> None:
    tiles = [t for t in data.tiles if t.result]
    if len(tiles) != 1:
        raise Invalid("CSV holds one table. Export a single tile, or choose Excel for the whole page.")
    columns, rows = table_of(tiles[0])
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([safe_text(c["label"]) for c in columns])
        for row in rows:
            writer.writerow(
                ["" if (v := row.get(c["key"])) is None else v if isinstance(v, int | float) else safe_text(v) for c in columns]
            )
        if data.truncated:
            writer.writerow([f"# Row limit reached: this file holds the first {len(rows)} rows"])
