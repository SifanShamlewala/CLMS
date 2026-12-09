"""Notifications (decision D15, spec section 13).

* The in-app row is written inside the caller's transaction, so it exists exactly when the
  change it announces exists.
* The email is sent only after that transaction commits. If sending fails, the row is marked
  FAILED and nothing else happens: a decision is never undone because an email did not go.
* Nobody is notified about their own action, and switched-off accounts are skipped.
* The text names people and dates but never balances, so it is safe for any recipient.
"""
import logging
from functools import partial

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile

from .models import LeaveApplication, Notification

logger = logging.getLogger("vsclms.notifications")

Kind = Notification.Kind
Status = LeaveApplication.Status
Role = StaffProfile.Role


def _day(value):
    return value.strftime("%a %d %b")


def _dates(dates):
    dates = sorted(dates)
    shown = ", ".join(_day(d) for d in dates[:4])
    return shown + (f" and {len(dates) - 4} more" if len(dates) > 4 else "")


def _name(profile):
    return profile.user.get_full_name() or profile.user.get_username()


def leave_url(leave):
    return reverse("leave_detail", args=[leave.pk])


# --------------------------------------------------------------------- the core
def notify(recipients, kind, title, message, *, actor=None, leave=None, url=""):
    """Create one in-app notification per recipient (users or staff profiles). Returns the rows."""
    users, seen = [], set()
    for who in recipients:
        user = getattr(who, "user", who)  # accept a StaffProfile or a User
        if user is None or user.pk in seen or not user.is_active:
            continue
        if actor is not None and user.pk == actor.pk:
            continue  # nobody is told about what they just did
        seen.add(user.pk)
        users.append(user)
    rows = [
        Notification.objects.create(
            recipient=user, kind=kind, title=title[:120], message=message[:400],
            leave=leave, url=url or (leave_url(leave) if leave is not None else ""),
        )
        for user in users
    ]
    if rows:
        # robust=True: a problem while sending can never turn a committed change into an error.
        transaction.on_commit(partial(deliver, [row.pk for row in rows]), robust=True)
    return rows


def deliver(notification_ids):
    """Send the emails for these notifications and record how it went on each row."""
    for row in Notification.objects.filter(pk__in=notification_ids).select_related("recipient"):
        try:
            _deliver_one(row)
        except Exception:  # noqa: BLE001 - delivery must never break the caller
            logger.exception("Could not record the delivery of notification %s", row.pk)


def _deliver_one(row):
    address = (row.recipient.email or "").strip()
    if not address:
        row.email_status = Notification.EmailStatus.SKIPPED
        row.save(update_fields=["email_status"])
        return
    link = f"{settings.SITE_URL.rstrip('/')}{row.url}" if row.url else ""
    body = row.message + (f"\n\nOpen it here: {link}" if link else "")
    try:
        send_mail(row.title, body, settings.DEFAULT_FROM_EMAIL, [address], fail_silently=False)
    except Exception as exc:  # noqa: BLE001 - any mail problem is recorded, not raised
        row.email_status = Notification.EmailStatus.FAILED
        row.email_error = f"{type(exc).__name__}: {exc}"[:200]
        row.save(update_fields=["email_status", "email_error"])
        logger.warning("Email for notification %s failed: %s", row.pk, exc)
        return
    row.email_status = Notification.EmailStatus.SENT
    row.email_sent_at = timezone.now()
    row.save(update_fields=["email_status", "email_sent_at"])


# ------------------------------------------------------------------ who decides
def reviewers_for(leave):
    """The people who must act next on this leave, or an empty list."""
    applicant = leave.applicant
    if leave.status == Status.HOD_PENDING:
        if applicant.role == Role.HOD:  # route "Principal as HOD"
            return list(StaffProfile.objects.filter(role=Role.PRINCIPAL, is_active=True).select_related("user"))
        head = applicant.department.hod
        return [head] if head is not None and head.is_active else []
    if leave.status == Status.PRINCIPAL_PENDING and applicant.role != Role.PRINCIPAL:
        return list(StaffProfile.objects.filter(role=Role.PRINCIPAL, is_active=True).select_related("user"))
    return []


# ---------------------------------------------------------------------- events
def review_needed(leave, actor=None):
    reviewers = reviewers_for(leave)
    if not reviewers:
        return []
    return notify(
        reviewers, Kind.REVIEW_NEEDED, "A leave is waiting for your decision",
        f"{_name(leave.applicant)} applied for {leave.leave_type.name} "
        f"({leave.start_date:%d %b} to {leave.end_date:%d %b %Y}), application #{leave.pk}.",
        actor=actor, leave=leave,
        url=reverse("hod_queue" if leave.status == Status.HOD_PENDING and leave.applicant.role != Role.HOD else "principal_queue"),
    )


