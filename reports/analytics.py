"""The analytical dashboards (changes request 5): KPI cards, charts and tables for every role.

Read-only. Nothing here has its own arithmetic for leave: every figure comes from the same builders
that produce the reports (``services`` and ``more``), so a dashboard and a report always agree, and
the scope (``ReportScope``) decides which rows a person may see:

* administrator: the whole institution, with staff, balances, workload and holidays;
* Principal: the whole institution, with approvals, conflicts and frequent applicants;
* head of department: the same view limited to the department;
* staff: their own leave, balance, cover duties and transfer requests.

A chart is plain data (``{"id", "title", "type", "labels", "datasets"}``) drawn by Chart.js in the
browser; the page also prints each chart's numbers as a table, so nothing depends on the script.
"""
import calendar
import datetime
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q, Sum

from academics.models import AcademicYear, Holiday, LeaveType
from accounts.models import Department, StaffProfile
from core.permissions import is_administrator
from core.validation import DomainError
from leaves import approvals, workload as workload_rules
from leaves.models import LeaveApplication, LeaveDay, LeaveWorkload, StaffLeaveBalance, WorkloadTransferRequest
from leaves.workload import person_name

from . import more, scope as sc, services
from .formats import format_days

AppStatus = LeaveApplication.Status
WStatus = LeaveWorkload.Status
ZERO = Decimal("0")
SHOWN = 8
CONFLICT_SOON_DAYS = 7


def today():
    from leaves import dashboard
    return dashboard.today()  # one clock for the dashboard, so tests can move the date


def _n(value):
    """A number ready for JSON (Decimal days become floats)."""
    return float(value) if isinstance(value, Decimal) else value


def _link(name):
    """``"report_page:leave-all"`` or a plain url name, as a path ("" when there is no link)."""
    from django.urls import reverse
    if not name:
        return ""
    if name.startswith("report_page:"):
        return reverse("report_page", args=[name.split(":", 1)[1]])
    return reverse(name)


def _kpi(label, value, note="", tone="teal", url=""):
    return {"label": label, "value": value, "note": note, "tone": tone, "url": _link(url)}


def _chart(cid, title, kind, labels, datasets, *, stacked=False, wide=False, note=""):
    datasets, labels = [(name, list(data)) for name, data in datasets], list(labels)
    if not any(v for _, data in datasets for v in data):
        # nothing but zeros: the page says "No data" instead of drawing an empty chart
        labels, datasets = [], [(name, []) for name, _ in datasets]
    return {
        "id": cid, "title": title, "type": kind, "labels": [str(x) for x in labels], "stacked": stacked, "wide": wide,
        "note": note, "datasets": [{"label": name, "data": [_n(v) for v in data]} for name, data in datasets],
        # The same numbers as a plain table, shown under the chart ("Show the numbers").
        "headers": [name for name, _ in datasets],
        "rows": [[str(label), *[_n(data[i]) for _, data in datasets]] for i, label in enumerate(labels)],
    }


def _table(title, columns, rows, note="", url=""):
    return {"title": title, "columns": columns, "rows": rows, "note": note, "url": _link(url)}


# ------------------------------------------------------------------- filters
def _months(year):
    """``[(value, label)]`` for each month of the academic year."""
    if year is None:
        return []
    out, d = [], year.start_date.replace(day=1)
    while d <= year.end_date:
        out.append((d.strftime("%Y-%m"), d.strftime("%b %Y")))
        d = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return out


def _parse_month(text, name, errors):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return datetime.datetime.strptime(text, "%Y-%m").date()
    except ValueError:
        errors[name] = "Choose a month from the list."
        return None


def read_filters(scope, params):
    """The dashboard filters. A wrong value is reported and ignored; the scope still limits every query."""
    f, errors = services.parse_filters(scope, params, sc.LEAVE_ALL)
    f.status = ""  # the dashboard has its own status split
    start = _parse_month(params.get("month_from"), "month_from", errors)
    end = _parse_month(params.get("month_to"), "month_to", errors)
    if start and end and start > end:
        errors["month_to"] = "The last month must not be before the first."
        start = end = None
    f.date_from = start
    f.date_to = end.replace(day=calendar.monthrange(end.year, end.month)[1]) if end else None
    return f, errors, start, end


