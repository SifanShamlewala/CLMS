"""Notifications (decision D15, spec section 13).

* The in-app row is written inside the caller's transaction, so it exists exactly when the
  change it announces exists.
* The email is sent only after that transaction commits. If sending fails, the row is marked
  FAILED and nothing else happens: a decision is never undone because an email did not go.
* Nobody is notified about their own action, and switched-off accounts are skipped.
* The text names people and dates but never balances, so it is safe for any recipient.
"""
import logging
from decimal import Decimal
from functools import partial

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from django.contrib.auth import get_user_model

from accounts.models import StaffProfile

from . import email_content
from .models import LeaveApplication, Notification

logger = logging.getLogger("vsclms.notifications")

Kind = Notification.Kind
Status = LeaveApplication.Status
Role = StaffProfile.Role


def _day(value):
    return value.strftime("%a %d %b")


def _dates(dates):
    dates = sorted(set(dates))   # a date with several lectures is still one date
    shown = ", ".join(_day(d) for d in dates[:4])
    return shown + (f" and {len(dates) - 4} more" if len(dates) > 4 else "")


def _name(profile):
    return profile.user.get_full_name() or profile.user.get_username()


def leave_url(leave):
    return reverse("leave_detail", args=[leave.pk])


# --------------------------------------------------------------------- the core
def notify(recipients, kind, title, message, *, actor=None, leave=None, url="", tell_actor=False):
    """Create one in-app notification per recipient (users or staff profiles). Returns the rows.

    The actor is normally left out (nobody is told about what they just did); ``tell_actor`` keeps them in, for
    confirmations such as "your application was submitted".
    """
    users, seen = [], set()
    for who in recipients:
        user = getattr(who, "user", who)  # accept a StaffProfile or a User
        if user is None or user.pk in seen or not user.is_active:
            continue
        if actor is not None and user.pk == actor.pk and not tell_actor:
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
    row.email_attempts += 1
    if not address:
        row.email_status = Notification.EmailStatus.SKIPPED
        row.email_to, row.email_error = "", ""
        row.save(update_fields=["email_status", "email_to", "email_error", "email_attempts"])
        return
    link = f"{settings.SITE_URL.rstrip('/')}{row.url}" if row.url else ""
    row.email_to = address
    try:
        subject, text, html = email_content.build(row, link)
        row.email_subject = subject
        send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [address], fail_silently=False, html_message=html)
    except Exception as exc:  # noqa: BLE001 - any mail problem is recorded, not raised
        row.email_status = Notification.EmailStatus.FAILED
        row.email_error = f"{type(exc).__name__}: {exc}"[:200]
        row.save(update_fields=["email_status", "email_error", "email_to", "email_subject", "email_attempts"])
        logger.warning("Email for notification %s failed: %s", row.pk, exc)
        return
    row.email_status = Notification.EmailStatus.SENT
    row.email_sent_at = timezone.now()
    row.email_error = ""
    row.save(update_fields=["email_status", "email_sent_at", "email_error", "email_to", "email_subject", "email_attempts"])


def retry_delivery(row, actor):
    """An administrator sends a failed (or never-sent) email again. Returns the row with its new status."""
    from core.permissions import require_administrator
    from core.validation import DomainError

    require_administrator(actor)
    with transaction.atomic():
        row = Notification.objects.select_for_update().select_related("recipient").get(pk=row.pk)
        if row.email_status not in (Notification.EmailStatus.FAILED, Notification.EmailStatus.PENDING):
            raise DomainError({"form": "Only an email that failed or was never sent can be sent again."})
        _deliver_one(row)
    logger.info("email for notification %s retried by user %s: %s", row.pk, actor.pk, row.email_status)
    return row


def retry_all_failed(actor, limit=200):
    """Send every failed email again (at most ``limit``). Returns ``{tried, sent, failed}``."""
    from core.permissions import require_administrator

    require_administrator(actor)
    ids = list(Notification.objects.filter(email_status=Notification.EmailStatus.FAILED).order_by("id").values_list("pk", flat=True)[:limit])
    outcome = {"tried": 0, "sent": 0, "failed": 0}
    for pk in ids:
        row = retry_delivery(Notification(pk=pk), actor)
        outcome["tried"] += 1
        outcome["sent" if row.email_status == Notification.EmailStatus.SENT else "failed"] += 1
    return outcome


