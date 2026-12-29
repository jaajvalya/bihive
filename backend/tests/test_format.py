"""The web application checks the same cases, so exports always match the screen."""

import json
from pathlib import Path

from bihive.format import format_date, format_value

CASES = json.loads((Path(__file__).resolve().parents[2] / "shared" / "format-cases.json").read_text())


def test_values_and_dates():
    for case in CASES["values"]:
        assert format_value(case["value"], case["unit"], case["currency"]) == case["text"]
    for case in CASES["dates"]:
        assert format_date(case["value"], case["grain"]) == case["text"]
