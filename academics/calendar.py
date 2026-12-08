"""Month grid for the holiday calendar (changes request section 2). Pure presentation helpers."""
import calendar
from datetime import date

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def parse_month(value):
    """'2026-11' becomes date(2026, 11, 1); anything else gives None."""
    try:
        year, month = (value or "").split("-")
        return date(int(year), int(month), 1)
    except (ValueError, TypeError):
        return None


def _first(day):
    return day.replace(day=1)


def _shift(first, step):
    index = first.year * 12 + (first.month - 1) + step
    return date(index // 12, index % 12 + 1, 1)


def month_for(academic_year, wanted, today):
    """The month to show: the asked one if it lies inside the year, else today's, else the year's first."""
    low, high = _first(academic_year.start_date), _first(academic_year.end_date)
    for candidate in (parse_month(wanted), _first(today)):
        if candidate is not None and low <= candidate <= high:
            return candidate
    return low


def build_month(academic_year, first, holidays, off_days, today):
    """Everything the template needs to draw one month.

    ``holidays`` maps a date to its Holiday row; ``off_days`` is the set of weekday numbers (Mon=0)
    that are never working days. A date outside the academic year cannot be selected.
    """
    low, high = _first(academic_year.start_date), _first(academic_year.end_date)
    weeks = []
    for week in calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month):
        row = []
        for day in week:
            row.append({
                "date": day,
                "iso": day.isoformat(),
                "in_month": day.month == first.month,
                "selectable": academic_year.start_date <= day <= academic_year.end_date,
                "holiday": holidays.get(day),
                "is_off": day.weekday() in off_days,
                "is_today": day == today,
            })
        weeks.append(row)
    previous, following = _shift(first, -1), _shift(first, 1)
    return {
        "first": first,
        "value": first.strftime("%Y-%m"),
        "label": first.strftime("%B %Y"),
        "weekdays": WEEKDAYS,
        "weeks": weeks,
        "prev": previous.strftime("%Y-%m") if previous >= low else None,
        "next": following.strftime("%Y-%m") if following <= high else None,
        # the month holding today, for the Today button; None when today is outside the academic year
        "today_value": today.strftime("%Y-%m") if low <= _first(today) <= high else None,
    }
