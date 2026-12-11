"""The five reports (spec sections 6 M and 14, decisions D52 to D55).

Every day figure comes from ``LeaveDay`` rows through ORM aggregation; the totals kept on
``LeaveApplication`` are never read. Only counted days of live (not soft-deleted) applications
take part, and the scope decides which people's rows are visible.

The columns always mean the same thing:

* requested - every counted day, whatever happened to it afterwards;
* pending   - counted days of a leave that is still waiting for someone;
* approved  - counted days of an approved leave that were not reversed;
* paid      - the part of the approved days that was deducted from the balance;
* lwp       - approved days that were leave without pay (never deducted);
* reversed  - days taken back after approval (their paid part went back to the balance);
* declined  - days of a leave that was rejected or cancelled.

So requested = pending + approved + reversed + declined, and approved = paid + lwp.
"Paid" leaves out reversed days, so it is the leave really consumed and it equals
``StaffLeaveBalance.used``.
"""
import datetime
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth

from academics.models import AcademicYear, LeaveType
from accounts.models import Department, StaffProfile
from core.lookup import parse_object
from core.validation import DomainError, parse_date
from leaves.models import LeaveDay, LeaveWorkload, StaffLeaveBalance
from leaves.workload import person_name

from . import scope as scopes

DayStatus = LeaveDay.Status
WorkStatus = LeaveWorkload.Status
ZERO = Decimal("0")
_DEC = DecimalField(max_digits=8, decimal_places=1)

LWP_STATUS_OPTIONS = [
    (DayStatus.APPROVED, "Approved"),
    (DayStatus.PENDING, "Pending (provisional)"),
    (DayStatus.REVERSED, "Reversed"),
]
WORKLOAD_STATUS_OPTIONS = [(s, WorkStatus(s).label) for s in WorkStatus.values] + [("WITHDRAWN", "Withdrawn")]


def _sum(column, **condition):
    expression = Sum(column, filter=Q(**condition)) if condition else Sum(column)
    return Coalesce(expression, Value(ZERO, output_field=_DEC), output_field=_DEC)


def day_measures():
    """The seven day columns as aggregate expressions (built fresh each call)."""
    return {
        "requested": _sum("fraction"),
        "pending": _sum("fraction", status=DayStatus.PENDING),
        "approved": _sum("fraction", status=DayStatus.APPROVED),
        "paid": _sum("paid_deducted", status=DayStatus.APPROVED),
        "lwp": _sum("fraction", status=DayStatus.APPROVED, is_lwp=True),
        "reversed": _sum("fraction", status=DayStatus.REVERSED),
        "declined": _sum("fraction", status__in=[DayStatus.REJECTED, DayStatus.CANCELLED]),
    }


MEASURE_KEYS = ("requested", "pending", "approved", "paid", "lwp", "reversed", "declined")
MEASURE_LABELS = {
    "requested": "Requested", "pending": "Pending", "approved": "Approved", "paid": "Paid",
    "lwp": "Without pay", "reversed": "Reversed", "declined": "Rejected / cancelled",
}


@dataclass
class Column:
    key: str
    label: str
    kind: str = "text"

    @property
    def numeric(self):
        return self.kind in ("days", "int", "pct", "hours")


@dataclass
class Table:
    title: str
    columns: list
    rows: list
    totals: dict = None
    note: str = ""

    @property
    def totals_row(self):
        return self.totals


@dataclass
class Result:
    slug: str
    title: str
    tables: list
    notes: list = field(default_factory=list)


@dataclass
class Filters:
    year: object = None
    leave_type: object = None
    department: object = None
    status: str = ""
    staff: object = None
    date_from: datetime.date = None
    date_to: datetime.date = None


@dataclass
class Spec:
    slug: str
    title: str
    summary: str
    fields: tuple
    category: str = "Leave Reports"
    status_options: tuple = ()      # (value, label) choices of the "status" filter, when the report has one
    status_label: str = "Status"


def _measure_columns():
    return [Column(key, MEASURE_LABELS[key], "days") for key in MEASURE_KEYS]


