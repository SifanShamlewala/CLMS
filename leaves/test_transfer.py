"""Handing approved cover over to another colleague (spec 8.5, decisions D51 and D60)."""
import datetime
from decimal import Decimal as D
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError

from core.testutils import make_admin
from core.validation import CONFLICT_MESSAGE, DomainError
from leaves import transfer, workload
from leaves.access import can_see_balance_details, can_view_application
from leaves.models import BalanceTransaction, LeaveApprovalLog, LeaveDay, LeaveWorkload, Notification
from leaves.testutils import NEXT_MON, NEXT_TUE, TransferTestCase

WS = LeaveWorkload.Status
WED18 = datetime.date(2026, 11, 18)
THU19 = datetime.date(2026, 11, 19)
FRI20 = datetime.date(2026, 11, 20)


def logs(leave, action):
    return list(LeaveApprovalLog.objects.filter(leave=leave, action=action).order_by("id"))


def alerts(person, kind):
    return list(Notification.objects.filter(recipient=person.user, kind=kind).order_by("id"))


class TransferTestBase(TransferTestCase):
    def moved_to(self, day):
        patcher = mock.patch("leaves.transfer.today", return_value=day)
        patcher.start()
        self.addCleanup(patcher.stop)

    def refuses(self, field, *args, **kwargs):
        """The transfer is refused with an error on ``field`` and nothing changes."""
        before = (LeaveWorkload.objects.count(), set(LeaveWorkload.objects.values_list("pk", "status")),
                  LeaveApprovalLog.objects.count())
        with self.assertRaises(DomainError) as ctx:
            self.transfer(*args, **kwargs)
        self.assertIn(field, ctx.exception.errors, ctx.exception.errors)
        after = (LeaveWorkload.objects.count(), set(LeaveWorkload.objects.values_list("pk", "status")),
                 LeaveApprovalLog.objects.count())
        self.assertEqual(before, after, "a refused transfer must change nothing")
        return ctx.exception.errors[field]


