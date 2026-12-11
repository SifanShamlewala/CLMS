"""The other reports of changes request 7, in the categories the request lists.

Same rules as the first five (see ``services.py``): day figures are added up from ``LeaveDay`` rows, the
scope decides which rows a person may read (``scope.py``), and a wrong filter value is reported and
replaced by the default. AI/ML reports are not part of this system (section 6 was left out).

Categories: Staff, Leave, Leave balance, Department, Workload, Coverage, Transfer, Holiday, Analytical.
"""
import calendar
import datetime
from collections import defaultdict
from decimal import Decimal

from django.db.models import Count, Q
from django.db.models.functions import ExtractIsoWeekDay, TruncMonth

from academics.models import AcademicYear, Holiday, LeaveType
from accounts.models import Department, StaffProfile
from leaves import workload as workload_rules
from leaves.models import LeaveApplication, LeaveDay, LeaveWorkload, Lecture, StaffLeaveBalance, WorkloadTransferRequest
from leaves.workload import person_name

from . import scope as sc
from .services import (
    MEASURE_KEYS, ZERO, Column, DayStatus, Result, Spec, Table, WORKLOAD_STATUS_OPTIONS, _day_rows,
    _measure_columns, _profiles, _sum, _with_totals, _workload_rows, day_measures,
)

AppStatus = LeaveApplication.Status
PENDING_STATES = (AppStatus.WORKLOAD_PENDING, AppStatus.HOD_PENDING, AppStatus.PRINCIPAL_PENDING)
LEAVE_STATUS_OPTIONS = [(value, str(label)) for value, label in AppStatus.choices]
TRANSFER_STATUS_OPTIONS = [(value, str(label)) for value, label in WorkloadTransferRequest.Status.choices]
# One person counts as carrying a heavy load when their hours are 25 % above the average, and a light
# one when 25 % below (the "Workload analysis" report); documented here so it is easy to find.
HEAVY, LIGHT = Decimal("1.25"), Decimal("0.75")
D = Decimal


# ------------------------------------------------------------------ shared helpers
def _minutes(start, end):
    return (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)


def _hours(minutes):
    return (D(minutes) / D(60)).quantize(D("0.1"))


def _people(scope, f, *, active_only=True):
    rows = scope.profiles()
    if active_only:
        rows = rows.filter(is_active=True)
    if f.department:
        rows = rows.filter(department=f.department)
    if f.staff:
        rows = rows.filter(pk=f.staff.pk)
    return rows.order_by("department__name", "user__first_name", "user__last_name", "employee_id")


def _types(f):
    rows = LeaveType.objects.order_by("code")
    return rows.filter(pk=f.leave_type.pk) if f.leave_type else rows.filter(is_active=True)


def _apps(scope, f, statuses=None):
    """Live applications in scope for the chosen year, type, department, person and date range."""
    if f.year is None:
        return scope.applications().none()
    rows = scope.applications().filter(academic_year=f.year).select_related(
        "applicant__user", "applicant__department", "leave_type"
    )
    if f.leave_type:
        rows = rows.filter(leave_type=f.leave_type)
    if f.department:
        rows = rows.filter(applicant__department=f.department)
    if f.staff:
        rows = rows.filter(applicant=f.staff)
    if statuses:
        rows = rows.filter(status__in=statuses)
    if f.date_from:
        rows = rows.filter(end_date__gte=f.date_from)
    if f.date_to:
        rows = rows.filter(start_date__lte=f.date_to)
    return rows


def _filter_workloads(scope, f):
    rows = _workload_rows(scope, f)
    if f.staff:
        rows = rows.filter(Q(assigned_staff=f.staff) | Q(leave_day__leave__applicant=f.staff))
    return rows


def _slot_time(row):
    return f"{row.start_time:%H:%M} to {row.end_time:%H:%M}" if row.start_time else "Whole day"


def _row_status(row):
    return "Withdrawn" if row.is_deleted else row.get_status_display()


def _stamp(value):
    return timezone_date(value) if value else None


def timezone_date(value):
    from django.utils import timezone
    return timezone.localtime(value).date() if timezone.is_aware(value) else value.date()


# ------------------------------------------------------------------------- staff
def staff_list(scope, f):
    rows = _people(scope, f, active_only=False).select_related("designation")
    out = [{
        "employee_id": p.employee_id, "name": person_name(p), "username": p.user.get_username(),
        "email": p.user.email, "department": p.department.name,
        "designation": p.designation.title if p.designation else "", "role": p.get_role_display(),
        "phone": p.phone, "joined_on": p.joined_on, "active": "Active" if p.is_active else "Inactive",
    } for p in rows]
    table = Table("Staff list", [
        Column("employee_id", "Employee ID"), Column("name", "Name"), Column("username", "Username"),
        Column("email", "Email"), Column("department", "Department"), Column("designation", "Designation"),
        Column("role", "Role"), Column("phone", "Phone"), Column("joined_on", "Joined", "date"),
        Column("active", "Status"),
    ], out)
    return Result(sc.STAFF_LIST, "Staff list", [table])


def staff_by_department(scope, f):
    people = _people(scope, f, active_only=False)
    grouped = defaultdict(lambda: defaultdict(int))
    for p in people:
        g = grouped[p.department_id]
        g["total"] += 1
        g["active"] += p.is_active
        g[p.role] += p.is_active
    departments = scope.departments().select_related("hod__user")
    if f.department:
        departments = departments.filter(pk=f.department.pk)
    out = []
    for d in departments.order_by("name"):
        g = grouped.get(d.pk, {})
        out.append({
            "department": d.name, "head": person_name(d.hod) if d.hod else "",
            "total": g.get("total", 0), "active": g.get("active", 0), "inactive": g.get("total", 0) - g.get("active", 0),
            "heads": g.get("HOD", 0), "staff": g.get("STAFF", 0),
        })
    table = Table("Department-wise staff list", [
        Column("department", "Department"), Column("head", "Head of department"), Column("total", "All staff", "int"),
        Column("active", "Active", "int"), Column("inactive", "Inactive", "int"),
        Column("heads", "Heads (active)", "int"), Column("staff", "Staff (active)", "int"),
    ], out)
    _with_totals(table, ("total", "active", "inactive", "heads", "staff"))
    return Result(sc.STAFF_BY_DEPARTMENT, "Department-wise staff list", [table])