def _with_totals(table, keys):
    table.totals = {key: sum((row[key] for row in table.rows), ZERO) for key in keys}
    return table


# ---------------------------------------------------------------- filters

def parse_filters(scope, params, slug):
    """Read the filter choices from the query string. Returns ``(Filters, errors)``.

    A wrong value never widens what the person may see: it is reported and replaced by the
    default, and the scope still limits every query.
    """
    spec = REPORTS[slug]
    errors = {}
    f = Filters()

    years = AcademicYear.objects.order_by("-start_date")
    raw = (params.get("year") or "").strip()
    if raw and "year" in spec.fields:
        try:
            f.year = parse_object(years, raw, "year", "academic year")
        except DomainError as exc:
            errors.update(exc.errors)
    if f.year is None:
        f.year = years.filter(is_active=True).first() or years.first()

    if "leave_type" in spec.fields and (params.get("leave_type") or "").strip():
        try:
            f.leave_type = parse_object(LeaveType.objects.all(), params.get("leave_type"), "leave_type", "leave type")
        except DomainError as exc:
            errors.update(exc.errors)

    if "department" in spec.fields and (params.get("department") or "").strip():
        try:
            f.department = parse_object(scope.departments(), params.get("department"), "department", "department")
        except DomainError as exc:
            errors.update(exc.errors)

    if "staff" in spec.fields and (params.get("staff") or "").strip():
        try:
            f.staff = parse_object(scope.profiles(), params.get("staff"), "staff", "staff member")
        except DomainError as exc:
            errors.update(exc.errors)

    if "status" in spec.fields:
        if slug == scopes.LWP:
            f.status = params.get("status", DayStatus.APPROVED).strip()
            allowed = {value for value, _ in LWP_STATUS_OPTIONS}
        else:
            f.status = (params.get("status") or "").strip()
            allowed = {value for value, _ in (spec.status_options or WORKLOAD_STATUS_OPTIONS)}
        if f.status and f.status not in allowed:
            errors["status"] = "Choose a valid status."
            f.status = DayStatus.APPROVED if slug == scopes.LWP else ""

    for name in ("date_from", "date_to"):
        if name in spec.fields and (params.get(name) or "").strip():
            try:
                setattr(f, name, parse_date(params.get(name), name, "Date"))
            except DomainError as exc:
                errors.update(exc.errors)
    if f.date_from and f.date_to and f.date_from > f.date_to:
        errors["date_to"] = "The end date must not be before the start date."
        f.date_from = f.date_to = None
    return f, errors


# ---------------------------------------------------------------- shared queries

def _day_rows(scope, f):
    if f.year is None:
        return scope.days().none()
    rows = scope.days().filter(leave__academic_year=f.year)
    if f.leave_type:
        rows = rows.filter(leave__leave_type=f.leave_type)
    if f.department:
        rows = rows.filter(staff__department=f.department)
    if f.date_from:
        rows = rows.filter(date__gte=f.date_from)
    if f.date_to:
        rows = rows.filter(date__lte=f.date_to)
    return rows


def _profiles(ids):
    rows = StaffProfile.objects.filter(pk__in=ids).select_related("user", "department")
    return {p.pk: p for p in rows}


# ---------------------------------------------------------------- the reports