# ------------------------------------------------------------------ shared blocks
def _status_counts(scope, f):
    rows = more._apps(scope, f).order_by().values("status").annotate(n=Count("id"))
    by = {r["status"]: r["n"] for r in rows}
    pending = sum(by.get(s, 0) for s in more.PENDING_STATES)
    return {
        "total": sum(by.values()), "approved": by.get(AppStatus.APPROVED, 0), "pending": pending,
        "rejected": by.get(AppStatus.REJECTED, 0), "cancelled": by.get(AppStatus.CANCELLED, 0),
    }


def _day_totals(scope, f):
    row = services._day_rows(scope, f).aggregate(**services.day_measures())
    return row


def _status_chart(counts, cid="status"):
    return _chart(cid, "Applications by status", "doughnut",
                  ["Approved", "Pending", "Rejected", "Cancelled"],
                  [("Applications", [counts["approved"], counts["pending"], counts["rejected"], counts["cancelled"]])])


def _monthly(scope, f):
    """Monthly rows from the monthly-trends report, so the chart and the report agree."""
    rows = more.analytics_monthly(scope, f).tables[0].rows
    if f.date_from:  # a month outside the chosen range is not shown, even if an application starts in it
        rows = [r for r in rows if r["month"] >= f.date_from.replace(day=1)]
    if f.date_to:
        rows = [r for r in rows if r["month"] <= f.date_to]
    return rows


def _monthly_chart(rows, cid="monthly", title="Leave days by month"):
    return _chart(cid, title, "bar", [r["month"].strftime("%b %Y") for r in rows], [
        ("Approved", [r["approved"] for r in rows]), ("Pending", [r["pending"] for r in rows]),
        ("Rejected / cancelled", [r["declined"] for r in rows]),
    ], stacked=True, wide=True)


def _monthly_table(rows):
    return _table("Monthly summary", ["Month", "Applications", "Days requested", "Approved", "Pending", "Without pay"], [
        [r["month"].strftime("%B %Y"), r["applications"], format_days(r["requested"]), format_days(r["approved"]),
         format_days(r["pending"]), format_days(r["lwp"])] for r in rows
    ], url="report_page:analytics-monthly")


def _yearly(scope, f):
    return more.analytics_yearly(scope, f).tables[0].rows


def _yearly_table(rows):
    return _table("Yearly summary", ["Academic year", "Applications", "Approved", "Rejected", "Approved days", "Without pay"], [
        [r["year"], r["applications"], r["approved_apps"], r["rejected"], format_days(r["approved"]), format_days(r["lwp"])]
        for r in rows
    ], url="report_page:analytics-yearly")


def _department_rows(scope, f):
    return services.department_usage(scope, f).tables[0].rows


def _department_chart(rows, cid="departments"):
    return _chart(cid, "Leave days by department", "bar", [r["department"] for r in rows], [
        ("Approved", [r["approved"] for r in rows]), ("Pending", [r["pending"] for r in rows]),
        ("Without pay", [r["lwp"] for r in rows]),
    ])


def _department_table(rows):
    return _table("Department-wise leave analysis", ["Department", "Waiting", "Requested", "Approved", "Pending", "Without pay"], [
        [r["department"], r["pending_applications"], format_days(r["requested"]), format_days(r["approved"]),
         format_days(r["pending"]), format_days(r["lwp"])] for r in rows
    ], url="report_page:department-usage")


def _type_chart(scope, f):
    rows = services._day_rows(scope, f).values("leave__leave_type__code").annotate(approved=services.day_measures()["approved"], pending=services.day_measures()["pending"]).order_by("leave__leave_type__code")
    return _chart("types", "Leave days by leave type", "bar", [r["leave__leave_type__code"] for r in rows],
                  [("Approved", [r["approved"] for r in rows]), ("Pending", [r["pending"] for r in rows])])


