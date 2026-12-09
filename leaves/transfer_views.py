"""Screens for transfer requests (changes request 4B): the colleague's request form, the approvers' queue."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from core.permissions import get_profile, is_administrator, role_required
from core.validation import DomainError

from . import transfer_requests, workload
from .models import LeaveWorkload, WorkloadTransferRequest

COVER = role_required(*workload.ANY_ROLE)
RStatus = WorkloadTransferRequest.Status
DECIDED_SHOWN = 30


def _own_row(request, pk):
    # Someone else's cover looks exactly like missing cover.
    return get_object_or_404(
        LeaveWorkload.objects.select_related(
            "leave_day__leave__applicant__user", "leave_day__leave__applicant__department",
            "leave_day__leave__leave_type", "lecture",
        ),
        pk=pk, assigned_staff=request.user.profile, is_deleted=False,
    )


@COVER
@require_http_methods(["GET", "POST"])
def transfer_request_new(request, pk):
    row = _own_row(request, pk)
    leave = row.leave_day.leave
    context = {"row": row, "leave": leave}
    if request.method == "POST":
        try:
            transfer_requests.request_transfer(workload_row=row, data=request.POST, actor=request.user)
        except DomainError as exc:
            return render(request, "leaves/transfer_request_form.html", {
                **context, "errors": exc.errors, "values": request.POST,
                "options": transfer_requests.assignee_options(row, leave),
            })
        messages.success(request, "Transfer requested. Your cover stays with you until it is approved.")
        return redirect("workload_inbox")
    try:
        transfer_requests._check_requestable(row, leave)
    except DomainError as exc:
        messages.error(request, exc.message)
        return redirect("workload_inbox")
    return render(request, "leaves/transfer_request_form.html", {
        **context, "errors": {}, "values": {}, "options": transfer_requests.assignee_options(row, leave),
    })


@COVER
@require_http_methods(["POST"])
def transfer_request_cancel(request, pk):
    item = get_object_or_404(WorkloadTransferRequest, pk=pk, requested_by=request.user)
    try:
        transfer_requests.cancel_transfer_request(transfer_request=item, actor=request.user)
    except DomainError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, "Transfer request taken back.")
    return redirect("workload_inbox")


@login_required
@require_http_methods(["GET"])
def transfer_queue(request):
    profile = get_profile(request.user)
    allowed = is_administrator(request.user) or (profile is not None and profile.role in ("HOD", "PRINCIPAL"))
    if not allowed:
        raise PermissionDenied
    visible = transfer_requests.requests_for(request.user)
    waiting = list(visible.filter(status=RStatus.PENDING).order_by("created_at"))
    for item in waiting:
        item.can_decide = transfer_requests.may_decide(request.user, item.workload.leave_day.leave, item)
    decided = list(visible.exclude(status=RStatus.PENDING).order_by("-decided_at", "-id")[:DECIDED_SHOWN])
    return render(request, "leaves/transfer_queue.html", {"waiting": waiting, "decided": decided})


@login_required
@require_http_methods(["POST"])
def transfer_decide(request, pk):
    item = get_object_or_404(transfer_requests.requests_for(request.user), pk=pk)
    try:
        transfer_requests.decide_transfer(
            transfer_request=item, decision=request.POST.get("decision"),
            remarks=request.POST.get("remarks"), actor=request.user,
        )
    except DomainError as exc:
        messages.error(request, exc.message)
    else:
        if request.POST.get("decision") == transfer_requests.APPROVE:
            messages.success(request, "Approved. The new colleague has been asked to accept.")
        else:
            messages.success(request, "Rejected. The cover stays with the colleague who asked.")
    return redirect("transfer_queue")
