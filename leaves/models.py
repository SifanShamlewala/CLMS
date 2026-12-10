"""Leave balances, leave applications and the day-by-day ledger.

LeaveDay is the single source of truth for day counts, paid and LWP totals,
deduction, reversal and reports. The totals on LeaveApplication are snapshots
only. The constraints below make the database refuse bad data even when a view
or a service forgets a rule.
"""
from decimal import Decimal

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models import F, Q


class StaffLeaveBalance(models.Model):
    """How many days of one leave type a person has in one academic year."""

    staff = models.ForeignKey("accounts.StaffProfile", on_delete=models.PROTECT, related_name="leave_balances")
    leave_type = models.ForeignKey("academics.LeaveType", on_delete=models.PROTECT, related_name="balances")
    academic_year = models.ForeignKey("academics.AcademicYear", on_delete=models.PROTECT, related_name="balances")
    total = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    used = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["staff", "leave_type", "academic_year"], name="balance_unique_per_year"
            ),
            models.CheckConstraint(condition=Q(total__gte=0), name="balance_total_not_negative"),
            models.CheckConstraint(
                condition=Q(used__gte=0, used__lte=F("total")), name="balance_used_within_total"
            ),
        ]

    @property
    def remaining(self):
        return self.total - self.used

    def __str__(self):
        return f"{self.staff} {self.leave_type.code} {self.academic_year}"


class LeaveApplication(models.Model):
    class Status(models.TextChoices):
        WORKLOAD_PENDING = "WORKLOAD_PENDING", "Workload pending"
        HOD_PENDING = "HOD_PENDING", "HOD pending"
        PRINCIPAL_PENDING = "PRINCIPAL_PENDING", "Principal pending"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    applicant = models.ForeignKey("accounts.StaffProfile", on_delete=models.PROTECT, related_name="leave_applications")
    academic_year = models.ForeignKey("academics.AcademicYear", on_delete=models.PROTECT, related_name="leave_applications")
    leave_type = models.ForeignKey("academics.LeaveType", on_delete=models.PROTECT, related_name="leave_applications")
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.TextField(max_length=500)
    requires_workload = models.BooleanField(default=True)
    status = models.CharField(max_length=20, choices=Status, default=Status.WORKLOAD_PENDING)
    is_principal_auto_approved = models.BooleanField(default=False)

    # Snapshots only. LeaveDay is the source of truth for every official count.
    balance_before = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    balance_after = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    total_days_counted = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    total_days_paid = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    total_days_lwp = models.DecimalField(max_digits=5, decimal_places=1, default=0)

    submitted_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    is_deleted = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="deleted_leave_applications",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(start_date__lte=F("end_date")), name="leave_start_not_after_end"),
        ]
        indexes = [
            models.Index(fields=["applicant", "status"]),
            models.Index(fields=["status", "submitted_at"]),
        ]

    def __str__(self):
        return f"{self.applicant} {self.start_date} to {self.end_date} ({self.status})"

    def live_days(self):
        """The leave days inside the application's own date range.

        An edit can shorten a leave. A day it drops is deleted, or, when cover history still points
        at it, kept as a retired row (cancelled, not counted, outside the range). Retired rows are
        history only, so every page and calculation that works on "the days of this leave" uses this.
        """
        return self.days.filter(date__range=(self.start_date, self.end_date))


