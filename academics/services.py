"""Business logic for leave types, academic years, holidays and the policy settings."""
import logging
import re

from django.db import IntegrityError, transaction
from django.utils import timezone

from core import audit
from core.lookup import parse_object
from core.permissions import require_administrator
from core.validation import (
    CONFLICT_MESSAGE, DomainError, ensure_unique, optional_text, parse_choice,
    parse_date, required_text, validate,
)

from .models import AcademicYear, Holiday, LeaveType, PolicyConfig

logger = logging.getLogger("vsclms.setup")


# ----------------------------------------------------------------- leave types
DUPLICATE_MESSAGES = {
    "name": "A leave type with this name already exists.",
    "code": "A leave type with this code already exists.",
}
CODE_PATTERN = re.compile(r"[A-Z0-9_-]+")


def _code(value):
    code = required_text(value, "code", 20, "Code").upper()
    if not CODE_PATTERN.fullmatch(code):
        raise DomainError({"code": "Code may contain only letters, numbers, hyphens and underscores."})
    return code


def _clean(data):
    return validate({
        "name": lambda: required_text(data.get("name"), "name", 100, "Name"),
        "code": lambda: _code(data.get("code")),
        "description": lambda: optional_text(data.get("description"), "description", 500, "Description"),
    })


def create_leave_type(*, data, actor):
    require_administrator(actor)
    cleaned = _clean(data)
    try:
        with transaction.atomic():
            ensure_unique(
                LeaveType, {"name": cleaned["name"], "code": cleaned["code"]}, DUPLICATE_MESSAGES
            )
            leave_type = LeaveType.objects.create(**cleaned)
    except IntegrityError:  # a concurrent request won the race
        raise DomainError({"form": CONFLICT_MESSAGE}) from None
    logger.info("leave type created id=%s code=%s by=%s", leave_type.pk, leave_type.code, actor.pk)
    return leave_type


def update_leave_type(*, leave_type, data, actor):
    require_administrator(actor)
    cleaned = _clean(data)
    try:
        with transaction.atomic():
            ensure_unique(
                LeaveType, {"name": cleaned["name"], "code": cleaned["code"]}, DUPLICATE_MESSAGES,
                exclude_pk=leave_type.pk,
            )
            for field, value in cleaned.items():
                setattr(leave_type, field, value)
            leave_type.save(update_fields=list(cleaned))
    except IntegrityError:
        raise DomainError({"form": CONFLICT_MESSAGE}) from None
    logger.info("leave type updated id=%s code=%s by=%s", leave_type.pk, leave_type.code, actor.pk)
    return leave_type


def set_leave_type_active(*, leave_type, active, actor):
    """Existing applications keep their leave type; inactive types are only
    hidden from new applications."""
    require_administrator(actor)
    leave_type.is_active = bool(active)
    leave_type.save(update_fields=["is_active"])
    logger.info("leave type active=%s id=%s by=%s", leave_type.is_active, leave_type.pk, actor.pk)
    return leave_type


# --------------------------------------------------------------- academic years
DUPLICATE_YEAR = "An academic year with this name already exists."


def _fmt(day):
    return day.strftime("%d %b %Y")


def _clean_year(data):
    cleaned = validate({
        "name": lambda: required_text(data.get("name"), "name", 20, "Name"),
        "start_date": lambda: parse_date(data.get("start_date"), "start_date", "Start date"),
        "end_date": lambda: parse_date(data.get("end_date"), "end_date", "End date"),
    })
    if cleaned["start_date"] >= cleaned["end_date"]:
        raise DomainError({"end_date": "End date must be after the start date."})
    return cleaned


def _ensure_no_overlap(cleaned, exclude_pk=None):
    """Years must not share a day, otherwise one leave date could belong to two years."""
    clash = AcademicYear.objects.filter(
        start_date__lte=cleaned["end_date"], end_date__gte=cleaned["start_date"]
    )
    if exclude_pk is not None:
        clash = clash.exclude(pk=exclude_pk)
    other = clash.order_by("start_date").first()
    if other is not None:
        raise DomainError({
            "start_date": (
                f"These dates overlap {other.name} "
                f"({_fmt(other.start_date)} to {_fmt(other.end_date)})."
            )
        })


