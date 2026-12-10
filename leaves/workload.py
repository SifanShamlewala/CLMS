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

Changes request 4 (see ``timetable.py``): when the applicant has a timetable, cover is arranged per
lecture from one table, and "every date has a colleague" becomes "every lecture has exactly one
colleague". Accepted cover can never be rejected or withdrawn, and cover on an approved leave is
locked; both are enforced here, in the services, whatever the screen shows (``is_locked``). The only
ways to change accepted cover are a transfer (see ``transfer.py`` and ``transfer_requests.py``) and
the Principal reversing the day itself (decision D72).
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

from .models import LeaveApplication, LeaveDay, LeaveWorkload, WorkloadTransferRequest
from . import notifications, timetable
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


def slot_statuses(leave):
    """``([(slot, [statuses of its live cover rows])], by_lecture)`` for a leave (see timetable.py)."""
    slots, by_lecture = timetable.required_slots(leave)
    by_key = defaultdict(list)
    rows = active_workloads().filter(leave_day_id__in={s.day.pk for s in slots})
    for day_id, lecture_id, status in rows.values_list("leave_day_id", "lecture_id", "status"):
        by_key[(day_id, lecture_id)].append(status)
    return [
        (slot, by_key.get((slot.day.pk, slot.lecture.pk if slot.lecture else None), [])) for slot in slots
    ], by_lecture


def _covered(statuses):
    return bool(statuses) and all(s == WStatus.ACCEPTED for s in statuses)


def workload_complete(leave):
    """Decision D11, per lecture: every lecture that needs cover has a live assignment, all accepted.

    A person with a timetable who has no lecture on any leave date has nothing to cover, so the stage
    is complete. Without a timetable the rule is the original one, per date.
    """
    states, by_lecture = slot_statuses(leave)
    if not states:
        # Nothing to prove cover for. Only a real timetable with no lecture on those dates counts as
        # "nothing to cover"; never advance on missing evidence.
        return by_lecture and leave.live_days().filter(workload_required=True, is_counted=True).exists()
    return all(_covered(statuses) for _, statuses in states)


def cover_summary(leave):
    """(slots needing cover, slots fully covered and accepted) for the detail page."""
    states, _ = slot_statuses(leave)
    return len(states), sum(1 for _, statuses in states if _covered(statuses))


# --------------------------------------------------------------------- the lock
ACCEPTED_LOCK = (
    "You have already answered this request. Accepted cover can't be rejected or cancelled; "
    "ask for a transfer instead."
)
APPROVED_LOCK = "This leave is approved, so its cover is locked. Cover can only change through a transfer."
TRANSFER_LOCK = "A transfer request is waiting for this cover, so it can't be changed until it is decided."


def has_pending_transfer(row):
    return WorkloadTransferRequest.objects.filter(workload=row, status=WorkloadTransferRequest.Status.PENDING).exists()


def lock_message(row, leave):
    """Why live cover can't be withdrawn, rejected or re-assigned, or None when it still can.

    The one rule behind every write path (changes request 4B and 4C): accepted cover is locked, cover on
    an approved leave is locked, and cover with a transfer request waiting is frozen.
    """
    if row.is_deleted or row.status not in ACTIVE:
        return None
    if row.status == WStatus.ACCEPTED:
        return ACCEPTED_LOCK
    if leave.status == Status.APPROVED and not leave.is_deleted:
        return APPROVED_LOCK
    if has_pending_transfer(row):
        return TRANSFER_LOCK
    return None


def is_locked(row, leave=None):
    return lock_message(row, leave or row.leave_day.leave) is not None


def lock_leave(leave_id):
    return LeaveApplication.objects.select_for_update().select_related("applicant__user").get(pk=leave_id)


def _advance_if_complete(leave, actor=None):
    """Move the leave on to its review stage when the completion rule is met."""
    if leave.status != Status.WORKLOAD_PENDING or not workload_complete(leave):
        return False
    leave.status = stage_after_workload(leave.applicant.role, PolicyConfig.get())
    leave.save(update_fields=["status", "updated_at"])
    audit.record(
        "LEAVE_UPDATED", actor=actor, leave=leave,
        remarks="All cover is in place" if timetable.required_slots(leave)[0] else "No lecture needs cover",
        before={"status": Status.WORKLOAD_PENDING}, after={"status": leave.status},
    )
    notifications.review_needed(leave, actor=actor)
    if timetable.required_slots(leave)[0]:
        notifications.cover_completed(leave, actor)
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
            if timetable.required_slots(leave)[1]:
                raise DomainError({"form": "Choose colleagues for each lecture in the table instead."})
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


