"""Editing and deleting a submitted application (spec section 4, decision D50).

* Only the applicant may edit, and only while the leave is WORKLOAD_PENDING (nothing has been
  decided by the head or the Principal yet).
* An edit works out the days again exactly as a new application would, with the same rules
  (active year, no overlap, balance only estimated). Its own days never count as an overlap.
* When the days themselves change (another date, a half day, a new date range), every open cover
  request is closed and kept as history, and the applicant asks colleagues again. A change of reason
  or leave type alone leaves the cover in place. Ticking "no cover needed" closes the cover and sends
  the leave on to review.
* A day the edit drops is deleted. If cover history points at it, it is kept as a retired row
  (cancelled, not counted, outside the leave's dates) so that history is never erased.
* Delete is a soft delete and follows the same rule as cancel (decision D13): nobody has answered a
  cover request yet. The dates become free and the application disappears from every page.
* Nothing here touches the balance: before approval nothing was ever deducted.
"""
import logging

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import StaffProfile
from core import audit
from core.permissions import get_profile, require_role
from core.validation import DomainError, optional_text

from . import notifications
from .applications import APPLICANT_ROLES, _prepare
from .cancellation import no_action_taken
from .models import LeaveApplication, LeaveDay
from .workload import active_workloads, advance_if_complete, close_active_cover, lock_leave

logger = logging.getLogger("vsclms.leave")

Status = LeaveApplication.Status
MAX_REMARKS = 300
NOT_EDITABLE = "This application can no longer be edited, because it has moved past the workload stage."


def can_edit(leave):
    return not leave.is_deleted and leave.status == Status.WORKLOAD_PENDING


def can_delete(leave):
    return no_action_taken(leave)


def edit_values(leave):
    """The form values that describe the leave as it stands (including half days)."""
    values = {
        "leave_type": str(leave.leave_type_id),
        "start_date": leave.start_date.isoformat(),
        "end_date": leave.end_date.isoformat(),
        "reason": leave.reason,
        "requires_workload": "on" if leave.requires_workload else "",
    }
    for day in leave.live_days().filter(is_counted=True).exclude(day_part=LeaveDay.DayPart.FULL):
        values[f"part_{day.date.isoformat()}"] = day.day_part
    return values


def _check_editable(leave):
    if leave.is_deleted:
        raise DomainError({"form": "This application is no longer available."})
    if not can_edit(leave):
        raise DomainError({"form": NOT_EDITABLE})


def build_edit_preview(*, user, application, data):
    """The day-by-day preview of an edit. Writes nothing."""
    require_role(user, *APPLICANT_ROLES)
    profile = get_profile(user)
    leave = LeaveApplication.objects.get(pk=application.pk)
    if leave.applicant_id != profile.pk:
        raise PermissionDenied
    _check_editable(leave)
    return _prepare(profile, data, exclude_leave=leave)


def _schedule(days):
    return {(d.date, d.day_part, d.is_counted) for d in days}


def _retire(day):
    """Keep a dropped day only as history: cover requests still point at it."""
    day.status = LeaveDay.Status.CANCELLED
    day.is_counted = False
    day.workload_required = False
    day.blocks_overlap = False
    day.is_lwp = False
    day.paid_deducted = 0


DAY_FIELDS = [
    "day_part", "fraction", "is_working_day", "is_sunday", "is_holiday", "holiday", "is_counted",
    "workload_required", "is_lwp", "status", "paid_deducted", "blocks_overlap",
]


