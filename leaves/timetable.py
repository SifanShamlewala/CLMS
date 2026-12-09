"""The weekly timetable and the lecture slots a leave needs cover for (changes request 4A).

Rules (decisions D65 to D66 and the answers to the timetable questions):
* The timetable repeats every week. A lab that runs over several periods is one lecture with a
  longer time range. Monday to Saturday can hold lectures; Sunday is never a working day.
* A leave needs one colleague per lecture, for every counted date on which the applicant teaches.
  A date on which the applicant has no lecture needs no cover. A person with no timetable at all
  keeps the original whole-day cover (one slot per date, no lecture).
* A half day covers the lectures that start before ``HALF_DAY_SPLIT`` (morning half) or from then
  on (afternoon half). The split is a constant in this module so it is easy to find and change.
* A colleague can be chosen only if they are free: not on leave that date, no lecture of their own
  at that time, and not already covering something else at that time. The same check runs on the
  server when the form is saved; the dropdown only shows the result.
"""
import datetime
import logging
from collections import defaultdict
from dataclasses import dataclass

from django.db import IntegrityError, transaction

from accounts.models import StaffProfile
from core import audit
from core.lookup import parse_object
from core.permissions import require_administrator
from core.validation import (
    CONFLICT_MESSAGE, DomainError, optional_text, parse_choice, required_text, validate,
)

from .models import LeaveDay, LeaveWorkload, Lecture

logger = logging.getLogger("vsclms.timetable")

HALF_DAY_SPLIT = datetime.time(13, 0)
WEEKDAY_NAMES = dict(Lecture.WEEKDAYS)
MAX_SUBJECT, MAX_CLASS = 80, 60
ACTIVE = ("PENDING", "ACCEPTED")


# ------------------------------------------------------------------- small helpers
def parse_time(value, field, label):
    """Accept 9:00, 09:00 or 09:00:00; reject everything else."""
    text = (value or "").strip()
    for pattern in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.datetime.strptime(text, pattern).time().replace(second=0)
        except ValueError:
            continue
    raise DomainError({field: f"{label} must be a time such as 09:30."})


def overlaps(start_a, end_a, start_b, end_b):
    """True when two time ranges share any time (touching ends do not overlap)."""
    return start_a < end_b and start_b < end_a


def person_name(profile):
    return profile.user.get_full_name() or profile.user.get_username()


def lecture_text(lecture):
    return f"{lecture.label} {lecture.start_time:%H:%M} to {lecture.end_time:%H:%M}"


# ------------------------------------------------------------------ lecture rules
def check_no_overlap(staff, weekday, start, end, exclude_pk=None):
    """A person cannot teach two things at once: refuse a lecture that shares time with another."""
    others = Lecture.objects.filter(staff=staff, weekday=weekday, is_active=True)
    if exclude_pk is not None:
        others = others.exclude(pk=exclude_pk)
    for other in others:
        if overlaps(start, end, other.start_time, other.end_time):
            raise DomainError({
                "start_time": (
                    f"This overlaps {other.subject} ({other.start_time:%H:%M} to {other.end_time:%H:%M}) "
                    f"on {WEEKDAY_NAMES[weekday]}."
                )
            })


def _clean(data, *, staff=None):
    checks = {
        "weekday": lambda: int(parse_choice(
            str(data.get("weekday", "")), "weekday", [str(n) for n in WEEKDAY_NAMES], "weekday"
        )),
        "start_time": lambda: parse_time(data.get("start_time"), "start_time", "Start time"),
        "end_time": lambda: parse_time(data.get("end_time"), "end_time", "End time"),
        "subject": lambda: required_text(data.get("subject"), "subject", MAX_SUBJECT, "Subject"),
        "class_name": lambda: optional_text(data.get("class_name"), "class_name", MAX_CLASS, "Class"),
    }
    if staff is None:
        checks["staff"] = lambda: parse_object(
            StaffProfile.objects.filter(is_active=True, user__is_active=True).select_related("user"),
            str(data.get("staff", "")), "staff", "staff member",
        )
    cleaned = validate(checks)
    if cleaned["start_time"] >= cleaned["end_time"]:
        raise DomainError({"end_time": "The end time must be after the start time."})
    return cleaned


