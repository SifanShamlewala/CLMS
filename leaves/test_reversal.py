from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction

from academics.models import PolicyConfig
from core.testutils import make_admin
from core.validation import DomainError
from leaves import reversal
from leaves.models import BalanceTransaction, LeaveApplication, LeaveApprovalLog, LeaveDay, LeaveWorkload, StaffLeaveBalance
from leaves.testutils import FRI, MON, SUN, THU, TUE, WED, ReversalTestCase

Status = LeaveApplication.Status
Action = LeaveApprovalLog.Action
R = BalanceTransaction.Type.RESTORE


class ReverseTests(ReversalTestCase):
    def balance(self):
        return StaffLeaveBalance.objects.get(staff=self.asha)

    def test_a_paid_day_goes_back_to_the_balance(self):
        self.assertEqual(self.balance().remaining, D("5"))
        result = self.reverse([WED])
        self.assertEqual((result["days"], result["restored"]), ([WED], D("1")))
        self.assertEqual(self.balance().remaining, D("6"))

    def test_the_day_is_marked_reversed_and_the_date_is_free(self):
        self.reverse([WED], "Plans changed")
        day = self.day(WED)
        self.assertEqual(day.status, LeaveDay.Status.REVERSED)
        self.assertFalse(day.blocks_overlap)
        self.assertIsNotNone(day.reversed_at)
        self.assertEqual((day.reversed_by, day.reverse_reason), (self.principal.user, "Plans changed"))

    def test_the_paid_figure_is_kept_as_history(self):
        self.reverse([WED])
        self.assertEqual(self.day(WED).paid_deducted, D("1"))
        self.assertFalse(self.day(WED).is_lwp)

    def test_each_restored_day_is_one_ledger_row_with_a_chain(self):
        self.reverse([WED, THU])
        rows = list(BalanceTransaction.objects.filter(type=R).order_by("leave_day__date"))
        self.assertEqual([(r.leave_day.date, r.amount, r.balance_before, r.balance_after) for r in rows],
                         [(WED, D("1"), D("5"), D("6")), (THU, D("1"), D("6"), D("7"))])
        self.assertEqual({r.created_by for r in rows}, {self.principal.user})

    def test_the_leave_stays_approved_and_its_snapshot_is_what_was_approved(self):
        self.reverse([WED])
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.status, Status.APPROVED)
        self.assertEqual((self.leave.total_days_paid, self.leave.balance_after), (D("5"), D("5")))

    def test_the_reason_is_logged(self):
        self.reverse([WED], "Plans changed")
        row = LeaveApprovalLog.objects.get(action=Action.LEAVE_PARTIALLY_REVERSED)
        self.assertEqual((row.remarks, row.action_by, row.leave), ("Plans changed", self.principal.user, self.leave))

    def test_other_days_are_untouched(self):
        self.reverse([WED])
        for date in (MON, TUE, THU, FRI):
            self.assertEqual(self.day(date).status, LeaveDay.Status.APPROVED)

    def test_the_date_can_be_applied_for_again(self):
        self.reverse([THU])
        again = self.apply(self.asha, start_date=THU.isoformat(), end_date=THU.isoformat(), requires_workload="")
        self.assertNotEqual(again.pk, self.leave.pk)

    def test_all_the_future_days_can_be_reversed_together(self):
        result = self.reverse([WED, THU, FRI])
        self.assertEqual(result["restored"], D("3"))
        self.assertEqual(self.balance().remaining, D("8"))
        self.assertEqual(self.refreshed(self.leave).status, Status.APPROVED)


class LeaveWithoutPayTests(ReversalTestCase):
    def test_an_unpaid_day_returns_nothing(self):
        # Fresh person, so the setup leave does not use up the balance.
        self.give(self.ben, "3")
        leave = self.approved(self.ben)  # Mon..Wed paid, Thu..Fri unpaid
        self.assertEqual([d.is_lwp for d in leave.days.order_by("date")], [False, False, False, True, True])
        before = StaffLeaveBalance.objects.get(staff=self.ben).used
        result = self.reverse([FRI], leave=leave)
        self.assertEqual(result["restored"], D("0"))
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.ben).used, before)
        self.assertEqual(BalanceTransaction.objects.filter(type=R).count(), 0)
        self.assertEqual(self.day(FRI, leave).status, LeaveDay.Status.REVERSED)

    def test_a_mixed_request_restores_only_the_paid_part(self):
        self.give(self.ben, "3")
        leave = self.approved(self.ben)
        result = self.reverse([WED, THU], leave=leave)  # Wednesday paid, Thursday unpaid
        self.assertEqual(result["restored"], D("1"))
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.ben).remaining, D("1"))
        self.assertEqual(BalanceTransaction.objects.filter(type=R).count(), 1)

    def test_a_half_day_returns_half(self):
        self.give(self.chitra, "10")
        leave = self.approved(self.chitra, start_date=WED.isoformat(), end_date=WED.isoformat())
        # Make the approved day a paid half day, as if it had been approved that way.
        LeaveDay.objects.filter(leave=leave).update(day_part="HALF_AM", fraction=D("0.5"), paid_deducted=D("0.5"))
        StaffLeaveBalance.objects.filter(staff=self.chitra).update(used=D("0.5"))
        result = self.reverse([WED], leave=leave)
        self.assertEqual(result["restored"], D("0.5"))
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.chitra).used, D("0"))