def staff_details(scope, f):
    """One row per person: who they are, their weekly teaching, and their leave in the chosen year."""
    people = list(_people(scope, f, active_only=False).select_related("designation"))
    ids = [p.pk for p in people]
    lectures = defaultdict(lambda: [0, 0])
    for lec in Lecture.objects.filter(staff_id__in=ids, is_active=True):
        lectures[lec.staff_id][0] += 1
        lectures[lec.staff_id][1] += _minutes(lec.start_time, lec.end_time)
    apps = defaultdict(int)
    days = {}
    balances = defaultdict(lambda: [ZERO, ZERO])
    if f.year is not None:
        for r in scope.applications().filter(academic_year=f.year, applicant_id__in=ids).values("applicant_id").annotate(n=Count("id")):
            apps[r["applicant_id"]] = r["n"]
        days = {
            r["staff_id"]: r for r in _day_rows(scope, f).filter(staff_id__in=ids).values("staff_id").annotate(**day_measures())
        }
        for b in StaffLeaveBalance.objects.filter(academic_year=f.year, staff_id__in=ids):
            balances[b.staff_id][0] += b.total
            balances[b.staff_id][1] += b.used
    out = []
    for p in people:
        n, minutes = lectures.get(p.pk, [0, 0])
        total, used = balances.get(p.pk, [ZERO, ZERO])
        out.append({
            "employee_id": p.employee_id, "name": person_name(p), "email": p.user.email, "phone": p.phone,
            "department": p.department.name, "designation": p.designation.title if p.designation else "",
            "role": p.get_role_display(), "joined_on": p.joined_on, "active": "Active" if p.is_active else "Inactive",
            "lectures": n, "hours": _hours(minutes), "applications": apps.get(p.pk, 0),
            "approved": days.get(p.pk, {}).get("approved", ZERO), "allowed": total, "remaining": total - used,
        })
    table = Table("Staff details", [
        Column("employee_id", "Employee ID"), Column("name", "Name"), Column("email", "Email"), Column("phone", "Phone"),
        Column("department", "Department"), Column("designation", "Designation"), Column("role", "Role"),
        Column("joined_on", "Joined", "date"), Column("active", "Status"),
        Column("lectures", "Lectures per week", "int"), Column("hours", "Teaching hours per week", "hours"),
        Column("applications", "Applications", "int"), Column("approved", "Approved days", "days"),
        Column("allowed", "Allowed days", "days"), Column("remaining", "Remaining days", "days"),
    ], out, note="Leave figures are for the chosen academic year; allowed and remaining add up all leave types.")
    return Result(sc.STAFF_DETAILS, "Staff details", [table])


# ------------------------------------------------------------------------- leave
def _leave_table(title, rows):
    rows = rows.annotate(
        counted=_sum("days__fraction", days__is_counted=True),
        paid=_sum("days__paid_deducted", days__is_counted=True, days__status=DayStatus.APPROVED),
        lwp_days=_sum("days__fraction", days__is_counted=True, days__status=DayStatus.APPROVED, days__is_lwp=True),
    ).order_by("start_date", "id")
    out = [{
        "id": a.pk, "employee_id": a.applicant.employee_id, "name": person_name(a.applicant),
        "department": a.applicant.department.name, "leave_type": a.leave_type.code,
        "start_date": a.start_date, "end_date": a.end_date, "days": a.counted, "paid": a.paid, "lwp": a.lwp_days,
        "status": a.get_status_display(), "submitted": _stamp(a.submitted_at), "decided": _stamp(a.decided_at),
        "reason": a.reason,
    } for a in rows]
    table = Table(title, [
        Column("id", "Application", "int"), Column("employee_id", "Employee ID"), Column("name", "Name"),
        Column("department", "Department"), Column("leave_type", "Leave type"), Column("start_date", "From", "date"),
        Column("end_date", "To", "date"), Column("days", "Days counted", "days"), Column("paid", "Paid", "days"),
        Column("lwp", "Without pay", "days"), Column("status", "Status"), Column("submitted", "Submitted", "date"),
        Column("decided", "Decided", "date"), Column("reason", "Reason"),
    ], out, note="Days counted skip Sundays and holidays. Paid and without pay are the approved part.")
    return _with_totals(table, ("days", "paid", "lwp"))


def _leave_report(slug, title, statuses):
    def build(scope, f):
        wanted = [f.status] if f.status else statuses
        return Result(slug, title, [_leave_table(title, _apps(scope, f, wanted))])
    return build


# ------------------------------------------------------------------------ balances
def _balance_rows(scope, f):
    """Every active person x leave type (a missing balance shows 0, as on the Balances screen)."""
    if f.year is None:
        return []
    people = list(_people(scope, f))
    types = list(_types(f))
    found = {
        (b.staff_id, b.leave_type_id): b
        for b in StaffLeaveBalance.objects.filter(academic_year=f.year, staff__in=[p.pk for p in people])
    }
    out = []
    for p in people:
        for t in types:
            b = found.get((p.pk, t.pk))
            total, used = (b.total, b.used) if b else (ZERO, ZERO)
            out.append((p, t, total, used))
    return out


def _pct(used, total):
    return (D(used) * 100 / D(total)).quantize(D("0.1")) if total else ZERO


def balance_staff(scope, f):
    out = [{
        "employee_id": p.employee_id, "name": person_name(p), "department": p.department.name,
        "leave_type": t.code, "total": total, "used": used, "remaining": total - used, "pct": _pct(used, total),
    } for p, t, total, used in _balance_rows(scope, f)]
    table = Table("Staff-wise leave balance", [
        Column("employee_id", "Employee ID"), Column("name", "Name"), Column("department", "Department"),
        Column("leave_type", "Leave type"), Column("total", "Allowed", "days"), Column("used", "Used", "days"),
        Column("remaining", "Remaining", "days"), Column("pct", "Used share", "pct"),
    ], out, note="A person without a balance row for a leave type shows 0 allowed.")
    return Result(sc.BALANCE_STAFF, "Staff-wise leave balance", [_with_totals(table, ("total", "used", "remaining"))])


