"""PowerPoint: native, editable charts and tables. Heatmaps are images."""

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.chart.data import CategoryChartData, XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.text import MSO_ANCHOR
from pptx.util import Emu, Inches, Pt

from ..format import format_cell, format_value
from .build import ExportData, ExportTile, pivot, table_of

NAVY, BLUE, MUTED, PALE = RGBColor(0x0B, 0x3A, 0x75), RGBColor(0x14, 0x62, 0xD9), RGBColor(0x5B, 0x6B, 0x82), RGBColor(0xE8, 0xF1, 0xFC)
SERIES = ["1462D9", "0B3A75", "5B9BEF", "00838F", "7A5AC8", "B4C9E8", "B26A00", "4E6E8E"]
STATUS = {"on_target": ("✓ On target", "176B3A"), "watch": ("! Watch", "8A5300"), "critical": ("✕ Critical", "B3261E"), "none": ("No target", "5B6B82")}
CHART_TYPES = {
    "line": XL_CHART_TYPE.LINE_MARKERS, "bar": XL_CHART_TYPE.COLUMN_CLUSTERED,
    "stacked_bar": XL_CHART_TYPE.COLUMN_STACKED, "area": XL_CHART_TYPE.AREA,
}  # fmt: skip
NUMBER_FORMATS = {"percent": "0.0%", "currency": "#,##0", "hours": "#,##0.0"}
TABLE_ROWS = 14


def _text(slide, text: str, left, top, width, height, size=14, color=MUTED, bold=False):
    frame = slide.shapes.add_textbox(left, top, width, height).text_frame
    frame.word_wrap = True
    for index, line in enumerate(text.split("\n")):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        run = paragraph.add_run()
        run.text = line
        run.font.size, run.font.bold, run.font.color.rgb = Pt(size), bold, color
    return frame


