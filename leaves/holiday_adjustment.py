"""What happens to existing leave when a holiday is added afterwards (decision G7).

* Pending applications (not yet approved) are recalculated: the day stops counting, its cover
  requests are closed, the paid / unpaid split is worked out again, and an application that
  was only waiting on that day's cover can move on. An application left with no counted day
  at all is cancelled, because it no longer asks for any working day.
* Approved days are only flagged (they point at the holiday). The balance is never changed
  automatically after approval; the Principal can reverse the day if that is right.
* Every affected application gets a HOLIDAY_ADJUSTED row in its approval log.
Everything runs in the caller's transaction, so adding the holiday and adjusting leave stand
or fall together. A holiday that is later removed, or moved off a date, does not undo this.
"""
import logging
from decimal import Decimal

from django.utils import timezone

from core import audit

from .day_engine import DayPlan, allocate_leave, summarize
from .models import LeaveApplication, LeaveApprovalLog, LeaveDay, LeaveWorkload, StaffLeaveBalance
from . import notifications
from .workload import active_workloads, advance_if_complete, close_active_cover, lock_leave

logger = logging.getLogger("vsclms.leave")

Status = LeaveApplication.Status
PRE_APPROVAL = (Status.WORKLOAD_PENDING, Status.HOD_PENDING, Status.PRINCIPAL_PENDING)


def adjust_for_holiday(holiday, actor):
    """Adjust every live leave day on the holiday's date. Returns counts for the message."""
    summary = {"recalculated": 0, "flagged": 0, "cancelled": 0}
    leave_ids = sorted(set(
        LeaveDay.objects.filter(
            date=holiday.date, is_counted=True, blocks_overlap=True,
            status__in=[LeaveDay.Status.PENDING, LeaveDay.Status.APPROVED],
        ).values_list("leave_id", flat=True)
    ))
    now = timezone.now()
    for leave_id in leave_ids:
        leave = lock_leave(leave_id)
        day = leave.days.select_for_update().get(date=holiday.date)
        if not (day.is_counted and day.blocks_overlap):
            continue  # changed while we waited for the lock
        status_before = leave.status
        if leave.status in PRE_APPROVAL and day.status == LeaveDay.Status.PENDING:
            outcome = _recalculate(leave, day, holiday, now, actor)
            summary["cancelled" if outcome == "cancelled" else "recalculated"] += 1
            note = _recalculated_note(holiday, outcome)
        elif leave.status == Status.APPROVED and day.status == LeaveDay.Status.APPROVED:
            day.holiday = holiday
            day.save(update_fields=["holiday"])
            summary["flagged"] += 1
            outcome = "flagged"
            note = (
                f"{holiday.name} was added on {holiday.date:%d %b %Y}, after approval. "
                "The balance was not changed automatically."
            )
        else:
            continue
        audit.record(
            "HOLIDAY_ADJUSTED", actor=actor, leave=leave, target=f"Holiday: {holiday.name}", remarks=note,
            before={"date": day.date, "status": status_before},
            after={"outcome": outcome, "status": leave.status, "balance_changed": False},
        )
        notifications.holiday_adjusted(leave, holiday, outcome, actor)
    return summary


def _recalculate(leave, day, holiday, now, actor):
    """Turn the day into a holiday row exactly as a new application would have it."""
    day.is_holiday, day.holiday = True, holiday
    day.is_counted = False
    day.workload_required = False
    day.is_lwp, day.paid_deducted = False, Decimal("0")
    day.day_part, day.fraction = LeaveDay.DayPart.FULL, Decimal("1.0")
    day.save(update_fields=[
        "is_holiday", "holiday", "is_counted", "workload_required", "is_lwp", "paid_deducted",
        "day_part", "fraction",
    ])
    close_active_cover(active_workloads().filter(leave_day=day), now, actor, "a holiday was added on that date")
    if not leave.days.filter(is_counted=True).exists():
        leave.status, leave.decided_at = Status.CANCELLED, now
        leave.total_days_counted = leave.total_days_paid = leave.total_days_lwp = Decimal("0")
        leave.save(update_fields=["status", "decided_at", "total_days_counted", "total_days_paid", "total_days_lwp", "updated_at"])
        leave.days.update(status=LeaveDay.Status.CANCELLED, blocks_overlap=False)
        close_active_cover(
            active_workloads().filter(leave_day__leave=leave), now, actor, "the leave has no working day left"
        )
        return "cancelled"
    _reallocate(leave)
    return "moved_on" if advance_if_complete(leave, actor) else "recalculated"


def _reallocate(leave):
    """Work the paid / unpaid split out again from what the applicant has left today."""
    balance = StaffLeaveBalance.objects.filter(
        staff=leave.applicant, leave_type=leave.leave_type, academic_year=leave.academic_year
    ).first()
    available = balance.remaining if balance else Decimal("0")
    days = list(leave.days.order_by("date"))
    plans = [
        DayPlan(
            date=d.date, day_part=d.day_part, fraction=d.fraction, is_sunday=d.is_sunday,
            is_holiday=d.is_holiday, is_working_day=d.is_working_day, is_counted=d.is_counted,
        )
        for d in days
    ]
    allocate_leave(plans, available)
    unpaid = {p.date for p in plans if p.is_counted and p.is_lwp}
    for day in days:
        day.is_lwp = day.is_counted and day.date in unpaid
    LeaveDay.objects.bulk_update(days, ["is_lwp"])
    totals = summarize(plans)
    leave.total_days_counted, leave.total_days_paid, leave.total_days_lwp = totals["counted"], totals["paid"], totals["lwp"]
    leave.save(update_fields=["total_days_counted", "total_days_paid", "total_days_lwp", "updated_at"])


def _recalculated_note(holiday, outcome):
    base = f"{holiday.name} was added on {holiday.date:%d %b %Y}, so that day no longer counts."
    if outcome == "cancelled":
        return base + " No working day was left, so the application was cancelled."
    if outcome == "moved_on":
        return base + " All remaining cover was in place, so the application moved on."
    return base