def assign_cover(*, application, data, actor):
    """Save the cover table: one colleague for each chosen lecture. All chosen rows are saved, or none.

    ``data`` holds one ``cover_<day id>_<lecture id>`` value per lecture (the colleague's id; blank means
    "not chosen yet"). Colleagues must be from the applicant's own department and free at that time;
    the checks are the same ones the dropdown shows (``timetable.Availability``). Returns the leave.
    """
    require_role(actor, *ANY_ROLE)
    profile = get_profile(actor)
    try:
        with transaction.atomic():
            leave = lock_leave(application.pk)
            if leave.applicant_id != profile.pk:
                raise PermissionDenied  # only the applicant arranges cover
            _check_open(leave)
            slots, by_lecture = timetable.required_slots(leave)
            if not by_lecture:
                raise DomainError({"form": "This leave has no lectures; use the cover form for whole days."})
            by_key = {slot.key: slot for slot in slots}
            posted = {k: (data.get(k) or "").strip() for k in list(data.keys()) if k.startswith("cover_")}
            unknown = [k for k in posted if k[len("cover_"):] not in by_key]
            if unknown:
                raise DomainError({"form": "Choose colleagues only for the lectures in the table."})
            picks = [(by_key[k[len("cover_"):]], v) for k, v in posted.items() if v]
            if not picks:
                raise DomainError({"form": "Choose a colleague for at least one lecture."})
            colleagues = {p.pk: p for p in timetable.colleagues_of(profile)}
            free = timetable.Availability(colleagues.values(), {slot.date for slot, _ in picks})
            errors, chosen = {}, []
            for slot, value in picks:
                field = f"cover_{slot.key}"
                person = colleagues.get(int(value)) if value.isdigit() else None
                if timetable.active_cover(slot).exists():
                    errors[field] = "This lecture already has a colleague."
                elif person is None:
                    errors[field] = "Choose a colleague from your own department."
                elif (reason := free.reason(person, slot)):
                    errors[field] = f"{person_name(person)} {reason}."
                else:
                    chosen.append((slot, person))
            if errors:
                raise DomainError(errors)
            LeaveWorkload.objects.bulk_create([
                LeaveWorkload(
                    leave_day=slot.day, assigned_staff=person, date=slot.date, status=WStatus.PENDING,
                    assigned_by=actor, lecture=slot.lecture, lecture_label=slot.lecture.label,
                    start_time=slot.start, end_time=slot.end,
                )
                for slot, person in chosen
            ])
            grouped = {}
            for slot, person in chosen:
                grouped.setdefault(person, []).append(slot)
            for person, person_slots in grouped.items():
                audit.record(
                    "WORKLOAD_ASSIGNED", actor=actor, leave=leave,
                    after={
                        "assignee": person_name(person), "dates": sorted({s.date for s in person_slots}),
                        "lectures": [f"{s.date:%Y-%m-%d} {s.text}" for s in person_slots],
                    },
                )
                notifications.cover_requested(
                    leave, person, [s.date for s in person_slots], actor,
                    detail="; ".join(f"{_fmt(s.date)} {s.text}" for s in person_slots[:6]),
                )
    except IntegrityError:  # another request took the same lecture at the same moment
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
        if row.is_deleted:
            raise DomainError({"form": "Only a request that hasn't been answered yet can be withdrawn."})
        locked = lock_message(row, leave)
        if locked:
            if row.status == WStatus.ACCEPTED:
                locked = "Only a request that hasn't been answered yet can be withdrawn. " + locked
            raise DomainError({"form": locked})
        _check_open(leave)
        if row.status != WStatus.PENDING:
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
        if row.status == WStatus.ACCEPTED and not row.is_deleted:
            raise DomainError({"form": ACCEPTED_LOCK})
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


HANDOVER_STATUSES = (Status.WORKLOAD_PENDING, Status.HOD_PENDING, Status.PRINCIPAL_PENDING, Status.APPROVED)


def is_handover(row, leave):
    """A request made by handing cover over (decision D60), on an approved leave or, since the
    transfer requests of changes request 4B, on one that is still being arranged or reviewed."""
    return row.transferred_from_id is not None and not leave.is_deleted and leave.status in HANDOVER_STATUSES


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
    if leave.status in (Status.HOD_PENDING, Status.PRINCIPAL_PENDING):
        # Cover is no longer complete, so the leave goes back to the workload stage until it is.
        _back_to_workload_stage(leave, actor, "A handed-over lecture was turned down")
    notifications.handover_rejected(leave, row, text, actor)


def _back_to_workload_stage(leave, actor, why):
    """Review may only start (or go on) when all cover is arranged and accepted (changes request 4A)."""
    before = leave.status
    leave.status = Status.WORKLOAD_PENDING
    leave.save(update_fields=["status", "updated_at"])
    audit.record(
        "LEAVE_UPDATED", actor=actor, leave=leave, remarks=why,
        before={"status": before}, after={"status": leave.status},
    )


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
    # A transfer request for cover that no longer exists has nothing left to decide.
    WorkloadTransferRequest.objects.filter(
        workload_id__in=[r.pk for r in rows], status=WorkloadTransferRequest.Status.PENDING
    ).update(
        status=WorkloadTransferRequest.Status.CANCELLED, decided_at=now,
        decision_remarks="The cover was closed before this was decided.",
    )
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