class TransferSuccessTests(TransferTestBase):
    def test_head_hands_one_date_to_a_colleague(self):
        old = self.row(NEXT_MON)
        new, = self.transfer([NEXT_MON], self.asha)
        old.refresh_from_db()
        self.assertEqual(old.status, WS.TRANSFERRED)
        self.assertEqual(
            (new.assigned_staff, new.date, new.status, new.transferred_from, new.assigned_by, new.leave_day),
            (self.asha, NEXT_MON, WS.PENDING, old, self.hod.user, old.leave_day),
        )
        self.assertFalse(new.is_deleted)
        self.chitra_leave.refresh_from_db()
        self.assertEqual(self.chitra_leave.status, "APPROVED")
        self.assertEqual(set(self.rows(self.chitra_leave, status=WS.ACCEPTED).values_list("date", flat=True)),
                         {NEXT_TUE, WED18, THU19, FRI20})

    def test_several_dates_move_together(self):
        new = self.transfer([NEXT_MON, NEXT_TUE, WED18], self.asha)
        self.assertEqual([r.date for r in new], [NEXT_MON, NEXT_TUE, WED18])
        self.assertEqual(self.rows(self.chitra_leave, status=WS.TRANSFERRED).count(), 3)

    def test_a_colleague_from_another_department_can_take_over(self):
        new, = self.transfer([NEXT_MON], self.dev)
        self.assertEqual(new.assigned_staff, self.dev)

    def test_the_principal_may_transfer(self):
        self.transfer([NEXT_MON], self.asha, person=self.principal)
        self.assertEqual(logs(self.chitra_leave, "WORKLOAD_TRANSFERRED")[0].action_by, self.principal.user)

    def test_the_administrator_may_transfer(self):
        from leaves import transfer as module
        admin = make_admin()
        module.transfer_workloads(
            application=self.chitra_leave,
            data={"assignee": str(self.asha.pk), "workloads": [str(self.row(NEXT_MON).pk)], "remarks": "Admin move"},
            actor=admin,
        )
        row = self.rows(self.chitra_leave, assigned_staff=self.asha).get()
        self.assertEqual(row.assigned_by, admin)

    def test_the_audit_trail_names_the_old_and_the_new_colleague(self):
        old = self.row(NEXT_MON)
        new, = self.transfer([NEXT_MON], self.asha, remarks="Ben is unwell")
        row, = logs(self.chitra_leave, "WORKLOAD_TRANSFERRED")
        self.assertEqual((row.action_by, row.remarks), (self.hod.user, "Ben is unwell"))
        self.assertEqual(row.before, {"assignee": "Ben", "date": "2026-11-16", "status": "ACCEPTED", "workload": old.pk})
        self.assertEqual(row.after["assignee"], "Asha")
        self.assertEqual((row.after["transferred_from"], row.after["workload"], row.after["status"]),
                         (old.pk, new.pk, "PENDING"))

    def test_one_audit_row_per_date(self):
        self.transfer([NEXT_MON, NEXT_TUE], self.asha)
        self.assertEqual(len(logs(self.chitra_leave, "WORKLOAD_TRANSFERRED")), 2)

    def test_everyone_affected_is_told_but_not_the_person_who_did_it(self):
        self.transfer([NEXT_MON, NEXT_TUE], self.asha, remarks="Ben is unwell")
        new, = alerts(self.asha, "COVER_REQUESTED")[-1:]
        self.assertIn("handed over to you", new.message)
        self.assertIn("Ben is unwell", new.message)
        away = alerts(self.ben, "COVER_CLOSED")[-1]
        self.assertIn("handed over to Asha", away.message)
        progress = alerts(self.chitra, "LEAVE_PROGRESS")[-1]
        self.assertIn("still need to accept", progress.message)
        for person in (self.hod,):
            self.assertFalse(Notification.objects.filter(recipient=person.user, message__contains="handed over").exists())

    def test_the_old_request_is_kept_as_history_and_linked_forward(self):
        old = self.row(NEXT_MON)
        new, = self.transfer([NEXT_MON], self.asha)
        self.assertEqual(list(old.transferred_to.all()), [new])
        self.assertFalse(LeaveWorkload.objects.get(pk=old.pk).is_deleted)

    def test_balance_and_days_are_untouched(self):
        ledger = BalanceTransaction.objects.count()
        days = list(self.chitra_leave.days.values_list("pk", "status", "is_lwp", "paid_deducted"))
        self.transfer([NEXT_MON], self.asha)
        self.assertEqual(BalanceTransaction.objects.count(), ledger)
        self.assertEqual(list(self.chitra_leave.days.values_list("pk", "status", "is_lwp", "paid_deducted")), days)

    def test_the_new_colleague_can_open_the_leave_but_not_its_balance(self):
        self.assertFalse(can_view_application(self.asha.user, self.chitra_leave))
        self.transfer([NEXT_MON], self.asha)
        self.assertTrue(can_view_application(self.asha.user, self.chitra_leave))
        self.assertFalse(can_see_balance_details(self.asha.user, self.chitra_leave))

    def test_the_workload_report_shows_the_hand_over(self):
        from reports import services
        from reports.scope import ReportScope
        self.transfer([NEXT_MON], self.asha)
        scope = ReportScope(self.principal.user)
        filters, _ = services.parse_filters(scope, {}, "workload")
        summary, detail = services.build("workload", scope, filters).tables
        ben = [r for r in summary.rows if r["employee_id"] == "EMP-ben"][0]
        asha = [r for r in summary.rows if r["employee_id"] == "EMP-asha"][0]
        self.assertEqual((ben["transferred"], asha["received"]), (1, 1))
        old = [r for r in detail.rows if r["employee_id"] == "EMP-ben" and r["date"] == NEXT_MON][0]
        self.assertEqual((old["status"], old["transferred_to"]), ("Transferred", "Asha"))

    def test_the_same_id_twice_counts_once(self):
        pk = str(self.row(NEXT_MON).pk)
        from leaves import transfer as module
        new = module.transfer_workloads(
            application=self.chitra_leave,
            data={"assignee": str(self.asha.pk), "workloads": [pk, pk], "remarks": "x"}, actor=self.hod.user,
        )
        self.assertEqual(len(new), 1)

    def test_today_itself_is_allowed_but_yesterday_is_not(self):
        self.moved_to(WED18)
        self.refuses("workloads", [NEXT_MON], self.asha)
        self.refuses("workloads", [NEXT_TUE], self.asha)
        new, = self.transfer([WED18], self.asha)
        self.assertEqual(new.date, WED18)


