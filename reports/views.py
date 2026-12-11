"""Report pages and CSV downloads. Thin on purpose: the scope decides what a person may read and
``reports.services`` builds the figures."""
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_http_methods

from academics.models import AcademicYear, LeaveType

from leaves.workload import person_name

from . import more, pdf_export, services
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
    allowed = [services.REPORTS[slug] for slug in scope.allowed_reports()]
    groups = [
        (category, [spec for spec in allowed if spec.category == category]) for category in more.CATEGORIES
    ]
    return render(request, "reports/index.html", {
        "groups": [(category, specs) for category, specs in groups if specs], "scope": scope,
    })


@login_required
@require_http_methods(["GET"])
def report_page(request, slug):
    scope, filters, errors = _prepare(request, slug)
    spec = services.REPORTS[slug]
    result = services.build(slug, scope, filters)
    for table in result.tables:
        table.shown = table.rows[:DISPLAY_LIMIT]
        table.hidden = max(0, len(table.rows) - DISPLAY_LIMIT)
    status_options = (
        services.LWP_STATUS_OPTIONS if slug == LWP
        else spec.status_options or (services.WORKLOAD_STATUS_OPTIONS if slug == WORKLOAD else [])
    )
    values = {
        "year": str(filters.year.pk) if filters.year else "",
        "leave_type": str(filters.leave_type.pk) if filters.leave_type else "",
        "department": str(filters.department.pk) if filters.department else "",
        "staff": str(filters.staff.pk) if filters.staff else "",
        "status": filters.status,
    }
    staff_options = []
    if "staff" in spec.fields and scope.kind != "SELF":
        staff_options = [
            (p.pk, f"{person_name(p)} ({p.employee_id})")
            for p in scope.profiles().filter(is_active=True).order_by("user__first_name", "user__last_name", "employee_id")
        ]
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
        "staff_options": staff_options,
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


def describe_filters(spec, filters, scope):
    """The filter lines and the date range printed on a PDF."""
    lines = [f"Showing {scope.label}."]
    if filters.year and "year" in spec.fields:
        lines.append(f"Academic year: {filters.year.name}")
    if filters.leave_type:
        lines.append(f"Leave type: {filters.leave_type.name}")
    if filters.department:
        lines.append(f"Department: {filters.department.name}")
    if filters.staff:
        lines.append(f"Staff member: {person_name(filters.staff)} ({filters.staff.employee_id})")
    if filters.status:
        options = dict(
            services.LWP_STATUS_OPTIONS if spec.slug == LWP
            else spec.status_options or services.WORKLOAD_STATUS_OPTIONS
        )
        lines.append(f"{spec.status_label}: {options.get(filters.status, filters.status)}")
    if filters.date_from or filters.date_to:
        start = filters.date_from.strftime("%d %b %Y") if filters.date_from else "the start"
        end = filters.date_to.strftime("%d %b %Y") if filters.date_to else "the end"
        date_line = f"{start} to {end}"
    elif filters.year and "year" in spec.fields:
        date_line = (
            f"whole academic year {filters.year.name} "
            f"({filters.year.start_date:%d %b %Y} to {filters.year.end_date:%d %b %Y})"
        )
    else:
        date_line = "all dates"
    return lines, date_line


@login_required
@require_http_methods(["GET"])
def report_pdf(request, slug):
    """The report as a PDF: every table by default, or one table with ``?table=N``."""
    scope, filters, errors = _prepare(request, slug)
    if errors:
        return HttpResponseBadRequest(" ".join(errors.values()), content_type="text/plain")
    result = services.build(slug, scope, filters)
    tables = result.tables
    if request.GET.get("table", "") != "":
        try:
            index = int(request.GET["table"])
            if index < 0:
                raise IndexError
            tables = [result.tables[index]]
        except (ValueError, IndexError):
            raise Http404
    spec = services.REPORTS[slug]
    lines, date_line = describe_filters(spec, filters, scope)
    user = request.user
    pdf = pdf_export.render(
        title=result.title, tables=tables, institute=settings.INSTITUTE_NAME, address=settings.INSTITUTE_ADDRESS,
        filter_lines=lines, date_line=date_line, generated_by=user.get_full_name() or user.get_username(),
        generated_at=timezone.localtime(), notes=result.notes,
    )
    name = f"vsclms-{slug}-{slugify(filters.year.name) if filters.year else 'no-year'}.pdf"
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response