def edit_application(*, application, data, actor):
    """Save an edit. Returns a dict: ``leave``, ``cover_closed``, ``moved_on``, ``added``, ``removed``."""
    require_role(actor, *APPLICANT_ROLES)
    profile = get_profile(actor)
    try:
        with transaction.atomic():
            # The same per-person lock as submitting, so two requests cannot race on one person's dates.
            StaffProfile.objects.select_for_update().get(pk=profile.pk)
            leave = lock_leave(application.pk)
            if leave.applicant_id != profile.pk:
                raise PermissionDenied
            _check_editable(leave)
            preview = _prepare(profile, data, exclude_leave=leave)

            old_days = {d.date: d for d in leave.days.select_for_update()}
            live_old = {d: day for d, day in old_days.items() if leave.start_date <= d <= leave.end_date}
            new_by_date = {row.plan.date: row for row in preview.rows}
            old_schedule = _schedule(live_old.values())
            new_schedule = {(r.plan.date, r.plan.day_part, r.plan.is_counted) for r in preview.rows}
            schedule_changed = old_schedule != new_schedule
            cover_dropped = leave.requires_workload and not preview.requires_workload

            unchanged = (
                leave.leave_type_id == preview.leave_type.pk and leave.start_date == preview.start
                and leave.end_date == preview.end and leave.reason == preview.reason
                and leave.requires_workload == preview.requires_workload
                and leave.academic_year_id == preview.year.pk and not schedule_changed
            )
            if unchanged:
                raise DomainError({"form": "You haven't changed anything."})

            before = {
                "status": leave.status, "leave_type": leave.leave_type.code, "start_date": leave.start_date,
                "end_date": leave.end_date, "reason": leave.reason, "requires_workload": leave.requires_workload,
                "counted": leave.total_days_counted,
            }
            now = timezone.now()
            cover_closed = 0
            if schedule_changed or cover_dropped:
                cover_closed = close_active_cover(
                    active_workloads().filter(leave_day__leave=leave), now, actor, "the applicant changed the leave"
                )

            # Days that are gone: deleted, or retired when cover history points at them.
            removed, drop_ids = [], []
            for d, day in live_old.items():
                if d in new_by_date:
                    continue
                removed.append(d)
                if day.workloads.exists():
                    _retire(day)
                    day.save(update_fields=DAY_FIELDS)
                else:
                    drop_ids.append(day.pk)
            if drop_ids:
                LeaveDay.objects.filter(pk__in=drop_ids).delete()

            # Days that stay (or come back): updated in place. New dates: created.
            to_update, to_create = [], []
            for d, row in new_by_date.items():
                fields = dict(
                    day_part=row.plan.day_part, fraction=row.plan.fraction, is_working_day=row.plan.is_working_day,
                    is_sunday=row.plan.is_sunday, is_holiday=row.plan.is_holiday, holiday=row.holiday,
                    is_counted=row.plan.is_counted,
                    workload_required=preview.requires_workload and row.plan.is_counted,
                    is_lwp=row.plan.is_lwp, status=LeaveDay.Status.PENDING, paid_deducted=0, blocks_overlap=True,
                )
                if d in old_days:
                    day = old_days[d]
                    for name, value in fields.items():
                        setattr(day, name, value)
                    to_update.append(day)
                else:
                    to_create.append(LeaveDay(leave=leave, staff=profile, date=d, **fields))
            if to_update:
                LeaveDay.objects.bulk_update(to_update, DAY_FIELDS)
            if to_create:
                LeaveDay.objects.bulk_create(to_create)
            added = sorted(d for d in new_by_date if d not in live_old)

            summary = preview.summary
            leave.academic_year, leave.leave_type = preview.year, preview.leave_type
            leave.start_date, leave.end_date, leave.reason = preview.start, preview.end, preview.reason
            leave.requires_workload, leave.status = preview.requires_workload, preview.status
            leave.balance_before = preview.available
            leave.total_days_counted, leave.total_days_paid = summary["counted"], summary["paid"]
            leave.total_days_lwp = summary["lwp"]
            leave.save(update_fields=[
                "academic_year", "leave_type", "start_date", "end_date", "reason", "requires_workload", "status",
                "balance_before", "total_days_counted", "total_days_paid", "total_days_lwp", "updated_at",
            ])
            audit.record(
                "LEAVE_UPDATED", actor=actor, leave=leave, remarks="Application edited", before=before,
                after={
                    "status": leave.status, "leave_type": preview.leave_type.code, "start_date": preview.start,
                    "end_date": preview.end, "reason": preview.reason,
                    "requires_workload": preview.requires_workload, "counted": summary["counted"],
                },
            )
            audit.record(
                "LEAVE_DAY_UPDATED", actor=actor, leave=leave,
                before={"dates": sorted(live_old)},
                after={"added": added, "removed": sorted(removed), "kept": len(set(live_old) & set(new_by_date)),
                       "cover_closed": cover_closed},
            )
            if leave.requires_workload and leave.status == Status.WORKLOAD_PENDING:
                moved_on = advance_if_complete(leave, actor=actor)  # no lecture left to cover
            else:
                moved_on = leave.status != Status.WORKLOAD_PENDING
                if moved_on:
                    notifications.review_needed(leave, actor=actor)
    except IntegrityError:
        raise DomainError({
            "form": "Another application for these dates was just saved. Check My leaves, then try again."
        }) from None
    return {"leave": leave, "cover_closed": cover_closed, "moved_on": moved_on, "added": added, "removed": sorted(removed)}


def delete_application(*, application, remarks, actor):
    """Soft-delete the applicant's own leave while nobody has acted on it. Returns the leave."""
    require_role(actor, *APPLICANT_ROLES)
    profile = get_profile(actor)
    with transaction.atomic():
        leave = lock_leave(application.pk)
        if leave.applicant_id != profile.pk:
            raise PermissionDenied
        if leave.is_deleted:
            raise DomainError({"form": "This application is no longer available."})
        text = optional_text(remarks, "remarks", MAX_REMARKS, "Reason")
        if not no_action_taken(leave):
            raise DomainError({
                "form": (
                    "This leave can no longer be deleted, because it has moved on or a colleague "
                    "has already answered a cover request."
                )
            })
        now = timezone.now()
        leave.is_deleted, leave.deleted_at, leave.deleted_by = True, now, actor
        leave.save(update_fields=["is_deleted", "deleted_at", "deleted_by", "updated_at"])
        leave.days.update(status=LeaveDay.Status.CANCELLED, blocks_overlap=False)
        close_active_cover(
            active_workloads().filter(leave_day__leave=leave), now, actor, "the applicant deleted the leave"
        )
        audit.record(
            "LEAVE_DELETED", actor=actor, leave=leave, remarks=text,
            before={"status": leave.status}, after={"deleted": True},
        )
    return leave