def oversight():
    """The people kept informed of important events (default D89): the Principal and every active administrator who
    has an email address."""
    principals = list(StaffProfile.objects.filter(role=Role.PRINCIPAL, is_active=True).select_related("user"))
    admins = list(get_user_model().objects.filter(is_superuser=True, is_active=True).exclude(email=""))
    return principals + admins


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
    # At the Principal stage the administrators are kept informed too (decision D89).
    informed = administrators() if leave.status == Status.PRINCIPAL_PENDING else []
    return notify(
        list(reviewers) + informed, Kind.REVIEW_NEEDED, "A leave is waiting for your decision",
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
    sent = notify(
        [leave.applicant], Kind.LEAVE_REJECTED, "Your leave was rejected",
        f"Your {leave.leave_type.name} application #{leave.pk} was rejected by {by}. Remarks: {remarks}",
        actor=actor, leave=leave,
    )
    return sent + outcome_copy(leave, "A leave was rejected", actor)


def leave_approved(leave, actor):
    paid, lwp = f"{leave.total_days_paid.normalize():f}", f"{leave.total_days_lwp.normalize():f}"
    text = f"Your {leave.leave_type.name} application #{leave.pk} is approved: {paid} paid day(s)"
    text += f", {lwp} without pay." if leave.total_days_lwp else "."
    sent = notify([leave.applicant], Kind.LEAVE_APPROVED, "Your leave was approved", text, actor=actor, leave=leave)
    return sent + outcome_copy(leave, "A leave was approved", actor)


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
    approver_ids = {p.user_id for p in transfer_approvers(leave)}
    others = [who for who in oversight() if getattr(who, "user_id", who.pk) not in approver_ids]
    sent += notify(
        others, Kind.TRANSFER_REQUESTED, "A cover transfer was requested",
        f"{_name(row.assigned_staff)} asks to hand over cover for {_name(leave.applicant)} on {what} (leave #{leave.pk}) "
        f"to {_name(request.proposed_assignee)}. It is waiting for a decision. Reason: {request.reason}",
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


# ------------------------------------------------- more events (changes request section 9, decision D89)
def _num(value):
    """A number of days without trailing zeros (12.0 becomes 12). Accepts ints, strings and Decimals."""
    return f"{Decimal(str(value)).normalize():f}"


def administrators():
    """Active administrator accounts that have an email address."""
    return list(get_user_model().objects.filter(is_superuser=True, is_active=True).exclude(email=""))


def leave_submitted(leave):
    """Confirm to the applicant that the application was saved, and say where it is now."""
    return notify(
        [leave.applicant], Kind.LEAVE_SUBMITTED, "Your leave application was submitted",
        f"Your {leave.leave_type.name} application #{leave.pk} for {leave.start_date:%d %b} to {leave.end_date:%d %b %Y} was submitted. "
        f"It is now: {leave.get_status_display().lower()}.",
        actor=leave.applicant.user, leave=leave, tell_actor=True,
    )


def balance_updated(balance, reason, actor):
    """Tell a staff member their balance changed. The text carries the new figures, and goes to the owner only (D71)."""
    text = (
        f"Your {balance.leave_type.name} balance for {balance.academic_year.name} is now {_num(balance.remaining)} day(s) "
        f"({_num(balance.total)} in total, {_num(balance.used)} used). {reason}"
    )
    return notify([balance.staff], Kind.BALANCE_UPDATED, "Your leave balance was updated", text, actor=actor, url=reverse("dashboard"))


def cover_completed(leave, actor):
    """All cover is accepted: tell the Principal and the administrators (the next reviewer is told separately)."""
    return notify(
        oversight(), Kind.COVER_COMPLETED, "Cover is complete for a leave",
        f"All cover for {_name(leave.applicant)}'s {leave.leave_type.name} leave #{leave.pk} "
        f"({leave.start_date:%d %b} to {leave.end_date:%d %b %Y}) is accepted. The leave is now: {leave.get_status_display().lower()}.",
        actor=actor, leave=leave,
    )


def outcome_copy(leave, headline, actor):
    """A copy of a leave's outcome for the Principal and the administrators ("leave approval status updates")."""
    return notify(
        oversight(), Kind.LEAVE_PROGRESS, headline,
        f"{_name(leave.applicant)}'s {leave.leave_type.name} leave #{leave.pk} "
        f"({leave.start_date:%d %b} to {leave.end_date:%d %b %Y}): {leave.get_status_display().lower()}.",
        actor=actor, leave=leave,
    )


def cover_conflicts(profile, dates):
    """Live cover duties of ``profile`` on any of ``dates``, grouped by the leave being covered."""
    from .models import LeaveWorkload

    rows = LeaveWorkload.objects.filter(
        assigned_staff=profile, date__in=list(dates), is_deleted=False,
        status__in=(LeaveWorkload.Status.PENDING, LeaveWorkload.Status.ACCEPTED),
        leave_day__leave__is_deleted=False,
        leave_day__leave__status__in=(Status.WORKLOAD_PENDING, Status.HOD_PENDING, Status.PRINCIPAL_PENDING, Status.APPROVED),
    ).select_related("leave_day__leave__applicant__user", "leave_day__leave__applicant__department", "leave_day__leave__leave_type")
    grouped = {}
    for row in rows:
        grouped.setdefault(row.leave_day.leave, []).append(row)
    return grouped


def workload_conflicts(new_leave, actor):
    """Someone applied for leave on dates when they are covering lectures for a colleague: an important conflict.

    Tell the colleague on leave, whoever approves transfers there, the Principal and the administrators.
    """
    dates = [d.date for d in new_leave.days.all()]
    sent = []
    for covered_leave, rows in cover_conflicts(new_leave.applicant, dates).items():
        shown = ", ".join(sorted({f"{r.date:%a %d %b}" + (f" {r.start_time:%H:%M}-{r.end_time:%H:%M}" if r.lecture_label else "") for r in rows}))
        recipients = [covered_leave.applicant] + transfer_approvers(covered_leave) + oversight()
        sent += notify(
            recipients, Kind.WORKLOAD_CONFLICT, "Cover conflict: a colleague applied for leave",
            f"{_name(new_leave.applicant)} applied for leave #{new_leave.pk} but is also covering for {_name(covered_leave.applicant)} "
            f"(leave #{covered_leave.pk}) on {shown}. Another colleague has to take over: ask for a transfer.",
            actor=actor, leave=covered_leave, url=reverse("transfer_queue"),
        )
    return sent