def balance_department(scope, f):
    grouped = defaultdict(lambda: [0, ZERO, ZERO])
    for p, t, total, used in _balance_rows(scope, f):
        g = grouped[(p.department.name, t.code)]
        g[0] += 1
        g[1] += total
        g[2] += used
    out = [
        {"department": d, "leave_type": c, "people": g[0], "total": g[1], "used": g[2], "remaining": g[1] - g[2],
         "pct": _pct(g[2], g[1])}
        for (d, c), g in sorted(grouped.items())
    ]
    table = Table("Department-wise leave balance", [
        Column("department", "Department"), Column("leave_type", "Leave type"), Column("people", "Staff", "int"),
        Column("total", "Allowed", "days"), Column("used", "Used", "days"), Column("remaining", "Remaining", "days"),
        Column("pct", "Used share", "pct"),
    ], out)
    return Result(sc.BALANCE_DEPARTMENT, "Department-wise leave balance", [_with_totals(table, ("total", "used", "remaining"))])


def balance_utilisation(scope, f):
    per = defaultdict(lambda: [ZERO, ZERO])
    people = {}
    for p, t, total, used in _balance_rows(scope, f):
        per[p.pk][0] += total
        per[p.pk][1] += used
        people[p.pk] = p
    pending = {}
    if f.year is not None and people:
        pending = {
            r["staff_id"]: r for r in _day_rows(scope, f).filter(staff_id__in=list(people))
            .values("staff_id").annotate(**day_measures())
        }
    out = []
    for pk, (total, used) in per.items():
        p = people[pk]
        d = pending.get(pk, {})
        out.append({
            "employee_id": p.employee_id, "name": person_name(p), "department": p.department.name,
            "total": total, "used": used, "remaining": total - used, "pct": _pct(used, total),
            "approved": d.get("approved", ZERO), "pending": d.get("pending", ZERO), "lwp": d.get("lwp", ZERO),
        })
    out.sort(key=lambda r: (-r["pct"], r["department"], r["name"]))
    table = Table("Leave utilisation", [
        Column("employee_id", "Employee ID"), Column("name", "Name"), Column("department", "Department"),
        Column("total", "Allowed", "days"), Column("used", "Used", "days"), Column("remaining", "Remaining", "days"),
        Column("pct", "Used share", "pct"), Column("approved", "Approved days", "days"),
        Column("pending", "Pending days", "days"), Column("lwp", "Without pay", "days"),
    ], out, note="Most used first. All leave types are added together.")
    return Result(sc.BALANCE_UTILISATION, "Leave utilisation", [_with_totals(table, ("total", "used", "remaining", "approved", "pending", "lwp"))])


# ------------------------------------------------------------------- departments
def department_leave(scope, f):
    rows = _apps(scope, f).values("applicant__department__name", "leave_type__code", "status").annotate(
        n=Count("id", distinct=True), approved_days=_sum("days__fraction", days__is_counted=True, days__status=DayStatus.APPROVED),
        lwp_days=_sum("days__fraction", days__is_counted=True, days__status=DayStatus.APPROVED, days__is_lwp=True),
    )
    grouped = defaultdict(lambda: defaultdict(lambda: ZERO))
    for r in rows:
        g = grouped[(r["applicant__department__name"], r["leave_type__code"])]
        g["applications"] += r["n"]
        key = ("pending" if r["status"] in PENDING_STATES else r["status"].lower())
        g[key] += r["n"]
        g["days"] += r["approved_days"]
        g["lwp"] += r["lwp_days"]
    out = [
        {"department": d, "leave_type": t, "applications": int(g["applications"]), "approved": int(g["approved"]),
         "pending": int(g["pending"]), "rejected": int(g["rejected"]), "cancelled": int(g["cancelled"]),
         "days": g["days"], "lwp": g["lwp"]}
        for (d, t), g in sorted(grouped.items())
    ]
    table = Table("Department-wise leave summary", [
        Column("department", "Department"), Column("leave_type", "Leave type"),
        Column("applications", "Applications", "int"), Column("approved", "Approved", "int"),
        Column("pending", "Pending", "int"), Column("rejected", "Rejected", "int"), Column("cancelled", "Cancelled", "int"),
        Column("days", "Approved days", "days"), Column("lwp", "Of which without pay", "days"),
    ], out, note="Applications are counted by their current status; days are the approved days.")
    return Result(sc.DEPARTMENT_LEAVE, "Department-wise leave summary",
                  [_with_totals(table, ("applications", "approved", "pending", "rejected", "cancelled", "days", "lwp"))])


def department_staff(scope, f):
    people = list(_people(scope, f, active_only=False))
    by_dept = defaultdict(list)
    for p in people:
        by_dept[p.department_id].append(p)
    ids = [p.pk for p in people if p.is_active]
    taught = {r["staff_id"] for r in Lecture.objects.filter(staff_id__in=ids, is_active=True).values("staff_id")}
    apps = {}
    days = {}
    if f.year is not None:
        apps = {r["applicant__department_id"]: r["n"] for r in _apps(scope, f).values("applicant__department_id").annotate(n=Count("id"))}
        days = {r["staff__department_id"]: r["approved"] for r in _day_rows(scope, f).values("staff__department_id").annotate(approved=day_measures()["approved"])}
    departments = scope.departments().select_related("hod__user")
    if f.department:
        departments = departments.filter(pk=f.department.pk)
    out = []
    for d in departments.order_by("name"):
        members = by_dept.get(d.pk, [])
        active = [p for p in members if p.is_active]
        approved = days.get(d.pk, ZERO)
        out.append({
            "department": d.name, "head": person_name(d.hod) if d.hod else "", "total": len(members), "active": len(active),
            "with_timetable": sum(1 for p in active if p.pk in taught), "applications": apps.get(d.pk, 0),
            "approved": approved, "per_person": (approved / len(active)).quantize(D("0.1")) if active else ZERO,
        })
    table = Table("Department-wise staff statistics", [
        Column("department", "Department"), Column("head", "Head of department"), Column("total", "All staff", "int"),
        Column("active", "Active", "int"), Column("with_timetable", "With a timetable", "int"),
        Column("applications", "Applications", "int"), Column("approved", "Approved days", "days"),
        Column("per_person", "Approved days per active person", "hours"),
    ], out, note="Applications and days are for the chosen academic year.")
    return Result(sc.DEPARTMENT_STAFF, "Department-wise staff statistics",
                  [_with_totals(table, ("total", "active", "with_timetable", "applications", "approved"))])


# ------------------------------------------------------------------ workload load
def _teaching(ids):
    """``{staff id: (lectures per week, minutes per week)}`` from the active timetable."""
    result = defaultdict(lambda: [0, 0])
    for lec in Lecture.objects.filter(staff_id__in=ids, is_active=True):
        result[lec.staff_id][0] += 1
        result[lec.staff_id][1] += _minutes(lec.start_time, lec.end_time)
    return result


