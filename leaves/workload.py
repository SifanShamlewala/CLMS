"""Workload cover: assigning colleagues, withdrawing, accepting and rejecting (spec 8.1 steps 3-4).

Rules (decisions D11, D13, D19):
* The applicant assigns colleagues per date, only while the leave is WORKLOAD_PENDING.
* Nobody can be assigned to their own work, twice on one date, while inactive, or on a
  date they are themselves on leave.
* Every date that needs cover needs at least one active assignment, and every active
  assignment must be ACCEPTED. When that is true the leave moves on to the review stage.
* Any rejection rejects the whole leave; the other open requests are cancelled, kept as history.
* Every change locks the leave row first, so an accept, a withdrawal and a new assignment
  for the same leave happen one at a time.
"""
import logging
from collections import defaultdict

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from academics.models import PolicyConfig
from accounts.models import StaffProfile
from core import audit
from core.lookup import parse_object
from core.permissions import get_profile, require_role
from core.validation import (
    CONFLICT_MESSAGE, DomainError, optional_text, parse_choice, parse_date, required_text, validate,
)

from .models import LeaveApplication, LeaveDay, LeaveWorkload
from . import notifications
from .workflow import stage_after_workload

logger = logging.getLogger("vsclms.leave")

Status = LeaveApplication.Status
WStatus = LeaveWorkload.Status
ACTIVE = (WStatus.PENDING, WStatus.ACCEPTED)
ANY_ROLE = (StaffProfile.Role.STAFF, StaffProfile.Role.HOD, StaffProfile.Role.PRINCIPAL)
MAX_REMARKS = 300
ACCEPT, REJECT = "accept", "reject"
MAX_DATES_SHOWN = 3


def _fmt(day):
    return day.strftime("%a %d %b")


def _dates_text(days):
    days = sorted(days)
    shown = ", ".join(_fmt(d) for d in days[:MAX_DATES_SHOWN])
    hidden = len(days) - MAX_DATES_SHOWN
    return shown + (f" and {hidden} more" if hidden > 0 else "")


def person_name(profile):
    return profile.user.get_full_name() or profile.user.get_username()


def _getlist(data, key):
    """Read several values for one key from request.POST or from a plain dict."""
    if hasattr(data, "getlist"):
        return data.getlist(key)
    value = data.get(key) or []
    return [value] if isinstance(value, str) else list(value)


def active_workloads():
    return LeaveWorkload.objects.filter(is_deleted=False, status__in=ACTIVE)


def assignee_clash_dates(profile, dates):
    """Dates among ``dates`` on which ``profile`` is on a live leave of their own."""
    return set(
        LeaveDay.objects.filter(staff=profile, blocks_overlap=True, date__in=list(dates))
        .values_list("date", flat=True)
    )


def cover_clash_dates(profile, start, end):
    """Dates in a range on which ``profile`` has agreed, or been asked, to cover a colleague."""
    return set(
        active_workloads().filter(assigned_staff=profile, date__range=(start, end))
        .values_list("date", flat=True)
    )


def eligible_assignees(applicant, target_dates):
    """Active colleagues in the same department who are not on leave on the target dates."""

    on_leave_ids = LeaveDay.objects.filter(
        staff__department=applicant.department,
        date__in=target_dates,
        status=LeaveDay.Status.APPROVED,
    ).values_list("staff_id", flat=True)

    return (
        StaffProfile.objects.filter(
            is_active=True,
            user__is_active=True,
            department=applicant.department,
        )
        .exclude(pk=applicant.pk)
        .exclude(pk__in=on_leave_ids)
        .select_related("user", "department")
        .order_by("user__first_name", "user__last_name", "employee_id")
    )


def workload_complete(leave):
    """Decision D11: every date that needs cover has an active assignment, all accepted."""
    required = list(
        leave.days.filter(workload_required=True, is_counted=True).values_list("pk", flat=True)
    )
    if not required:
        return False  # nothing to prove cover for; never advance on no evidence
    by_day = defaultdict(list)
    rows = active_workloads().filter(leave_day_id__in=required).values_list("leave_day_id", "status")
    for day_id, status in rows:
        by_day[day_id].append(status)
    return all(by_day[day] and all(s == WStatus.ACCEPTED for s in by_day[day]) for day in required)


def cover_summary(leave):
    """(dates needing cover, dates fully covered and accepted) for the detail page."""
    required = list(
        leave.days.filter(workload_required=True, is_counted=True).values_list("pk", flat=True)
    )
    by_day = defaultdict(list)
    rows = active_workloads().filter(leave_day_id__in=required).values_list("leave_day_id", "status")
    for day_id, status in rows:
        by_day[day_id].append(status)
    covered = sum(1 for d in required if by_day[d] and all(s == WStatus.ACCEPTED for s in by_day[d]))
    return len(required), covered


def lock_leave(leave_id):
    return LeaveApplication.objects.select_for_update().select_related("applicant__user").get(pk=leave_id)


