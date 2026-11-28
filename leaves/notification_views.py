from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .models import Notification

PAGE_SIZE = 20
FILTERS = [("unread", "Unread only")]


def _safe_path(url):
    """Only a path on this site; never an address typed by someone else."""
    return url if url.startswith("/") and not url.startswith("//") else ""


@login_required
@require_http_methods(["GET"])
def notification_list(request):
    # Nothing chosen means everything; "unread" narrows it.
    status = request.GET.get("status", "").strip()
    rows = Notification.objects.filter(recipient=request.user).select_related("leave")
    if status == "unread":
        rows = rows.filter(is_read=False)
    page_obj = Paginator(rows, PAGE_SIZE).get_page(request.GET.get("page"))
    base = request.GET.copy()
    base.pop("page", None)
    return render(request, "leaves/notifications.html", {
        "page_obj": page_obj, "qs_base": base.urlencode(), "filters": {"status": status},
        "status_options": FILTERS,
        "unread_total": Notification.objects.filter(recipient=request.user, is_read=False).count(),
    })


@login_required
@require_http_methods(["POST"])
def notification_open(request, pk):
    # Someone else's alert looks exactly like a missing one.
    row = get_object_or_404(Notification, pk=pk, recipient=request.user)
    if not row.is_read:
        row.is_read, row.read_at = True, timezone.now()
        row.save(update_fields=["is_read", "read_at"])
    return redirect(_safe_path(row.url) or "notification_list")


@login_required
@require_http_methods(["POST"])
def notification_read_all(request):
    Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True, read_at=timezone.now())
    return redirect("notification_list")
