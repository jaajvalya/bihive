"""PDF: the web application's own chart code, printed by headless Chromium.

The page is self-contained and every network request is refused, so exported text cannot load anything.
"""

import html
import json
from pathlib import Path

from ..config import get_settings
from ..errors import SourceUnavailable
from .build import ExportData

STATIC = Path(__file__).resolve().parents[1] / "static"


def _page(data: ExportData) -> str:
    script, style = STATIC / "print" / "print.js", STATIC / "print" / "print.css"
    if not script.exists():
        raise SourceUnavailable("The print layout is missing. Run the frontend build.")
    payload = {
        "title": data.title, "currency": data.currency, "filters": data.filters, "asOf": data.as_of(),
        "summary": data.summary, "summaryEngine": data.summary_engine, "definitions": data.definitions(),
        "tiles": [{"title": t.title, "chart": t.chart, "options": t.options, "result": t.result, "error": t.error} for t in data.tiles],
    }  # fmt: skip
    # "</script>" inside data must not end the script element.
    encoded = json.dumps(payload, default=str).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{html.escape(data.title)}</title>"
        f"<style>{style.read_text() if style.exists() else ''}</style></head><body><div id='root'></div>"
        f"<script>window.__BIHIVE_PRINT__={encoded}</script><script>{script.read_text()}</script></body></html>"
    )


def write_pdf(data: ExportData, target: Path) -> None:
    from playwright.sync_api import sync_playwright

    page_html = _page(data)
    small = "font:8px Arial,sans-serif;color:#5B6B82;width:100%;padding:0 12mm;display:flex;justify-content:space-between"
    footer = f"<div style='{small}'><span>{html.escape(data.footer)}</span><span>Page <span class='pageNumber'></span> of <span class='totalPages'></span></span></div>"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=get_settings().chromium_channel or None)
        try:
            page = browser.new_page(viewport={"width": 1100, "height": 800})
            page.route("**/*", lambda route: route.abort())
            page.set_content(page_html)
            page.wait_for_function("window.__BIHIVE_READY__ === true", timeout=30_000)
            page.pdf(
                path=str(target), format=data.paper if data.paper in ("Letter", "A4") else "Letter", landscape=True,
                print_background=True, display_header_footer=True, header_template="<span></span>", footer_template=footer,
                margin={"top": "10mm", "bottom": "14mm", "left": "10mm", "right": "10mm"}, tagged=True,
            )  # fmt: skip
        finally:
            browser.close()