class TransferPermissionTests(TransferTestBase):
    def denied(self, person, **kw):
        with self.assertRaises(PermissionDenied):
            self.transfer([NEXT_MON], self.asha, person=person, **kw)
        self.assertEqual(self.rows(self.chitra_leave, status=WS.TRANSFERRED).count(), 0)

    def test_the_person_on_leave_cannot(self):
        self.denied(self.chitra)

    def test_the_colleague_being_replaced_cannot(self):
        self.denied(self.ben)

    def test_ordinary_staff_cannot(self):
        self.denied(self.asha)
        self.denied(self.dev)

    def test_the_head_of_another_department_cannot(self):
        self.denied(self.maths_hod)

    def test_an_inactive_head_cannot(self):
        self.hod.is_active = False
        self.hod.save()
        self.denied(self.hod)

    def test_a_head_cannot_hand_over_cover_for_their_own_leave(self):
        leave = self.apply(self.hod, start_date="2026-11-23", end_date="2026-11-23")
        self.assign(leave, self.ben)
        workload.decide_workload(workload=self.rows(leave).get(), decision="accept", remarks="", actor=self.ben.user)
        self.decide(leave, self.principal, "approve")
        leave.refresh_from_db()
        self.assertEqual(leave.status, "APPROVED")
        row = self.rows(leave).get()
        data = {"assignee": str(self.asha.pk), "workloads": [str(row.pk)], "remarks": "x"}
        with self.assertRaises(PermissionDenied):
            transfer.transfer_workloads(application=leave, data=data, actor=self.hod.user)
        transfer.transfer_workloads(application=leave, data=data, actor=self.principal.user)  # the Principal can
        self.assertEqual(self.rows(leave, status=WS.TRANSFERRED).count(), 1)

    def test_may_transfer_unit(self):
        leave = self.chitra_leave
        self.assertTrue(all(transfer.may_transfer(u, leave) for u in (self.hod.user, self.principal.user, make_admin())))
        self.assertFalse(any(transfer.may_transfer(u, leave) for u in (
            self.chitra.user, self.ben.user, self.asha.user, self.maths_hod.user, self.dev.user)))
        leave.is_deleted = True
        self.assertFalse(transfer.may_transfer(self.principal.user, leave))