def _cover_by_person(rows):
    """Cover rows by colleague: ``{id: dict(requests, accepted, pending, minutes)}`` (withdrawn left out)."""
    result = defaultdict(lambda: defaultdict(int))
    for w in rows.filter(is_deleted=False):
        g = result[w.assigned_staff_id]
        g["requests"] += 1
        if w.status == LeaveWorkload.Status.ACCEPTED:
            g["accepted"] += 1
            if w.start_time:
                g["minutes"] += _minutes(w.start_time, w.end_time)
        elif w.status == LeaveWorkload.Status.PENDING:
            g["pending"] += 1
    return result


def workload_staff(scope, f):
    people = list(_people(scope, f))
    ids = [p.pk for p in people]
    teaching = _teaching(ids)
    cover = _cover_by_person(_workload_rows(scope, f).filter(assigned_staff_id__in=ids))
    out = []
    for p in people:
        n, minutes = teaching.get(p.pk, [0, 0])
        c = cover.get(p.pk, {})
        out.append({
            "employee_id": p.employee_id, "name": person_name(p), "department": p.department.name,
            "lectures": n, "hours": _hours(minutes), "requests": c.get("requests", 0), "accepted": c.get("accepted", 0),
            "pending": c.get("pending", 0), "cover_hours": _hours(c.get("minutes", 0)),
        })
    table = Table("Staff-wise workload", [
        Column("employee_id", "Employee ID"), Column("name", "Name"), Column("department", "Department"),
        Column("lectures", "Lectures per week", "int"), Column("hours", "Teaching hours per week", "hours"),
        Column("requests", "Cover requests", "int"), Column("accepted", "Cover accepted", "int"),
        Column("pending", "Cover waiting", "int"), Column("cover_hours", "Cover hours accepted", "hours"),
    ], out, note="Teaching comes from the weekly timetable; cover is for the chosen year and dates.")
    return Result(sc.WORKLOAD_STAFF, "Staff-wise workload", [_with_totals(table, ("lectures", "hours", "requests", "accepted", "pending", "cover_hours"))])


def workload_department(scope, f):
    people = list(_people(scope, f))
    ids = [p.pk for p in people]
    teaching = _teaching(ids)
    cover = _cover_by_person(_workload_rows(scope, f).filter(assigned_staff_id__in=ids))
    needed = defaultdict(int)
    for r in _workload_rows(scope, f).filter(is_deleted=False).values("leave_day__leave__applicant__department_id").annotate(n=Count("id")):
        needed[r["leave_day__leave__applicant__department_id"]] += r["n"]
    grouped = defaultdict(lambda: defaultdict(lambda: 0))
    for p in people:
        g = grouped[p.department_id]
        g["staff"] += 1
        g["lectures"] += teaching.get(p.pk, [0, 0])[0]
        g["minutes"] += teaching.get(p.pk, [0, 0])[1]
        g["given"] += cover.get(p.pk, {}).get("requests", 0)
        g["accepted"] += cover.get(p.pk, {}).get("accepted", 0)
    departments = scope.departments()
    if f.department:
        departments = departments.filter(pk=f.department.pk)
    out = []
    for d in departments.order_by("name"):
        g = grouped.get(d.pk, {})
        staff = g.get("staff", 0)
        out.append({
            "department": d.name, "staff": staff, "lectures": g.get("lectures", 0), "hours": _hours(g.get("minutes", 0)),
            "avg": (_hours(g.get("minutes", 0)) / staff).quantize(D("0.1")) if staff else ZERO,
            "given": g.get("given", 0), "accepted": g.get("accepted", 0), "needed": needed.get(d.pk, 0),
        })
    table = Table("Department-wise workload", [
        Column("department", "Department"), Column("staff", "Active staff", "int"), Column("lectures", "Lectures per week", "int"),
        Column("hours", "Teaching hours per week", "hours"), Column("avg", "Hours per person", "hours"),
        Column("given", "Cover asked of the department", "int"), Column("accepted", "Cover accepted", "int"),
        Column("needed", "Cover needed by its staff on leave", "int"),
    ], out)
    return Result(sc.WORKLOAD_DEPARTMENT, "Department-wise workload", [_with_totals(table, ("staff", "lectures", "hours", "given", "accepted", "needed"))])


# ------------------------------------------------------------------------ coverage
def coverage_lectures(scope, f):
    rows = _filter_workloads(scope, f).select_related(
        "assigned_staff__user", "assigned_staff__department", "leave_day__leave__applicant__user",
        "leave_day__leave__applicant__department", "transferred_from__assigned_staff__user", "lecture",
    ).order_by("date", "start_time", "id")
    out = [{
        "date": w.date, "day": calendar.day_name[w.date.weekday()], "time": _slot_time(w),
        "lecture": w.lecture_label or "Whole day", "applicant": person_name(w.leave_day.leave.applicant),
        "applicant_department": w.leave_day.leave.applicant.department.name, "colleague": person_name(w.assigned_staff),
        "colleague_department": w.assigned_staff.department.name, "status": _row_status(w),
        "from": person_name(w.transferred_from.assigned_staff) if w.transferred_from else "", "leave": w.leave_day.leave_id,
    } for w in rows]
    table = Table("Lecture coverage details", [
        Column("date", "Date", "date"), Column("day", "Day"), Column("time", "Lecture time"), Column("lecture", "Lecture"),
        Column("applicant", "On leave"), Column("applicant_department", "Department"), Column("colleague", "Covering colleague"),
        Column("colleague_department", "Colleague's department"), Column("status", "Status"),
        Column("from", "Handed over from"), Column("leave", "Application", "int"),
    ], out)
    return Result(sc.COVERAGE_LECTURES, "Lecture coverage details", [table])


