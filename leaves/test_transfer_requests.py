"""Changes request 4B: the covering colleague asks for a transfer; an authority decides; the new colleague accepts."""
import datetime
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.urls import reverse

from core.testutils import make_staff
from core.validation import DomainError
from leaves import approvals, reversal, transfer, transfer_requests as tr, workload
from leaves.models import LeaveApplication, LeaveApprovalLog, LeaveWorkload, Notification, WorkloadTransferRequest
from leaves.testutils import MON, TUE, TimetableTestCase

Status = LeaveApplication.Status
RStatus = WorkloadTransferRequest.Status


class RequestBase(TimetableTestCase):
    TODAY = MON

    def setUp(self):
        super().setUp()
        self.today = mock.patch("leaves.transfer.today", return_value=self.TODAY)
        self.today.start()
        self.addCleanup(self.today.stop)
        self.leave = self.full_cover()          # HOD_PENDING
        self.mon_row = self.rows(self.leave, lecture=self.mon_am).get()      # Chitra, 09:00
        self.lab_row = self.rows(self.leave, lecture=self.mon_lab).get()     # Chitra, 14:00
        self.tue_row = self.rows(self.leave, lecture=self.tue).get()         # Ben, Tuesday

    def ask(self, row=None, to=None, person=None, reason="I have a clash", **extra):
        row = row or self.tue_row
        to = to or self.chitra
        person = person or row.assigned_staff
        data = {"assignee": str(to.pk), "reason": reason}
        data.update(extra)
        return tr.request_transfer(workload_row=row, data=data, actor=person.user)

    def decide(self, request, decision="approve", person=None, remarks=""):
        return tr.decide_transfer(
            transfer_request=request, decision=decision, remarks=remarks, actor=(person or self.hod).user)

    def approve_leave(self):
        approvals.decide_leave(application=self.leave, decision="approve", remarks="", actor=self.hod.user)
        approvals.decide_leave(application=self.leave, decision="approve", remarks="", actor=self.principal.user)
        self.leave.refresh_from_db()

    def status(self, leave=None):
        leave = leave or self.leave
        leave.refresh_from_db()
        return leave.status