class TransferRuleTests(TransferTestBase):
    def test_the_leave_must_be_approved(self):
        from leaves.models import LeaveApplication
        for status in ("WORKLOAD_PENDING", "HOD_PENDING", "PRINCIPAL_PENDING", "REJECTED", "CANCELLED"):
            LeaveApplication.objects.filter(pk=self.chitra_leave.pk).update(status=status)
            self.chitra_leave.refresh_from_db()
            self.assertIn("approved leave", self.refuses("form", [NEXT_MON], self.asha))

    def test_only_accepted_cover_can_move(self):
        LeaveWorkload.objects.filter(pk=self.row(NEXT_MON).pk).update(status=WS.PENDING)
        self.assertIn("Only accepted cover", self.refuses("workloads", [NEXT_MON], self.asha))

    def test_a_date_that_has_passed_is_refused(self):
        self.moved_to(WED18)
        self.assertIn("already passed", self.refuses("workloads", [NEXT_MON], self.asha))

    def test_a_reversed_day_cannot_be_handed_over(self):
        self.reverse([NEXT_MON], leave=self.chitra_leave)
        self.assertIn("Only accepted cover", self.refuses("workloads", [NEXT_MON], self.asha))

    def test_a_day_that_is_no_longer_approved_is_refused(self):
        LeaveDay.objects.filter(leave=self.chitra_leave, date=NEXT_MON).update(status=LeaveDay.Status.PENDING)
        self.assertIn("no longer part", self.refuses("workloads", [NEXT_MON], self.asha))

    def test_the_person_on_leave_cannot_be_the_new_colleague(self):
        self.assertIn("can't cover their own", self.refuses("assignee", [NEXT_MON], self.chitra))

    def test_an_inactive_colleague_is_refused(self):
        self.asha.is_active = False
        self.asha.save()
        self.assertIn("Choose a valid colleague", self.refuses("assignee", [NEXT_MON], self.asha))

    def test_a_colleague_with_a_switched_off_login_is_refused(self):
        self.asha.user.is_active = False
        self.asha.user.save()
        self.refuses("assignee", [NEXT_MON], self.asha)

    def test_the_colleague_already_covering_that_date_is_refused(self):
        self.assertIn("already covering", self.refuses("assignee", [NEXT_MON], self.ben))
        self.transfer([NEXT_MON], self.asha)
        LeaveWorkload.objects.create(
            leave_day=self.row(NEXT_TUE).leave_day, assigned_staff=self.asha, date=NEXT_TUE,
            status=WS.ACCEPTED, assigned_by=self.hod.user,
        )
        self.assertIn("already covering", self.refuses("assignee", [NEXT_TUE], self.asha))

    def test_a_colleague_on_leave_that_date_is_refused(self):
        self.approved(self.asha, start_date=NEXT_TUE.isoformat(), end_date=NEXT_TUE.isoformat())
        self.assertIn("is on leave", self.refuses("assignee", [NEXT_TUE], self.asha))

    def test_all_or_nothing_when_one_date_clashes(self):
        self.approved(self.asha, start_date=NEXT_TUE.isoformat(), end_date=NEXT_TUE.isoformat())
        self.refuses("assignee", [NEXT_MON, NEXT_TUE], self.asha)
        self.assertEqual(self.rows(self.chitra_leave, status=WS.ACCEPTED).count(), 5)

    def test_a_reason_is_required(self):
        self.assertIn("Reason is required", self.refuses("remarks", [NEXT_MON], self.asha, remarks=" "))

    def test_a_reason_has_a_length_limit(self):
        self.refuses("remarks", [NEXT_MON], self.asha, remarks="x" * 301)

    def test_at_least_one_date_is_needed(self):
        self.refuses("workloads", [], self.asha)

    def test_junk_ids_are_refused(self):
        from leaves import transfer as module
        for bad in (["abc"], ["-1"], ["99999"]):
            with self.assertRaises(DomainError) as ctx:
                module.transfer_workloads(
                    application=self.chitra_leave, actor=self.hod.user,
                    data={"assignee": str(self.asha.pk), "workloads": bad, "remarks": "x"},
                )
            self.assertIn("workloads", ctx.exception.errors, bad)

    def test_requests_of_another_leave_are_refused(self):
        other = self.apply(self.asha, start_date="2026-11-23", end_date="2026-11-23")
        self.assign(other, self.ben)
        stray = self.rows(other).get()
        from leaves import transfer as module
        with self.assertRaises(DomainError) as ctx:
            module.transfer_workloads(
                application=self.chitra_leave, actor=self.hod.user,
                data={"assignee": str(self.dev.pk), "workloads": [str(stray.pk)], "remarks": "x"},
            )
        self.assertIn("belong to this leave", ctx.exception.errors["workloads"])

    def test_withdrawn_requests_are_not_in_play(self):
        row = self.row(NEXT_MON)
        LeaveWorkload.objects.filter(pk=row.pk).update(is_deleted=True)
        from leaves import transfer as module
        with self.assertRaises(DomainError):
            module.transfer_workloads(
                application=self.chitra_leave, actor=self.hod.user,
                data={"assignee": str(self.asha.pk), "workloads": [str(row.pk)], "remarks": "x"},
            )

    def test_two_colleagues_on_one_date_cannot_both_go_to_the_same_person(self):
        extra = LeaveWorkload.objects.create(
            leave_day=self.row(NEXT_MON).leave_day, assigned_staff=self.dev, date=NEXT_MON,
            status=WS.ACCEPTED, assigned_by=self.hod.user,
        )
        from leaves import transfer as module
        with self.assertRaises(DomainError) as ctx:
            module.transfer_workloads(
                application=self.chitra_leave, actor=self.hod.user,
                data={"assignee": str(self.asha.pk), "workloads": [str(self.row(NEXT_MON).pk), str(extra.pk)],
                      "remarks": "x"},
            )
        self.assertIn("each date only once", ctx.exception.errors["workloads"])

    def test_the_same_request_cannot_be_handed_over_twice(self):
        self.transfer([NEXT_MON], self.asha)
        self.assertIn("Only accepted cover", self.refuses("workloads", [NEXT_MON], self.dev))

    def test_a_failure_halfway_changes_nothing(self):
        before = LeaveWorkload.objects.count()
        with mock.patch("leaves.transfer.notifications.cover_transferred", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.transfer([NEXT_MON, NEXT_TUE], self.asha)
        self.assertEqual(LeaveWorkload.objects.count(), before)
        self.assertEqual(self.rows(self.chitra_leave, status=WS.ACCEPTED).count(), 5)
        self.assertEqual(logs(self.chitra_leave, "WORKLOAD_TRANSFERRED"), [])

    def test_a_racing_duplicate_becomes_a_friendly_error(self):
        with mock.patch.object(LeaveWorkload.objects, "create", side_effect=IntegrityError("dup")):
            with self.assertRaises(DomainError) as ctx:
                self.transfer([NEXT_MON], self.asha)
        self.assertEqual(ctx.exception.errors["form"], CONFLICT_MESSAGE)
        self.assertEqual(self.rows(self.chitra_leave, status=WS.ACCEPTED).count(), 5)

    def test_the_row_lock_is_taken(self):
        with mock.patch("leaves.transfer.lock_leave", wraps=transfer.lock_leave) as locked:
            self.transfer([NEXT_MON], self.asha)
        locked.assert_called_once()


class AnsweringTests(TransferTestBase):
    def setUp(self):
        super().setUp()
        self.new, = self.transfer([NEXT_MON], self.asha)

    def answer(self, decision, remarks="", person=None, row=None):
        return workload.decide_workload(
            workload=row or self.new, decision=decision, remarks=remarks, actor=(person or self.asha).user
        )

    def test_accepting_covers_the_date_and_the_leave_stays_approved(self):
        leave = self.answer("accept", "Happy to")
        self.new.refresh_from_db()
        self.assertEqual((self.new.status, self.new.remarks), (WS.ACCEPTED, "Happy to"))
        self.assertEqual(leave.status, "APPROVED")
        self.assertEqual(logs(self.chitra_leave, "WORKLOAD_ACCEPTED")[-1].action_by, self.asha.user)
        self.assertTrue(alerts(self.chitra, "COVER_ANSWERED"))

    def test_rejecting_never_rejects_the_approved_leave(self):
        leave = self.answer("reject", "I have exams")
        self.new.refresh_from_db()
        self.assertEqual((self.new.status, self.new.remarks), (WS.REJECTED, "I have exams"))
        self.assertEqual(leave.status, "APPROVED")
        self.assertEqual(set(leave.days.values_list("status", flat=True)), {LeaveDay.Status.APPROVED})
        self.assertEqual(self.rows(leave, status=WS.ACCEPTED).count(), 4)  # nothing else was cancelled
        row = logs(self.chitra_leave, "WORKLOAD_REJECTED")[-1]
        self.assertEqual(row.after, {"status": "REJECTED", "handover": True})
        self.assertFalse(logs(self.chitra_leave, "LEAVE_REJECTED"))

    def test_a_rejection_needs_remarks(self):
        with self.assertRaises(DomainError) as ctx:
            self.answer("reject", "")
        self.assertIn("remarks", ctx.exception.errors)
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, WS.PENDING)

    def test_a_rejection_tells_the_person_who_handed_it_over_and_the_person_on_leave(self):
        self.answer("reject", "I have exams")
        for person in (self.chitra, self.hod):
            alert = alerts(person, "COVER_ANSWERED")[-1]
            self.assertIn("rejected the hand-over", alert.message)
            self.assertIn("I have exams", alert.message)
            self.assertIn("needs to be handed to someone else", alert.message)

    def test_a_rejected_hand_over_can_be_handed_on_again(self):
        self.answer("reject", "No")
        self.assertIn(self.new.pk, [r.pk for r in transfer.transferable_rows(self.chitra_leave)])
        second, = self.transfer_from(self.new, self.dev)
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, WS.REJECTED)  # its own answer is kept
        self.assertEqual((second.transferred_from, second.assigned_staff, second.status), (self.new, self.dev, WS.PENDING))
        self.assertEqual(list(self.new.transferred_to.all()), [second])

    def transfer_from(self, row, to, person=None):
        return transfer.transfer_workloads(
            application=self.chitra_leave, actor=(person or self.hod).user,
            data={"assignee": str(to.pk), "workloads": [str(row.pk)], "remarks": "Next try"},
        )

    def test_the_whole_chain_is_kept(self):
        self.answer("reject", "No")
        second, = self.transfer_from(self.new, self.dev)
        workload.decide_workload(workload=second, decision="accept", remarks="", actor=self.dev.user)
        chain = []
        row = LeaveWorkload.objects.get(pk=second.pk)
        while row is not None:
            chain.append((row.assigned_staff.user.username, row.status))
            row = row.transferred_from
        self.assertEqual(chain, [("dev", "ACCEPTED"), ("asha", "REJECTED"), ("ben", "TRANSFERRED")])

    def test_only_the_new_colleague_can_answer(self):
        for person in (self.ben, self.chitra, self.hod, self.principal, self.dev):
            with self.assertRaises(PermissionDenied, msg=person):
                self.answer("accept", person=person)
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, WS.PENDING)

    def test_a_second_answer_is_refused(self):
        self.answer("accept")
        with self.assertRaises(DomainError):
            self.answer("reject", "changed my mind")

    def test_a_colleague_who_is_on_leave_that_day_cannot_accept(self):
        self.approved(self.asha, start_date=NEXT_MON.isoformat(), end_date=NEXT_MON.isoformat())
        with self.assertRaises(DomainError) as ctx:
            self.answer("accept")
        self.assertIn("on leave", ctx.exception.errors["form"])
        self.answer("reject", "I am on leave")  # saying no is always possible

    def test_an_ordinary_pending_request_on_an_approved_leave_cannot_be_answered(self):
        stray = LeaveWorkload.objects.create(
            leave_day=self.row(NEXT_TUE).leave_day, assigned_staff=self.dev, date=NEXT_TUE,
            status=WS.PENDING, assigned_by=self.chitra.user,
        )
        with self.assertRaises(DomainError) as ctx:
            self.answer("accept", person=self.dev, row=stray)
        self.assertIn("no longer waiting", ctx.exception.errors["form"])

    def test_a_reversed_day_closes_the_pending_hand_over(self):
        self.reverse([NEXT_MON], leave=self.chitra_leave)
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, WS.CANCELLED)
        with self.assertRaises(DomainError):
            self.answer("accept")

    def test_is_handover(self):
        self.assertTrue(workload.is_handover(self.new, self.chitra_leave))
        self.assertFalse(workload.is_handover(self.row(NEXT_TUE), self.chitra_leave))
        # Since the transfer requests of changes request 4B a hand-over can also be answered while the leave
        # is still being arranged or reviewed; a closed leave is never a hand-over.
        for status in ("WORKLOAD_PENDING", "HOD_PENDING", "PRINCIPAL_PENDING"):
            self.chitra_leave.status = status
            self.assertTrue(workload.is_handover(self.new, self.chitra_leave), status)
        for status in ("REJECTED", "CANCELLED"):
            self.chitra_leave.status = status
            self.assertFalse(workload.is_handover(self.new, self.chitra_leave), status)