def cover_requested(leave, assignee, dates, actor, detail=""):
    text = f"{_name(leave.applicant)} asked you to cover {_dates(dates)} (leave #{leave.pk})."
    if detail:
        text += f" Lectures: {detail}."
    return notify(
        [assignee], Kind.COVER_REQUESTED, "You were asked to cover work", text,
        actor=actor, leave=leave, url=reverse("workload_inbox"),
    )


def cover_answered(leave, row, accepted, remarks, actor):
    answer = "accepted" if accepted else "rejected"
    text = f"{_name(row.assigned_staff)} {answer} cover for {_day(row.date)}"
    text += f" ({row.slot_text})" if row.lecture_label else ""
    text += f" (leave #{leave.pk})."
    if not accepted:
        text += " Because of this, your leave was rejected."
    if remarks:
        text += f" Remarks: {remarks}"
    return notify(
        [leave.applicant], Kind.LEAVE_REJECTED if not accepted else Kind.COVER_ANSWERED,
        f"Cover {answer}", text, actor=actor, leave=leave,
    )


def cover_closed(grouped, reason, actor):
    """``grouped`` maps an assignee (StaffProfile) to (leave, dates) for requests that were just closed."""
    sent = []
    for assignee, (leave, dates) in grouped.items():
        sent += notify(
            [assignee], Kind.COVER_CLOSED, "A cover request was closed",
            f"Your request to cover {_dates(dates)} for {_name(leave.applicant)} (leave #{leave.pk}) "
            f"is closed: {reason}.",
            actor=actor, leave=leave, url=reverse("workload_inbox"),
        )
    return sent


def cover_transferred(leave, moves, assignee, reason, actor, tell_previous=True):
    """Tell the new colleague, each colleague who was replaced, and the person on leave.

    ``moves`` is a list of (old request, new request).
    """
    dates = [new.date for _, new in moves]
    sent = notify(
        [assignee], Kind.COVER_REQUESTED, "You were asked to cover work",
        f"Cover for {_name(leave.applicant)} on {_dates(dates)} (leave #{leave.pk}) was handed over to you. "
        f"Reason: {reason}",
        actor=actor, leave=leave, url=reverse("workload_inbox"),
    )
    grouped = {}
    for old, new in moves:
        grouped.setdefault(old.assigned_staff, []).append(new.date)
    for previous, previous_dates in (grouped.items() if tell_previous else []):
        sent += notify(
            [previous], Kind.COVER_CLOSED, "Your cover was handed over",
            f"Your cover for {_name(leave.applicant)} on {_dates(previous_dates)} (leave #{leave.pk}) "
            f"was handed over to {_name(assignee)}. Reason: {reason}",
            actor=actor, leave=leave, url=reverse("workload_inbox"),
        )
    sent += notify(
        [leave.applicant], Kind.LEAVE_PROGRESS, "Your cover changed",
        f"Cover for your leave #{leave.pk} on {_dates(dates)} was handed over to {_name(assignee)}. "
        f"They still need to accept. Reason: {reason}",
        actor=actor, leave=leave,
    )
    return sent


def handover_rejected(leave, row, remarks, actor):
    """A colleague turned down a hand-over: tell whoever handed it over and the person on leave."""
    recipients = [leave.applicant]
    if row.assigned_by_id:
        recipients.append(row.assigned_by)
    text = (
        f"{_name(row.assigned_staff)} rejected the hand-over of cover for {_day(row.date)} (leave #{leave.pk}). "
        f"That date has no cover now and needs to be handed to someone else. Remarks: {remarks}"
    )
    if leave.status != Status.APPROVED:
        text = (
            f"{_name(row.assigned_staff)} rejected the hand-over of cover for {_day(row.date)} (leave #{leave.pk}). "
            f"The leave is back at the workload stage until that lecture has a colleague. Remarks: {remarks}"
        )
    return notify(recipients, Kind.COVER_ANSWERED, "Hand-over rejected", text, actor=actor, leave=leave)


def head_approved(leave, actor, remarks):
    text = f"Your {leave.leave_type.name} application #{leave.pk} was approved by the head of department and now waits for the Principal."
    if remarks:
        text += f" Remarks: {remarks}"
    return notify([leave.applicant], Kind.LEAVE_PROGRESS, "Leave moved on", text, actor=actor, leave=leave)


def leave_rejected(leave, actor, by, remarks):
    return notify(
        [leave.applicant], Kind.LEAVE_REJECTED, "Your leave was rejected",
        f"Your {leave.leave_type.name} application #{leave.pk} was rejected by {by}. Remarks: {remarks}",
        actor=actor, leave=leave,
    )