def create_lecture(*, data, actor):
    require_administrator(actor)
    try:
        with transaction.atomic():
            cleaned = _clean(data)
            staff = cleaned["staff"]
            check_no_overlap(staff, cleaned["weekday"], cleaned["start_time"], cleaned["end_time"])
            lecture = write_lecture(None, staff, cleaned, actor)
    except IntegrityError:
        raise DomainError({"start_time": "This person already has a lecture starting at that time that day."}) from None
    return lecture


def update_lecture(*, lecture, data, actor):
    """Change a lecture's day, time, subject or class. The person stays the same."""
    require_administrator(actor)
    try:
        with transaction.atomic():
            lecture = Lecture.objects.select_for_update().select_related("staff__user").get(pk=lecture.pk)
            cleaned = _clean(data, staff=lecture.staff)
            if lecture.is_active:
                check_no_overlap(
                    lecture.staff, cleaned["weekday"], cleaned["start_time"], cleaned["end_time"], lecture.pk
                )
            write_lecture(lecture, lecture.staff, cleaned, actor)
    except IntegrityError:
        raise DomainError({"start_time": "This person already has a lecture starting at that time that day."}) from None
    return lecture


def set_lecture_active(*, lecture, active, actor):
    """Switch a lecture off (kept as history, because cover rows may point at it) or on again."""
    require_administrator(actor)
    with transaction.atomic():
        lecture = Lecture.objects.select_for_update().select_related("staff__user").get(pk=lecture.pk)
        if lecture.is_active == active:
            return lecture
        if active:
            check_no_overlap(lecture.staff, lecture.weekday, lecture.start_time, lecture.end_time, lecture.pk)
        lecture.is_active = active
        lecture.save(update_fields=["is_active", "updated_at"])
        audit.record(
            "LECTURE_UPDATED", actor=actor, target=f"Lecture: {person_name(lecture.staff)}",
            remarks="Switched on" if active else "Switched off",
            before={"is_active": not active}, after={"is_active": active, "lecture": lecture.pk},
        )
    return lecture


def write_lecture(lecture, staff, cleaned, actor):
    """Save a lecture and audit it. The caller has already checked overlap."""
    fields = {k: cleaned[k] for k in ("weekday", "start_time", "end_time", "subject", "class_name")}
    if lecture is None:
        lecture = Lecture.objects.create(staff=staff, **fields)
        audit.record(
            "LECTURE_CREATED", actor=actor, target=f"Lecture: {person_name(staff)}",
            after={**fields, "lecture": lecture.pk},
        )
        return lecture
    before = {k: getattr(lecture, k) for k in fields}
    for name, value in fields.items():
        setattr(lecture, name, value)
    lecture.save(update_fields=[*fields, "updated_at"])
    audit.record(
        "LECTURE_UPDATED", actor=actor, target=f"Lecture: {person_name(staff)}",
        before=before, after={**fields, "lecture": lecture.pk},
    )
    return lecture


# ---------------------------------------------------------------------- the slots
@dataclass(frozen=True)
class Slot:
    """One thing that needs a colleague: a lecture on a date, or a whole date (no lecture)."""

    day: LeaveDay
    lecture: Lecture = None

    @property
    def date(self):
        return self.day.date

    @property
    def key(self):
        return f"{self.day.pk}_{self.lecture.pk if self.lecture else 0}"

    @property
    def start(self):
        return self.lecture.start_time if self.lecture else None

    @property
    def end(self):
        return self.lecture.end_time if self.lecture else None

    @property
    def text(self):
        return lecture_text(self.lecture) if self.lecture else "Whole day"