def create_academic_year(*, data, actor):
    """New years start inactive. Use ``activate_academic_year`` to switch."""
    require_administrator(actor)
    cleaned = _clean_year(data)
    try:
        with transaction.atomic():
            ensure_unique(AcademicYear, {"name": cleaned["name"]}, {"name": DUPLICATE_YEAR})
            _ensure_no_overlap(cleaned)
            year = AcademicYear.objects.create(is_active=False, **cleaned)
            audit.record(
                "ACADEMIC_YEAR_CREATED", actor=actor, target=f"Academic year: {year.name}",
                after=_year_snapshot(year),
            )
    except IntegrityError:
        raise DomainError({"name": DUPLICATE_YEAR}) from None
    return year


def _year_snapshot(year):
    return {"name": year.name, "start_date": year.start_date, "end_date": year.end_date, "is_active": year.is_active}


def update_academic_year(*, year, data, actor):
    require_administrator(actor)
    cleaned = _clean_year(data)
    try:
        with transaction.atomic():
            ensure_unique(
                AcademicYear, {"name": cleaned["name"]}, {"name": DUPLICATE_YEAR}, exclude_pk=year.pk
            )
            _ensure_no_overlap(cleaned, exclude_pk=year.pk)
            outside = (
                year.holidays.filter(is_deleted=False)
                .exclude(date__range=(cleaned["start_date"], cleaned["end_date"]))
                .count()
            )
            if outside:
                raise DomainError({
                    "form": (
                        f"{outside} holiday{'s' if outside != 1 else ''} in {year.name} "
                        "would fall outside these dates. Move or remove "
                        f"{'them' if outside != 1 else 'it'} first."
                    )
                })
            # Later phases also block date changes once leave applications exist.
            before = _year_snapshot(year)
            for field, value in cleaned.items():
                setattr(year, field, value)
            year.save(update_fields=list(cleaned))
            audit.record(
                "ACADEMIC_YEAR_UPDATED", actor=actor, target=f"Academic year: {year.name}",
                before=before, after=_year_snapshot(year),
            )
    except IntegrityError:
        raise DomainError({"name": DUPLICATE_YEAR}) from None
    return year


def activate_academic_year(*, year, actor):
    """Make ``year`` the one active year, switching off the previous one.

    Both writes happen in one transaction and in this order: the database
    allows only one active row, so the old year must be switched off first.
    """
    require_administrator(actor)
    try:
        with transaction.atomic():
            year = AcademicYear.objects.select_for_update().get(pk=year.pk)
            if year.is_active:
                return year
            previous = list(AcademicYear.objects.filter(is_active=True).values_list("name", flat=True))
            AcademicYear.objects.filter(is_active=True).update(is_active=False)
            year.is_active = True
            year.save(update_fields=["is_active"])
            audit.record(
                "ACADEMIC_YEAR_ACTIVATED", actor=actor, target=f"Academic year: {year.name}",
                before={"active_years": previous}, after={"active_years": [year.name]},
            )
    except IntegrityError:  # two administrators activated different years at once
        raise DomainError({"form": CONFLICT_MESSAGE}) from None
    return year


# --------------------------------------------------------------------- holidays
def _duplicate_holiday_message(year):
    return f"A holiday on this date already exists in {year.name}."


def _clean_holiday(data, year):
    cleaned = validate({
        "name": lambda: required_text(data.get("name"), "name", 100, "Name"),
        "date": lambda: parse_date(data.get("date"), "date", "Date"),
    })
    if not (year.start_date <= cleaned["date"] <= year.end_date):
        raise DomainError({
            "date": (
                f"Date must fall inside {year.name} "
                f"({_fmt(year.start_date)} to {_fmt(year.end_date)})."
            )
        })
    return cleaned


def _ensure_holiday_free(year, day, exclude_pk=None):
    clash = Holiday.objects.filter(academic_year=year, date=day, is_deleted=False)
    if exclude_pk is not None:
        clash = clash.exclude(pk=exclude_pk)
    if clash.exists():
        raise DomainError({"date": _duplicate_holiday_message(year)})