def leave_approved(leave, actor):
    paid, lwp = f"{leave.total_days_paid.normalize():f}", f"{leave.total_days_lwp.normalize():f}"
    text = f"Your {leave.leave_type.name} application #{leave.pk} is approved: {paid} paid day(s)"
    text += f", {lwp} without pay." if leave.total_days_lwp else "."
    return notify([leave.applicant], Kind.LEAVE_APPROVED, "Your leave was approved", text, actor=actor, leave=leave)


def leave_cancelled_by_system(leave, reason):
    return notify(
        [leave.applicant], Kind.LEAVE_CANCELLED, "Your leave was cancelled",
        f"Your {leave.leave_type.name} application #{leave.pk} was cancelled: {reason}.", leave=leave,
    )


def days_reversed(leave, actor, dates, remarks):
    return notify(
        [leave.applicant], Kind.DAYS_REVERSED, "Days of your leave were reversed",
        f"The Principal reversed {_dates(dates)} of leave #{leave.pk}. Reason: {remarks}",
        actor=actor, leave=leave,
    )


def holiday_adjusted(leave, holiday, outcome, actor):
    text = f"{holiday.name} was added on {holiday.date:%d %b %Y}, which affects your leave #{leave.pk}. "
    text += {
        "cancelled": "No working day was left, so it was cancelled.",
        "moved_on": "That day no longer counts, and your leave moved on.",
        "recalculated": "That day no longer counts.",
        "flagged": "Your leave was already approved, so your balance was not changed.",
    }[outcome]
    return notify([leave.applicant], Kind.HOLIDAY_ADJUSTED, "A holiday affects your leave", text, actor=actor, leave=leave)


# ------------------------------------------------------------ transfer requests
def transfer_approvers(leave):
    """Who is asked to decide a transfer request: the applicant's head, or the Principal."""
    applicant = leave.applicant
    head = applicant.department.hod
    if applicant.role != Role.HOD and head is not None and head.is_active:
        return [head]
    return list(StaffProfile.objects.filter(role=Role.PRINCIPAL, is_active=True).select_related("user"))


def transfer_requested(leave, request, actor):
    """Tell the people who can decide, the colleague proposed, and the person on leave."""
    row = request.workload
    what = f"{_day(row.date)}" + (f", {row.slot_text}" if row.lecture_label else "")
    sent = notify(
        transfer_approvers(leave), Kind.TRANSFER_REQUESTED, "A cover transfer needs your decision",
        f"{_name(row.assigned_staff)} asks to hand over cover for {_name(leave.applicant)} on {what} "
        f"(leave #{leave.pk}) to {_name(request.proposed_assignee)}. Reason: {request.reason}",
        actor=actor, leave=leave, url=reverse("transfer_queue"),
    )
    sent += notify(
        [request.proposed_assignee], Kind.TRANSFER_REQUESTED, "You were proposed to take over cover",
        f"{_name(row.assigned_staff)} proposed that you take over cover for {_name(leave.applicant)} on {what} "
        f"(leave #{leave.pk}). It needs approval first; you will be asked to accept after that.",
        actor=actor, leave=leave, url=reverse("workload_inbox"),
    )
    sent += notify(
        [leave.applicant], Kind.TRANSFER_REQUESTED, "A colleague asked to transfer your cover",
        f"{_name(row.assigned_staff)} asked to hand over cover for {what} (leave #{leave.pk}) to "
        f"{_name(request.proposed_assignee)}. Until it is decided, nothing changes.",
        actor=actor, leave=leave,
    )
    return sent


def transfer_decided(leave, request, approved, remarks, actor):
    row = request.workload
    what = f"{_day(row.date)}" + (f", {row.slot_text}" if row.lecture_label else "")
    answer = "approved" if approved else "rejected"
    text = f"Your request to hand over cover for {_name(leave.applicant)} on {what} (leave #{leave.pk}) was {answer}."
    if approved:
        text += f" {_name(request.proposed_assignee)} now has to accept it; until then the duty is theirs to answer."
    else:
        text += " You keep the cover."
    if remarks:
        text += f" Remarks: {remarks}"
    sent = notify(
        [request.requested_by], Kind.TRANSFER_DECIDED, f"Your transfer request was {answer}", text,
        actor=actor, leave=leave, url=reverse("workload_inbox"),
    )
    if not approved:
        sent += notify(
            [request.proposed_assignee], Kind.TRANSFER_DECIDED, "A transfer request was rejected",
            f"The request to hand cover for {_name(leave.applicant)} on {what} (leave #{leave.pk}) to you was rejected.",
            actor=actor, leave=leave, url=reverse("workload_inbox"),
        )
    return sent