class RequestingTests(RequestBase):
    def test_a_request_is_created_and_the_cover_stays_accepted(self):
        req = self.ask()
        self.assertEqual((req.status, req.proposed_assignee, req.requested_by), (RStatus.PENDING, self.chitra, self.ben.user))
        self.tue_row.refresh_from_db()
        self.assertEqual(self.tue_row.status, "ACCEPTED")
        self.assertEqual(self.status(), Status.HOD_PENDING)

    def test_it_is_audited(self):
        self.ask()
        row = LeaveApprovalLog.objects.get(action="WORKLOAD_TRANSFER_REQUESTED")
        self.assertEqual((row.leave, row.action_by, row.remarks), (self.leave, self.ben.user, "I have a clash"))
        self.assertEqual(row.after["to"], "Chitra")

    def test_the_head_the_colleague_proposed_and_the_applicant_are_told(self):
        self.ask()
        self.assertTrue(Notification.objects.filter(recipient=self.hod.user, kind="TRANSFER_REQUESTED").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.chitra.user, kind="TRANSFER_REQUESTED").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.asha.user, kind="TRANSFER_REQUESTED").exists())
        self.assertFalse(Notification.objects.filter(recipient=self.ben.user, kind="TRANSFER_REQUESTED").exists())

    def test_only_the_covering_colleague_can_ask(self):
        for person in (self.chitra, self.asha, self.hod, self.principal):
            with self.assertRaises(PermissionDenied):
                self.ask(person=person)
        self.assertEqual(WorkloadTransferRequest.objects.count(), 0)

    def test_the_administrator_cannot_ask_either(self):
        with self.assertRaises(PermissionDenied):
            tr.request_transfer(workload_row=self.tue_row, data={"assignee": str(self.chitra.pk), "reason": "x"}, actor=self.admin)

    def test_only_accepted_cover_can_be_transferred(self):
        leave = self.apply(self.chitra, start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assertEqual(leave.status, Status.WORKLOAD_PENDING)
        # Chitra has no timetable: whole-date cover. Ask Ben to cover; he has not answered yet.
        self.assign(leave, self.ben)
        row = self.rows(leave).get()
        with self.assertRaises(DomainError):
            self.ask(row=row, to=self.hod)

    def test_a_reason_is_required(self):
        for reason in ("", "  "):
            with self.assertRaises(DomainError) as ctx:
                self.ask(reason=reason)
            self.assertIn("reason", ctx.exception.errors)

    def test_who_may_be_proposed(self):
        dev = make_staff("dev", self.maths)
        gone = make_staff("gone", self.physics, is_active=False)
        for target in (self.asha, self.ben, dev, gone):  # the applicant, himself, another department, inactive
            with self.assertRaises(DomainError, msg=target):
                self.ask(to=target)
        with self.assertRaises(DomainError):
            tr.request_transfer(workload_row=self.tue_row, data={"assignee": "", "reason": "x"}, actor=self.ben.user)
        self.assertEqual(WorkloadTransferRequest.objects.count(), 0)

    def test_the_proposed_colleague_must_be_free_at_that_time(self):
        with self.assertRaises(DomainError) as ctx:
            self.ask(row=self.mon_row, to=self.ben)  # Ben teaches at 09:00 on Mondays
        self.assertIn("has a lecture at this time", ctx.exception.message)
        self.assertEqual(WorkloadTransferRequest.objects.count(), 0)
        self.ask(row=self.lab_row, to=self.ben)       # but he is free for the afternoon lab

    def test_a_colleague_who_is_on_leave_that_day_cannot_be_proposed(self):
        self.apply(self.hod, start_date=TUE.isoformat(), end_date=TUE.isoformat(), requires_workload="")
        with self.assertRaises(DomainError):
            self.ask(to=self.hod)

    def test_only_one_pending_request_per_cover(self):
        self.ask()
        with self.assertRaises(DomainError):
            self.ask(to=self.hod)
        self.assertEqual(WorkloadTransferRequest.objects.count(), 1)

    def test_past_lectures_cannot_be_transferred_but_today_and_later_can(self):
        for day, ok in ((TUE, False), (MON, True)):
            with mock.patch("leaves.transfer.today", return_value=day if not ok else MON):
                if ok:
                    self.ask(row=self.lab_row, to=self.hod)
                else:
                    with self.assertRaises(DomainError) as ctx:
                        self.ask(row=self.mon_row, to=self.hod)
                    self.assertIn("already passed", ctx.exception.message)
        self.assertEqual(WorkloadTransferRequest.objects.count(), 1)

    def test_today_itself_is_allowed(self):
        with mock.patch("leaves.transfer.today", return_value=TUE):
            self.ask()

    def test_allowed_while_the_leave_is_still_open_or_approved_only(self):
        self.approve_leave()
        self.ask()
        LeaveWorkload.objects.filter(pk=self.lab_row.pk).update(status="ACCEPTED")
        LeaveApplication.objects.filter(pk=self.leave.pk).update(status="CANCELLED")
        with self.assertRaises(DomainError):
            self.ask(row=self.lab_row, to=self.hod)

    def test_a_reversed_day_cannot_be_transferred(self):
        self.approve_leave()
        with mock.patch("leaves.reversal.today", return_value=MON):
            reversal.reverse_days(application=self.leave, data={"days": [str(self.tue_row.leave_day_id)], "remarks": "No"}, actor=self.principal.user)
        with self.assertRaises(DomainError):
            self.ask()

    def test_a_pending_request_freezes_the_cover(self):
        self.approve_leave()
        self.ask()
        with self.assertRaises(DomainError):
            transfer.transfer_workloads(
                application=self.leave, actor=self.hod.user,
                data={"assignee": str(self.chitra.pk), "workloads": [str(self.tue_row.pk)], "remarks": "x"})
        self.assertTrue(workload.is_locked(self.tue_row))
        self.assertIn("transfer request", transfer_message(self))


def transfer_message(case):
    try:
        transfer.transfer_workloads(
            application=case.leave, actor=case.hod.user,
            data={"assignee": str(case.chitra.pk), "workloads": [str(case.tue_row.pk)], "remarks": "x"})
    except DomainError as exc:
        return exc.message
    return ""


class DecidingTests(RequestBase):
    def setUp(self):
        super().setUp()
        self.req = self.ask()

    def test_approval_moves_the_cover_and_the_new_colleague_must_accept(self):
        self.decide(self.req)
        self.req.refresh_from_db()
        self.tue_row.refresh_from_db()
        self.assertEqual(self.req.status, RStatus.APPROVED)
        self.assertEqual((self.req.decided_by, self.req.decided_at is not None), (self.hod.user, True))
        self.assertEqual(self.tue_row.status, "TRANSFERRED")
        new = LeaveWorkload.objects.get(transferred_from=self.tue_row)
        self.assertEqual((new.assigned_staff, new.status, new.lecture, new.start_time), (self.chitra, "PENDING", self.tue, datetime.time(11, 0)))

    def test_the_leave_goes_back_to_workload_until_the_new_colleague_accepts(self):
        self.decide(self.req)
        self.assertEqual(self.status(), Status.WORKLOAD_PENDING)
        new = LeaveWorkload.objects.get(transferred_from=self.tue_row)
        workload.decide_workload(workload=new, decision="accept", remarks="", actor=self.chitra.user)
        self.assertEqual(self.status(), Status.HOD_PENDING)

    def test_on_an_approved_leave_it_stays_approved(self):
        self.approve_leave()
        self.decide(self.req)
        self.assertEqual(self.status(), Status.APPROVED)
        new = LeaveWorkload.objects.get(transferred_from=self.tue_row)
        workload.decide_workload(workload=new, decision="accept", remarks="", actor=self.chitra.user)
        new.refresh_from_db()
        self.assertEqual(new.status, "ACCEPTED")
        self.assertEqual(self.status(), Status.APPROVED)

    def test_at_the_principal_stage_it_goes_back_too(self):
        approvals.decide_leave(application=self.leave, decision="approve", remarks="", actor=self.hod.user)
        self.decide(self.req, person=self.principal)
        self.assertEqual(self.status(), Status.WORKLOAD_PENDING)

    def test_the_new_colleague_rejecting_leaves_the_lecture_open_and_the_leave_in_workload(self):
        self.decide(self.req)
        new = LeaveWorkload.objects.get(transferred_from=self.tue_row)
        workload.decide_workload(workload=new, decision="reject", remarks="Cannot", actor=self.chitra.user)
        self.assertEqual(self.status(), Status.WORKLOAD_PENDING)  # not rejected: it was a hand-over
        new.refresh_from_db()
        self.assertEqual(new.status, "REJECTED")
        # The applicant can pick someone for that lecture again from the table.
        self.cover(self.leave, {self.tue: self.hod})
        self.assertEqual(self.rows(self.leave, lecture=self.tue, status="PENDING").count(), 1)

    def test_rejecting_after_approval_of_the_leave_keeps_it_approved(self):
        self.approve_leave()
        self.decide(self.req)
        new = LeaveWorkload.objects.get(transferred_from=self.tue_row)
        workload.decide_workload(workload=new, decision="reject", remarks="Cannot", actor=self.chitra.user)
        self.assertEqual(self.status(), Status.APPROVED)

    def test_approval_is_audited_and_told(self):
        self.decide(self.req, remarks="Fine")
        actions = list(LeaveApprovalLog.objects.filter(leave=self.leave, action__startswith="WORKLOAD_TRANSFER").values_list("action", flat=True))
        self.assertIn("WORKLOAD_TRANSFER_APPROVED", actions)
        self.assertTrue(LeaveApprovalLog.objects.filter(action="WORKLOAD_TRANSFERRED", leave=self.leave).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.ben.user, kind="TRANSFER_DECIDED").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.chitra.user, kind="COVER_REQUESTED").exists())
        self.assertFalse(Notification.objects.filter(recipient=self.ben.user, kind="COVER_CLOSED").exists())

    def test_rejection_needs_remarks_and_leaves_the_cover_with_the_colleague(self):
        with self.assertRaises(DomainError):
            self.decide(self.req, "reject", remarks="")
        self.decide(self.req, "reject", remarks="Not now")
        self.req.refresh_from_db()
        self.tue_row.refresh_from_db()
        self.assertEqual((self.req.status, self.req.decision_remarks), (RStatus.REJECTED, "Not now"))
        self.assertEqual(self.tue_row.status, "ACCEPTED")
        self.assertEqual(self.status(), Status.HOD_PENDING)
        self.assertTrue(LeaveApprovalLog.objects.filter(action="WORKLOAD_TRANSFER_REJECTED").exists())

    def test_after_a_rejection_a_new_request_may_be_made(self):
        self.decide(self.req, "reject", remarks="Not now")
        self.ask(to=self.hod)
        self.assertEqual(WorkloadTransferRequest.objects.filter(status="PENDING").count(), 1)

    def test_who_may_decide(self):
        for person in (self.ben, self.chitra, self.asha, self.maths_hod):
            with self.assertRaises(PermissionDenied, msg=person):
                self.decide(self.req, person=person)
        self.decide(self.req, person=self.principal)

    def test_the_administrator_may_decide(self):
        tr.decide_transfer(transfer_request=self.req, decision="approve", remarks="", actor=self.admin)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RStatus.APPROVED)

    def test_the_colleague_who_asked_never_decides_their_own_request(self):
        head_cover = self.apply(self.asha, start_date="2026-11-17", end_date="2026-11-17")
        # The head covers Asha's Tuesday lecture, then asks to transfer it: only the Principal can decide.
        self.cover(head_cover, {self.tue: self.hod})
        row = self.rows(head_cover).get()
        workload.decide_workload(workload=row, decision="accept", remarks="", actor=self.hod.user)
        own = tr.request_transfer(workload_row=row, data={"assignee": str(self.chitra.pk), "reason": "x"}, actor=self.hod.user)
        with self.assertRaises(PermissionDenied):
            self.decide(own, person=self.hod)
        self.decide(own, person=self.principal)

    def test_nobody_decides_a_request_on_their_own_leave(self):
        hod_leave = self.apply(self.hod, start_date=TUE.isoformat(), end_date=TUE.isoformat(), requires_workload="")
        self.assertFalse(tr.may_decide(self.hod.user, hod_leave))
        self.assertTrue(tr.may_decide(self.principal.user, hod_leave))
        self.assertFalse(tr.may_decide(self.principal.user, self.apply(self.principal, start_date=TUE.isoformat(), end_date=TUE.isoformat())))

    def test_a_decided_request_cannot_be_decided_again(self):
        self.decide(self.req)
        with self.assertRaises(DomainError):
            self.decide(self.req)
        with self.assertRaises(DomainError):
            self.decide(self.req, "reject", remarks="x")

    def test_a_bad_decision_word_is_refused(self):
        with self.assertRaises(DomainError):
            self.decide(self.req, "maybe")

    def test_it_is_checked_again_at_approval(self):
        # Chitra gets her own leave on Tuesday meanwhile, so she can no longer take the lecture.
        self.apply(self.chitra, start_date=TUE.isoformat(), end_date=TUE.isoformat(), requires_workload="")
        with self.assertRaises(DomainError):
            self.decide(self.req)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RStatus.PENDING)
        self.tue_row.refresh_from_db()
        self.assertEqual(self.tue_row.status, "ACCEPTED")

    def test_a_date_that_has_passed_by_then_cannot_be_approved(self):
        with mock.patch("leaves.transfer.today", return_value=datetime.date(2026, 11, 20)):
            with self.assertRaises(DomainError):
                self.decide(self.req)

    def test_two_approvals_in_a_row_move_it_once(self):
        self.decide(self.req)
        try:
            self.decide(self.req)
        except DomainError:
            pass
        self.assertEqual(LeaveWorkload.objects.filter(transferred_from=self.tue_row).count(), 1)


