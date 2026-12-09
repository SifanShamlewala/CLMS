"""Transfer requests: a covering colleague asks to hand an accepted duty to someone else
(changes request 4B and 4C, decisions D67, D72, D73).

How it works:
* Only the colleague who ACCEPTED the cover can ask, and only for a lecture (or date) that is today or
  later, on a leave that is still alive (being arranged, under review, or approved). They name another
  colleague from the applicant's own department who is free at that time, and give a reason.
* The cover row stays ACCEPTED, and is frozen, while the request waits: it can't be rejected, withdrawn
  or handed over directly (see ``workload.lock_message`` and ``transfer._check_rows``).
* The applicant's head of department, the Principal or the administrator decides. Nobody decides a
  request on their own leave (so the Principal decides for a head's own leave) or a request they made.
  Rejecting needs remarks; the row simply becomes changeable again.
* Approving runs the normal move (``transfer.move_row``): the old row becomes TRANSFERRED, a new PENDING
  row is linked to it, and the new colleague has to accept. If the leave was under review, it goes back to
  the workload stage until the new colleague accepts, because review may only go on when all cover is
  accepted. Everything is re-checked inside the transaction and audited.
* The covering colleague can take a pending request back. A request whose cover is closed meanwhile
  (the day was reversed, the leave was rejected) is cancelled by the system.
"""
import logging

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import StaffProfile
from core import audit
from core.lookup import parse_object
from core.permissions import get_profile, is_administrator, require_role
from core.validation import (
    CONFLICT_MESSAGE, DomainError, optional_text, parse_choice, required_text, validate,
)

from . import notifications, timetable, transfer, workload
from .models import LeaveApplication, LeaveDay, LeaveWorkload, WorkloadTransferRequest

logger = logging.getLogger("vsclms.leave")

Status = LeaveApplication.Status
WStatus = LeaveWorkload.Status
RStatus = WorkloadTransferRequest.Status
Role = StaffProfile.Role
APPROVE, REJECT = "approve", "reject"
MAX_TEXT = 300
REVIEW_STATUSES = (Status.HOD_PENDING, Status.PRINCIPAL_PENDING)


# ------------------------------------------------------------------ who may do what
def may_decide(user, leave, request=None):
    """The applicant's head, the Principal or the administrator; never on one's own leave or request."""
    if request is not None and request.requested_by_id == user.pk:
        return False
    if leave.is_deleted:
        return False
    if is_administrator(user):
        return True
    profile = get_profile(user)
    if profile is None or not profile.is_active or not user.is_active or profile.pk == leave.applicant_id:
        return False
    if profile.role == Role.PRINCIPAL:
        return True
    return profile.role == Role.HOD and leave.applicant.department.hod_id == profile.pk


def requests_for(user):
    """Every request this person may see in the queue (decided or not), newest first."""
    rows = WorkloadTransferRequest.objects.select_related(
        "workload__leave_day__leave__applicant__user", "workload__leave_day__leave__applicant__department",
        "workload__leave_day__leave__leave_type", "workload__assigned_staff__user",
        "proposed_assignee__user", "requested_by", "decided_by",
    )
    if is_administrator(user):
        return rows
    profile = get_profile(user)
    if profile is None or not profile.is_active or not user.is_active:
        return rows.none()
    own = "workload__leave_day__leave__applicant"
    if profile.role == Role.PRINCIPAL:
        return rows.exclude(**{own: profile})
    if profile.role == Role.HOD:
        return rows.filter(**{f"{own}__department__hod": profile}).exclude(**{own: profile})
    return rows.none()