class TransferableRowsTests(TransferTestBase):
    def dates(self):
        return [r.date for r in transfer.transferable_rows(self.chitra_leave)]

    def test_every_future_accepted_date(self):
        self.assertEqual(self.dates(), [NEXT_MON, NEXT_TUE, WED18, THU19, FRI20])

    def test_past_dates_are_left_out(self):
        self.moved_to(WED18)
        self.assertEqual(self.dates(), [WED18, THU19, FRI20])

    def test_handed_over_and_withdrawn_rows_are_left_out(self):
        self.transfer([NEXT_MON], self.asha)
        LeaveWorkload.objects.filter(pk=self.row(NEXT_TUE).pk).update(is_deleted=True)
        self.assertEqual(self.dates(), [WED18, THU19, FRI20])

    def test_a_pending_hand_over_is_not_a_source_but_a_rejected_one_is(self):
        new, = self.transfer([NEXT_MON], self.asha)
        self.assertNotIn(NEXT_MON, self.dates())
        workload.decide_workload(workload=new, decision="reject", remarks="No", actor=self.asha.user)
        self.assertIn(NEXT_MON, self.dates())

    def test_an_unapproved_or_deleted_leave_has_none(self):
        self.chitra_leave.status = "HOD_PENDING"
        self.assertEqual(self.dates(), [])
        self.chitra_leave.status = "APPROVED"
        self.chitra_leave.is_deleted = True
        self.assertEqual(self.dates(), [])

    def test_reversed_days_are_left_out(self):
        self.reverse([NEXT_MON, NEXT_TUE], leave=self.chitra_leave)
        self.assertEqual(self.dates(), [WED18, THU19, FRI20])
