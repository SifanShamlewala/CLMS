"""Report pages and CSV downloads. Thin on purpose: the scope decides what a person may read and
``reports.services`` builds the figures."""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import render
from django.utils.text import slugify
from django.views.decorators.http import require_http_methods

from academics.models import AcademicYear, LeaveType

from . import services
from .csv_export import csv_response
from .scope import LWP, WORKLOAD, ReportScope

DISPLAY_LIMIT = 500  # rows shown on a page; the CSV file always holds every row


def _prepare(request, slug):
    scope = ReportScope(request.user)  # 403 for anyone who may not read reports at all
    if slug not in services.REPORTS:
        raise Http404
    if not scope.can_see(slug):
        raise PermissionDenied
    filters, errors = services.parse_filters(scope, request.GET, slug)
    return scope, filters, errors


@login_required
@require_http_methods(["GET"])
def report_index(request):
    scope = ReportScope(request.user)
    reports = [services.REPORTS[slug] for slug in scope.allowed_reports()]
    return render(request, "reports/index.html", {"reports": reports, "scope": scope})


@login_required
@require_http_methods(["GET"])
def report_page(request, slug):
    scope, filters, errors = _prepare(request, slug)
    spec = services.REPORTS[slug]
    result = services.build(slug, scope, filters)
    for table in result.tables:
        table.shown = table.rows[:DISPLAY_LIMIT]
        table.hidden = max(0, len(table.rows) - DISPLAY_LIMIT)
    status_options = {LWP: services.LWP_STATUS_OPTIONS, WORKLOAD: services.WORKLOAD_STATUS_OPTIONS}.get(slug, [])
    values = {
        "year": str(filters.year.pk) if filters.year else "",
        "leave_type": str(filters.leave_type.pk) if filters.leave_type else "",
        "department": str(filters.department.pk) if filters.department else "",
        "status": filters.status,
    }
    query = request.GET.copy()
    query.pop("table", None)
    return render(request, "reports/report.html", {
        "spec": spec, "result": result, "scope": scope, "errors": errors, "values": values,
        "date_from": filters.date_from.isoformat() if filters.date_from else "",
        "date_to": filters.date_to.isoformat() if filters.date_to else "",
        "year_options": [(y.pk, y.name) for y in AcademicYear.objects.order_by("-start_date")],
        "type_options": [(t.pk, f"{t.name} ({t.code})") for t in LeaveType.objects.order_by("code")],
        "department_options": [(d.pk, d.name) for d in scope.departments().order_by("name")],
        "status_options": [(value, str(label)) for value, label in status_options],
        "query": query.urlencode(), "limit": DISPLAY_LIMIT, "year": filters.year,
    })


@login_required
@require_http_methods(["GET"])
def report_csv(request, slug):
    scope, filters, errors = _prepare(request, slug)
    if errors:  # never hand over a file that differs from what was asked for
        return HttpResponseBadRequest(" ".join(errors.values()), content_type="text/plain")
    result = services.build(slug, scope, filters)
    try:
        index = int(request.GET.get("table", "0"))
        table = result.tables[index] if index >= 0 else None
    except (ValueError, IndexError):
        table = None
    if table is None:
        raise Http404
    name = f"vsclms-{slug}-{slugify(filters.year.name) if filters.year else 'no-year'}"
    if index:
        name += f"-{slugify(table.title)}"
    return csv_response(table, f"{name}.csv")