# ------------------------------------------------------------------------ checks
def _check_requestable(row, leave, *, ignore_pending=False):
    if leave.is_deleted or leave.status not in workload.HANDOVER_STATUSES:
        raise DomainError({"form": "Cover can only be transferred on a leave that is still open or approved."})
    if row.is_deleted or row.status != WStatus.ACCEPTED:
        raise DomainError({"form": "Only cover that has been accepted can be transferred."})
    if row.date < transfer.today():
        raise DomainError({"form": f"{row.date:%a %d %b} has already passed, so it can't be transferred."})
    day = row.leave_day
    if not day.is_counted or day.status not in (LeaveDay.Status.PENDING, LeaveDay.Status.APPROVED):
        raise DomainError({"form": f"{row.date:%a %d %b} is no longer part of the leave."})
    if not ignore_pending and workload.has_pending_transfer(row):
        raise DomainError({"form": "A transfer request is already waiting for this cover."})


def _check_assignee(row, leave, assignee):
    """The proposed colleague: active, from the applicant's department, and free at that time."""
    if (
        not assignee.is_active or not assignee.user.is_active
        or assignee.department_id != leave.applicant.department_id
        or assignee.pk in (leave.applicant_id, row.assigned_staff_id)
    ):
        raise DomainError({"assignee": "Choose a colleague from the applicant's own department."})
    slot = timetable.Slot(row.leave_day, row.lecture)
    reason = timetable.Availability([assignee], [row.date]).reason(assignee, slot)
    if reason:
        raise DomainError({"assignee": f"{workload.person_name(assignee)} {reason}."})


def can_request(row, leave, profile):
    """For the inbox: may this colleague ask to transfer this row right now?"""
    try:
        if row.assigned_staff_id != profile.pk:
            return False
        _check_requestable(row, leave)
    except DomainError:
        return False
    return True


def assignee_options(row, leave):
    """Dropdown choices ``[(pk, name, reason or None)]`` for a request on this row."""
    candidates = [
        p for p in timetable.colleagues_of(leave.applicant) if p.pk != row.assigned_staff_id
    ]
    free = timetable.Availability(candidates, [row.date])
    slot = timetable.Slot(row.leave_day, row.lecture)
    return [(p.pk, workload.person_name(p), free.reason(p, slot)) for p in candidates]


# ---------------------------------------------------------------------- requesting
def request_transfer(*, workload_row, data, actor):
    """The covering colleague asks to hand an accepted duty to ``data["assignee"]``. Returns the request."""
    require_role(actor, Role.STAFF, Role.HOD, Role.PRINCIPAL)
    profile = get_profile(actor)
    try:
        with transaction.atomic():
            leave_id = LeaveWorkload.objects.select_related("leave_day").get(pk=workload_row.pk).leave_day.leave_id
            leave = workload.lock_leave(leave_id)
            row = (
                LeaveWorkload.objects.select_for_update()
                .select_related("leave_day", "lecture", "assigned_staff__user").get(pk=workload_row.pk)
            )
            if row.assigned_staff_id != profile.pk:
                raise PermissionDenied  # only the colleague who accepted the cover can hand it on
            cleaned = validate({
                "assignee": lambda: parse_object(
                    StaffProfile.objects.filter(is_active=True, user__is_active=True).select_related("user", "department"),
                    data.get("assignee"), "assignee", "colleague",
                ),
                "reason": lambda: required_text(data.get("reason"), "reason", MAX_TEXT, "Reason"),
            })
            _check_requestable(row, leave)
            assignee = cleaned["assignee"]
            _check_assignee(row, leave, assignee)
            request = WorkloadTransferRequest.objects.create(
                workload=row, requested_by=actor, proposed_assignee=assignee, reason=cleaned["reason"],
            )
            audit.record(
                "WORKLOAD_TRANSFER_REQUESTED", actor=actor, leave=leave, remarks=cleaned["reason"],
                after={
                    "request": request.pk, "workload": row.pk, "date": row.date, "lecture": row.slot_text,
                    "from": workload.person_name(profile), "to": workload.person_name(assignee),
                },
            )
            notifications.transfer_requested(leave, request, actor)
    except IntegrityError:  # two requests for the same cover at the same moment
        raise DomainError({"form": CONFLICT_MESSAGE}) from None
    return request


