"""The email history for administrators (changes request section 9): did each email go out, and if not, why.

Read-only apart from the "send again" buttons, which use the same delivery code as the first attempt.
"""
import datetime
import logging

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from core.permissions import administrator_required
from core.validation import DomainError

from . import notifications
from .models import Notification

logger = logging.getLogger("vsclms.notifications")
PAGE_SIZE = 25
RETRY_BATCH = 200


def _date(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


@administrator_required
@require_http_methods(["GET"])
def email_log(request):
    status = request.GET.get("status", "").strip()
    kind = request.GET.get("kind", "").strip()
    q = request.GET.get("q", "").strip()
    date_from, date_to = _date(request.GET.get("date_from")), _date(request.GET.get("date_to"))
    rows = Notification.objects.select_related("recipient", "leave__leave_type").order_by("-created_at", "-id")
    if status in Notification.EmailStatus.values:
        rows = rows.filter(email_status=status)
    if kind in Notification.Kind.values:
        rows = rows.filter(kind=kind)
    if q:
        rows = rows.filter(
            Q(recipient__username__icontains=q) | Q(recipient__first_name__icontains=q) | Q(recipient__last_name__icontains=q)
            | Q(email_to__icontains=q) | Q(recipient__email__icontains=q) | Q(title__icontains=q),
        )
    if date_from:
        rows = rows.filter(created_at__date__gte=date_from)
    if date_to:
        rows = rows.filter(created_at__date__lte=date_to)
    counts = {r["email_status"]: r["n"] for r in rows.order_by().values("email_status").annotate(n=Count("id"))}
    page_obj = Paginator(rows, PAGE_SIZE).get_page(request.GET.get("page"))
    base = request.GET.copy()
    base.pop("page", None)
    return render(request, "leaves/email_log.html", {
        "page_obj": page_obj, "qs_base": base.urlencode(),
        "filters": {"status": status, "kind": kind, "q": q, "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", "")},
        "status_options": Notification.EmailStatus.choices,
        "kind_options": Notification.Kind.choices,
        "counts": {
            "sent": counts.get(Notification.EmailStatus.SENT, 0), "failed": counts.get(Notification.EmailStatus.FAILED, 0),
            "skipped": counts.get(Notification.EmailStatus.SKIPPED, 0), "pending": counts.get(Notification.EmailStatus.PENDING, 0),
            "total": sum(counts.values()),
        },
        "failed_total": Notification.objects.filter(email_status=Notification.EmailStatus.FAILED).count(),
        "has_filters": any((status, kind, q, date_from, date_to)),
    })


def _back(request):
    target = request.POST.get("back", "")
    return target if target.startswith("/notifications/emails/") else "/notifications/emails/"


@administrator_required
@require_POST
def email_retry(request, pk):
    row = get_object_or_404(Notification, pk=pk)
    try:
        row = notifications.retry_delivery(row, request.user)
    except DomainError as exc:
        messages.error(request, exc.message)
    else:
        if row.email_status == Notification.EmailStatus.SENT:
            messages.success(request, f"The email to {row.email_to} was sent.")
        elif row.email_status == Notification.EmailStatus.SKIPPED:
            messages.warning(request, "That person has no email address, so nothing was sent.")
        else:
            messages.error(request, f"It failed again: {row.email_error}")
    return redirect(_back(request))


@administrator_required
@require_POST
def email_retry_failed(request):
    outcome = notifications.retry_all_failed(request.user, limit=RETRY_BATCH)
    if not outcome["tried"]:
        messages.info(request, "There are no failed emails.")
    else:
        text = f"Tried {outcome['tried']} failed email{'s' if outcome['tried'] != 1 else ''}: {outcome['sent']} sent, {outcome['failed']} failed again."
        (messages.success if not outcome["failed"] else messages.warning)(request, text)
    return redirect(_back(request))
