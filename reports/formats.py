"""How a report value is written, on the page and in a CSV file."""
from decimal import Decimal

KINDS = ("text", "days", "int", "date", "month", "pct", "hours")
NUMERIC = ("days", "int", "pct", "hours")


def format_days(value):
    """5.0 reads as 5, 2.5 stays 2.5."""
    return f"{Decimal(value).normalize():f}"


def format_value(kind, value, *, csv=False):
    if value is None:
        return ""
    if kind == "days":
        return format_days(value)
    if kind == "pct":
        return f"{Decimal(str(value)):.1f}%"
    if kind == "hours":
        return f"{Decimal(str(value)):.1f}"
    if kind == "date":
        return value.isoformat() if csv else value.strftime("%d %b %Y")
    if kind == "month":
        return value.strftime("%Y-%m") if csv else value.strftime("%B %Y")
    return str(value)
