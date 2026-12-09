"""Handing approved cover over to another colleague (spec section 8.5, decisions D51 and D60).

Who: the head of the applicant's department (never on their own leave), the Principal, or the
administrator. The applicant cannot hand over their own cover.

When: the leave is APPROVED, the date is today or later, the day was not reversed, and the colleague
being replaced has ACCEPTED (or, decision D60, has rejected a hand-over that was itself made to them,
so a date that nobody wants can be handed on again).

How: in one transaction the old request becomes TRANSFERRED (a rejected one keeps its status), a new
PENDING request for the new colleague is linked to it through ``transferred_from``, and every change
is audited as WORKLOAD_TRANSFERRED with the old and the new colleague. History is never deleted.
The new colleague answers from their inbox; if they accept, the date is covered again.
"""
import logging

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import StaffProfile
from core import audit
from core.lookup import parse_object
from core.permissions import get_profile, is_administrator
from core.validation import CONFLICT_MESSAGE, DomainError, parse_date, required_text, validate

from . import notifications
from .models import LeaveApplication, LeaveDay, LeaveWorkload, WorkloadTransferRequest
from . import timetable
from .workload import (
    _dates_text, _getlist, active_workloads, assignee_clash_dates, eligible_assignees, lock_leave, person_name,
)

logger = logging.getLogger("vsclms.leave")

Status = LeaveApplication.Status
WStatus = LeaveWorkload.Status
Role = StaffProfile.Role
MAX_REMARKS = 300


def today():
    """One place to ask what day it is, so tests can move the date."""
    return timezone.localdate()


def may_transfer(user, leave):
    """Decision G5: the applicant's head, the Principal or the administrator."""
    if leave.is_deleted:
        return False
    if is_administrator(user):
        return True
    profile = get_profile(user)
    if profile is None or not profile.is_active or not user.is_active:
        return False
    if profile.role == Role.PRINCIPAL:
        return True
    if profile.role == Role.HOD:
        return leave.applicant.department.hod_id == profile.pk and leave.applicant_id != profile.pk
    return False


def is_source(row):
    """Decision D60: an accepted request, or a hand-over request its colleague rejected."""
    return row.status == WStatus.ACCEPTED or (row.status == WStatus.REJECTED and row.transferred_from_id is not None)


def transferable_rows(leave):
    """Requests of an approved leave that could be handed over today."""
    if leave.is_deleted or leave.status != Status.APPROVED:
        return []
    rows = (
        LeaveWorkload.objects.filter(
            leave_day__leave=leave, is_deleted=False, date__gte=today(),
            leave_day__status=LeaveDay.Status.APPROVED, leave_day__is_counted=True,
        )
        .select_related("assigned_staff__user", "assigned_staff__department", "leave_day")
        .order_by("date", "id")
    )
    return [row for row in rows if is_source(row)]


def _parse_rows(values):
    ids = []
    for value in values:
        value = (value or "").strip()
        if not value:
            continue
        if not value.isdigit():
            raise DomainError({"workloads": "Choose only requests from the list."})
        if int(value) not in ids:
            ids.append(int(value))
    if not ids:
        raise DomainError({"workloads": "Choose at least one date to hand over."})
    return ids


def transfer_workloads(*, application, data, actor):
    """Hand the chosen requests over to ``data["assignee"]``. All of them move, or none. Returns the new rows."""
    try:
        with transaction.atomic():
            leave = lock_leave(application.pk)
            if not may_transfer(actor, leave):
                raise PermissionDenied
            if leave.status != Status.APPROVED:
                raise DomainError({"form": "Cover can only be handed over on an approved leave."})
            cleaned = validate({
                "assignee": lambda: parse_object(
                    StaffProfile.objects.filter(is_active=True, user__is_active=True).select_related("user"),
                    data.get("assignee"), "assignee", "colleague",
                ),
                "workloads": lambda: _parse_rows(_getlist(data, "workloads")),
                "remarks": lambda: required_text(data.get("remarks"), "remarks", MAX_REMARKS, "Reason"),
            })
            assignee, ids, reason = cleaned["assignee"], cleaned["workloads"], cleaned["remarks"]
            rows = list(
                LeaveWorkload.objects.select_for_update()
                .filter(pk__in=ids, leave_day__leave=leave, is_deleted=False)
                .select_related("assigned_staff__user", "leave_day")
                .order_by("date", "id")
            )
            if len(rows) != len(ids):
                raise DomainError({"workloads": "Choose only requests that belong to this leave."})
            _check_rows(rows, assignee, leave)

            moves = [(row, move_row(row, leave, assignee, actor, reason)) for row in rows]
            notifications.cover_transferred(leave, moves, assignee, reason, actor)
    except IntegrityError:  # a duplicate slipped past the check at the same moment
        raise DomainError({"form": CONFLICT_MESSAGE}) from None
    return [new for _, new in moves]