def _live_cover(scope_rows):
    """Cover rows still in play on a live leave."""
    return scope_rows.filter(is_deleted=False, leave_day__leave__is_deleted=False)


def _pending_acceptance(rows):
    """Cover asked of a colleague who has not answered yet, on a leave that is still alive."""
    return rows.filter(status=WStatus.PENDING).filter(
        Q(leave_day__leave__status__in=[AppStatus.WORKLOAD_PENDING, AppStatus.HOD_PENDING, AppStatus.PRINCIPAL_PENDING, AppStatus.APPROVED])
    ).select_related(
        "assigned_staff__user", "assigned_staff__department", "leave_day__leave__applicant__user", "lecture",
    ).order_by("date", "start_time", "id")


def _cover_status_chart(rows, cid="cover"):
    live = rows.filter(is_deleted=False).values("status").annotate(n=Count("id"))
    by = {r["status"]: r["n"] for r in live}
    labels = [WStatus(s).label for s in WStatus.values]
    return _chart(cid, "Cover requests by status", "doughnut", labels, [("Requests", [by.get(s, 0) for s in WStatus.values])])


def _pending_table(rows, title="Waiting for a colleague's answer"):
    shown = list(rows[:SHOWN])
    return _table(title, ["Date", "Lecture", "Colleague", "On leave", "Application"], [
        [r.date.strftime("%a %d %b"), r.slot_text, person_name(r.assigned_staff),
         person_name(r.leave_day.leave.applicant), f"#{r.leave_day.leave_id}"] for r in shown
    ], note=f"{rows.count()} in all." if rows.count() > SHOWN else "")


def _transfer_table(rows, title="Transfer requests waiting for a decision"):
    items = list(rows.select_related(
        "workload__assigned_staff__user", "proposed_assignee__user", "workload__leave_day__leave__applicant__user", "workload",
    ).order_by("created_at")[:SHOWN])
    return _table(title, ["Lecture date", "Lecture", "From", "To", "On leave"], [
        [t.workload.date.strftime("%a %d %b"), t.workload.slot_text, person_name(t.workload.assigned_staff),
         person_name(t.proposed_assignee), person_name(t.workload.leave_day.leave.applicant)] for t in items
    ], url="transfer_queue")


def _holiday_blocks(f, now):
    upcoming = list(Holiday.objects.filter(is_deleted=False, date__gte=now).order_by("date")[:SHOWN])
    table = _table("Upcoming holidays", ["Date", "Day", "Holiday"], [
        [h.date.strftime("%d %b %Y"), calendar.day_name[h.date.weekday()], h.name] for h in upcoming
    ], url="report_page:holiday-calendar")
    per_month = defaultdict(int)
    if f.year is not None:
        for h in Holiday.objects.filter(is_deleted=False, academic_year=f.year):
            per_month[h.date.replace(day=1)] += 1
    months = sorted(per_month)
    chart = _chart("holidays", "Holidays by month", "bar", [m.strftime("%b %Y") for m in months], [("Holidays", [per_month[m] for m in months])])
    return table, chart


