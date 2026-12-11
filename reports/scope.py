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
from leaves.models import LeaveApplication, LeaveDay, LeaveWorkload, WorkloadTransferRequest

Role = StaffProfile.Role

STAFF_SUMMARY = "staff-summary"
DEPARTMENT_USAGE = "department-usage"
MONTHLY = "monthly"
LWP = "lwp"
WORKLOAD = "workload"
# Changes request 7: the other reports, by category.
STAFF_LIST, STAFF_BY_DEPARTMENT, STAFF_DETAILS = "staff-list", "staff-by-department", "staff-details"
LEAVE_ALL, LEAVE_APPROVED, LEAVE_REJECTED, LEAVE_PENDING = (
    "leave-all", "leave-approved", "leave-rejected", "leave-pending"
)
BALANCE_STAFF, BALANCE_DEPARTMENT, BALANCE_UTILISATION = "balance-staff", "balance-department", "balance-utilisation"
DEPARTMENT_LEAVE, DEPARTMENT_STAFF = "department-leave", "department-staff"
WORKLOAD_STAFF, WORKLOAD_DEPARTMENT = "workload-staff", "workload-department"
COVERAGE_LECTURES, COVERAGE_COLLEAGUE, COVERAGE_PENDING = "coverage-lectures", "coverage-colleague", "coverage-pending"
TRANSFER_HISTORY, TRANSFER_PENDING = "transfer-history", "transfer-pending"
HOLIDAY_LIST, HOLIDAY_CALENDAR = "holiday-list", "holiday-calendar"
ANALYTICS_MONTHLY, ANALYTICS_YEARLY = "analytics-monthly", "analytics-yearly"
ANALYTICS_PATTERN, ANALYTICS_WORKLOAD = "analytics-pattern", "analytics-workload"

ALL_REPORTS = (
    STAFF_SUMMARY, DEPARTMENT_USAGE, MONTHLY, LWP, WORKLOAD,
    STAFF_LIST, STAFF_BY_DEPARTMENT, STAFF_DETAILS,
    LEAVE_ALL, LEAVE_APPROVED, LEAVE_REJECTED, LEAVE_PENDING,
    BALANCE_STAFF, BALANCE_DEPARTMENT, BALANCE_UTILISATION,
    DEPARTMENT_LEAVE, DEPARTMENT_STAFF, WORKLOAD_STAFF, WORKLOAD_DEPARTMENT,
    COVERAGE_LECTURES, COVERAGE_COLLEAGUE, COVERAGE_PENDING, TRANSFER_HISTORY, TRANSFER_PENDING,
    HOLIDAY_LIST, HOLIDAY_CALENDAR,
    ANALYTICS_MONTHLY, ANALYTICS_YEARLY, ANALYTICS_PATTERN, ANALYTICS_WORKLOAD,
)
# A staff member may read only reports that are about their own leave and balance, or public facts.
SELF_REPORTS = (
    STAFF_SUMMARY, STAFF_DETAILS, LEAVE_ALL, LEAVE_APPROVED, LEAVE_REJECTED, LEAVE_PENDING,
    BALANCE_STAFF, BALANCE_UTILISATION, HOLIDAY_LIST, HOLIDAY_CALENDAR,
)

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
        return SELF_REPORTS if self.kind == SELF else ALL_REPORTS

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

    def applications(self):
        """Live leave applications this person may read."""
        rows = LeaveApplication.objects.filter(is_deleted=False)
        if self.kind == DEPARTMENT:
            return rows.filter(applicant__department_id=self.department_id)
        if self.kind == SELF:
            return rows.filter(applicant=self.profile)
        return rows

    def transfers(self):
        """Transfer requests of live leaves in this person's scope (none for a staff member)."""
        rows = WorkloadTransferRequest.objects.filter(workload__leave_day__leave__is_deleted=False)
        if self.kind == DEPARTMENT:
            return rows.filter(workload__leave_day__leave__applicant__department_id=self.department_id)
        if self.kind == SELF:
            return rows.none()
        return rows
