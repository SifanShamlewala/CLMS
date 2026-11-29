"""What each person sees first (spec section 12): decisions waiting, balances, upcoming leave,
cover they were asked for, and recent alerts. Reads only; nothing here changes data."""
from django.db.models import Q
from django.utils import timezone

from academics.models import AcademicYear
from accounts.models import StaffProfile
from core.permissions import get_profile

from . import approvals
from .models import LeaveApplication, LeaveWorkload, Notification, StaffLeaveBalance

Role = StaffProfile.Role
Status = LeaveApplication.Status
SHOWN = 5


def today():
    """One place to ask what day it is, so tests can move the date."""
    return timezone.localdate()


def build(user):
    """The dashboard panels for this user. Empty panels are simply left out by the page."""
    profile = get_profile(user)
    panels = {
        "alerts": list(Notification.objects.filter(recipient=user)[:SHOWN]),
        "unread": Notification.objects.filter(recipient=user, is_read=False).count(),
    }
    if profile is None or not profile.is_active:
        return panels
    panels.update(_decisions(profile))
    panels.update(_balances(profile))
    panels["upcoming"] = _upcoming(profile)
    panels.update(_cover(profile))
    return panels


def _decisions(profile):
    """The queue this person decides from: the department head's, or the Principal's."""
    if profile.role == Role.HOD:
        rows = approvals.hod_queue(profile, Status.HOD_PENDING)
        return {"decisions": list(rows[:SHOWN]), "decisions_total": rows.count(), "decisions_url": "hod_queue"}
    if profile.role == Role.PRINCIPAL:
        rows = approvals.principal_queue(profile, approvals.WAITING)
        return {"decisions": list(rows[:SHOWN]), "decisions_total": rows.count(), "decisions_url": "principal_queue"}
    return {}


def _balances(profile):
    year = AcademicYear.objects.filter(is_active=True).first()
    if year is None:
        return {"balance_year": None, "balances": []}
    rows = (
        StaffLeaveBalance.objects.filter(staff=profile, academic_year=year)
        .select_related("leave_type").order_by("leave_type__name")
    )
    return {"balance_year": year, "balances": list(rows)}


def _upcoming(profile):
    """Leave that has not finished yet, soonest first: waiting for a decision, or approved."""
    return list(
        LeaveApplication.objects.filter(
            applicant=profile, is_deleted=False, end_date__gte=today(),
            status__in=[Status.WORKLOAD_PENDING, Status.HOD_PENDING, Status.PRINCIPAL_PENDING, Status.APPROVED],
        ).select_related("leave_type").order_by("start_date", "id")[:SHOWN]
    )


def _cover(profile):
    """Dates colleagues asked this person to cover that still wait for an answer."""
    rows = LeaveWorkload.objects.filter(
        assigned_staff=profile, is_deleted=False, status=LeaveWorkload.Status.PENDING,
        leave_day__leave__is_deleted=False,
    ).filter(
        # Waiting for cover, or an approved leave whose cover was handed over to this person.
        Q(leave_day__leave__status=Status.WORKLOAD_PENDING)
        | Q(leave_day__leave__status=Status.APPROVED, transferred_from__isnull=False)
    ).select_related("leave_day__leave__applicant__user").order_by("date", "id")
    return {"cover": list(rows[:SHOWN]), "cover_total": rows.count()}