class WhichDaysTests(ReversalTestCase):
    def refused(self, days, **kwargs):
        with self.assertRaises(DomainError) as caught:
            self.reverse(days, **kwargs)
        return caught.exception.errors

    def test_only_days_after_today_can_be_reversed(self):
        for past_or_today in (MON, TUE):
            self.assertIn("can't be reversed", self.refused([past_or_today])["days"])
        self.assertEqual(self.day(TUE).status, LeaveDay.Status.APPROVED)

    def test_today_can_be_reversed_when_the_policy_allows_it(self):
        policy = PolicyConfig.get()
        policy.reversal_includes_today = True
        policy.save()
        self.reverse([TUE])
        self.assertEqual(self.day(TUE).status, LeaveDay.Status.REVERSED)
        self.assertIn("can't be reversed", self.refused([MON])["days"])

    def test_one_bad_day_stops_the_whole_request(self):
        self.refused([TUE, WED])
        self.assertEqual({d.status for d in self.leave.days.all()}, {LeaveDay.Status.APPROVED})
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).remaining, D("5"))
        self.assertEqual(LeaveApprovalLog.objects.filter(action=Action.LEAVE_PARTIALLY_REVERSED).count(), 0)

    def test_a_day_cannot_be_reversed_twice(self):
        self.reverse([WED])
        self.assertIn("can't be reversed", self.refused([WED])["days"])
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).remaining, D("6"))
        self.assertEqual(BalanceTransaction.objects.filter(type=R).count(), 1)

    def test_a_day_that_never_counted_cannot_be_reversed(self):
        leave = self.approved(self.chitra, start_date=THU.isoformat(), end_date=SUN.isoformat())
        sunday = leave.days.get(date=SUN)
        self.assertFalse(sunday.is_counted)
        data = {"days": [str(sunday.pk)], "remarks": "x"}
        with self.assertRaises(DomainError):
            reversal.reverse_days(application=leave, data=data, actor=self.principal.user)

    def test_a_day_of_another_leave_is_refused(self):
        other = self.approved(self.chitra, start_date=THU.isoformat(), end_date=THU.isoformat())
        data = {"days": [str(other.days.get().pk)], "remarks": "x"}
        with self.assertRaises(DomainError) as caught:
            reversal.reverse_days(application=self.leave, data=data, actor=self.principal.user)
        self.assertEqual(caught.exception.errors["days"], "Choose days from the list.")
        self.assertEqual(other.days.get().status, LeaveDay.Status.APPROVED)

    def test_the_list_of_days_must_make_sense(self):
        for bad in ([], [""], ["abc"], ["1.5"], ["-3"]):
            with self.assertRaises(DomainError) as caught:
                reversal.reverse_days(application=self.leave, data={"days": bad, "remarks": "x"}, actor=self.principal.user)
            self.assertIn("days", caught.exception.errors)

    def test_a_reason_is_required_and_limited(self):
        for bad in ("", "   ", None):
            self.assertEqual(self.refused([WED], remarks=bad)["remarks"], "Reason is required.")
        self.assertIn("at most 300", self.refused([WED], remarks="x" * 301)["remarks"])
        self.assertEqual(self.day(WED).status, LeaveDay.Status.APPROVED)

    def test_every_error_is_reported_together(self):
        with self.assertRaises(DomainError) as caught:
            reversal.reverse_days(application=self.leave, data={"days": [], "remarks": ""}, actor=self.principal.user)
        self.assertEqual(set(caught.exception.errors), {"days", "remarks"})

    def test_which_days_are_on_offer(self):
        self.assertEqual([d.date for d in reversal.reversible_days(self.leave)], [WED, THU, FRI])
        self.reverse([THU])
        self.assertEqual([d.date for d in reversal.reversible_days(self.leave)], [WED, FRI])

    def test_nothing_is_on_offer_for_a_leave_that_is_not_approved(self):
        pending = self.pending_hod(self.ben)
        self.assertEqual(reversal.reversible_days(pending), [])