# ----------------------------------------------------------------------- deciding
def decide_transfer(*, transfer_request, decision, remarks, actor):
    """Approve or reject a pending request. Returns the (updated) request."""
    with transaction.atomic():
        first = WorkloadTransferRequest.objects.select_related("workload__leave_day").get(pk=transfer_request.pk)
        leave = workload.lock_leave(first.workload.leave_day.leave_id)
        request = (
            WorkloadTransferRequest.objects.select_for_update()
            .select_related("proposed_assignee__user", "proposed_assignee__department", "requested_by").get(pk=first.pk)
        )
        row = (
            LeaveWorkload.objects.select_for_update()
            .select_related("leave_day", "lecture", "assigned_staff__user").get(pk=request.workload_id)
        )
        if not may_decide(actor, leave, request):
            raise PermissionDenied
        cleaned = validate({
            "decision": lambda: parse_choice(decision, "decision", (APPROVE, REJECT), "answer"),
        })
        if request.status != RStatus.PENDING:
            raise DomainError({"form": "This request was already decided or taken back."})
        now = timezone.now()
        if cleaned["decision"] == REJECT:
            text = required_text(remarks, "remarks", MAX_TEXT, "Remarks")
            _finish(request, RStatus.REJECTED, actor, text, now)
            audit.record(
                "WORKLOAD_TRANSFER_REJECTED", actor=actor, leave=leave, remarks=text,
                before={"request": request.pk, "status": RStatus.PENDING},
                after={"status": RStatus.REJECTED, "date": row.date},
            )
            notifications.transfer_decided(leave, request, False, text, actor)
            return request
        text = optional_text(remarks, "remarks", MAX_TEXT, "Remarks")
        _check_requestable(row, leave, ignore_pending=True)
        _check_assignee(row, leave, request.proposed_assignee)
        try:
            new = transfer.move_row(row, leave, request.proposed_assignee, actor, request.reason)
        except IntegrityError:
            raise DomainError({"form": CONFLICT_MESSAGE}) from None
        _finish(request, RStatus.APPROVED, actor, text, now)
        audit.record(
            "WORKLOAD_TRANSFER_APPROVED", actor=actor, leave=leave, remarks=text,
            before={"request": request.pk, "status": RStatus.PENDING},
            after={"status": RStatus.APPROVED, "date": row.date, "new_workload": new.pk,
                   "assignee": workload.person_name(request.proposed_assignee)},
        )
        if leave.status in REVIEW_STATUSES:
            workload._back_to_workload_stage(leave, actor, "A transfer was approved; the new colleague must accept")
        notifications.transfer_decided(leave, request, True, text, actor)
        notifications.cover_transferred(
            leave, [(row, new)], request.proposed_assignee, request.reason, actor, tell_previous=False,
        )
    return request


def _finish(request, status, actor, remarks, now):
    request.status, request.decided_by, request.decided_at = status, actor, now
    request.decision_remarks = remarks
    request.save(update_fields=["status", "decided_by", "decided_at", "decision_remarks"])


# ---------------------------------------------------------------------- taking back
def cancel_transfer_request(*, transfer_request, actor):
    """The colleague who asked takes a pending request back."""
    require_role(actor, Role.STAFF, Role.HOD, Role.PRINCIPAL)
    with transaction.atomic():
        first = WorkloadTransferRequest.objects.select_related("workload__leave_day").get(pk=transfer_request.pk)
        leave = workload.lock_leave(first.workload.leave_day.leave_id)
        request = WorkloadTransferRequest.objects.select_for_update().get(pk=first.pk)
        if request.requested_by_id != actor.pk:
            raise PermissionDenied
        if request.status != RStatus.PENDING:
            raise DomainError({"form": "This request was already decided or taken back."})
        _finish(request, RStatus.CANCELLED, actor, "Taken back by the colleague who asked", timezone.now())
        audit.record(
            "WORKLOAD_TRANSFER_CANCELLED", actor=actor, leave=leave,
            before={"request": request.pk, "status": RStatus.PENDING}, after={"status": RStatus.CANCELLED},
        )
    return request
