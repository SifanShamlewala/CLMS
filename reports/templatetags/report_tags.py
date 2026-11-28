from django import template

from reports.formats import format_value

register = template.Library()


@register.simple_tag
def cell(row, column):
    """The value of one cell, written the way the page shows it."""
    return format_value(column.kind, row.get(column.key))


@register.simple_tag
def total_cell(table, column):
    value = (table.totals or {}).get(column.key)
    return "" if value is None else format_value(column.kind, value)