def coverage_colleague(scope, f):
    rows = _filter_workloads(scope, f).filter(is_deleted=False)
    grouped = defaultdict(lambda: defaultdict(int))
    for w in rows:
        g = grouped[w.assigned_staff_id]
        g["requests"] += 1
        g[w.status.lower()] += 1
        if w.status == LeaveWorkload.Status.ACCEPTED and w.start_time:
            g["lectures"] += 1
            g["minutes"] += _minutes(w.start_time, w.end_time)
    people = _profiles(grouped)
    out = [{
        "employee_id": people[pk].employee_id, "name": person_name(people[pk]), "department": people[pk].department.name,
        "requests": g["requests"], "accepted": g["accepted"], "pending": g["pending"], "rejected": g["rejected"],
        "transferred": g["transferred"], "lectures": g["lectures"], "hours": _hours(g["minutes"]),
    } for pk, g in grouped.items()]
    out.sort(key=lambda r: (r["department"], r["name"], r["employee_id"]))
    table = Table("Colleague-wise coverage", [
        Column("employee_id", "Employee ID"), Column("name", "Colleague"), Column("department", "Department"),
        Column("requests", "Requests", "int"), Column("accepted", "Accepted", "int"), Column("pending", "Waiting", "int"),
        Column("rejected", "Rejected", "int"), Column("transferred", "Transferred away", "int"),
        Column("lectures", "Lectures covered", "int"), Column("hours", "Hours covered", "hours"),
    ], out, note="Withdrawn requests are left out. Hours count accepted lectures only.")
    return Result(sc.COVERAGE_COLLEAGUE, "Colleague-wise coverage",
                  [_with_totals(table, ("requests", "accepted", "pending", "rejected", "transferred", "lectures", "hours"))])


def coverage_pending(scope, f):
    """Lectures that still need an accepted colleague: nobody asked yet, or the colleague has not answered."""
    out = []
    in_range = lambda d: (not f.date_from or d >= f.date_from) and (not f.date_to or d <= f.date_to)
    waiting = _apps(scope, f, [AppStatus.WORKLOAD_PENDING]).order_by("start_date", "id")
    for leave in waiting:
        states, by_lecture = workload_rules.slot_statuses(leave)
        for slot, statuses in states:
            if all(s == LeaveWorkload.Status.ACCEPTED for s in statuses) and statuses or not in_range(slot.date):
                continue
            rows = workload_rules.active_workloads().filter(leave_day=slot.day, **({"lecture": slot.lecture} if slot.lecture else {"lecture__isnull": True})).select_related("assigned_staff__user")
            out.append({
                "date": slot.date, "time": slot.text if slot.lecture else "Whole day", "leave": leave.pk,
                "applicant": person_name(leave.applicant), "department": leave.applicant.department.name,
                "colleague": ", ".join(person_name(r.assigned_staff) for r in rows),
                "state": "Waiting for the colleague's answer" if statuses else "Nobody asked yet", "status": leave.get_status_display(),
            })
    handed = _workload_rows(scope, f).filter(
        is_deleted=False, status=LeaveWorkload.Status.PENDING, transferred_from__isnull=False,
        leave_day__leave__status__in=[AppStatus.HOD_PENDING, AppStatus.PRINCIPAL_PENDING, AppStatus.APPROVED],
    ).select_related("assigned_staff__user", "leave_day__leave__applicant__user", "leave_day__leave__applicant__department")
    if f.staff:
        handed = handed.filter(Q(assigned_staff=f.staff) | Q(leave_day__leave__applicant=f.staff))
    for w in handed:
        leave = w.leave_day.leave
        out.append({
            "date": w.date, "time": _slot_time(w), "leave": leave.pk, "applicant": person_name(leave.applicant),
            "department": leave.applicant.department.name, "colleague": person_name(w.assigned_staff),
            "state": "Handed over, waiting for the new colleague", "status": leave.get_status_display(),
        })
    out.sort(key=lambda r: (r["date"], r["leave"]))
    table = Table("Pending coverage", [
        Column("date", "Date", "date"), Column("time", "Lecture time"), Column("leave", "Application", "int"),
        Column("applicant", "On leave"), Column("department", "Department"), Column("colleague", "Colleague asked"),
        Column("state", "What is missing"), Column("status", "Leave status"),
    ], out, note="Only lectures that still lack an accepted colleague are listed.")
    return Result(sc.COVERAGE_PENDING, "Pending coverage", [table])


# ------------------------------------------------------------------------ transfers
def _transfer_rows(scope, f, force_status=None):
    rows = scope.transfers().select_related(
        "workload__assigned_staff__user", "workload__assigned_staff__department", "proposed_assignee__user",
        "workload__leave_day__leave__applicant__user", "workload__leave_day__leave__applicant__department", "decided_by",
    )
    if f.year is not None:
        rows = rows.filter(workload__leave_day__leave__academic_year=f.year)
    else:
        rows = rows.none()
    if f.leave_type:
        rows = rows.filter(workload__leave_day__leave__leave_type=f.leave_type)
    if f.department:
        rows = rows.filter(workload__leave_day__leave__applicant__department=f.department)
    if f.staff:
        rows = rows.filter(
            Q(workload__assigned_staff=f.staff) | Q(proposed_assignee=f.staff)
            | Q(workload__leave_day__leave__applicant=f.staff)
        )
    status = force_status or f.status
    if status:
        rows = rows.filter(status=status)
    if f.date_from:
        rows = rows.filter(workload__date__gte=f.date_from)
    if f.date_to:
        rows = rows.filter(workload__date__lte=f.date_to)
    return rows.order_by("-created_at", "-id")


def _transfer_table(title, rows):
    out = []
    for t in rows:
        w = t.workload
        leave = w.leave_day.leave
        out.append({
            "requested": _stamp(t.created_at), "date": w.date, "time": _slot_time(w), "lecture": w.lecture_label or "Whole day",
            "applicant": person_name(leave.applicant), "department": leave.applicant.department.name,
            "from": person_name(w.assigned_staff), "to": person_name(t.proposed_assignee), "reason": t.reason,
            "status": t.get_status_display(), "decided_by": (t.decided_by.get_full_name() or t.decided_by.get_username()) if t.decided_by else "",
            "decided": _stamp(t.decided_at), "remarks": t.decision_remarks, "leave": leave.pk,
        })
    return Table(title, [
        Column("requested", "Requested", "date"), Column("date", "Lecture date", "date"), Column("time", "Lecture time"),
        Column("lecture", "Lecture"), Column("applicant", "On leave"), Column("department", "Department"),
        Column("from", "From"), Column("to", "To"), Column("reason", "Reason"), Column("status", "Status"),
        Column("decided_by", "Decided by"), Column("decided", "Decided", "date"), Column("remarks", "Remarks"),
        Column("leave", "Application", "int"),
    ], out)


def transfer_history(scope, f):
    return Result(sc.TRANSFER_HISTORY, "Workload transfer history", [_transfer_table("Workload transfer history", _transfer_rows(scope, f))])


