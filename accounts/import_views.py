"""Staff CSV upload screens (changes request section 1). Administrator only."""
import time

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core.permissions import administrator_required
from core.validation import DomainError

from . import csv_import

SESSION_KEY = "staff_import"
KEEP_SECONDS = 30 * 60   # a checked file may be imported within half an hour


@administrator_required
@require_http_methods(["GET", "POST"])
def staff_import(request):
    context = {"columns": csv_import.COLUMNS, "required": csv_import.REQUIRED, "errors": {}}
    if request.method == "GET":
        request.session.pop(SESSION_KEY, None)
        return render(request, "accounts/staff_import.html", context)

    step = request.POST.get("step", "upload")
    if step == "confirm":
        saved = request.session.get(SESSION_KEY)
        if not saved or time.time() - saved["at"] > KEEP_SECONDS:
            request.session.pop(SESSION_KEY, None)
            context["errors"] = {"file": "That upload has expired. Upload the file again."}
            return render(request, "accounts/staff_import.html", context)
        try:
            outcome = csv_import.import_rows(rows=saved["rows"], actor=request.user, filename=saved.get("name", ""))
        except DomainError as exc:
            request.session.pop(SESSION_KEY, None)
            results = getattr(exc, "results", None)
            context.update({"errors": exc.errors, "results": results, "summary": csv_import.summarize(results) if results else None})
            return render(request, "accounts/staff_import.html", context)
        request.session.pop(SESSION_KEY, None)
        text = f"Imported {outcome['created']} staff member{'s' if outcome['created'] != 1 else ''}."
        if outcome["welcomed"]:
            text += f" {outcome['welcomed']} welcome email{'s' if outcome['welcomed'] != 1 else ''} with a password link were queued."
        messages.success(request, text)
        return redirect("staff_list")

    upload = request.FILES.get("file")
    if upload is None:
        context["errors"] = {"file": "Choose a CSV file to upload."}
        return render(request, "accounts/staff_import.html", context)
    try:
        rows = csv_import.parse_upload(upload.read(csv_import.MAX_BYTES + 1))
    except DomainError as exc:
        context["errors"] = exc.errors
        return render(request, "accounts/staff_import.html", context)
    results = csv_import.check_rows(rows)
    summary = csv_import.summarize(results)
    if summary["bad"] == 0:
        request.session[SESSION_KEY] = {"rows": rows, "at": time.time(), "name": upload.name}
    else:
        request.session.pop(SESSION_KEY, None)
    context.update({"results": results, "summary": summary, "filename": upload.name})
    return render(request, "accounts/staff_import.html", context)


@administrator_required
@require_http_methods(["GET"])
def staff_import_template(request):
    response = HttpResponse(csv_import.template_csv(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="staff_import_template.csv"'
    return response
