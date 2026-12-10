"""Reversing single days of an approved leave (spec 8.4, decisions D14 and D38 to D40).

* Only the Principal reverses, and only counted days of an APPROVED leave that are still
  in the future: strictly after today, or today as well when the policy allows it (D14).
* Each reversed day is marked REVERSED and frees its date. If it was paid, exactly that paid
  fraction goes back to the balance, with one RESTORE row in the ledger. Leave without pay is
  never restored. The database allows one RESTORE per day, so a retry cannot restore twice.
* Cover requests for the day are retired, not erased.
* Several days are reversed together or not at all, with one reason, and the leave itself
  stays APPROVED. Lock order is the same as for approval: leave row, then balance row.
"""
import logging
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from academics.models import PolicyConfig
from accounts.models import StaffProfile
from core import audit
from core.permissions import require_role
from core.validation import DomainError, required_text, validate

from .models import BalanceTransaction, LeaveApplication, LeaveApprovalLog, LeaveDay, LeaveWorkload, StaffLeaveBalance
from . import notifications
from .workload import active_workloads, close_active_cover, lock_leave

logger = logging.getLogger("vsclms.leave")

Status = LeaveApplication.Status
Role = StaffProfile.Role
ZERO = Decimal("0")
MAX_REMARKS = 300


def today():
    """One place to ask what day it is, so tests can move the date."""
    return timezone.localdate()


def is_reversible_date(day, policy):
    """Decision D14: strictly after today, or today too when the policy says so."""
    now = today()
    return day > now or (policy.reversal_includes_today and day == now)


def reversible_days(leave):
    """The counted, approved days of this leave that may still be reversed."""
    if leave.is_deleted or leave.status != Status.APPROVED:
        return []
    policy = PolicyConfig.get()
    days = leave.days.filter(status=LeaveDay.Status.APPROVED, is_counted=True).order_by("date")
    return [d for d in days if is_reversible_date(d.date, policy)]


def reverse_days(*, application, data, actor):
    """Reverse the chosen days. ``data`` has ``days`` (LeaveDay ids) and ``remarks`` (the reason)."""
    require_role(actor, Role.PRINCIPAL)
    now = timezone.now()
    with transaction.atomic():
        leave = lock_leave(application.pk)
        if leave.is_deleted or leave.status != Status.APPROVED:
            raise DomainError({"form": "Days can only be reversed on an approved leave."})
        balance = (
            StaffLeaveBalance.objects.select_for_update()
            .filter(staff=leave.applicant, leave_type=leave.leave_type, academic_year=leave.academic_year)
            .first()
        )
        cleaned = validate({
            "days": lambda: _parse_ids(_getlist(data, "days")),
            "remarks": lambda: required_text(data.get("remarks"), "remarks", MAX_REMARKS, "Reason"),
        })
        days = _load_days(leave, cleaned["days"])
        restored, ledger = _restore(days, balance, leave, actor)
        for day in days:
            day.status = LeaveDay.Status.REVERSED
            day.blocks_overlap = False  # the date is free for another application
            day.reversed_at, day.reversed_by, day.reverse_reason = now, actor, cleaned["remarks"]
        LeaveDay.objects.bulk_update(days, ["status", "blocks_overlap", "reversed_at", "reversed_by", "reverse_reason"])
        if ledger:
            balance.used -= restored
            balance.save(update_fields=["used", "updated_at"])
            BalanceTransaction.objects.bulk_create(ledger)
        # Cover for those dates is no longer needed; keep the requests as history.
        close_active_cover(
            active_workloads().filter(leave_day__in=days), now, actor, "the day was reversed"
        )
        audit.record(
            "LEAVE_PARTIALLY_REVERSED", actor=actor, leave=leave, remarks=cleaned["remarks"],
            before={"days": [d.date for d in days], "status": LeaveDay.Status.APPROVED},
            after={"status": LeaveDay.Status.REVERSED, "restored": restored},
        )
        if ledger:
            audit.record(
                "BALANCE_RESTORED", actor=actor, leave=leave, target=f"Balance #{balance.pk}",
                before={"remaining": ledger[0].balance_before},
                after={"remaining": ledger[-1].balance_after, "restored": restored},
            )
        notifications.days_reversed(leave, actor, [d.date for d in days], cleaned["remarks"])
        if ledger:
            notifications.balance_updated(balance, f"{restored.normalize():f} day(s) were given back for leave #{leave.pk}.", actor)
    return {"days": [d.date for d in days], "restored": restored}


def _getlist(data, key):
    if hasattr(data, "getlist"):
        return data.getlist(key)
    value = data.get(key) or []
    return [value] if isinstance(value, (str, int)) else list(value)


def _parse_ids(values):
    ids = []
    for value in values:
        text = str(value).strip()
        if not text:
            continue
        if not text.isdigit():
            raise DomainError({"days": "Choose days from the list."})
        if int(text) not in ids:
            ids.append(int(text))
    if not ids:
        raise DomainError({"days": "Choose at least one day to reverse."})
    return ids


def _load_days(leave, ids):
    days = list(leave.days.select_for_update().filter(pk__in=ids).order_by("date"))
    if len(days) != len(ids):
        raise DomainError({"days": "Choose days from the list."})
    policy = PolicyConfig.get()
    refused = [
        d.date for d in days
        if d.status != LeaveDay.Status.APPROVED or not d.is_counted or not is_reversible_date(d.date, policy)
    ]
    if refused:
        shown = ", ".join(d.strftime("%a %d %b") for d in refused[:3]) + (f" and {len(refused) - 3} more" if len(refused) > 3 else "")
        raise DomainError({"days": f"These days can't be reversed (already reversed, or not in the future): {shown}."})
    return days


def _restore(days, balance, leave, actor):
    """Work out the paid fractions to give back and the ledger rows that record them."""
    paid = [d for d in days if d.paid_deducted > 0]
    if not paid:
        return ZERO, []
    if balance is None:
        raise DomainError({"form": "The balance record for this leave is missing, so nothing can be restored."})
    restored = sum((d.paid_deducted for d in paid), ZERO)
    if balance.used < restored:
        raise DomainError({"form": "The balance records do not match this leave. Ask the administrator to check them."})
    running = balance.remaining
    ledger = []
    for day in paid:
        ledger.append(BalanceTransaction(
            balance=balance, leave=leave, leave_day=day, type=BalanceTransaction.Type.RESTORE,
            amount=day.paid_deducted, balance_before=running, balance_after=running + day.paid_deducted,
            created_by=actor, remarks="Day reversal",
        ))
        running += day.paid_deducted
    return restored, ledger
