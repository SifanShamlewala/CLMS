"""Changes request 4B and 4C: accepted cover and cover on an approved leave are locked in the backend."""
import datetime
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.urls import reverse

from core.validation import DomainError
from leaves import approvals, cancellation, editing, reversal, transfer, workload
from leaves.models import LeaveApplication, LeaveApprovalLog, LeaveWorkload
from leaves.testutils import FRI, MON, TUE, WED, TimetableTestCase

Status = LeaveApplication.Status


class LockBase(TimetableTestCase):
    def setUp(self):
        super().setUp()
        for target in ("leaves.transfer.today", "leaves.reversal.today"):
            patcher = mock.patch(target, return_value=MON)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.leave = self.full_cover()  # HOD_PENDING, every lecture accepted
        self.row = self.rows(self.leave, lecture=self.mon_am).get()
        self.tue_row = self.rows(self.leave, lecture=self.tue).get()

    def to_principal(self):
        approvals.decide_leave(application=self.leave, decision="approve", remarks="", actor=self.hod.user)
        self.leave.refresh_from_db()

    def approve(self):
        if self.leave.status == Status.HOD_PENDING:
            self.to_principal()
        approvals.decide_leave(application=self.leave, decision="approve", remarks="", actor=self.principal.user)
        self.leave.refresh_from_db()

    def snapshot(self):
        return list(LeaveWorkload.objects.order_by("pk").values_list("pk", "status", "is_deleted", "assigned_staff_id"))


class AcceptedCoverIsLockedTests(LockBase):
    def stages(self):
        yield "HOD_PENDING", lambda: None
        yield "PRINCIPAL_PENDING", self.to_principal
        yield "APPROVED", self.approve

    def test_an_accepted_colleague_cannot_reject_in_any_stage(self):
        for name, advance in self.stages():
            advance()
            before = self.snapshot()
            with self.assertRaises(DomainError, msg=name) as ctx:
                workload.decide_workload(workload=self.row, decision="reject", remarks="Changed my mind", actor=self.chitra.user)
            self.assertIn("can't be rejected or cancelled", ctx.exception.message)
            self.assertEqual(self.snapshot(), before, name)
            self.leave.refresh_from_db()
            self.assertEqual(self.leave.status, name)

    def test_accepting_again_is_refused_too(self):
        with self.assertRaises(DomainError):
            workload.decide_workload(workload=self.row, decision="accept", remarks="", actor=self.chitra.user)

    def test_the_applicant_cannot_withdraw_accepted_cover_in_any_stage(self):
        for name, advance in self.stages():
            advance()
            with self.assertRaises(DomainError, msg=name) as ctx:
                workload.remove_workload(workload=self.row, actor=self.asha.user)
            self.assertIn("hasn't been answered", ctx.exception.message)
            self.row.refresh_from_db()
            self.assertFalse(self.row.is_deleted)
            self.assertEqual(self.row.status, "ACCEPTED")

    def test_nobody_else_can_answer_or_withdraw_it(self):
        for person in (self.ben, self.hod, self.principal):
            with self.assertRaises(PermissionDenied):
                workload.decide_workload(workload=self.row, decision="reject", remarks="x", actor=person.user)
        for person in (self.chitra, self.hod, self.principal, self.ben):
            with self.assertRaises(PermissionDenied):
                workload.remove_workload(workload=self.row, actor=person.user)

    def test_rejecting_through_the_page_changes_nothing(self):
        before = self.snapshot()
        self.sign_in(self.chitra)
        r = self.client.post(reverse("workload_decide", args=[self.row.pk]), {"decision": "reject", "remarks": "No"}, follow=True)
        self.assertContains(r, "can&#x27;t be rejected or cancelled")
        self.assertEqual(self.snapshot(), before)
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.status, Status.HOD_PENDING)

    def test_withdrawing_through_the_page_changes_nothing(self):
        before = self.snapshot()
        self.sign_in(self.asha)
        self.client.post(reverse("workload_remove", args=[self.row.pk]))
        self.assertEqual(self.snapshot(), before)

    def test_someone_elses_row_is_a_404_through_the_page(self):
        self.sign_in(self.ben)
        self.assertEqual(self.client.post(reverse("workload_decide", args=[self.row.pk]), {"decision": "reject", "remarks": "x"}).status_code, 404)

    def test_the_inbox_offers_no_reject_button_for_accepted_cover(self):
        self.sign_in(self.chitra)
        page = self.client.get(reverse("workload_inbox") + "?status=").content.decode()
        self.assertNotIn('value="reject"', page)
        self.assertIn("can't be rejected or cancelled", page)

    def test_the_applicant_cannot_cancel_or_delete_once_cover_is_accepted(self):
        with self.assertRaises(DomainError):
            cancellation.cancel_leave(application=self.leave, remarks="", actor=self.asha.user)
        with self.assertRaises(DomainError):
            editing.delete_application(application=self.leave, remarks="", actor=self.asha.user)
        self.assertFalse(editing.can_edit(self.leave))

    def test_is_locked_reflects_the_rule(self):
        self.assertTrue(workload.is_locked(self.row))
        pending = self.rows(self.apply(self.chitra, start_date=WED.isoformat(), end_date=WED.isoformat()))
        self.assertFalse(pending.exists())  # no lectures, so no rows