def staff_summary(scope, f):
    """One row per person and leave type: the balance next to what the days add up to."""
    grouped = {
        (r["staff_id"], r["leave__leave_type_id"]): r
        for r in _day_rows(scope, f)
        .values("staff_id", "leave__leave_type_id")
        .annotate(**day_measures())
    }
    balances = {}
    if f.year is not None:
        rows = StaffLeaveBalance.objects.filter(academic_year=f.year, staff__in=scope.profiles())
        if f.leave_type:
            rows = rows.filter(leave_type=f.leave_type)
        if f.department:
            rows = rows.filter(staff__department=f.department)
        balances = {(b.staff_id, b.leave_type_id): b for b in rows}

    keys = set(grouped) | set(balances)
    people = _profiles({k[0] for k in keys})
    types = {t.pk: t for t in LeaveType.objects.filter(pk__in={k[1] for k in keys})}
    out = []
    for staff_id, type_id in keys:
        person, leave_type = people[staff_id], types[type_id]
        day = grouped.get((staff_id, type_id), {})
        balance = balances.get((staff_id, type_id))
        total = balance.total if balance else ZERO
        used = balance.used if balance else ZERO
        row = {
            "employee_id": person.employee_id, "name": person_name(person),
            "department": person.department.name, "leave_type": leave_type.code,
            "total": total, "used": used, "remaining": total - used,
        }
        row.update({key: day.get(key, ZERO) for key in MEASURE_KEYS})
        # The days must add up to what the balance says was used. A row that does not is shown.
        row["check"] = "OK" if row["paid"] == used else "Mismatch"
        out.append(row)
    out.sort(key=lambda r: (r["department"], r["name"], r["employee_id"], r["leave_type"]))

    columns = [
        Column("employee_id", "Employee ID"), Column("name", "Name"), Column("department", "Department"),
        Column("leave_type", "Leave type"), Column("total", "Allowed", "days"), Column("used", "Used (balance)", "days"),
        Column("remaining", "Remaining", "days"),
    ] + _measure_columns() + [Column("check", "Paid equals used")]
    table = Table("Staff leave summary", columns, out,
                  note="Allowed, used and remaining come from the balance. The other columns are added up from the leave days.")
    return Result(scopes.STAFF_SUMMARY, "Staff leave summary",
                  [_with_totals(table, ("total", "used", "remaining") + MEASURE_KEYS)])


def department_usage(scope, f):
    grouped = {
        r["staff__department_id"]: r
        for r in _day_rows(scope, f)
        .values("staff__department_id")
        .annotate(
            pending_applications=Count("leave", filter=Q(status=DayStatus.PENDING), distinct=True),
            **day_measures(),
        )
    }
    departments = scope.departments()
    if f.department:
        departments = departments.filter(pk=f.department.pk)
    names = {d.pk: d for d in departments.filter(Q(is_active=True) | Q(pk__in=grouped))}
    out = []
    for pk, department in names.items():
        day = grouped.get(pk, {})
        row = {"department": department.name, "pending_applications": day.get("pending_applications", 0)}
        row.update({key: day.get(key, ZERO) for key in MEASURE_KEYS})
        out.append(row)
    out.sort(key=lambda r: r["department"])
    columns = [Column("department", "Department"), Column("pending_applications", "Applications waiting", "int")]
    columns += _measure_columns()
    table = Table("Department usage", columns, out,
                  note="Applications waiting counts leaves that still need cover, a head's decision or the Principal's.")
    _with_totals(table, MEASURE_KEYS)
    table.totals["pending_applications"] = sum(r["pending_applications"] for r in out)
    return Result(scopes.DEPARTMENT_USAGE, "Department usage", [table])


def monthly(scope, f):
    grouped = (
        _day_rows(scope, f).annotate(month=TruncMonth("date")).values("month")
        .annotate(**day_measures()).order_by("month")
    )
    out = [{"month": r["month"], **{key: r[key] for key in MEASURE_KEYS}} for r in grouped]
    columns = [Column("month", "Month", "month")] + _measure_columns()
    table = Table("Leave by month", columns, out, note="Each day is placed in the month of its own date.")
    return Result(scopes.MONTHLY, "Monthly leave", [_with_totals(table, MEASURE_KEYS)])