def move_row(row, leave, assignee, actor, reason):
    """Hand one cover row to ``assignee``: the old row becomes TRANSFERRED (a rejected hand-over keeps its
    own status), a new PENDING row for the same lecture is linked to it, and the move is audited.
    Used by the direct hand-over and by an approved transfer request, so both behave the same."""
    old_status = row.status
    if row.status == WStatus.ACCEPTED:  # retire the old row first: a lecture may have only one live colleague
        row.status = WStatus.TRANSFERRED
        row.save(update_fields=["status"])
    new = LeaveWorkload.objects.create(
        leave_day=row.leave_day, assigned_staff=assignee, date=row.date, status=WStatus.PENDING,
        assigned_by=actor, transferred_from=row,
        lecture=row.lecture, lecture_label=row.lecture_label, start_time=row.start_time, end_time=row.end_time,
    )
    before = {"assignee": person_name(row.assigned_staff), "date": row.date, "status": old_status, "workload": row.pk}
    after = {"assignee": person_name(assignee), "date": row.date, "status": WStatus.PENDING,
             "workload": new.pk, "transferred_from": row.pk}
    if row.lecture_label:  # only per-lecture cover names the lecture; whole-day rows are logged as before
        before["lecture"], after["lecture"] = row.slot_text, new.slot_text
    audit.record("WORKLOAD_TRANSFERRED", actor=actor, leave=leave, remarks=reason, before=before, after=after)
    return new


def _check_rows(rows, assignee, leave):
    if assignee.pk == leave.applicant_id:
        raise DomainError({"assignee": "The person on leave can't cover their own work."})
    dates = [row.date for row in rows]
    keys = [(row.date, row.lecture_id) for row in rows]
    if len(set(keys)) != len(keys):
        raise DomainError({"workloads": "Choose each date only once; a colleague can't take a date twice."})
    waiting = WorkloadTransferRequest.objects.filter(
        workload__in=rows, status=WorkloadTransferRequest.Status.PENDING
    ).select_related("workload")
    for request in waiting:
        raise DomainError({
            "workloads": f"A transfer request is waiting for {request.workload.date:%a %d %b}; decide it first."
        })
    for row in rows:
        if not is_source(row):
            raise DomainError({
                "workloads": f"Only accepted cover can be handed over; {row.date:%d %b} is {row.get_status_display().lower()}."
            })
        if row.date < today():
            raise DomainError({"workloads": f"{row.date:%a %d %b} has already passed, so it can't be handed over."})
        if row.leave_day.status != LeaveDay.Status.APPROVED or not row.leave_day.is_counted:
            raise DomainError({"workloads": f"{row.date:%a %d %b} is no longer part of the approved leave."})
    duplicates = set(
        active_workloads().filter(
            assigned_staff=assignee, lecture__isnull=True,
            leave_day__in=[row.leave_day for row in rows if row.lecture_id is None],
        ).values_list("date", flat=True)
    )
    if duplicates:
        raise DomainError({
            "assignee": f"{person_name(assignee)} is already covering {_dates_text(duplicates)} for this leave."
        })
    clashes = assignee_clash_dates(assignee, dates)
    if clashes:
        raise DomainError({
            "assignee": f"{person_name(assignee)} is on leave on {_dates_text(clashes)} and can't cover then."
        })
    lecture_rows = [row for row in rows if row.lecture_id is not None]
    if lecture_rows:
        free = timetable.Availability([assignee], {row.date for row in lecture_rows})
        for row in lecture_rows:
            reason = free.reason(assignee, timetable.Slot(row.leave_day, row.lecture))
            if reason:
                raise DomainError({
                    "assignee": f"{person_name(assignee)} {reason} on {row.date:%a %d %b} ({row.slot_text})."
                })


def assignee_options(leave, target_dates):
    return [
        (p.pk, f"{person_name(p)} ({p.department.name})") for p in eligible_assignees(leave.applicant, target_dates)
    ]