# ----------------------------------------------------------------- conflicts
def conflicts(scope, now):
    """Places where the cover arrangements may not work (decision D93, widened for the dashboard).

    * a colleague is covering on a date when they are on leave themselves;
    * a colleague covers two things that overlap in time on one date;
    * a leave still being arranged starts within a week and has lectures nobody has accepted yet.
    """
    found = []
    rows = list(
        _live_cover(scope.workloads()).filter(status__in=[WStatus.PENDING, WStatus.ACCEPTED], date__gte=now)
        .select_related("assigned_staff__user", "leave_day__leave__applicant__user", "lecture").order_by("date", "start_time")
    )
    if rows:
        away = set(
            LeaveDay.objects.filter(
                staff_id__in={r.assigned_staff_id for r in rows}, date__in={r.date for r in rows}, blocks_overlap=True
            ).values_list("staff_id", "date")
        )
        by_person_day = defaultdict(list)
        for r in rows:
            by_person_day[(r.assigned_staff_id, r.date)].append(r)
            if (r.assigned_staff_id, r.date) in away:
                found.append({
                    "kind": "Colleague on leave", "date": r.date, "who": person_name(r.assigned_staff),
                    "detail": f"covers {r.slot_text} for {person_name(r.leave_day.leave.applicant)} but is on leave", "leave": r.leave_day.leave_id,
                })
        for (_, day), items in by_person_day.items():
            for i, a in enumerate(items):
                for b in items[i + 1:]:
                    if a.start_time is None or b.start_time is None or more_overlap(a, b):
                        found.append({
                            "kind": "Overlapping cover", "date": day, "who": person_name(a.assigned_staff),
                            "detail": f"{a.slot_text} (leave #{a.leave_day.leave_id}) and {b.slot_text} (leave #{b.leave_day.leave_id})",
                            "leave": a.leave_day.leave_id,
                        })
    soon = now + datetime.timedelta(days=CONFLICT_SOON_DAYS)
    waiting = scope.applications().filter(status=AppStatus.WORKLOAD_PENDING, start_date__lte=soon, end_date__gte=now).select_related("applicant__user")
    for leave in waiting:
        needed, done = workload_rules.cover_summary(leave)
        if done < needed:
            found.append({
                "kind": "Cover not arranged", "date": leave.start_date, "who": person_name(leave.applicant),
                "detail": f"leave #{leave.pk} starts {leave.start_date:%d %b}; {needed - done} of {needed} lectures have no accepted colleague",
                "leave": leave.pk,
            })
    found.sort(key=lambda c: (c["date"], c["kind"]))
    return found


def more_overlap(a, b):
    from leaves import timetable
    return timetable.overlaps(a.start_time, a.end_time, b.start_time, b.end_time)


def _conflict_table(items):
    return _table("Workload conflicts and pending arrangements", ["Date", "Type", "Who", "What"], [
        [c["date"].strftime("%a %d %b"), c["kind"], c["who"], c["detail"]] for c in items[:SHOWN]
    ], note=f"{len(items)} in all." if len(items) > SHOWN else "")


def _frequent(scope, f):
    rows = more._apps(scope, f).order_by().values("applicant_id").annotate(n=Count("id")).order_by("-n", "applicant__user__first_name", "applicant_id")[:5]
    people = services._profiles({r["applicant_id"] for r in rows})
    days = {
        r["staff_id"]: r["approved"] for r in services._day_rows(scope, f).filter(staff_id__in=list(people)).values("staff_id").annotate(approved=services.day_measures()["approved"])
    }
    return _table("Staff who apply most often", ["Name", "Department", "Applications", "Approved days"], [
        [person_name(people[r["applicant_id"]]), people[r["applicant_id"]].department.name, r["n"], format_days(days.get(r["applicant_id"], ZERO))]
        for r in rows
    ], url="report_page:balance-utilisation")


def _workload_dept_chart(scope, f):
    rows = more.workload_department(scope, f).tables[0].rows
    return _chart("workload_dept", "Workload by department", "bar", [r["department"] for r in rows], [
        ("Teaching hours per week", [r["hours"] for r in rows]), ("Cover accepted", [r["accepted"] for r in rows]),
    ]), rows


def _utilisation_table(scope, f, limit=10):
    rows = more.balance_utilisation(scope, f).tables[0].rows[:limit]
    return _table("Staff-wise leave utilisation (most used first)", ["Name", "Department", "Allowed", "Used", "Remaining", "Used share"], [
        [r["name"], r["department"], format_days(r["total"]), format_days(r["used"]), format_days(r["remaining"]), f"{r['pct']}%"] for r in rows
    ], url="report_page:balance-utilisation")