def lwp(scope, f):
    rows = _day_rows(scope, f).filter(is_lwp=True)
    rows = rows.filter(status=f.status) if f.status else rows.filter(
        status__in=[DayStatus.APPROVED, DayStatus.PENDING, DayStatus.REVERSED]
    )
    grouped = rows.values("staff_id", "leave__leave_type_id").annotate(days=_sum("fraction"), day_count=Count("id"))
    people = _profiles({r["staff_id"] for r in grouped})
    types = {t.pk: t for t in LeaveType.objects.filter(pk__in={r["leave__leave_type_id"] for r in grouped})}
    by_staff = []
    for r in grouped:
        person = people[r["staff_id"]]
        by_staff.append({
            "employee_id": person.employee_id, "name": person_name(person), "department": person.department.name,
            "leave_type": types[r["leave__leave_type_id"]].code, "days": r["days"], "day_count": r["day_count"],
        })
    by_staff.sort(key=lambda r: (r["department"], r["name"], r["employee_id"], r["leave_type"]))
    summary = Table("Without pay by person", [
        Column("employee_id", "Employee ID"), Column("name", "Name"), Column("department", "Department"),
        Column("leave_type", "Leave type"), Column("days", "Days without pay", "days"),
        Column("day_count", "Dates", "int"),
    ], by_staff)
    _with_totals(summary, ("days",))
    summary.totals["day_count"] = sum(r["day_count"] for r in by_staff)

    detail = []
    listing = rows.select_related("staff__user", "staff__department", "leave__leave_type").order_by("date", "staff_id")
    for day in listing:
        detail.append({
            "date": day.date, "employee_id": day.staff.employee_id, "name": person_name(day.staff),
            "department": day.staff.department.name, "leave_type": day.leave.leave_type.code,
            "fraction": day.fraction, "part": day.get_day_part_display(), "status": day.get_status_display(),
            "leave": day.leave_id,
        })
    day_table = Table("Day by day", [
        Column("date", "Date", "date"), Column("employee_id", "Employee ID"), Column("name", "Name"),
        Column("department", "Department"), Column("leave_type", "Leave type"),
        Column("fraction", "Fraction", "days"), Column("part", "Part of day"), Column("status", "Status"),
        Column("leave", "Application", "int"),
    ], detail)
    notes = []
    if f.status in ("", DayStatus.PENDING):
        notes.append("Days of a leave that is still waiting are provisional: the balance is checked again at final approval.")
    return Result(scopes.LWP, "Leave without pay", [summary, day_table], notes)


def _workload_rows(scope, f):
    rows = scope.workloads()
    if f.year is None:
        return rows.none()
    rows = rows.filter(leave_day__leave__academic_year=f.year)
    if f.leave_type:
        rows = rows.filter(leave_day__leave__leave_type=f.leave_type)
    if f.department:
        rows = rows.filter(scopes.workload_department_q(f.department.pk))
    if f.status == "WITHDRAWN":
        rows = rows.filter(is_deleted=True)
    elif f.status:
        rows = rows.filter(status=f.status, is_deleted=False)
    if f.date_from:
        rows = rows.filter(date__gte=f.date_from)
    if f.date_to:
        rows = rows.filter(date__lte=f.date_to)
    return rows