class LeaveDay(models.Model):
    """One row per requested date. The single source of truth for day counts."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        APPROVED = "APPROVED", "Approved"
        REVERSED = "REVERSED", "Reversed"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    class DayPart(models.TextChoices):
        FULL = "FULL", "Full day"
        HALF_AM = "HALF_AM", "Morning half"
        HALF_PM = "HALF_PM", "Afternoon half"

    leave = models.ForeignKey(LeaveApplication, on_delete=models.PROTECT, related_name="days")
    # Denormalised applicant so the database can stop one person holding two leaves on a date.
    staff = models.ForeignKey("accounts.StaffProfile", on_delete=models.PROTECT, related_name="leave_days")
    date = models.DateField()
    day_part = models.CharField(max_length=10, choices=DayPart, default=DayPart.FULL)
    fraction = models.DecimalField(max_digits=2, decimal_places=1, default=1)

    is_working_day = models.BooleanField(default=True)
    is_sunday = models.BooleanField(default=False)
    is_holiday = models.BooleanField(default=False)
    holiday = models.ForeignKey(
        "academics.Holiday", on_delete=models.SET_NULL, null=True, blank=True, related_name="leave_days"
    )
    is_counted = models.BooleanField(default=False)
    workload_required = models.BooleanField(default=False)
    is_lwp = models.BooleanField(default=False)

    status = models.CharField(max_length=10, choices=Status, default=Status.PENDING)
    paid_deducted = models.DecimalField(max_digits=2, decimal_places=1, default=0)
    # True while this day should block another application on the same date. Set to
    # False when the leave is rejected, cancelled or deleted, or the day is reversed.
    blocks_overlap = models.BooleanField(default=True)

    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="reversed_leave_days",
    )
    reverse_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["leave", "date"], name="leaveday_one_per_date"),
            models.UniqueConstraint(
                fields=["staff", "date"], condition=Q(blocks_overlap=True), name="leaveday_no_overlap"
            ),
            models.CheckConstraint(
                condition=Q(fraction__in=[Decimal("0.5"), Decimal("1.0")]),
                name="leaveday_fraction_half_or_full",
            ),
            models.CheckConstraint(
                condition=Q(is_counted=False) | Q(is_working_day=True, is_sunday=False, is_holiday=False),
                name="leaveday_counted_means_working",
            ),
            models.CheckConstraint(
                condition=Q(is_lwp=False) | Q(paid_deducted=0), name="leaveday_lwp_never_deducted"
            ),
            models.CheckConstraint(
                condition=Q(paid_deducted__gte=0, paid_deducted__lte=F("fraction")),
                name="leaveday_deduction_within_fraction",
            ),
        ]
        indexes = [
            models.Index(fields=["staff", "date"]),
            models.Index(fields=["leave", "status"]),
        ]

    def __str__(self):
        return f"{self.staff} {self.date} {self.day_part}"


class Lecture(models.Model):
    """One lecture slot in a person's weekly timetable (changes request 4A, decision D65).

    The timetable repeats every week. A lab that runs over several periods is one lecture with a
    longer time range. Sunday is not a working day, so weekdays run from Monday (0) to Saturday (5).
    """

    WEEKDAYS = [
        (0, "Monday"), (1, "Tuesday"), (2, "Wednesday"), (3, "Thursday"), (4, "Friday"), (5, "Saturday"),
    ]

    staff = models.ForeignKey("accounts.StaffProfile", on_delete=models.PROTECT, related_name="lectures")
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAYS)
    start_time = models.TimeField()
    end_time = models.TimeField()
    subject = models.CharField(max_length=80)
    class_name = models.CharField(max_length=60, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["weekday", "start_time", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(start_time__lt=F("end_time")), name="lecture_start_before_end"),
            models.CheckConstraint(condition=Q(weekday__gte=0, weekday__lte=5), name="lecture_weekday_mon_to_sat"),
            models.UniqueConstraint(fields=["staff", "weekday", "start_time"], name="lecture_one_per_start"),
        ]
        indexes = [models.Index(fields=["staff", "weekday", "is_active"])]

    @property
    def label(self):
        """The text kept on a cover row, so history survives a later timetable change."""
        return f"{self.subject} ({self.class_name})" if self.class_name else self.subject

    @property
    def time_text(self):
        return f"{self.start_time:%H:%M} to {self.end_time:%H:%M}"

    def __str__(self):
        return f"{self.staff} {self.get_weekday_display()} {self.time_text} {self.subject}"


class LeaveWorkload(models.Model):
    """One colleague covering one date of a leave (spec section 9, Day 7).

    History is never erased: a withdrawn row is soft-deleted, a row retired by a
    rejected leave becomes CANCELLED, and a later transfer keeps the old row as
    TRANSFERRED with ``transferred_from`` pointing back to it.
    """

    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting for answer"
        ACCEPTED = "ACCEPTED", "Accepted"
        REJECTED = "REJECTED", "Rejected"
        TRANSFERRED = "TRANSFERRED", "Transferred"
        CANCELLED = "CANCELLED", "Cancelled"

    leave_day = models.ForeignKey(LeaveDay, on_delete=models.PROTECT, related_name="workloads")
    assigned_staff = models.ForeignKey("accounts.StaffProfile", on_delete=models.PROTECT, related_name="workloads")
    # Denormalised from the leave day so the inbox and the clash checks need no join.
    date = models.DateField()
    status = models.CharField(max_length=12, choices=Status, default=Status.PENDING)
    remarks = models.CharField(max_length=300, blank=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="assigned_workloads",
    )
    transferred_from = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="transferred_to",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    is_deleted = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True)
    # Changes request 4A: the lecture this row covers. Empty means the whole day (the original
    # behaviour, kept for people without a timetable). The label and times are copied so the
    # history stays readable after the timetable changes.
    lecture = models.ForeignKey(Lecture, on_delete=models.SET_NULL, null=True, blank=True, related_name="workloads")
    lecture_label = models.CharField(max_length=140, blank=True)
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)

    class Meta:
        constraints = [
            # Transfer history must not collide with the live assignment, so only
            # PENDING and ACCEPTED rows that are not removed count as active.
            models.UniqueConstraint(
                fields=["leave_day", "assigned_staff"],
                condition=Q(status__in=["PENDING", "ACCEPTED"], is_deleted=False, lecture__isnull=True),
                name="workload_one_active_per_person_day",
            ),
            # With a timetable: one person per lecture, and a person once per lecture.
            models.UniqueConstraint(
                fields=["leave_day", "lecture"],
                condition=Q(status__in=["PENDING", "ACCEPTED"], is_deleted=False, lecture__isnull=False),
                name="workload_one_active_per_lecture",
            ),
        ]
        indexes = [
            models.Index(fields=["assigned_staff", "date", "status"]),
            models.Index(fields=["leave_day", "status"]),
        ]

    @property
    def slot_text(self):
        """"Whole day", or the lecture with its time, for pages and emails."""
        if self.lecture_label or self.start_time:
            time = f"{self.start_time:%H:%M} to {self.end_time:%H:%M}" if self.start_time else ""
            return f"{self.lecture_label} {time}".strip()
        return "Whole day"

    def __str__(self):
        return f"{self.assigned_staff} covers {self.date} ({self.status})"


class WorkloadTransferRequest(models.Model):
    """A covering colleague asks to hand an accepted duty to someone else (changes request 4B).

    The cover row stays ACCEPTED, and frozen, while the request is PENDING. An authority approves or
    rejects it; approval runs the normal transfer, and the new colleague then has to accept.
    """

    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting for a decision"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    workload = models.ForeignKey(LeaveWorkload, on_delete=models.PROTECT, related_name="transfer_requests")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="transfer_requests_made"
    )
    proposed_assignee = models.ForeignKey(
        "accounts.StaffProfile", on_delete=models.PROTECT, related_name="transfer_requests_received"
    )
    reason = models.CharField(max_length=300)
    status = models.CharField(max_length=10, choices=Status, default=Status.PENDING)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="transfer_requests_decided",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_remarks = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["workload"], condition=Q(status="PENDING"), name="transfer_one_pending_per_workload"
            ),
        ]
        indexes = [models.Index(fields=["status", "created_at"])]

    def __str__(self):
        return f"Transfer of workload {self.workload_id} to {self.proposed_assignee_id} ({self.status})"


class AppendOnlyQuerySet(models.QuerySet):
    """History must never be rewritten, so bulk changes are refused as well."""

    def update(self, **kwargs):
        raise RuntimeError("This history is append-only and cannot be updated.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise RuntimeError("This history is append-only and cannot be updated.")

    def delete(self):
        raise RuntimeError("This history is append-only and cannot be deleted.")


class AppendOnlyModel(models.Model):
    """A table that only ever grows: a saved row cannot be changed or deleted."""

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("This history is append-only and cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("This history is append-only and cannot be deleted.")


class LeaveApprovalLog(AppendOnlyModel):
    """The audit trail: one row for each decision, step or setup change. Rows are only ever added.

    Written inside the same transaction as the change it records (see ``core/audit.py``).
    """

    class Action(models.TextChoices):
        # The approved audit action list (decision D17).
        LEAVE_CREATED = "LEAVE_CREATED"
        LEAVE_UPDATED = "LEAVE_UPDATED"
        LEAVE_DELETED = "LEAVE_DELETED"
        LEAVE_DAY_CREATED = "LEAVE_DAY_CREATED"
        LEAVE_DAY_UPDATED = "LEAVE_DAY_UPDATED"
        WORKLOAD_ASSIGNED = "WORKLOAD_ASSIGNED"
        WORKLOAD_ACCEPTED = "WORKLOAD_ACCEPTED"
        WORKLOAD_REJECTED = "WORKLOAD_REJECTED"
        WORKLOAD_TRANSFERRED = "WORKLOAD_TRANSFERRED"
        HOD_APPROVED = "HOD_APPROVED", "Head of department approved"
        HOD_REJECTED = "HOD_REJECTED", "Head of department rejected"
        PRINCIPAL_APPROVED = "PRINCIPAL_APPROVED", "Principal approved"
        PRINCIPAL_REJECTED = "PRINCIPAL_REJECTED", "Principal rejected"
        PRINCIPAL_AUTO_APPROVED = "PRINCIPAL_AUTO_APPROVED"
        LEAVE_APPROVED = "LEAVE_APPROVED"
        LEAVE_REJECTED = "LEAVE_REJECTED"
        LEAVE_CANCELLED = "LEAVE_CANCELLED"
        LEAVE_PARTIALLY_REVERSED = "LEAVE_PARTIALLY_REVERSED"
        HOLIDAY_ADDED = "HOLIDAY_ADDED"
        HOLIDAY_ADJUSTED = "HOLIDAY_ADJUSTED"
        HOLIDAY_DELETED = "HOLIDAY_DELETED"
        BALANCE_CREATED = "BALANCE_CREATED"
        BALANCE_DEDUCTED = "BALANCE_DEDUCTED"
        BALANCE_RESTORED = "BALANCE_RESTORED"
        BALANCE_ADJUSTED = "BALANCE_ADJUSTED"
        ACADEMIC_YEAR_ACTIVATED = "ACADEMIC_YEAR_ACTIVATED"
        STAFF_ROLE_CHANGED = "STAFF_ROLE_CHANGED"
        # Added on Day 11 so that every former console audit line has a name (spec section 13:
        # "add explicit audit action values where needed and document them").
        ACADEMIC_YEAR_CREATED = "ACADEMIC_YEAR_CREATED"
        ACADEMIC_YEAR_UPDATED = "ACADEMIC_YEAR_UPDATED"
        HOLIDAY_UPDATED = "HOLIDAY_UPDATED"
        POLICY_UPDATED = "POLICY_UPDATED"
        STAFF_CREATED = "STAFF_CREATED"
        STAFF_UPDATED = "STAFF_UPDATED"
        STAFF_ACTIVE_CHANGED = "STAFF_ACTIVE_CHANGED"
        STAFF_PASSWORD_RESET = "STAFF_PASSWORD_RESET"
        PASSWORD_CHANGED = "PASSWORD_CHANGED"
        PASSWORD_RESET = "PASSWORD_RESET"
        STAFF_IMPORTED = "STAFF_IMPORTED"
        # Changes request 4: timetable and transfer requests.
        LECTURE_CREATED = "LECTURE_CREATED"
        LECTURE_UPDATED = "LECTURE_UPDATED"
        TIMETABLE_IMPORTED = "TIMETABLE_IMPORTED"
        WORKLOAD_TRANSFER_REQUESTED = "WORKLOAD_TRANSFER_REQUESTED"
        WORKLOAD_TRANSFER_APPROVED = "WORKLOAD_TRANSFER_APPROVED"
        WORKLOAD_TRANSFER_REJECTED = "WORKLOAD_TRANSFER_REJECTED"
        WORKLOAD_TRANSFER_CANCELLED = "WORKLOAD_TRANSFER_CANCELLED"

    # Empty for setup events (holidays, staff, policy ...) that belong to no leave.
    leave = models.ForeignKey(
        LeaveApplication, on_delete=models.PROTECT, null=True, blank=True, related_name="approval_logs"
    )
    # What a non-leave event is about, in words, for example "Holiday: Founders Day".
    target = models.CharField(max_length=120, blank=True)
    # Decision D17: the state before and after the change, as JSON (never secrets).
    before = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    after = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    action_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="leave_approval_logs",
    )
    action = models.CharField(max_length=30, choices=Action)
    remarks = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    is_deleted = models.BooleanField(default=False)  # in the spec; nothing sets it

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["leave", "created_at"])]

    def __str__(self):
        return f"{self.action} on leave {self.leave_id}"


class BalanceTransaction(AppendOnlyModel):
    """The balance ledger: every change to ``StaffLeaveBalance.used`` leaves a row here.

    ``amount`` is always positive; the type says which way the balance moved. A paid
    day can be deducted once and restored once, which the unique constraint enforces
    even if two requests race.
    """

    class Type(models.TextChoices):
        DEDUCT = "DEDUCT", "Deducted"
        RESTORE = "RESTORE", "Restored"
        ADJUST = "ADJUST", "Adjusted"

    balance = models.ForeignKey(StaffLeaveBalance, on_delete=models.PROTECT, related_name="transactions")
    leave = models.ForeignKey(
        LeaveApplication, on_delete=models.PROTECT, null=True, blank=True, related_name="balance_transactions"
    )
    leave_day = models.ForeignKey(
        LeaveDay, on_delete=models.PROTECT, null=True, blank=True, related_name="balance_transactions"
    )
    type = models.CharField(max_length=10, choices=Type)
    amount = models.DecimalField(max_digits=5, decimal_places=1)
    # The days remaining (total minus used) just before and just after this row.
    balance_before = models.DecimalField(max_digits=5, decimal_places=1)
    balance_after = models.DecimalField(max_digits=5, decimal_places=1)
    remarks = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="balance_transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["leave_day", "type"],
                condition=Q(leave_day__isnull=False, type__in=["DEDUCT", "RESTORE"]),
                name="balancetx_one_per_day_and_type",
            ),
            models.CheckConstraint(condition=Q(amount__gt=0), name="balancetx_amount_positive"),
            models.CheckConstraint(
                condition=Q(type="ADJUST") | Q(leave_day__isnull=False), name="balancetx_day_needs_leave_day"
            ),
        ]
        indexes = [models.Index(fields=["balance", "created_at"])]

    def __str__(self):
        return f"{self.type} {self.amount} on balance {self.balance_id}"


class Notification(models.Model):
    """An alert for one person (decision D15): the in-app row is written with the change itself,
    the email goes out only after the transaction commits, and a failed email changes nothing."""

    class Kind(models.TextChoices):
        REVIEW_NEEDED = "REVIEW_NEEDED", "Waiting for your decision"
        COVER_REQUESTED = "COVER_REQUESTED", "Cover requested"
        COVER_ANSWERED = "COVER_ANSWERED", "Cover answered"
        COVER_CLOSED = "COVER_CLOSED", "Cover request closed"
        LEAVE_PROGRESS = "LEAVE_PROGRESS", "Leave moved on"
        LEAVE_APPROVED = "LEAVE_APPROVED", "Leave approved"
        LEAVE_REJECTED = "LEAVE_REJECTED", "Leave rejected"
        LEAVE_CANCELLED = "LEAVE_CANCELLED", "Leave cancelled"
        DAYS_REVERSED = "DAYS_REVERSED", "Days reversed"
        HOLIDAY_ADJUSTED = "HOLIDAY_ADJUSTED", "Holiday adjustment"
        TRANSFER_REQUESTED = "TRANSFER_REQUESTED", "Transfer requested"
        TRANSFER_DECIDED = "TRANSFER_DECIDED", "Transfer decided"
        LEAVE_SUBMITTED = "LEAVE_SUBMITTED", "Leave submitted"
        BALANCE_UPDATED = "BALANCE_UPDATED", "Balance updated"
        COVER_COMPLETED = "COVER_COMPLETED", "Cover completed"
        WORKLOAD_CONFLICT = "WORKLOAD_CONFLICT", "Workload conflict"

    class EmailStatus(models.TextChoices):
        PENDING = "PENDING", "Waiting to send"
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"
        SKIPPED = "SKIPPED", "No email address"

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="notifications")
    kind = models.CharField(max_length=20, choices=Kind)
    title = models.CharField(max_length=120)
    message = models.CharField(max_length=400)
    leave = models.ForeignKey(
        LeaveApplication, on_delete=models.SET_NULL, null=True, blank=True, related_name="notifications"
    )
    url = models.CharField(max_length=200, blank=True)  # a path on this site, never an outside address
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    email_status = models.CharField(max_length=10, choices=EmailStatus, default=EmailStatus.PENDING)
    email_sent_at = models.DateTimeField(null=True, blank=True)
    email_error = models.CharField(max_length=200, blank=True)
    # What was really sent and to whom, kept on the row so the email history stays true even if the person's
    # address or the wording changes later (changes request 9).
    email_to = models.CharField(max_length=254, blank=True)
    email_subject = models.CharField(max_length=200, blank=True)
    email_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["recipient", "is_read", "created_at"])]

    def __str__(self):
        return f"{self.kind} for user {self.recipient_id}"
