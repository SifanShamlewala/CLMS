"""CSV files for the reports (decision D55).

* UTF-8 with a byte order mark, so Excel opens names correctly.
* A text cell that starts with ``=``, ``+``, ``-``, ``@``, a tab or a carriage return would be run
  as a formula by a spreadsheet, so it gets a leading apostrophe. Numbers and dates are written by
  this code and never start with those characters (except as plain data).
* The file holds the data rows only; totals are left out so the file can be pivoted.
"""
import csv

from django.http import HttpResponse

from .formats import format_value

DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(text):
    text = "" if text is None else str(text)
    return "'" + text if text.startswith(DANGEROUS) else text


def csv_response(table, filename):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow([safe_cell(column.label) for column in table.columns])
    for row in table.rows:
        cells = []
        for column in table.columns:
            text = format_value(column.kind, row[column.key], csv=True)
            # Only free text can be read as a formula; numbers and dates are our own output.
            cells.append(safe_cell(text) if column.kind == "text" else text)
        writer.writerow(cells)
    return response
