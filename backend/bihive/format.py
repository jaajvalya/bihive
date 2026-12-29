"""Text form of values. The web application follows the same rules, so exports match the screen."""

from datetime import date

_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "MXN": "MX$", "BRL": "R$", "CAD": "CA$", "AUD": "A$"}
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def format_value(value, unit: str = "", currency: str = "USD") -> str:
    if value is None:
        return "No value"
    if isinstance(value, bool) or not isinstance(value, int | float):
        return str(value)
    if unit == "percent":
        # Small rates such as 0.18% need a second decimal to show a change.
        return f"{value * 100:.{2 if 0 < abs(value) < 0.01 else 1}f}%"
    if unit == "currency":
        symbol, size = _SYMBOLS.get(currency, currency + " "), abs(value)
        sign = "-" if value < 0 else ""
        if size >= 1e9:
            return f"{sign}{symbol}{size / 1e9:.2f}B"
        if size >= 1e6:
            return f"{sign}{symbol}{size / 1e6:.2f}M"
        return f"{sign}{symbol}{size:,.0f}"
    if unit == "hours":
        return f"{value:,.1f} h"
    if unit == "days":
        return f"{value:,.1f} days"
    if unit == "ratio":
        return f"{value:,.4f}" if abs(value) < 0.1 else f"{value:,.2f}"
    return f"{value:,.0f}" if abs(value) >= 100 or value == int(value) else f"{value:,.2f}"


def format_date(value: str | None, grain: str | None = None) -> str:
    if not value:
        return "No date"
    try:
        day = date.fromisoformat(value[:10])
    except ValueError:
        return value
    if grain == "month":
        return f"{_MONTHS[day.month - 1]} {day.year}"
    if grain == "quarter":
        return f"{_MONTHS[day.month - 1]} to {_MONTHS[(day.month + 1) % 12]} {day.year}"
    if grain == "year":
        return str(day.year) if day.month == 1 else f"Year from {_MONTHS[day.month - 1]} {day.year}"
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def format_cell(value, column: dict, currency: str = "USD") -> str:
    if value is None:
        return "No value" if column.get("role") == "measure" else "Not set"
    if column.get("type") in ("date", "datetime"):
        return format_date(str(value), column.get("grain"))
    return format_value(value, column.get("unit", ""), currency) if column.get("role") == "measure" else str(value)