def transfer_pending(scope, f):
    rows = _transfer_rows(scope, f, force_status=WorkloadTransferRequest.Status.PENDING)
    return Result(sc.TRANSFER_PENDING, "Pending transfer requests", [_transfer_table("Pending transfer requests", rows)])


# ------------------------------------------------------------------------- holidays
def _holidays(f):
    rows = Holiday.objects.filter(is_deleted=False).select_related("academic_year").order_by("date")
    if f.year is not None:
        rows = rows.filter(academic_year=f.year)
    else:
        rows = rows.none()
    if f.date_from:
        rows = rows.filter(date__gte=f.date_from)
    if f.date_to:
        rows = rows.filter(date__lte=f.date_to)
    return rows


def holiday_list(scope, f):
    out = [{"date": h.date, "day": calendar.day_name[h.date.weekday()], "name": h.name, "year": h.academic_year.name} for h in _holidays(f)]
    table = Table("Holiday list", [
        Column("date", "Date", "date"), Column("day", "Day"), Column("name", "Holiday"), Column("year", "Academic year"),
    ], out)
    return Result(sc.HOLIDAY_LIST, "Holiday list", [table])


def holiday_calendar(scope, f):
    by_month = defaultdict(list)
    for h in _holidays(f):
        by_month[h.date.replace(day=1)].append(h)
    out = [{
        "month": month, "count": len(items),
        "holidays": "; ".join(f"{h.date:%d} {calendar.day_abbr[h.date.weekday()]} {h.name}" for h in items),
    } for month, items in sorted(by_month.items())]
    table = Table("Monthly holiday calendar", [
        Column("month", "Month", "month"), Column("count", "Holidays", "int"), Column("holidays", "Dates"),
    ], out)
    return Result(sc.HOLIDAY_CALENDAR, "Monthly holiday calendar", [_with_totals(table, ("count",))])


# ---------------------------------------------------------------------- analytical
def analytics_monthly(scope, f):
    days = {r["month"]: r for r in _day_rows(scope, f).annotate(month=TruncMonth("date")).values("month").annotate(**day_measures())}
    apps = {r["month"]: r["n"] for r in _apps(scope, f).annotate(month=TruncMonth("start_date")).values("month").annotate(n=Count("id"))}
    covers = {
        r["month"]: r["n"] for r in _workload_rows(scope, f).filter(is_deleted=False)
        .annotate(month=TruncMonth("date")).values("month").annotate(n=Count("id"))
    }
    out = []
    for month in sorted(set(days) | set(apps) | set(covers)):
        d = days.get(month, {})
        n = apps.get(month, 0)
        requested = d.get("requested", ZERO)
        out.append({
            "month": month, "applications": n, "requested": requested, "approved": d.get("approved", ZERO),
            "pending": d.get("pending", ZERO), "declined": d.get("declined", ZERO), "lwp": d.get("lwp", ZERO),
            "average": (requested / n).quantize(D("0.1")) if n else ZERO, "covers": covers.get(month, 0),
        })
    table = Table("Monthly trends", [
        Column("month", "Month", "month"), Column("applications", "Applications starting", "int"),
        Column("requested", "Days requested", "days"), Column("approved", "Approved", "days"), Column("pending", "Pending", "days"),
        Column("declined", "Rejected / cancelled", "days"), Column("lwp", "Without pay", "days"),
        Column("average", "Days per application", "hours"), Column("covers", "Cover requests", "int"),
    ], out, note="Days are placed in the month of their own date; applications in the month they start.")
    return Result(sc.ANALYTICS_MONTHLY, "Monthly trends", [_with_totals(table, ("applications", "requested", "approved", "pending", "declined", "lwp", "covers"))])


def analytics_yearly(scope, f):
    """All academic years side by side; the year filter is ignored, the others apply."""
    base = scope.applications()
    days = scope.days()
    work = scope.workloads().filter(is_deleted=False)
    if f.leave_type:
        base, days = base.filter(leave_type=f.leave_type), days.filter(leave__leave_type=f.leave_type)
        work = work.filter(leave_day__leave__leave_type=f.leave_type)
    if f.department:
        base, days = base.filter(applicant__department=f.department), days.filter(staff__department=f.department)
        work = work.filter(scope_department_q(f.department.pk))
    apps = {
        r["academic_year_id"]: r for r in base.values("academic_year_id").annotate(
            n=Count("id"), approved=Count("id", filter=Q(status=AppStatus.APPROVED)),
            rejected=Count("id", filter=Q(status=AppStatus.REJECTED)), cancelled=Count("id", filter=Q(status=AppStatus.CANCELLED)),
            people=Count("applicant", distinct=True),
        )
    }
    measured = {r["leave__academic_year_id"]: r for r in days.values("leave__academic_year_id").annotate(**day_measures())}
    covers = {r["leave_day__leave__academic_year_id"]: r["n"] for r in work.values("leave_day__leave__academic_year_id").annotate(n=Count("id"))}
    out = []
    for year in AcademicYear.objects.order_by("start_date"):
        a, d = apps.get(year.pk, {}), measured.get(year.pk, {})
        out.append({
            "year": year.name, "applications": a.get("n", 0), "approved_apps": a.get("approved", 0), "rejected": a.get("rejected", 0),
            "cancelled": a.get("cancelled", 0), "people": a.get("people", 0), "approved": d.get("approved", ZERO),
            "lwp": d.get("lwp", ZERO), "reversed": d.get("reversed", ZERO), "covers": covers.get(year.pk, 0),
        })
    table = Table("Yearly trends", [
        Column("year", "Academic year"), Column("applications", "Applications", "int"), Column("approved_apps", "Approved", "int"),
        Column("rejected", "Rejected", "int"), Column("cancelled", "Cancelled", "int"), Column("people", "People who applied", "int"),
        Column("approved", "Approved days", "days"), Column("lwp", "Without pay", "days"), Column("reversed", "Reversed", "days"),
        Column("covers", "Cover requests", "int"),
    ], out, note="Every academic year is shown; the year filter does not apply here.")
    return Result(sc.ANALYTICS_YEARLY, "Yearly trends", [_with_totals(table, ("applications", "approved_apps", "rejected", "cancelled", "approved", "lwp", "reversed", "covers"))])


def scope_department_q(pk):
    return sc.workload_department_q(pk)