class Deck:
    def __init__(self, data: ExportData):
        self.data, self.deck = data, Presentation()
        self.deck.slide_width, self.deck.slide_height = Inches(13.333), Inches(7.5)
        self.blank = self.deck.slide_layouts[5]

    def slide(self, title: str):
        slide = self.deck.slides.add_slide(self.blank)
        heading = slide.shapes.title
        heading.left, heading.top, heading.width, heading.height = Inches(0.6), Inches(0.35), Inches(12.1), Inches(0.8)
        frame = heading.text_frame
        frame.text, frame.word_wrap, frame.vertical_anchor = title, True, MSO_ANCHOR.MIDDLE
        paragraph = frame.paragraphs[0]
        paragraph.font.size, paragraph.font.bold, paragraph.font.color.rgb = Pt(24), True, NAVY
        paragraph.alignment = 1
        number = len(self.deck.slides)
        _text(slide, f"{self.data.footer} · {number}", Inches(0.6), Inches(7.0), Inches(12), Inches(0.35), 10)
        return slide

    def build(self, target: Path) -> None:
        data = self.data
        slide = self.slide(data.title)
        details = [f"Filters: {'; '.join(data.filters) or 'None'}", f"Data as of: {data.as_of() or 'Not recorded'}", f"Prepared by {data.user_name}, {data.created}", f"Sensitivity: {data.label}"]
        _text(slide, "\n".join(details), Inches(0.6), Inches(1.5), Inches(12), Inches(2), 16)
        if data.summary:
            _text(slide, "\n".join(data.summary), Inches(0.6), Inches(3.5), Inches(12), Inches(2.6), 18, NAVY)
            _text(slide, "Summary written by AI from the numbers in this deck. Check it before you use it.", Inches(0.6), Inches(6.3), Inches(12), Inches(0.4), 11)
        cards = [t for t in data.tiles if t.chart == "card" and t.result]
        for start in range(0, len(cards), 8):
            self.cards(cards[start : start + 8])
        for item in data.tiles:
            if item.chart != "card" or item.error:
                self.tile(item)
        self.definitions()
        self.deck.core_properties.title, self.deck.core_properties.author = data.title, data.user_name
        self.deck.core_properties.category, self.deck.core_properties.comments = data.label, data.footer
        self.deck.save(str(target))

    def cards(self, items: list[ExportTile]) -> None:
        slide = self.slide("Key figures")
        for index, item in enumerate(items):
            left, top = Inches(0.6 + (index % 4) * 3.05), Inches(1.5 + (index // 4) * 2.6)
            box = slide.shapes.add_shape(1, left, top, Inches(2.9), Inches(2.3))
            box.fill.solid()
            box.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            box.line.color.rgb = RGBColor(0xC5, 0xD5, 0xEA)
            card, column = item.result["card"], next(c for c in item.result["columns"] if c["role"] == "measure")
            inner = Inches(2.6)
            _text(slide, item.title, left + Inches(0.1), top + Inches(0.05), inner, Inches(0.5), 13)
            _text(slide, format_value(card["value"], column["unit"], self.data.currency), left + Inches(0.1), top + Inches(0.55), inner, Inches(0.8), 30, NAVY, True)
            word, color = STATUS[card["status"]]
            target = "" if card.get("target") is None else f"Target {format_value(card['target'], column['unit'], self.data.currency)}"
            _text(slide, target, left + Inches(0.1), top + Inches(1.35), inner, Inches(0.4), 12)
            _text(slide, word, left + Inches(0.1), top + Inches(1.7), inner, Inches(0.4), 13, RGBColor.from_string(color), True)

    def tile(self, item: ExportTile) -> None:
        slide = self.slide(item.title)
        area = (Inches(0.6), Inches(1.3), Inches(12.1), Inches(5.5))
        if item.error or not item.result:
            _text(slide, item.error or str(item.options.get("text", "")), *area, 16)
        elif not item.result["rows"]:
            _text(slide, "No data for these filters.", *area, 16)
        elif item.chart in CHART_TYPES:
            self.chart(slide, item, area)
        elif item.chart == "scatter":
            self.scatter(slide, item, area)
        elif item.chart == "heatmap":
            slide.shapes.add_picture(io.BytesIO(heatmap_image(item.result, self.data.currency)), area[0], area[1], height=area[3])
        elif item.chart == "pivot":
            self.table(slide, *pivot_table(item.result, self.data.currency), area)
        else:
            columns, rows = table_of(item)
            body = [[format_cell(r.get(c["key"]), c, self.data.currency) for c in columns] for r in rows]
            self.table(slide, [c["label"] for c in columns], body, area)

    def chart(self, slide, item: ExportTile, area) -> None:
        categories, series, values = pivot(item.result)
        dims = [c for c in item.result["columns"] if c["role"] != "measure"]
        unit = next(c["unit"] for c in item.result["columns"] if c["role"] == "measure")
        chart_data = CategoryChartData(number_format=NUMBER_FORMATS.get(unit, "#,##0.##"))
        chart_data.categories = [format_cell(c, dims[0]) if dims else item.title for c in categories]
        for name in series[:20]:
            label = format_cell(name, dims[1]) if len(dims) > 1 else str(name)
            chart_data.add_series(label, [values.get((c, name)) for c in categories])
        chart = slide.shapes.add_chart(CHART_TYPES[item.chart], *area, chart_data).chart
        self._style(chart, len(series) > 1)
        for index, one in enumerate(chart.plots[0].series):
            color = RGBColor.from_string(SERIES[index % len(SERIES)])
            if item.chart == "line":
                one.format.line.color.rgb, one.format.line.width, one.smooth = color, Pt(2.25), False
                one.marker.format.fill.solid()
                one.marker.format.fill.fore_color.rgb = color
            else:
                one.format.fill.solid()
                one.format.fill.fore_color.rgb = color

    def scatter(self, slide, item: ExportTile, area) -> None:
        measures = [c for c in item.result["columns"] if c["role"] == "measure"]
        dims = [c for c in item.result["columns"] if c["role"] != "measure"]
        chart_data = XyChartData()
        if len(measures) < 2:
            return self.chart(slide, ExportTile(item.title, "bar", item.options, item.result), area)
        for row in item.result["rows"][:50]:
            x, y = row[measures[0]["key"]], row[measures[1]["key"]]
            if x is not None and y is not None:
                one = chart_data.add_series(format_cell(row[dims[0]["key"]], dims[0]) if dims else "All")
                one.add_data_point(x, y)
        chart = slide.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER, *area, chart_data).chart
        self._style(chart, bool(dims))

    @staticmethod
    def _style(chart, legend: bool) -> None:
        chart.has_title, chart.has_legend = False, legend
        chart.font.size, chart.font.color.rgb = Pt(12), MUTED
        if legend:
            chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
        chart.value_axis.major_gridlines.format.line.color.rgb = RGBColor(0xE3, 0xE9, 0xF2)

    def table(self, slide, header: list[str], body: list[list[str]], area) -> None:
        shown = body[:TABLE_ROWS]
        height = Emu(int(area[3] / (TABLE_ROWS + 1)) * (len(shown) + 1))
        grid = slide.shapes.add_table(len(shown) + 1, len(header), area[0], area[1], area[2], height).table
        for y, row in enumerate([header, *shown]):
            for x, value in enumerate(row):
                cell = grid.cell(y, x)
                cell.text = value
                cell.fill.solid()
                cell.fill.fore_color.rgb = PALE if y == 0 else RGBColor(0xFF, 0xFF, 0xFF)
                font = cell.text_frame.paragraphs[0].font
                font.size, font.bold, font.color.rgb = Pt(12), y == 0, NAVY if y == 0 else RGBColor(0x1B, 0x2A, 0x41)
        if len(body) > len(shown):
            _text(slide, f"Showing {len(shown)} of {len(body)} rows. Export to Excel for all rows.", area[0], Inches(6.7), area[2], Inches(0.3), 11)

    def definitions(self) -> None:
        found = self.data.definitions()
        for start in range(0, len(found), 8):
            slide = self.slide("Definitions")
            body = [[d["name"], d["formula"], d["definition"] or "", f"Version {d['version']}"] for d in found[start : start + 8]]
            self.table(slide, ["Name", "Formula", "Meaning", "Version"], body, (Inches(0.6), Inches(1.3), Inches(12.1), Inches(5.5)))


def pivot_table(result: dict, currency: str) -> tuple[list[str], list[list[str]]]:
    dims = [c for c in result["columns"] if c["role"] != "measure"]
    measure = next(c for c in result["columns"] if c["role"] == "measure")
    categories, series, values = pivot(result)
    series = sorted(series, key=str) if len(dims) > 1 else series
    header = [dims[0]["label"] if dims else ""] + [format_cell(s, dims[1]) if len(dims) > 1 else str(s) for s in series]
    body = [[format_cell(c, dims[0]) if dims else ""] + [format_value(values.get((c, s)), measure["unit"], currency) for s in series] for c in categories]
    return header, body


def heatmap_image(result: dict, currency: str) -> bytes:
    header, body = pivot_table(result, currency)
    categories, series, values = pivot(result)
    dims = [c for c in result["columns"] if c["role"] != "measure"]
    series = sorted(series, key=str) if len(dims) > 1 else series
    known = [v for v in values.values() if v is not None]
    low, high = (min(known), max(known)) if known else (0, 1)
    font = ImageFont.load_default(size=26)
    left, width, height = 300, 150, 80
    image = Image.new("RGB", (left + width * len(series) + 20, height * (len(body) + 1) + 20), "white")
    draw = ImageDraw.Draw(image)
    for x, label in enumerate(header[1:]):
        draw.text((left + x * width + width / 2, height / 2), label, "#5B6B82", font, anchor="mm")
    for y, category in enumerate(categories):
        top = (y + 1) * height
        draw.text((10, top + height / 2), body[y][0], "#0B3A75", font, anchor="lm")
        for x, name in enumerate(series):
            value = values.get((category, name))
            share = 0 if value is None else (value - low) / (high - low or 1)
            start, end = (0xEA, 0xF2, 0xFD), (0x0B, 0x3A, 0x75)
            color = "#F3F5F8" if value is None else tuple(round(a + (b - a) * share) for a, b in zip(start, end, strict=True))
            draw.rectangle((left + x * width + 2, top + 2, left + (x + 1) * width - 2, top + height - 2), fill=color)
            draw.text((left + x * width + width / 2, top + height / 2), body[y][x + 1], "white" if share > 0.5 else "#0B3A75", font, anchor="mm")
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def write_pptx(data: ExportData, target: Path) -> None:
    Deck(data).build(target)