def _advance_if_complete(leave, actor=None):
    """Move the leave on to its review stage when the completion rule is met."""
    if leave.status != Status.WORKLOAD_PENDING or not workload_complete(leave):
        return False
    leave.status = stage_after_workload(leave.applicant.role, PolicyConfig.get())
    leave.save(update_fields=["status", "updated_at"])
    audit.record(
        "LEAVE_UPDATED", actor=actor, leave=leave, remarks="All cover is in place",
        before={"status": Status.WORKLOAD_PENDING}, after={"status": leave.status},
    )
    notifications.review_needed(leave, actor=actor)
    return True


# The public name for other modules; the workload code itself keeps using the private one.
advance_if_complete = _advance_if_complete


def _check_open(leave):
    if leave.is_deleted:
        raise DomainError({"form": "This application is no longer available."})
    if leave.status != Status.WORKLOAD_PENDING or not leave.requires_workload:
        raise DomainError({"form": "This leave is no longer waiting for workload cover."})


# ------------------------------------------------------------------- assigning
def assign_workload(*, application, data, actor):
    """Ask one colleague to cover one or more dates. All dates are saved, or none."""
    require_role(actor, *ANY_ROLE)
    profile = get_profile(actor)
    try:
        with transaction.atomic():
            leave = lock_leave(application.pk)
            if leave.applicant_id != profile.pk:
                raise PermissionDenied  # only the applicant arranges cover
            _check_open(leave)
            required = {
                d.date: d for d in leave.days.filter(workload_required=True, is_counted=True)
            }
            cleaned = validate({
                "assignee": lambda: parse_object(
                    StaffProfile.objects.filter(is_active=True, user__is_active=True).select_related("user"),
                    data.get("assignee"), "assignee", "colleague",
                ),
                "dates": lambda: _parse_dates(_getlist(data, "dates"), required),
            })
            assignee, dates = cleaned["assignee"], cleaned["dates"]
            _check_assignment(leave, assignee, dates, required)
            LeaveWorkload.objects.bulk_create([
                LeaveWorkload(
                    leave_day=required[d], assigned_staff=assignee, date=d,
                    status=WStatus.PENDING, assigned_by=actor,
                )
                for d in dates
            ])
            audit.record(
                "WORKLOAD_ASSIGNED", actor=actor, leave=leave,
                after={"assignee": person_name(assignee), "dates": dates},
            )
            notifications.cover_requested(leave, assignee, dates, actor)
    except IntegrityError:  # a duplicate slipped past the check at the same moment
        raise DomainError({"form": CONFLICT_MESSAGE}) from None
    return leave


def _parse_dates(values, required):
    if not [v for v in values if (v or "").strip()]:
        raise DomainError({"dates": "Choose at least one date for this colleague to cover."})
    dates = []
    for value in values:
        day = parse_date(value, "dates", "Date")
        if day not in required:
            raise DomainError({"dates": "Choose only dates from the list of days that need cover."})
        if day not in dates:
            dates.append(day)
    return sorted(dates)