def analytics_pattern(scope, f):
    days = _day_rows(scope, f)
    weekdays = {r["wd"]: r for r in days.annotate(wd=ExtractIsoWeekDay("date")).values("wd").annotate(**day_measures())}
    by_day = [{"day": calendar.day_name[i - 1], **{k: weekdays.get(i, {}).get(k, ZERO) for k in ("requested", "approved", "pending")}} for i in range(1, 7)]
    total = sum((r["requested"] for r in by_day), ZERO)
    for r in by_day:
        r["share"] = _pct(r["requested"], total)
    t_day = Table("By day of the week", [
        Column("day", "Day"), Column("requested", "Days requested", "days"), Column("approved", "Approved", "days"),
        Column("pending", "Pending", "days"), Column("share", "Share of all days", "pct"),
    ], by_day)
    by_type = [
        {"leave_type": r["leave__leave_type__code"], **{k: r[k] for k in ("requested", "approved", "pending", "lwp")}}
        for r in days.values("leave__leave_type__code").annotate(**day_measures()).order_by("leave__leave_type__code")
    ]
    t_type = Table("By leave type", [
        Column("leave_type", "Leave type"), Column("requested", "Days requested", "days"), Column("approved", "Approved", "days"),
        Column("pending", "Pending", "days"), Column("lwp", "Without pay", "days"),
    ], by_type)
    buckets = {"1 day or less": 0, "2 to 3 days": 0, "4 to 7 days": 0, "More than 7 days": 0}
    for a in _apps(scope, f).annotate(counted=_sum("days__fraction", days__is_counted=True)):
        n = a.counted
        key = "1 day or less" if n <= 1 else "2 to 3 days" if n <= 3 else "4 to 7 days" if n <= 7 else "More than 7 days"
        buckets[key] += 1
    t_len = Table("By length of application", [Column("length", "Counted days"), Column("applications", "Applications", "int")],
                  [{"length": k, "applications": v} for k, v in buckets.items()])
    by_dept = [
        {"department": r["staff__department__name"], **{k: r[k] for k in ("requested", "approved", "pending", "lwp")}}
        for r in days.values("staff__department__name").annotate(**day_measures()).order_by("staff__department__name")
    ]
    t_dept = Table("By department", [
        Column("department", "Department"), Column("requested", "Days requested", "days"), Column("approved", "Approved", "days"),
        Column("pending", "Pending", "days"), Column("lwp", "Without pay", "days"),
    ], by_dept)
    notes = []
    if total:
        edge = by_day[0]["requested"] + by_day[4]["requested"] + by_day[5]["requested"]
        notes.append(
            f"Mondays, Fridays and Saturdays hold {_pct(edge, total)}% of the requested days (they sit next to the weekly off day)."
        )
    return Result(sc.ANALYTICS_PATTERN, "Leave pattern analysis", [t_day, t_type, t_len, t_dept], notes)


def analytics_workload(scope, f):
    people = list(_people(scope, f))
    ids = [p.pk for p in people]
    teaching = _teaching(ids)
    cover = _cover_by_person(_workload_rows(scope, f).filter(assigned_staff_id__in=ids))
    loads = {}
    for p in people:
        minutes = teaching.get(p.pk, [0, 0])[1] + cover.get(p.pk, {}).get("minutes", 0)
        loads[p.pk] = _hours(minutes)
    average = (sum(loads.values(), ZERO) / len(loads)) if loads else ZERO
    out = []
    for p in people:
        n, minutes = teaching.get(p.pk, [0, 0])
        load = loads[p.pk]
        level = "Heavy" if average and load > average * HEAVY else "Light" if average and load < average * LIGHT else "Normal"
        out.append({
            "employee_id": p.employee_id, "name": person_name(p), "department": p.department.name, "hours": _hours(minutes),
            "cover": _hours(cover.get(p.pk, {}).get("minutes", 0)), "load": load,
            "vs_average": (load - average).quantize(D("0.1")), "level": level,
        })
    out.sort(key=lambda r: (-r["load"], r["department"], r["name"]))
    table = Table("Workload analysis", [
        Column("employee_id", "Employee ID"), Column("name", "Name"), Column("department", "Department"),
        Column("hours", "Teaching hours per week", "hours"), Column("cover", "Cover hours accepted", "hours"),
        Column("load", "Load (hours)", "hours"), Column("vs_average", "Difference from average", "hours"), Column("level", "Load level"),
    ], out, note=(
        f"Average load is {average.quantize(D('0.1'))} hours. Heavy means more than 25 % above the average, light more than 25 % below. "
        "It is a plain count of hours from the timetable and accepted cover, to help the person who plans the workload."
    ))
    return Result(sc.ANALYTICS_WORKLOAD, "Workload analysis", [table])


# --------------------------------------------------------------------- registration
ST, WK = "Staff Reports", "Workload Reports"
LV, BL, DP = "Leave Reports", "Leave Balance Reports", "Department Reports"
CV, TR, HL, AN = "Coverage Reports", "Transfer Reports", "Holiday Reports", "Analytical Reports"
CATEGORIES = (ST, LV, BL, DP, WK, CV, TR, HL, AN)