def _balance_chart(scope, f):
    if f.year is None:
        return _chart("balances", "Leave balances by leave type", "bar", [], [])
    rows = StaffLeaveBalance.objects.filter(academic_year=f.year, staff__in=scope.profiles().filter(is_active=True))
    if f.leave_type:
        rows = rows.filter(leave_type=f.leave_type)
    if f.department:
        rows = rows.filter(staff__department=f.department)
    grouped = rows.values("leave_type__code").annotate(total=Sum("total"), used=Sum("used")).order_by("leave_type__code")
    return _chart("balances", "Leave balances by leave type", "bar", [r["leave_type__code"] for r in grouped], [
        ("Used", [r["used"] for r in grouped]), ("Remaining", [r["total"] - r["used"] for r in grouped]),
    ], stacked=True)


# --------------------------------------------------------------- the variants
def _admin(scope, f, now):
    counts, days = _status_counts(scope, f), _day_totals(scope, f)
    people = StaffProfile.objects.filter(is_active=True)
    by_dept = list(Department.objects.annotate(n=Count("staff", filter=Q(staff__is_active=True))).order_by("name"))
    all_cover = _live_cover(LeaveWorkload.objects.all())  # withdrawn requests and deleted leaves are not counted
    pending_rows = _pending_acceptance(all_cover)
    transfers = scope.transfers().filter(status=WorkloadTransferRequest.Status.PENDING)
    dept_rows = _department_rows(scope, f)
    monthly, yearly = _monthly(scope, f), _yearly(scope, f)
    cover_dept_chart, _ = _workload_dept_chart(scope, f)
    holiday_table, holiday_chart = _holiday_blocks(f, now)
    kpis = [
        _kpi("Active staff", people.count(), f"{len(by_dept)} departments", url="staff_list"),
        _kpi("Leave applications", counts["total"], "in the chosen year and filters", url="report_page:leave-all"),
        _kpi("Approved", counts["approved"], f"{format_days(days['approved'])} days", "green", "report_page:leave-approved"),
        _kpi("Pending", counts["pending"], "waiting for cover or a decision", "amber", "report_page:leave-pending"),
        _kpi("Rejected", counts["rejected"], f"{counts['cancelled']} cancelled", "red", "report_page:leave-rejected"),
        _kpi("Days without pay", format_days(days["lwp"]), "approved days", "slate", "report_page:lwp"),
        _kpi("Cover waiting for an answer", pending_rows.count(), "lectures", "amber", "report_page:coverage-pending"),
        _kpi("Transfer requests", transfers.count(), "waiting for a decision", "slate", "transfer_queue"),
    ]
    charts = [
        _chart("staff_dept", "Staff by department", "bar", [d.name for d in by_dept], [("Active staff", [d.n for d in by_dept])]),
        _status_chart(counts),
        _monthly_chart(monthly), _department_chart(dept_rows), _type_chart(scope, f),
        _chart("yearly", "Applications and approved days by year", "bar", [r["year"] for r in yearly],
               [("Applications", [r["applications"] for r in yearly]), ("Approved days", [r["approved"] for r in yearly])]),
        _balance_chart(scope, f), cover_dept_chart,
        _cover_status_chart(all_cover), holiday_chart,
    ]
    tables = [
        _department_table(dept_rows), _utilisation_table(scope, f), _monthly_table(monthly), _yearly_table(yearly),
        _pending_table(pending_rows), _transfer_table(transfers), holiday_table,
    ]
    return kpis, charts, tables