class CancellingAndClosingTests(RequestBase):
    def setUp(self):
        super().setUp()
        self.req = self.ask()

    def test_the_colleague_takes_the_request_back(self):
        tr.cancel_transfer_request(transfer_request=self.req, actor=self.ben.user)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RStatus.CANCELLED)
        self.assertFalse(workload.is_locked(self.tue_row) and workload.has_pending_transfer(self.tue_row))
        self.assertTrue(LeaveApprovalLog.objects.filter(action="WORKLOAD_TRANSFER_CANCELLED").exists())

    def test_nobody_else_can_take_it_back(self):
        for person in (self.chitra, self.hod, self.principal, self.asha):
            with self.assertRaises(PermissionDenied):
                tr.cancel_transfer_request(transfer_request=self.req, actor=person.user)

    def test_a_decided_request_cannot_be_taken_back(self):
        self.decide(self.req)
        with self.assertRaises(DomainError):
            tr.cancel_transfer_request(transfer_request=self.req, actor=self.ben.user)

    def test_reversing_the_day_cancels_the_waiting_request(self):
        self.approve_leave()
        with mock.patch("leaves.reversal.today", return_value=MON):
            reversal.reverse_days(application=self.leave, data={"days": [str(self.tue_row.leave_day_id)], "remarks": "No"}, actor=self.principal.user)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RStatus.CANCELLED)
        self.assertIn("closed", self.req.decision_remarks)
        with self.assertRaises(DomainError):
            self.decide(self.req)

    def test_the_database_allows_one_pending_request_per_cover(self):
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkloadTransferRequest.objects.create(
                workload=self.tue_row, requested_by=self.ben.user, proposed_assignee=self.hod, reason="x")