SPECS = [
    Spec(sc.STAFF_LIST, "Staff list", "Every staff member with department, role and contact details.", ("department", "staff"), ST),
    Spec(sc.STAFF_BY_DEPARTMENT, "Department-wise staff list", "Staff numbers and the head of each department.", ("department",), ST),
    Spec(sc.STAFF_DETAILS, "Staff details", "Personal details with weekly teaching and leave for the year.", ("year", "department", "staff"), ST),
    Spec(sc.LEAVE_ALL, "All leave applications", "Every application with its days, paid and unpaid part and status.",
         ("year", "leave_type", "department", "staff", "status", "date_from", "date_to"), LV, tuple(LEAVE_STATUS_OPTIONS), "Leave status"),
    Spec(sc.LEAVE_APPROVED, "Approved leaves", "Applications that were approved.", ("year", "leave_type", "department", "staff", "date_from", "date_to"), LV),
    Spec(sc.LEAVE_REJECTED, "Rejected leaves", "Applications that were rejected.", ("year", "leave_type", "department", "staff", "date_from", "date_to"), LV),
    Spec(sc.LEAVE_PENDING, "Pending leaves", "Applications still waiting for cover, a head or the Principal.", ("year", "leave_type", "department", "staff", "date_from", "date_to"), LV),
    Spec(sc.BALANCE_STAFF, "Staff-wise leave balance", "Allowed, used and remaining days for each person and leave type.", ("year", "leave_type", "department", "staff"), BL),
    Spec(sc.BALANCE_DEPARTMENT, "Department-wise leave balance", "Allowed, used and remaining days added up by department.", ("year", "leave_type", "department"), BL),
    Spec(sc.BALANCE_UTILISATION, "Leave utilisation", "How much of the allowance each person has used, most used first.", ("year", "leave_type", "department", "staff"), BL),
    Spec(sc.DEPARTMENT_LEAVE, "Department-wise leave summary", "Applications and approved days by department and leave type.", ("year", "leave_type", "department", "date_from", "date_to"), DP),
    Spec(sc.DEPARTMENT_STAFF, "Department-wise staff statistics", "Staff numbers, timetables and leave per department.", ("year", "leave_type", "department", "date_from", "date_to"), DP),
    Spec(sc.WORKLOAD_STAFF, "Staff-wise workload", "Weekly teaching hours and cover taken, by person.", ("year", "department", "staff", "status", "date_from", "date_to"), WK, tuple(WORKLOAD_STATUS_OPTIONS), "Cover status"),
    Spec(sc.WORKLOAD_DEPARTMENT, "Department-wise workload", "Teaching hours and cover given and needed, by department.", ("year", "department", "status", "date_from", "date_to"), WK, tuple(WORKLOAD_STATUS_OPTIONS), "Cover status"),
    Spec(sc.COVERAGE_LECTURES, "Lecture coverage details", "Every lecture or date that needed cover and who took it.", ("year", "leave_type", "department", "staff", "status", "date_from", "date_to"), CV, tuple(WORKLOAD_STATUS_OPTIONS), "Cover status"),
    Spec(sc.COVERAGE_COLLEAGUE, "Colleague-wise coverage", "Cover requests, answers and hours by colleague.", ("year", "leave_type", "department", "staff", "status", "date_from", "date_to"), CV, tuple(WORKLOAD_STATUS_OPTIONS), "Cover status"),
    Spec(sc.COVERAGE_PENDING, "Pending coverage", "Lectures that still need an accepted colleague.", ("year", "leave_type", "department", "staff", "date_from", "date_to"), CV),
    Spec(sc.TRANSFER_HISTORY, "Workload transfer history", "Every transfer request and how it was decided.", ("year", "leave_type", "department", "staff", "status", "date_from", "date_to"), TR, tuple(TRANSFER_STATUS_OPTIONS), "Request status"),
    Spec(sc.TRANSFER_PENDING, "Pending transfer requests", "Transfer requests waiting for a decision.", ("year", "leave_type", "department", "staff", "date_from", "date_to"), TR),
    Spec(sc.HOLIDAY_LIST, "Holiday list", "Holidays of the academic year.", ("year", "date_from", "date_to"), HL),
    Spec(sc.HOLIDAY_CALENDAR, "Monthly holiday calendar", "Holidays grouped by month.", ("year", "date_from", "date_to"), HL),
    Spec(sc.ANALYTICS_MONTHLY, "Monthly trends", "Applications, days and cover for each month.", ("year", "leave_type", "department", "staff", "date_from", "date_to"), AN),
    Spec(sc.ANALYTICS_YEARLY, "Yearly trends", "Every academic year side by side.", ("leave_type", "department"), AN),
    Spec(sc.ANALYTICS_PATTERN, "Leave pattern analysis", "Which days, types and lengths of leave are taken most.", ("year", "leave_type", "department", "staff", "date_from", "date_to"), AN),
    Spec(sc.ANALYTICS_WORKLOAD, "Workload analysis", "Who carries a heavy or light load, from the timetable and accepted cover.", ("year", "department", "staff", "status", "date_from", "date_to"), AN, tuple(WORKLOAD_STATUS_OPTIONS), "Cover status"),
]

NEW_BUILDERS = {
    sc.STAFF_LIST: staff_list, sc.STAFF_BY_DEPARTMENT: staff_by_department, sc.STAFF_DETAILS: staff_details,
    sc.LEAVE_ALL: _leave_report(sc.LEAVE_ALL, "All leave applications", None),
    sc.LEAVE_APPROVED: _leave_report(sc.LEAVE_APPROVED, "Approved leaves", [AppStatus.APPROVED]),
    sc.LEAVE_REJECTED: _leave_report(sc.LEAVE_REJECTED, "Rejected leaves", [AppStatus.REJECTED]),
    sc.LEAVE_PENDING: _leave_report(sc.LEAVE_PENDING, "Pending leaves", list(PENDING_STATES)),
    sc.BALANCE_STAFF: balance_staff, sc.BALANCE_DEPARTMENT: balance_department, sc.BALANCE_UTILISATION: balance_utilisation,
    sc.DEPARTMENT_LEAVE: department_leave, sc.DEPARTMENT_STAFF: department_staff,
    sc.WORKLOAD_STAFF: workload_staff, sc.WORKLOAD_DEPARTMENT: workload_department,
    sc.COVERAGE_LECTURES: coverage_lectures, sc.COVERAGE_COLLEAGUE: coverage_colleague, sc.COVERAGE_PENDING: coverage_pending,
    sc.TRANSFER_HISTORY: transfer_history, sc.TRANSFER_PENDING: transfer_pending,
    sc.HOLIDAY_LIST: holiday_list, sc.HOLIDAY_CALENDAR: holiday_calendar,
    sc.ANALYTICS_MONTHLY: analytics_monthly, sc.ANALYTICS_YEARLY: analytics_yearly,
    sc.ANALYTICS_PATTERN: analytics_pattern, sc.ANALYTICS_WORKLOAD: analytics_workload,
}

# The first five keep their definitions; this puts them in the categories of the request.
EXISTING_CATEGORY = {
    sc.STAFF_SUMMARY: LV, sc.DEPARTMENT_USAGE: DP, sc.MONTHLY: LV, sc.LWP: LV, sc.WORKLOAD: WK,
}


def register(reports, builders):
    for slug, category in EXISTING_CATEGORY.items():
        reports[slug].category = category
    reports[sc.LWP].status_label = "Pay status"
    reports[sc.WORKLOAD].status_label = "Cover status"
    for spec in SPECS:
        reports[spec.slug] = spec
    builders.update(NEW_BUILDERS)


from . import services as _services  # noqa: E402

register(_services.REPORTS, _services.BUILDERS)  # safe to repeat; covers the case that this module loaded first