def _principal(scope, f, now, *, head):
    counts, days = _status_counts(scope, f), _day_totals(scope, f)
    profile = scope.profile
    if head:
        waiting = approvals.hod_queue(profile, AppStatus.HOD_PENDING).count()
        queue_url = "hod_queue"
    else:
        waiting = approvals.principal_queue(profile, approvals.WAITING).count() if profile else 0
        queue_url = "principal_queue"
    items = conflicts(scope, now)
    monthly = _monthly(scope, f)
    cover = scope.workloads()
    kpis = [
        _kpi("Leave applications", counts["total"], "in the chosen year and filters", url="report_page:leave-all"),
        _kpi("Waiting for your decision", waiting, "open the queue", "amber", queue_url),
        _kpi("Approved", counts["approved"], f"{format_days(days['approved'])} days", "green", "report_page:leave-approved"),
        _kpi("Pending", counts["pending"], "all stages", "amber", "report_page:leave-pending"),
        _kpi("Rejected", counts["rejected"], f"{counts['cancelled']} cancelled", "red", "report_page:leave-rejected"),
        _kpi("Days without pay", format_days(days["lwp"]), "approved days", "slate", "report_page:lwp"),
        _kpi("Cover waiting for an answer", _pending_acceptance(_live_cover(cover)).count(), "lectures", "amber", "report_page:coverage-pending"),
        _kpi("Conflicts and open arrangements", len(items), "see the table below", "red" if items else "slate"),
    ]
    charts = [_status_chart(counts), _monthly_chart(monthly, title="Leave trend by month")]
    dept_rows = _department_rows(scope, f)
    if not head:
        charts.append(_department_chart(dept_rows))
        charts.append(_workload_dept_chart(scope, f)[0])
    else:
        top = more.balance_utilisation(scope, f).tables[0].rows[:10]
        charts.append(_chart("staff_use", "Approved days by person", "bar", [r["name"] for r in top], [("Approved", [r["approved"] for r in top]), ("Pending", [r["pending"] for r in top])]))
        wl = more.workload_staff(scope, f).tables[0].rows[:10]
        charts.append(_chart("staff_load", "Teaching hours and cover by person", "bar", [r["name"] for r in wl], [("Teaching hours per week", [r["hours"] for r in wl]), ("Cover hours accepted", [r["cover_hours"] for r in wl])]))
    charts.append(_type_chart(scope, f))
    charts.append(_cover_status_chart(cover))
    tables = [
        _conflict_table(items), _department_table(dept_rows), _frequent(scope, f), _monthly_table(monthly),
        _yearly_table(_yearly(scope, f)), _pending_table(_pending_acceptance(_live_cover(cover))),
    ]
    return kpis, charts, tables