def create_holiday(*, data, actor):
    require_administrator(actor)
    year = parse_object(AcademicYear.objects.all(), data.get("academic_year"), "academic_year", "academic year")
    cleaned = _clean_holiday(data, year)
    with transaction.atomic():
        try:
            with transaction.atomic():
                _ensure_holiday_free(year, cleaned["date"])
                holiday = Holiday.objects.create(academic_year=year, created_by=actor, **cleaned)
        except IntegrityError:
            raise DomainError({"date": _duplicate_holiday_message(year)}) from None
        audit.record(
            "HOLIDAY_ADDED", actor=actor, target=f"Holiday: {holiday.name}",
            after={"name": holiday.name, "date": holiday.date, "academic_year": year.name},
        )
        # Decision G7: adding the holiday and adjusting existing leave stand or fall together.
        holiday.adjustment = _adjust_leave(holiday, actor)
    return holiday


def _adjust_leave(holiday, actor):
    """Recalculate pending leave and flag approved leave on the holiday's date (decision G7)."""
    from leaves.holiday_adjustment import adjust_for_holiday  # leaves depends on this app, not the reverse

    return adjust_for_holiday(holiday, actor)


def describe_adjustment(summary):
    """A short sentence for the screen, or an empty string when nothing was affected."""
    parts = []
    if summary["recalculated"]:
        parts.append(f"{summary['recalculated']} pending application(s) recalculated")
    if summary["cancelled"]:
        parts.append(f"{summary['cancelled']} cancelled because no working day was left")
    if summary["flagged"]:
        parts.append(f"{summary['flagged']} approved day(s) flagged, balances unchanged")
    return ("; ".join(parts) + ".") if parts else ""


def update_holiday(*, holiday, data, actor):
    require_administrator(actor)
    year = holiday.academic_year
    cleaned = _clean_holiday(data, year)
    moved = cleaned["date"] != holiday.date
    before = {"name": holiday.name, "date": holiday.date}
    with transaction.atomic():
        try:
            with transaction.atomic():
                _ensure_holiday_free(year, cleaned["date"], exclude_pk=holiday.pk)
                holiday.name = cleaned["name"]
                holiday.date = cleaned["date"]
                holiday.save(update_fields=["name", "date"])
        except IntegrityError:
            raise DomainError({"date": _duplicate_holiday_message(year)}) from None
        audit.record(
            "HOLIDAY_UPDATED", actor=actor, target=f"Holiday: {holiday.name}",
            before=before, after={"name": holiday.name, "date": holiday.date},
        )
        # Moving a holiday onto a new date is treated like adding it there. Leave days that were
        # adjusted for the old date are left as they are (see leaves/holiday_adjustment.py).
        holiday.adjustment = _adjust_leave(holiday, actor) if moved else {"recalculated": 0, "flagged": 0, "cancelled": 0}
    return holiday


def delete_holiday(*, holiday, actor):
    """Soft delete: the row stays for history and the date becomes free again."""
    require_administrator(actor)
    if holiday.is_deleted:
        return holiday
    with transaction.atomic():
        holiday.is_deleted = True
        holiday.deleted_at = timezone.now()
        holiday.deleted_by = actor
        holiday.save(update_fields=["is_deleted", "deleted_at", "deleted_by"])
        audit.record(
            "HOLIDAY_DELETED", actor=actor, target=f"Holiday: {holiday.name}",
            before={"name": holiday.name, "date": holiday.date, "is_deleted": False},
            after={"is_deleted": True},
        )
    return holiday


# ------------------------------------------------------- calendar (several dates at once)
MAX_CALENDAR_DATES = 62


def _calendar_dates(data):
    """The ticked dates of the calendar: at least one, no repeats, a sensible number."""
    raw = [v.strip() for v in _getlist(data, "dates") if v and v.strip()]
    if not raw:
        raise DomainError({"dates": "Select at least one date on the calendar."})
    days = sorted({parse_date(v, "dates", "Date") for v in raw})
    if len(days) > MAX_CALENDAR_DATES:
        raise DomainError({"dates": f"Select at most {MAX_CALENDAR_DATES} dates at a time."})
    return days


