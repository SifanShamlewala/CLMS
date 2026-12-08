"""Department-wise balances and the balance CSV upload (changes request section 3). Administrator only."""
import time

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from academics.models import AcademicYear, LeaveType
from accounts.models import Department
from core.permissions import administrator_required
from core.validation import DomainError

from . import balance_import, balance_overview

SESSION_KEY = "balance_import"
KEEP_SECONDS = 30 * 60


def _years(request, key="year"):
    years = list(AcademicYear.objects.order_by("-start_date"))
    wanted = request.GET.get(key) or request.POST.get(key) or ""
    selected = (
        next((y for y in years if str(y.pk) == wanted), None)
        or next((y for y in years if y.is_active), None)
        or (years[0] if years else None)
    )
    return years, selected


def _number(value):
    return int(value) if (value or "").isdigit() else None


@administrator_required
@require_http_methods(["GET"])
def balance_overview_page(request):
    years, selected = _years(request)
    q = request.GET.get("q", "").strip()
    department = request.GET.get("department", "").strip()
    leave_type = request.GET.get("leave_type", "").strip()
    overview = None
    if selected is not None:
        overview = balance_overview.build(
            selected, department_id=_number(department), leave_type_id=_number(leave_type), q=q,
        )
    return render(request, "leaves/balance_overview.html", {
        "selected": selected, "overview": overview,
        "filters": {"year": str(selected.pk) if selected else "", "q": q, "department": department, "leave_type": leave_type},
        "year_options": [(y.pk, y.name) for y in years],
        "department_options": [(d.pk, d.name) for d in Department.objects.order_by("name")],
        "leave_type_options": [(t.pk, f"{t.name} ({t.code})") for t in LeaveType.objects.order_by("name")],
        "has_filters": bool(q or department or leave_type),
    })


@administrator_required
@require_http_methods(["GET"])
def balance_export(request):
    _, selected = _years(request)
    if selected is None:
        return HttpResponse("Add an academic year first.", status=404, content_type="text/plain")
    overview = balance_overview.build(selected)
    response = HttpResponse(balance_import.export_csv(overview), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="balances_{selected.name}.csv"'
    return response


@administrator_required
@require_http_methods(["GET"])
def balance_import_template(request):
    response = HttpResponse(balance_import.template_csv(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="balance_import_template.csv"'
    return response


@administrator_required
@require_http_methods(["GET", "POST"])
def balance_import_page(request):
    years, selected = _years(request)
    context = {
        "errors": {}, "year_options": [(y.pk, y.name) for y in years],
        "values": {"year": str(selected.pk) if selected else "", "remarks": ""}, "selected": selected,
        "results": None, "summary": None, "done": False,
    }
    if request.method == "GET":
        request.session.pop(SESSION_KEY, None)
        return render(request, "leaves/balance_import.html", context)
    if selected is None:
        context["errors"] = {"file": "Add an academic year first."}
        return render(request, "leaves/balance_import.html", context)

    if request.POST.get("step") == "confirm":
        saved = request.session.pop(SESSION_KEY, None)
        if not saved or time.time() - saved["at"] > KEEP_SECONDS:
            context["errors"] = {"file": "That upload has expired. Upload the file again."}
            return render(request, "leaves/balance_import.html", context)
        year = next((y for y in years if y.pk == saved["year"]), None)
        context["values"] = {"year": str(saved["year"]), "remarks": saved["remarks"]}
        context["selected"] = year
        try:
            results = balance_import.apply(rows=saved["rows"], year=year, remarks=saved["remarks"], actor=request.user)
        except DomainError as exc:
            results = getattr(exc, "results", None)
            context.update({"errors": exc.errors, "results": results, "summary": balance_import.summarize(results) if results else None})
            return render(request, "leaves/balance_import.html", context)
        summary = balance_import.summarize(results)
        messages.success(
            request,
            f"Balances for {year.name}: {summary['create']} created, {summary['update']} updated, {summary['unchanged']} unchanged.",
        )
        context.update({"results": results, "summary": summary, "done": True})
        return render(request, "leaves/balance_import.html", context)

    # upload and check
    remarks = request.POST.get("remarks", "").strip()
    context["values"] = {"year": str(selected.pk), "remarks": remarks}
    upload = request.FILES.get("file")
    if upload is None:
        context["errors"] = {"file": "Choose a CSV file to upload."}
        return render(request, "leaves/balance_import.html", context)
    try:
        rows = balance_import.parse_upload(upload.read(balance_import.MAX_BYTES + 1))
    except DomainError as exc:
        context["errors"] = exc.errors
        return render(request, "leaves/balance_import.html", context)
    if len(remarks) > 300:
        context["errors"] = {"remarks": "Remarks must be at most 300 characters."}
        return render(request, "leaves/balance_import.html", context)
    results = balance_import.check_rows(rows, selected)
    summary = balance_import.summarize(results)
    ready = summary["bad"] == 0
    if ready and summary["update"] and not remarks:
        context["errors"] = {"remarks": "Remarks are required when existing balances change."}
        ready = False
    if ready:
        request.session[SESSION_KEY] = {"rows": rows, "year": selected.pk, "remarks": remarks, "at": time.time()}
    else:
        request.session.pop(SESSION_KEY, None)
    context.update({"results": results, "summary": summary, "filename": upload.name, "ready": ready})
    return render(request, "leaves/balance_import.html", context)