def workload(scope, f):
    rows = _workload_rows(scope, f)
    live = Q(is_deleted=False)
    grouped = rows.values("assigned_staff_id").annotate(
        requests=Count("id"),
        pending=Count("id", filter=live & Q(status=WorkStatus.PENDING)),
        accepted=Count("id", filter=live & Q(status=WorkStatus.ACCEPTED)),
        rejected=Count("id", filter=live & Q(status=WorkStatus.REJECTED)),
        transferred=Count("id", filter=live & Q(status=WorkStatus.TRANSFERRED)),
        cancelled=Count("id", filter=live & Q(status=WorkStatus.CANCELLED)),
        withdrawn=Count("id", filter=Q(is_deleted=True)),
        received=Count("id", filter=Q(transferred_from__isnull=False)),
    )
    people = _profiles({r["assigned_staff_id"] for r in grouped})
    keys = ("requests", "pending", "accepted", "rejected", "transferred", "cancelled", "withdrawn", "received")
    by_person = []
    for r in grouped:
        person = people[r["assigned_staff_id"]]
        by_person.append({
            "employee_id": person.employee_id, "name": person_name(person), "department": person.department.name,
            **{key: r[key] for key in keys},
        })
    by_person.sort(key=lambda r: (r["department"], r["name"], r["employee_id"]))
    summary = Table("Cover by colleague", [
        Column("employee_id", "Employee ID"), Column("name", "Colleague"), Column("department", "Department"),
        Column("requests", "Requests", "int"), Column("pending", "Waiting", "int"),
        Column("accepted", "Accepted", "int"), Column("rejected", "Rejected", "int"),
        Column("transferred", "Transferred away", "int"), Column("cancelled", "Cancelled", "int"),
        Column("withdrawn", "Withdrawn", "int"), Column("received", "Received by transfer", "int"),
    ], by_person, note="One request is one date. Withdrawn requests are not counted in the status columns.")
    summary.totals = {key: sum(r[key] for r in by_person) for key in keys}

    listing = rows.select_related(
        "assigned_staff__user", "assigned_staff__department", "leave_day__leave__applicant__user",
        "transferred_from__assigned_staff__user",
    ).prefetch_related("transferred_to__assigned_staff__user").order_by("date", "id")
    detail = []
    for w in listing:
        detail.append({
            "date": w.date, "employee_id": w.assigned_staff.employee_id, "name": person_name(w.assigned_staff),
            "department": w.assigned_staff.department.name, "leave": w.leave_day.leave_id,
            "applicant": person_name(w.leave_day.leave.applicant),
            "status": "Withdrawn" if w.is_deleted else w.get_status_display(),
            "transferred_from": person_name(w.transferred_from.assigned_staff) if w.transferred_from else "",
            "transferred_to": ", ".join(person_name(t.assigned_staff) for t in w.transferred_to.all()),
        })
    detail_table = Table("Request by request", [
        Column("date", "Date", "date"), Column("employee_id", "Employee ID"), Column("name", "Colleague"),
        Column("department", "Department"), Column("leave", "Application", "int"), Column("applicant", "On leave"),
        Column("status", "Status"), Column("transferred_from", "Transferred from"),
        Column("transferred_to", "Transferred to"),
    ], detail, note="The transfer columns keep the history of who covered a date before and after a change.")
    return Result(scopes.WORKLOAD, "Workload distribution", [summary, detail_table])


REPORTS = {
    scopes.STAFF_SUMMARY: Spec(
        scopes.STAFF_SUMMARY, "Staff leave summary",
        "Balance and days by person and leave type, with a check that paid days equal the balance used.",
        ("year", "leave_type", "department"),
    ),
    scopes.DEPARTMENT_USAGE: Spec(
        scopes.DEPARTMENT_USAGE, "Department usage",
        "Days used by each department and the applications still waiting.",
        ("year", "leave_type", "department"),
    ),
    scopes.MONTHLY: Spec(
        scopes.MONTHLY, "Monthly leave", "Days grouped by the month of the leave date.",
        ("year", "leave_type", "department"),
    ),
    scopes.LWP: Spec(
        scopes.LWP, "Leave without pay", "Days without pay by person, leave type, date and fraction.",
        ("year", "leave_type", "department", "status"),
    ),
    scopes.WORKLOAD: Spec(
        scopes.WORKLOAD, "Workload distribution",
        "Cover requests by colleague, date and status, including transfer history.",
        ("year", "leave_type", "department", "status", "date_from", "date_to"),
    ),
}

BUILDERS = {
    scopes.STAFF_SUMMARY: staff_summary,
    scopes.DEPARTMENT_USAGE: department_usage,
    scopes.MONTHLY: monthly,
    scopes.LWP: lwp,
    scopes.WORKLOAD: workload,
}


def build(slug, scope, filters):
    """Build one report. The caller has already checked ``scope.can_see(slug)``."""
    if slug not in BUILDERS:
        raise KeyError(slug)
    return BUILDERS[slug](scope, filters)


# Changes request 7: the other reports live in ``more.py`` and register themselves here.
from . import more  # noqa: E402  (needs the classes above)

if hasattr(more, "register"):  # false only when ``more`` was imported first and is still loading
    more.register(REPORTS, BUILDERS)
