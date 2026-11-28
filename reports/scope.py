"""Who may see which rows in the reports (decision D52).

One object decides everything, so every report page, every CSV export and every
test goes through the same rule:

* the administrator and the Principal see the whole institution;
* a head of department sees their own department;
* a staff member sees only their own leave, and only in the staff summary;
* anyone else (no profile, inactive profile, inactive login) gets a 403.

Hiding a link is never security: the views build a ``ReportScope`` first and the
scope hands out only the rows that person may read.
"""
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from accounts.models import Department, StaffProfile
from core.permissions import get_profile, is_administrator
from leaves.models import LeaveDay, LeaveWorkload

Role = StaffProfile.Role

STAFF_SUMMARY = "staff-summary"
DEPARTMENT_USAGE = "department-usage"
MONTHLY = "monthly"
LWP = "lwp"
WORKLOAD = "workload"
ALL_REPORTS = (STAFF_SUMMARY, DEPARTMENT_USAGE, MONTHLY, LWP, WORKLOAD)

ALL = "ALL"
DEPARTMENT = "DEPARTMENT"
SELF = "SELF"


def workload_department_q(department_id):
    """Cover rows where the colleague or the person on leave belongs to the department."""
    return Q(assigned_staff__department_id=department_id) | Q(leave_day__staff__department_id=department_id)


class ReportScope:
    def __init__(self, user):
        self.user = user
        self.profile = get_profile(user)
        self.department_id = None
        if is_administrator(user):
            self.kind = ALL
            return
        profile = self.profile
        if profile is None or not profile.is_active or not user.is_active:
            raise PermissionDenied
        if profile.role == Role.PRINCIPAL:
            self.kind = ALL
        elif profile.role == Role.HOD:
            self.kind = DEPARTMENT
            self.department_id = profile.department_id
        else:
            self.kind = SELF

    @property
    def label(self):
        return {ALL: "the whole institution", DEPARTMENT: "your department", SELF: "your own leave"}[self.kind]

    def allowed_reports(self):
        return (STAFF_SUMMARY,) if self.kind == SELF else ALL_REPORTS

    def can_see(self, slug):
        return slug in self.allowed_reports()

    def days(self):
        """Counted days of live applications that this person may read."""
        rows = LeaveDay.objects.filter(leave__is_deleted=False, is_counted=True)
        if self.kind == DEPARTMENT:
            return rows.filter(staff__department_id=self.department_id)
        if self.kind == SELF:
            return rows.filter(staff=self.profile)
        return rows

    def profiles(self):
        rows = StaffProfile.objects.select_related("user", "department")
        if self.kind == DEPARTMENT:
            return rows.filter(department_id=self.department_id)
        if self.kind == SELF:
            return rows.filter(pk=self.profile.pk)
        return rows

    def departments(self):
        """The departments this person may pick in a filter (none for a staff member)."""
        if self.kind == DEPARTMENT:
            return Department.objects.filter(pk=self.department_id)
        if self.kind == SELF:
            return Department.objects.none()
        return Department.objects.all()

    def workloads(self):
        rows = LeaveWorkload.objects.filter(leave_day__leave__is_deleted=False)
        if self.kind == DEPARTMENT:
            return rows.filter(workload_department_q(self.department_id))
        if self.kind == SELF:
            return rows.none()
        return rows