class PendingCoverCanStillBeWithdrawnTests(TimetableTestCase):
    def test_an_unanswered_request_can_be_withdrawn_and_is_not_locked(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        row = self.rows(leave).get()
        self.assertFalse(workload.is_locked(row))
        workload.remove_workload(workload=row, actor=self.asha.user)
        row.refresh_from_db()
        self.assertTrue(row.is_deleted)


class ApprovedLeaveIsLockedTests(LockBase):
    def setUp(self):
        super().setUp()
        self.approve()

    def test_the_leave_is_approved(self):
        self.assertEqual(self.leave.status, Status.APPROVED)
        self.assertTrue(all(w.status == "ACCEPTED" for w in self.rows(self.leave)))

    def test_the_applicant_cannot_add_or_change_cover(self):
        with self.assertRaises(DomainError):
            self.cover(self.leave, {self.mon_am: self.hod})
        with self.assertRaises(DomainError):
            workload.assign_workload(application=self.leave, data={"assignee": str(self.hod.pk), "dates": [MON.isoformat()]}, actor=self.asha.user)

    def test_a_pending_hand_over_row_can_be_answered_by_the_new_colleague(self):
        new = transfer.transfer_workloads(
            application=self.leave, actor=self.hod.user,
            data={"assignee": str(self.hod.pk), "workloads": [str(self.tue_row.pk)], "remarks": "Ben unwell"})[0]
        self.assertEqual(new.lecture, self.tue)
        self.assertEqual(new.slot_text, self.tue_row.slot_text)
        workload.decide_workload(workload=new, decision="accept", remarks="", actor=self.hod.user)
        new.refresh_from_db()
        self.assertEqual(new.status, "ACCEPTED")
        # The old row is history now, and the lecture still has exactly one live colleague.
        self.tue_row.refresh_from_db()
        self.assertEqual(self.tue_row.status, "TRANSFERRED")
        self.assertEqual(LeaveWorkload.objects.filter(lecture=self.tue, status__in=("PENDING", "ACCEPTED"), is_deleted=False).count(), 1)

    def test_a_pending_hand_over_row_cannot_be_withdrawn_by_the_applicant(self):
        new = transfer.transfer_workloads(
            application=self.leave, actor=self.hod.user,
            data={"assignee": str(self.hod.pk), "workloads": [str(self.tue_row.pk)], "remarks": "Ben unwell"})[0]
        with self.assertRaises(DomainError) as ctx:
            workload.remove_workload(workload=new, actor=self.asha.user)
        self.assertIn("approved, so its cover is locked", ctx.exception.message)
        self.assertEqual(workload.lock_message(new, self.leave), workload.APPROVED_LOCK)

    def test_the_lock_message_for_every_active_row(self):
        for row in self.rows(self.leave):
            self.assertIsNotNone(workload.lock_message(row, self.leave))

    def test_the_applicant_cannot_cancel_edit_or_delete(self):
        for call in (
            lambda: cancellation.cancel_leave(application=self.leave, remarks="", actor=self.asha.user),
            lambda: editing.delete_application(application=self.leave, remarks="", actor=self.asha.user),
            lambda: editing.edit_application(application=self.leave, data=self.payload(reason="Other"), actor=self.asha.user),
        ):
            with self.assertRaises(DomainError):
                call()
        self.assertEqual(self.rows(self.leave, status="ACCEPTED").count(), 3)

    def test_nobody_can_reject_the_leave_afterwards(self):
        for person in (self.hod, self.principal):
            with self.assertRaises(DomainError):
                approvals.decide_leave(application=self.leave, decision="reject", remarks="x", actor=person.user)
        self.assertEqual(self.rows(self.leave, status="ACCEPTED").count(), 3)

    def test_a_holiday_added_later_leaves_cover_alone(self):
        from academics import services as academic
        self.holiday(TUE, "Surprise holiday")
        from leaves.holiday_adjustment import adjust_for_holiday
        from academics.models import Holiday
        adjust_for_holiday(Holiday.objects.get(date=TUE), self.admin)
        self.tue_row.refresh_from_db()
        self.assertEqual(self.tue_row.status, "ACCEPTED")
        self.assertFalse(self.tue_row.is_deleted)

    def test_the_documented_exception_the_principal_reversing_a_day(self):
        reversal.reverse_days(application=self.leave, data={"days": [str(self.tue_row.leave_day_id)], "remarks": "Not needed"}, actor=self.principal.user)
        self.tue_row.refresh_from_db()
        self.assertEqual(self.tue_row.status, "CANCELLED")
        # The other days keep their locked cover.
        self.assertEqual(self.rows(self.leave, status="ACCEPTED").count(), 2)

    def test_the_lock_holds_through_the_pages(self):
        before = self.snapshot()
        self.sign_in(self.asha)
        self.client.post(reverse("workload_remove", args=[self.row.pk]))
        self.client.post(reverse("leave_cancel", args=[self.leave.pk]))
        self.client.post(reverse("leave_delete", args=[self.leave.pk]))
        slot_key = f"{self.row.leave_day_id}_{self.mon_am.pk}"
        self.client.post(reverse("workload_cover", args=[self.leave.pk]), {f"cover_{slot_key}": str(self.hod.pk)})
        self.sign_in(self.chitra)
        self.client.post(reverse("workload_decide", args=[self.row.pk]), {"decision": "reject", "remarks": "x"})
        self.assertEqual(self.snapshot(), before)
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.status, Status.APPROVED)
        self.assertFalse(self.leave.is_deleted)

    def test_no_new_audit_rows_for_refused_changes(self):
        count = LeaveApprovalLog.objects.count()
        for call in (
            lambda: workload.decide_workload(workload=self.row, decision="reject", remarks="x", actor=self.chitra.user),
            lambda: workload.remove_workload(workload=self.row, actor=self.asha.user),
        ):
            with self.assertRaises(DomainError):
                call()
        self.assertEqual(LeaveApprovalLog.objects.count(), count)