class DirectHandOverKeepsTheLectureTests(RequestBase):
    def test_a_direct_hand_over_of_two_lectures_on_one_day_to_one_colleague(self):
        # Both of Chitra's Monday lectures go to the head: allowed because they are different lectures.
        self.approve_leave()
        rows = [self.mon_row, self.lab_row]
        new = transfer.transfer_workloads(
            application=self.leave, actor=self.principal.user,
            data={"assignee": str(self.hod.pk), "workloads": [str(r.pk) for r in rows], "remarks": "Reorganised"})
        self.assertEqual({n.lecture_id for n in new}, {self.mon_am.pk, self.mon_lab.pk})

    def test_a_direct_hand_over_to_someone_busy_at_that_time_is_refused(self):
        self.approve_leave()
        with self.assertRaises(DomainError):
            transfer.transfer_workloads(
                application=self.leave, actor=self.principal.user,
                data={"assignee": str(self.ben.pk), "workloads": [str(self.mon_row.pk)], "remarks": "x"})


class TransferPagesTests(RequestBase):
    def test_the_inbox_offers_a_transfer_for_accepted_cover(self):
        self.sign_in(self.ben)
        page = self.client.get(reverse("workload_inbox") + "?status=").content.decode()
        self.assertIn("Request transfer", page)
        self.assertIn(reverse("transfer_request_new", args=[self.tue_row.pk]), page)

    def test_the_form_lists_free_colleagues_and_disables_busy_ones(self):
        self.sign_in(self.chitra)
        page = self.client.get(reverse("transfer_request_new", args=[self.mon_row.pk])).content.decode()
        self.assertIn("Ben (has a lecture at this time)", page)
        self.assertIn("HOD", page.upper())

    def test_submitting_the_form(self):
        self.sign_in(self.ben)
        r = self.client.post(reverse("transfer_request_new", args=[self.tue_row.pk]), {"assignee": self.chitra.pk, "reason": "Clash"})
        self.assertRedirects(r, reverse("workload_inbox"))
        self.assertEqual(WorkloadTransferRequest.objects.get().status, "PENDING")

    def test_form_errors_keep_the_typed_values(self):
        self.sign_in(self.chitra)
        r = self.client.post(reverse("transfer_request_new", args=[self.mon_row.pk]), {"assignee": self.ben.pk, "reason": "Typed reason"})
        self.assertContains(r, "has a lecture at this time.")
        self.assertContains(r, "Typed reason")
        self.assertEqual(WorkloadTransferRequest.objects.count(), 0)

    def test_someone_elses_cover_is_a_404(self):
        self.sign_in(self.chitra)
        self.assertEqual(self.client.get(reverse("transfer_request_new", args=[self.tue_row.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("transfer_request_new", args=[self.tue_row.pk]), {"assignee": self.hod.pk, "reason": "x"}).status_code, 404)

    def test_the_inbox_shows_a_pending_request_and_lets_it_be_taken_back(self):
        req = self.ask()
        self.sign_in(self.ben)
        page = self.client.get(reverse("workload_inbox") + "?status=").content.decode()
        self.assertIn("Transfer requested", page)
        self.assertNotIn(reverse("transfer_request_new", args=[self.tue_row.pk]), page)
        self.client.post(reverse("transfer_request_cancel", args=[req.pk]))
        req.refresh_from_db()
        self.assertEqual(req.status, "CANCELLED")

    def test_someone_else_cannot_take_it_back_through_the_page(self):
        req = self.ask()
        self.sign_in(self.hod)
        self.assertEqual(self.client.post(reverse("transfer_request_cancel", args=[req.pk])).status_code, 404)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")

    def test_the_queue_is_for_heads_the_principal_and_the_administrator(self):
        url = reverse("transfer_queue")
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        for person in (self.asha, self.ben, self.chitra):
            self.sign_in(person)
            self.assertEqual(self.client.get(url).status_code, 403, person)
        for person in (self.hod, self.maths_hod, self.principal):
            self.sign_in(person)
            self.assertEqual(self.client.get(url).status_code, 200, person)
        from core.testutils import login
        self.client.logout()
        login(self.client, self.admin)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_each_head_sees_only_their_own_department(self):
        self.ask()
        for person, sees in ((self.hod, True), (self.principal, True), (self.maths_hod, False)):
            self.sign_in(person)
            page = self.client.get(reverse("transfer_queue")).content.decode()
            self.assertEqual("Approve" in page, sees, person)

    def test_approving_through_the_queue(self):
        req = self.ask()
        self.sign_in(self.hod)
        r = self.client.post(reverse("transfer_decide", args=[req.pk]), {"decision": "approve"})
        self.assertRedirects(r, reverse("transfer_queue"))
        req.refresh_from_db()
        self.assertEqual(req.status, "APPROVED")

    def test_rejecting_through_the_queue_needs_remarks(self):
        req = self.ask()
        self.sign_in(self.hod)
        self.client.post(reverse("transfer_decide", args=[req.pk]), {"decision": "reject", "remarks": ""})
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
        self.client.post(reverse("transfer_decide", args=[req.pk]), {"decision": "reject", "remarks": "No"})
        req.refresh_from_db()
        self.assertEqual(req.status, "REJECTED")

    def test_another_departments_head_gets_a_404_when_deciding(self):
        req = self.ask()
        self.sign_in(self.maths_hod)
        self.assertEqual(self.client.post(reverse("transfer_decide", args=[req.pk]), {"decision": "approve"}).status_code, 404)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")

    def test_a_colleague_cannot_decide_through_the_page(self):
        req = self.ask()
        self.sign_in(self.chitra)
        self.assertEqual(self.client.post(reverse("transfer_decide", args=[req.pk]), {"decision": "approve"}).status_code, 404)

    def test_the_leave_page_shows_the_waiting_transfer(self):
        self.ask()
        self.sign_in(self.asha)
        self.assertIn("Transfer requested", self.client.get(reverse("leave_detail", args=[self.leave.pk])).content.decode())

    def test_get_is_not_allowed_on_decide_and_cancel(self):
        req = self.ask()
        self.sign_in(self.hod)
        self.assertEqual(self.client.get(reverse("transfer_decide", args=[req.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse("transfer_request_cancel", args=[req.pk])).status_code, 405)