class StateAndPermissionTests(ReversalTestCase):
    def test_only_an_approved_leave_can_have_days_reversed(self):
        for status in (Status.WORKLOAD_PENDING, Status.HOD_PENDING, Status.PRINCIPAL_PENDING, Status.REJECTED, Status.CANCELLED):
            LeaveApplication.objects.filter(pk=self.leave.pk).update(status=status)
            with self.assertRaises(DomainError) as caught:
                self.reverse([WED], leave=self.refreshed(self.leave))
            self.assertIn("approved leave", caught.exception.errors["form"])
        LeaveApplication.objects.filter(pk=self.leave.pk).update(status=Status.APPROVED, is_deleted=True)
        with self.assertRaises(DomainError):
            self.reverse([WED], leave=self.refreshed(self.leave))

    def test_only_the_principal_may_reverse(self):
        for person in (self.hod, self.maths_hod, self.asha, self.ben):
            with self.assertRaises(PermissionDenied):
                self.reverse([WED], actor=person)
        for user in (make_admin(), AnonymousUser()):
            with self.assertRaises(PermissionDenied):
                from leaves import reversal as r
                r.reverse_days(application=self.leave, data={"days": [str(self.day(WED).pk)], "remarks": "x"}, actor=user)
        self.assertEqual(self.day(WED).status, LeaveDay.Status.APPROVED)

    def test_an_inactive_principal_cannot(self):
        self.principal.is_active = False
        self.principal.save()
        with self.assertRaises(PermissionDenied):
            self.reverse([WED])

    def test_the_principal_may_reverse_days_of_their_own_leave(self):
        self.give(self.principal, "10")
        from leaves import applications
        own = applications.submit_application(
            user=self.principal.user, data=self.payload(start_date=WED.isoformat(), end_date=THU.isoformat())
        )
        self.assertEqual(own.status, Status.APPROVED)
        result = self.reverse([THU], leave=own)
        self.assertEqual(result["restored"], D("1"))


class CoverAndSafetyTests(ReversalTestCase):
    def test_cover_for_a_reversed_day_is_retired_but_kept(self):
        leave = self.apply(self.ben, start_date=WED.isoformat(), end_date=THU.isoformat())
        self.assign(leave, self.chitra)
        from leaves import workload
        for row in self.rows(leave):
            workload.decide_workload(workload=row, decision="accept", remarks="", actor=self.chitra.user)
        self.decide(leave, self.hod, "approve")
        self.decide(leave, self.principal, "approve")
        self.reverse([WED], leave=leave)
        statuses = {r.date: (r.status, r.is_deleted) for r in self.rows(leave)}
        self.assertEqual(statuses[WED], (LeaveWorkload.Status.CANCELLED, False))
        self.assertEqual(statuses[THU], (LeaveWorkload.Status.ACCEPTED, False))

    def test_a_second_restore_for_a_day_is_refused_by_the_database(self):
        self.reverse([WED])
        with self.assertRaises(IntegrityError), transaction.atomic():
            BalanceTransaction.objects.create(
                balance=StaffLeaveBalance.objects.get(staff=self.asha), leave=self.leave, leave_day=self.day(WED),
                type=R, amount=D("1"), balance_before=D("6"), balance_after=D("7"),
            )

    def test_a_failure_part_way_changes_nothing_and_a_retry_works_once(self):
        with mock.patch.object(BalanceTransaction.objects, "bulk_create", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.reverse([WED])
        self.assertEqual(self.day(WED).status, LeaveDay.Status.APPROVED)
        self.assertTrue(self.day(WED).blocks_overlap)
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).remaining, D("5"))
        self.assertEqual(LeaveApprovalLog.objects.filter(action=Action.LEAVE_PARTIALLY_REVERSED).count(), 0)
        self.reverse([WED])
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).remaining, D("6"))

    def test_the_leave_then_the_balance_are_locked_in_that_order(self):
        order = []
        real_leave = LeaveApplication.objects.select_for_update
        real_balance = StaffLeaveBalance.objects.select_for_update
        with mock.patch.object(LeaveApplication.objects, "select_for_update",
                               side_effect=lambda *a, **k: (order.append("leave"), real_leave(*a, **k))[1]), \
             mock.patch.object(StaffLeaveBalance.objects, "select_for_update",
                               side_effect=lambda *a, **k: (order.append("balance"), real_balance(*a, **k))[1]):
            self.reverse([WED])
        self.assertEqual(order, ["leave", "balance"])  # SQLite ignores the locks; PostgreSQL honours them

    def test_records_that_do_not_match_stop_the_reversal(self):
        StaffLeaveBalance.objects.filter(staff=self.asha).update(used=D("0"))
        with self.assertRaises(DomainError) as caught:
            self.reverse([WED])
        self.assertIn("do not match", caught.exception.errors["form"])
        self.assertEqual(self.day(WED).status, LeaveDay.Status.APPROVED)