def has_timetable(profile):
    return Lecture.objects.filter(staff=profile, is_active=True).exists()


def _in_half(lecture, day_part):
    if day_part == LeaveDay.DayPart.HALF_AM:
        return lecture.start_time < HALF_DAY_SPLIT
    if day_part == LeaveDay.DayPart.HALF_PM:
        return lecture.start_time >= HALF_DAY_SPLIT
    return True


def required_slots(leave):
    """The slots of a leave that need cover, and whether they are per lecture.

    Returns ``(slots, by_lecture)``. Without a timetable, ``by_lecture`` is False and there is one
    whole-day slot per counted date that needs cover.
    """
    days = list(leave.live_days().filter(workload_required=True, is_counted=True).order_by("date"))
    lectures = list(Lecture.objects.filter(staff=leave.applicant, is_active=True))
    if not lectures:
        return [Slot(day) for day in days], False
    by_weekday = defaultdict(list)
    for lecture in lectures:
        by_weekday[lecture.weekday].append(lecture)
    slots = []
    for day in days:
        for lecture in sorted(by_weekday.get(day.date.weekday(), []), key=lambda l: (l.start_time, l.pk)):
            if _in_half(lecture, day.day_part):
                slots.append(Slot(day, lecture))
    return slots, True


def active_cover(slot):
    """The live cover rows on a slot (PENDING or ACCEPTED, not withdrawn)."""
    rows = LeaveWorkload.objects.filter(leave_day=slot.day, status__in=ACTIVE, is_deleted=False)
    return rows.filter(lecture=slot.lecture) if slot.lecture else rows.filter(lecture__isnull=True)


# ----------------------------------------------------------------- who is free
class Availability:
    """Answers "is this colleague free for this slot?" for many people and slots with few queries."""

    def __init__(self, colleagues, dates):
        self.ids = [p.pk for p in colleagues]
        dates = list(dates)
        self.lectures = defaultdict(list)
        for lecture in Lecture.objects.filter(staff_id__in=self.ids, is_active=True):
            self.lectures[(lecture.staff_id, lecture.weekday)].append(lecture)
        self.on_leave = set(
            LeaveDay.objects.filter(staff_id__in=self.ids, blocks_overlap=True, date__in=dates)
            .values_list("staff_id", "date")
        )
        self.covers = defaultdict(list)
        rows = LeaveWorkload.objects.filter(
            assigned_staff_id__in=self.ids, date__in=dates, status__in=ACTIVE, is_deleted=False
        )
        for row in rows:
            self.covers[(row.assigned_staff_id, row.date)].append(row)

    def reason(self, profile, slot):
        """Why this person can't take the slot, or None when they can."""
        if (profile.pk, slot.date) in self.on_leave:
            return "is on leave that day"
        covers = self.covers.get((profile.pk, slot.date), [])
        if slot.lecture is None:
            return "is already covering something that day" if covers else None
        for lecture in self.lectures.get((profile.pk, slot.date.weekday()), []):
            if overlaps(slot.start, slot.end, lecture.start_time, lecture.end_time):
                return "has a lecture at this time"
        for row in covers:
            if row.start_time is None or overlaps(slot.start, slot.end, row.start_time, row.end_time):
                return "is already covering at this time"
        return None


def colleagues_of(applicant):
    """Active people from the applicant's own department (never the applicant)."""
    return list(
        StaffProfile.objects.filter(
            is_active=True, user__is_active=True, department=applicant.department
        )
        .exclude(pk=applicant.pk)
        .select_related("user", "department")
        .order_by("user__first_name", "user__last_name", "employee_id")
    )


def slot_options(applicant, slots):
    """For each slot key, the dropdown choices: ``[(pk, label, reason_or_None)]``."""
    colleagues = colleagues_of(applicant)
    free = Availability(colleagues, {s.date for s in slots})
    return {
        slot.key: [(p.pk, person_name(p), free.reason(p, slot)) for p in colleagues]
        for slot in slots
    }