def _check_assignment(leave, assignee, dates, required):
    if assignee.pk == leave.applicant_id:
        raise DomainError({"assignee": "You can't assign your own work to yourself."})
    duplicates = set(
        active_workloads().filter(assigned_staff=assignee, leave_day__in=[required[d] for d in dates])
        .values_list("date", flat=True)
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


# ------------------------------------------------------------------ withdrawing
def remove_workload(*, workload, actor):
    """Withdraw a request nobody has answered yet (kept as history, not erased)."""
    require_role(actor, *ANY_ROLE)
    profile = get_profile(actor)
    with transaction.atomic():
        leave_id = LeaveWorkload.objects.select_related("leave_day").get(pk=workload.pk).leave_day.leave_id
        leave = lock_leave(leave_id)
        row = LeaveWorkload.objects.select_for_update().get(pk=workload.pk)
        if leave.applicant_id != profile.pk:
            raise PermissionDenied
        _check_open(leave)
        if row.is_deleted or row.status != WStatus.PENDING:
            raise DomainError({"form": "Only a request that hasn't been answered yet can be withdrawn."})
        row.is_deleted = True
        row.deleted_at = timezone.now()
        row.save(update_fields=["is_deleted", "deleted_at"])
        audit.record(
            "LEAVE_UPDATED", actor=actor, leave=leave, remarks="Cover request withdrawn",
            before={"assignee": person_name(row.assigned_staff), "date": row.date, "status": row.status},
            after={"withdrawn": True},
        )
        notifications.cover_closed({row.assigned_staff: (leave, [row.date])}, "the applicant withdrew it", actor)
        # Taking away the one unanswered request can finish the stage.
        _advance_if_complete(leave, actor)
    return leave


# --------------------------------------------------------------------- deciding
def decide_workload(*, workload, decision, remarks, actor):
    """The assigned colleague accepts or rejects. Returns the (updated) leave."""
    require_role(actor, *ANY_ROLE)
    profile = get_profile(actor)
    with transaction.atomic():
        leave_id = LeaveWorkload.objects.select_related("leave_day").get(pk=workload.pk).leave_day.leave_id
        leave = lock_leave(leave_id)
        row = LeaveWorkload.objects.select_for_update().get(pk=workload.pk)
        if row.assigned_staff_id != profile.pk:
            raise PermissionDenied  # only the person asked can answer
        cleaned = validate({
            "decision": lambda: parse_choice(decision, "decision", (ACCEPT, REJECT), "answer"),
        })
        if row.is_deleted or row.status != WStatus.PENDING:
            raise DomainError({"form": "This request was already answered or withdrawn."})
        handover = is_handover(row, leave)
        if leave.is_deleted or (leave.status != Status.WORKLOAD_PENDING and not handover):
            raise DomainError({"form": "This leave is no longer waiting for workload cover."})
        now = timezone.now()
        if cleaned["decision"] == ACCEPT:
            _accept(row, leave, remarks, profile, now)
        elif handover:
            _reject_handover(row, leave, remarks, now)
        else:
            _reject(row, leave, remarks, now)
    return leave


def is_handover(row, leave):
    """A request made by handing cover over on an approved leave (decision D60)."""
    return row.transferred_from_id is not None and leave.status == Status.APPROVED and not leave.is_deleted


def _reject_handover(row, leave, remarks, now):
    """Turning down a hand-over never rejects the leave: it is already approved. The date is left
    without cover, the people responsible are told, and the date can be handed on again."""
    text = required_text(remarks, "remarks", MAX_REMARKS, "Remarks")
    row.status, row.remarks, row.decided_at = WStatus.REJECTED, text, now
    row.save(update_fields=["status", "remarks", "decided_at"])
    actor = row.assigned_staff.user
    audit.record(
        "WORKLOAD_REJECTED", actor=actor, leave=leave, remarks=text,
        before={"status": WStatus.PENDING, "date": row.date}, after={"status": WStatus.REJECTED, "handover": True},
    )
    notifications.handover_rejected(leave, row, text, actor)


def _accept(row, leave, remarks, profile, now):
    text = optional_text(remarks, "remarks", MAX_REMARKS, "Remarks")
    if row.date in assignee_clash_dates(profile, [row.date]):
        raise DomainError({
            "form": f"You are on leave on {_fmt(row.date)}, so you can't accept. Reject it and say why."
        })
    row.status, row.remarks, row.decided_at = WStatus.ACCEPTED, text, now
    row.save(update_fields=["status", "remarks", "decided_at"])
    audit.record(
        "WORKLOAD_ACCEPTED", actor=profile.user, leave=leave, remarks=text,
        before={"status": WStatus.PENDING, "date": row.date}, after={"status": WStatus.ACCEPTED},
    )
    notifications.cover_answered(leave, row, True, text, profile.user)
    _advance_if_complete(leave, profile.user)


def _reject(row, leave, remarks, now):
    text = required_text(remarks, "remarks", MAX_REMARKS, "Remarks")
    row.status, row.remarks, row.decided_at = WStatus.REJECTED, text, now
    row.save(update_fields=["status", "remarks", "decided_at"])
    actor = row.assigned_staff.user
    audit.record(
        "WORKLOAD_REJECTED", actor=actor, leave=leave, remarks=text,
        before={"status": WStatus.PENDING, "date": row.date}, after={"status": WStatus.REJECTED},
    )
    # Decision D11: any rejection rejects the leave.
    reject_leave(leave, now, keep=row, actor=actor, reason="a colleague rejected cover")
    notifications.cover_answered(leave, row, False, text, actor)


def close_active_cover(requests, now, actor, reason):
    """Close open cover requests (cancelled, kept as history) and tell each colleague why."""
    rows = list(requests.select_related(
        "assigned_staff__user", "leave_day__leave__applicant__user", "leave_day__leave__leave_type"
    ))
    if not rows:
        return 0
    LeaveWorkload.objects.filter(pk__in=[r.pk for r in rows]).update(status=WStatus.CANCELLED, decided_at=now)
    grouped = {}
    for row in rows:
        leave, dates = grouped.setdefault(row.assigned_staff, (row.leave_day.leave, []))
        dates.append(row.date)
    notifications.cover_closed(grouped, reason, actor)
    return len(rows)


def reject_leave(leave, now, keep=None, actor=None, reason="the leave was rejected"):
    """Close a leave as REJECTED, whoever rejected it (a colleague, the head or the Principal).

    Its dates are free again (days REJECTED, no longer blocking overlap) and every
    open cover request is cancelled but kept as history. ``keep`` is a request that
    must not be touched because the caller has just set it itself.
    """
    before = leave.status
    leave.status, leave.decided_at = Status.REJECTED, now
    leave.save(update_fields=["status", "decided_at", "updated_at"])
    leave.days.update(status=LeaveDay.Status.REJECTED, blocks_overlap=False)
    open_requests = active_workloads().filter(leave_day__leave=leave)
    if keep is not None:
        open_requests = open_requests.exclude(pk=keep.pk)
    close_active_cover(open_requests, now, actor, f"the leave was rejected ({reason})")
    audit.record(
        "LEAVE_REJECTED", actor=actor, leave=leave, remarks=reason,
        before={"status": before}, after={"status": Status.REJECTED},
    )