def _sum_adjustments(parts):
    total = {"recalculated": 0, "flagged": 0, "cancelled": 0}
    for part in parts:
        for key in total:
            total[key] += part.get(key, 0)
    return total


def add_holidays(*, data, actor):
    """Make every ticked date a holiday with one name. All or nothing; each date follows the same rules as the
    Add holiday form because it goes through ``create_holiday``. Returns ``{holidays, adjustment}``."""
    require_administrator(actor)
    year = parse_object(AcademicYear.objects.all(), data.get("academic_year"), "academic_year", "academic year")
    name = validate({"name": lambda: required_text(data.get("name"), "name", 100, "Name")})["name"]
    days = _calendar_dates(data)
    created = []
    with transaction.atomic():
        for day in days:
            try:
                created.append(create_holiday(
                    data={"academic_year": str(year.pk), "name": name, "date": day.isoformat()}, actor=actor,
                ))
            except DomainError as exc:
                raise DomainError({"dates": f"{_fmt(day)}: {exc.message}"}) from None
    return {"holidays": created, "adjustment": _sum_adjustments(h.adjustment for h in created)}


def remove_holidays(*, data, actor):
    """Remove the holiday on every ticked date (soft delete, like the Remove button). All or nothing."""
    require_administrator(actor)
    year = parse_object(AcademicYear.objects.all(), data.get("academic_year"), "academic_year", "academic year")
    days = _calendar_dates(data)
    found = {h.date: h for h in Holiday.objects.filter(academic_year=year, date__in=days, is_deleted=False)}
    missing = [d for d in days if d not in found]
    if missing:
        raise DomainError({"dates": "No holiday on " + ", ".join(_fmt(d) for d in missing) + "."})
    with transaction.atomic():
        removed = [delete_holiday(holiday=found[d], actor=actor) for d in days]
    return {"holidays": removed}


# ----------------------------------------------------------------------- policy
VALID_WEEKDAYS = {str(n) for n in range(7)}
POLICY_FLAGS = (
    "allow_cross_year_leave", "reversal_includes_today", "principal_bypass_stages", "admin_adjust_enabled",
)


def _getlist(data, key):
    """Read several values for one key from request.POST or from a plain dict."""
    if hasattr(data, "getlist"):
        return data.getlist(key)
    value = data.get(key) or []
    return [value] if isinstance(value, str) else list(value)


def _off_days(values):
    """Turn posted weekday numbers into the stored text, always including Sunday."""
    days = set()
    for value in values:
        value = (value or "").strip()
        if value not in VALID_WEEKDAYS:
            raise DomainError({"weekly_off_days": "Choose valid weekdays."})
        days.add(int(value))
    days.add(6)  # Sunday is always off
    if len(days) == 7:
        raise DomainError({"weekly_off_days": "At least one weekday must stay a working day."})
    return ",".join(str(day) for day in sorted(days))


def update_policy(*, data, actor):
    """Save the single policy row. Unticked checkboxes arrive as missing keys, so
    every flag is read as "on" or off. Changes affect NEW applications only:
    leave days already created keep the classification they were given."""
    require_administrator(actor)
    cleaned = validate({
        "weekly_off_days": lambda: _off_days(_getlist(data, "weekly_off_days")),
        "hod_own_leave_route": lambda: parse_choice(
            data.get("hod_own_leave_route"), "hod_own_leave_route",
            PolicyConfig.HodOwnLeaveRoute.values, "route",
        ),
    })
    for flag in POLICY_FLAGS:
        cleaned[flag] = data.get(flag) == "on"
    with transaction.atomic():
        policy = PolicyConfig.get()
        before = {field: getattr(policy, field) for field in cleaned}
        for field, value in cleaned.items():
            setattr(policy, field, value)
        policy.save()
        changed = [f for f in cleaned if before[f] != cleaned[f]]
        if changed:
            audit.record(
                "POLICY_UPDATED", actor=actor, target="Policy settings",
                before={f: before[f] for f in changed}, after={f: cleaned[f] for f in changed},
            )
    return policy