def _staff(scope, f, now):
    profile = scope.profile
    counts, days = _status_counts(scope, f), _day_totals(scope, f)
    balances = StaffLeaveBalance.objects.filter(staff=profile, academic_year=f.year) if f.year else StaffLeaveBalance.objects.none()
    if f.leave_type:
        balances = balances.filter(leave_type=f.leave_type)
    balances = list(balances.select_related("leave_type").order_by("leave_type__code"))
    total = sum((b.total for b in balances), ZERO)
    used = sum((b.used for b in balances), ZERO)
    mine = LeaveWorkload.objects.filter(assigned_staff=profile, is_deleted=False, leave_day__leave__is_deleted=False)
    asked = mine.filter(status=WStatus.PENDING).filter(
        Q(leave_day__leave__status__in=[AppStatus.WORKLOAD_PENDING, AppStatus.APPROVED, AppStatus.HOD_PENDING, AppStatus.PRINCIPAL_PENDING])
    )
    accepted = mine.filter(status=WStatus.ACCEPTED)
    upcoming = list(accepted.filter(date__gte=now).select_related("leave_day__leave__applicant__user").order_by("date", "start_time")[:SHOWN])
    requests = WorkloadTransferRequest.objects.filter(Q(requested_by=profile.user) | Q(proposed_assignee=profile)).select_related(
        "workload__assigned_staff__user", "proposed_assignee__user", "workload__leave_day__leave__applicant__user",
    ).order_by("-created_at")[:SHOWN]
    monthly = _monthly(scope, f)
    holiday_table, _ = _holiday_blocks(f, now)
    kpis = [
        _kpi("My applications", counts["total"], "in the chosen year", url="leave_mine"),
        _kpi("Leave available", format_days(total - used), f"of {format_days(total)} days allowed", "green", "report_page:balance-staff"),
        _kpi("Leave used", format_days(used), "paid days taken", "slate", "report_page:balance-utilisation"),
        _kpi("Pending", counts["pending"], "waiting for cover or a decision", "amber", "report_page:leave-pending"),
        _kpi("Approved", counts["approved"], f"{format_days(days['approved'])} days", "green", "report_page:leave-approved"),
        _kpi("Rejected", counts["rejected"], f"{counts['cancelled']} cancelled", "red", "report_page:leave-rejected"),
        _kpi("Cover I was asked for", asked.count(), "waiting for my answer", "amber", "workload_inbox"),
        _kpi("Cover I accepted", accepted.filter(date__gte=now).count(), "still to come", "teal", "workload_inbox"),
    ]
    status_cover = [mine.filter(status=s).count() for s in WStatus.values]
    charts = [
        _status_chart(counts),
        _chart("my_months", "My leave days by month", "bar", [r["month"].strftime("%b %Y") for r in monthly],
               [("Approved", [r["approved"] for r in monthly]), ("Pending", [r["pending"] for r in monthly])], stacked=True, wide=True),
        _chart("my_balance", "My balance by leave type", "bar", [b.leave_type.code for b in balances],
               [("Used", [b.used for b in balances]), ("Remaining", [b.total - b.used for b in balances])], stacked=True),
        _chart("my_cover", "My cover duties by status", "doughnut", [WStatus(s).label for s in WStatus.values], [("Duties", status_cover)]),
    ]
    tables = [
        _table("Upcoming coverage schedule", ["Date", "Lecture", "Covering for", "Status"], [
            [w.date.strftime("%a %d %b"), w.slot_text, person_name(w.leave_day.leave.applicant), w.get_status_display()] for w in upcoming
        ], url="workload_inbox"),
        _table("My transfer requests", ["Lecture date", "Lecture", "From", "To", "Status"], [
            [t.workload.date.strftime("%a %d %b"), t.workload.slot_text, person_name(t.workload.assigned_staff),
             person_name(t.proposed_assignee), t.get_status_display()] for t in requests
        ], url="workload_inbox"),
        holiday_table, _monthly_table(monthly),
    ]
    return kpis, charts, tables


# -------------------------------------------------------------------- entry
def build(user, params):
    """Everything the dashboard needs for this user, or ``None`` when they have no analytics (no profile)."""
    try:
        scope = sc.ReportScope(user)
    except PermissionDenied:
        return None
    f, errors, start, end = read_filters(scope, params)
    if scope.kind == sc.DEPARTMENT:
        f.department = Department.objects.get(pk=scope.department_id)
    now = today()
    if is_administrator(user):
        variant, (kpis, charts, tables) = "admin", _admin(scope, f, now)
    elif scope.kind == sc.SELF:
        variant, (kpis, charts, tables) = "staff", _staff(scope, f, now)
    elif scope.kind == sc.DEPARTMENT:
        variant, (kpis, charts, tables) = "hod", _principal(scope, f, now, head=True)
    else:
        variant, (kpis, charts, tables) = "principal", _principal(scope, f, now, head=False)
    years = AcademicYear.objects.order_by("-start_date")
    return {
        "variant": variant, "kpis": kpis, "charts": charts, "tables": tables, "errors": errors, "year": f.year,
        "values": {
            "year": str(f.year.pk) if f.year else "", "leave_type": str(f.leave_type.pk) if f.leave_type else "",
            "department": str(f.department.pk) if f.department and scope.kind == sc.ALL else "",
            "month_from": start.strftime("%Y-%m") if start else "", "month_to": end.strftime("%Y-%m") if end else "",
        },
        "year_options": [(y.pk, y.name) for y in years],
        "type_options": [(t.pk, f"{t.name} ({t.code})") for t in LeaveType.objects.order_by("code")],
        "department_options": [(d.pk, d.name) for d in scope.departments().order_by("name")] if scope.kind == sc.ALL else [],
        "month_options": _months(f.year),
        "scope_label": scope.label, "is_filtered": bool(start or end or f.leave_type or (f.department and scope.kind == sc.ALL)),
    }
