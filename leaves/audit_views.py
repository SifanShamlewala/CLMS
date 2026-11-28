"""A read-only page for the administrator: the whole audit trail, newest first."""
from django.core.paginator import Paginator
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from core.permissions import administrator_required

from .models import LeaveApprovalLog

PAGE_SIZE = 25


@administrator_required
@require_http_methods(["GET"])
def audit_list(request):
    action = request.GET.get("action", "").strip()
    leave_id = request.GET.get("leave", "").strip()
    rows = LeaveApprovalLog.objects.select_related("action_by", "leave__applicant__user").order_by("-created_at", "-id")
    if action in LeaveApprovalLog.Action.values:
        rows = rows.filter(action=action)
    if leave_id.isdigit():
        rows = rows.filter(leave_id=int(leave_id))
    page_obj = Paginator(rows, PAGE_SIZE).get_page(request.GET.get("page"))
    base = request.GET.copy()
    base.pop("page", None)
    return render(request, "leaves/audit_list.html", {
        "page_obj": page_obj, "qs_base": base.urlencode(),
        "filters": {"action": action, "leave": leave_id},
        "action_options": LeaveApprovalLog.Action.choices,
    })
