"""Setup screens for the weekly timetable (changes request 4A). Administrator only."""
import time

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from accounts.models import Department, StaffProfile
from core.permissions import administrator_required
from core.validation import DomainError

from . import timetable, timetable_import
from .models import Lecture

PAGE_SIZE = 10
SESSION_KEY = "timetable_import"
KEEP_SECONDS = 30 * 60
FORM = "leaves/timetable_form.html"


def _name(profile):
    return profile.user.get_full_name() or profile.user.get_username()


def _staff_options():
    people = (
        StaffProfile.objects.select_related("user", "department")
        .filter(is_active=True, user__is_active=True)
        .order_by("user__first_name", "user__last_name", "employee_id")
    )
    return [(p.pk, f"{_name(p)} ({p.employee_id}, {p.department.name})") for p in people]


def _weekday_options():
    return [(n, name) for n, name in Lecture.WEEKDAYS]


@administrator_required
@require_http_methods(["GET"])
def timetable_list(request):
    q = request.GET.get("q", "").strip()
    department = request.GET.get("department", "").strip()
    show_off = request.GET.get("all") == "1"
    lecture_filter = Q() if show_off else Q(is_active=True)
    people = StaffProfile.objects.filter(is_active=True, user__is_active=True).select_related("user", "department")
    if department.isdigit():
        people = people.filter(department_id=int(department))
    if q:
        people = people.filter(
            Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q)
            | Q(user__username__icontains=q) | Q(employee_id__icontains=q)
        )
    people = people.prefetch_related(
        Prefetch("lectures", queryset=Lecture.objects.filter(lecture_filter), to_attr="shown_lectures")
    ).order_by("department__name", "user__first_name", "user__last_name", "employee_id")
    page_obj = Paginator(people, PAGE_SIZE).get_page(request.GET.get("page"))
    for person in page_obj:
        person.has_active = any(l.is_active for l in person.shown_lectures)
    base = request.GET.copy()
    base.pop("page", None)
    without = (
        StaffProfile.objects.filter(is_active=True, user__is_active=True)
        .exclude(lectures__is_active=True).count()
    )
    return render(request, "leaves/timetable_list.html", {
        "page_obj": page_obj, "qs_base": base.urlencode(), "without": without,
        "filters": {"q": q, "department": department, "all": "1" if show_off else ""},
        "department_options": [(d.pk, d.name) for d in Department.objects.order_by("name")],
        "has_filters": bool(q or department or show_off),
    })


@administrator_required
@require_http_methods(["GET", "POST"])
def timetable_create(request):
    context = {
        "mode": "create", "staff_options": _staff_options(), "weekday_options": _weekday_options(),
    }
    if request.method == "GET":
        prefill = {"staff": request.GET.get("staff", ""), "weekday": request.GET.get("weekday", "0")}
        return render(request, FORM, {**context, "errors": {}, "values": prefill})
    try:
        lecture = timetable.create_lecture(data=request.POST, actor=request.user)
    except DomainError as exc:
        return render(request, FORM, {**context, "errors": exc.errors, "values": request.POST})
    messages.success(request, f"Lecture added for {_name(lecture.staff)}.")
    return redirect(f"{reverse('timetable_list')}?q={lecture.staff.employee_id}")


@administrator_required
@require_http_methods(["GET", "POST"])
def timetable_edit(request, pk):
    lecture = get_object_or_404(Lecture.objects.select_related("staff__user", "staff__department"), pk=pk)
    context = {"mode": "edit", "lecture": lecture, "weekday_options": _weekday_options()}
    if request.method == "GET":
        values = {
            "weekday": lecture.weekday, "start_time": f"{lecture.start_time:%H:%M}",
            "end_time": f"{lecture.end_time:%H:%M}", "subject": lecture.subject, "class_name": lecture.class_name,
        }
        return render(request, FORM, {**context, "errors": {}, "values": values})
    try:
        timetable.update_lecture(lecture=lecture, data=request.POST, actor=request.user)
    except DomainError as exc:
        return render(request, FORM, {**context, "errors": exc.errors, "values": request.POST})
    messages.success(request, "Lecture saved.")
    return redirect(f"{reverse('timetable_list')}?q={lecture.staff.employee_id}")


@administrator_required
@require_http_methods(["POST"])
def timetable_toggle(request, pk):
    lecture = get_object_or_404(Lecture.objects.select_related("staff__user"), pk=pk)
    wanted = not lecture.is_active
    try:
        timetable.set_lecture_active(lecture=lecture, active=wanted, actor=request.user)
    except DomainError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, "Lecture switched on." if wanted else "Lecture switched off. Past cover keeps its history.")
    return redirect(f"{reverse('timetable_list')}?q={lecture.staff.employee_id}&all=1")


@administrator_required
@require_http_methods(["GET"])
def timetable_export(request):
    response = HttpResponse(timetable_import.export_csv(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="timetable.csv"'
    return response


@administrator_required
@require_http_methods(["GET"])
def timetable_import_template(request):
    response = HttpResponse(timetable_import.template_csv(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="timetable_import_template.csv"'
    return response


@administrator_required
@require_http_methods(["GET", "POST"])
def timetable_import_page(request):
    page = "leaves/timetable_import.html"
    context = {"errors": {}, "values": {"replace": ""}, "results": None, "summary": None, "done": False}
    if request.method == "GET":
        request.session.pop(SESSION_KEY, None)
        return render(request, page, context)

    if request.POST.get("step") == "confirm":
        saved = request.session.pop(SESSION_KEY, None)
        if not saved or time.time() - saved["at"] > KEEP_SECONDS:
            context["errors"] = {"file": "That upload has expired. Upload the file again."}
            return render(request, page, context)
        try:
            results = timetable_import.apply(rows=saved["rows"], replace=saved["replace"], actor=request.user)
        except DomainError as exc:
            results = getattr(exc, "results", None)
            context.update({
                "errors": exc.errors, "results": results,
                "summary": timetable_import.summarize(results) if results else None,
            })
            return render(request, page, context)
        summary = timetable_import.summarize(results)
        messages.success(
            request,
            f"Timetable: {summary['create']} added, {summary['update']} changed, {summary['unchanged']} unchanged.",
        )
        context.update({"results": results, "summary": summary, "done": True})
        return render(request, page, context)

    replace = request.POST.get("replace") == "on"
    context["values"] = {"replace": "on" if replace else ""}
    upload = request.FILES.get("file")
    if upload is None:
        context["errors"] = {"file": "Choose a CSV file to upload."}
        return render(request, page, context)
    try:
        rows = timetable_import.parse_upload(upload.read(timetable_import.MAX_BYTES + 1))
    except DomainError as exc:
        context["errors"] = exc.errors
        return render(request, page, context)
    results = timetable_import.check_rows(rows, replace)
    summary = timetable_import.summarize(results)
    ready = summary["bad"] == 0
    if ready:
        request.session[SESSION_KEY] = {"rows": rows, "replace": replace, "at": time.time()}
    else:
        request.session.pop(SESSION_KEY, None)
    context.update({"results": results, "summary": summary, "filename": upload.name, "ready": ready})
    return render(request, page, context)
