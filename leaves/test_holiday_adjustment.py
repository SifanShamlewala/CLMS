import datetime
from decimal import Decimal as D
from unittest import mock

from django.urls import reverse

from academics import services
from academics.models import Holiday
from core.testutils import make_admin
from core.validation import DomainError
from leaves import workload
from leaves.models import BalanceTransaction, LeaveApplication, LeaveApprovalLog, LeaveDay, LeaveWorkload, StaffLeaveBalance
from leaves.testutils import MON, SUN, THU, TUE, WED, ApprovalTestCase

Status = LeaveApplication.Status
Action = LeaveApprovalLog.Action
W = LeaveWorkload.Status


class AdjustCase(ApprovalTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()

    def add(self, day, name="Founders Day"):
        """Add a holiday the way the administrator does, so the adjustment runs with it."""
        return services.create_holiday(
            data={"academic_year": str(self.year.pk), "name": name, "date": day.isoformat()}, actor=self.admin
        )

    def day(self, leave, date):
        return leave.days.get(date=date)

    def adjust_logs(self, leave):
        return list(LeaveApprovalLog.objects.filter(leave=leave, action=Action.HOLIDAY_ADJUSTED))


class PendingLeaveTests(AdjustCase):
    def setUp(self):
        super().setUp()
        self.leave = self.pending_hod()  # Monday to Friday, waiting for the head

    def test_the_day_becomes_a_holiday_row_like_a_new_application_would_have(self):
        holiday = self.add(WED)
        day = self.day(self.leave, WED)
        self.assertEqual((day.is_holiday, day.holiday, day.is_counted), (True, holiday, False))
        self.assertEqual((day.workload_required, day.is_lwp, day.paid_deducted), (False, False, 0))
        self.assertEqual((day.day_part, day.fraction), ("FULL", D("1.0")))

    def test_a_half_day_goes_back_to_a_whole_uncounted_row(self):
        LeaveDay.objects.filter(leave=self.leave, date=WED).update(day_part="HALF_AM", fraction=D("0.5"))
        self.add(WED)
        self.assertEqual((self.day(self.leave, WED).day_part, self.day(self.leave, WED).fraction), ("FULL", D("1.0")))

    def test_the_totals_are_worked_out_again(self):
        self.add(WED)
        self.leave.refresh_from_db()
        self.assertEqual((self.leave.total_days_counted, self.leave.total_days_paid, self.leave.total_days_lwp),
                         (D("4"), D("4"), D("0")))

    def test_the_paid_and_unpaid_split_moves_with_the_days(self):
        self.give(self.ben, "3")
        leave = self.pending_hod(self.ben)  # Mon..Wed paid, Thu..Fri unpaid
        self.assertEqual(leave.total_days_lwp, D("2"))
        self.add(MON)
        leave.refresh_from_db()
        self.assertEqual((leave.total_days_counted, leave.total_days_paid, leave.total_days_lwp), (D("4"), D("3"), D("1")))
        self.assertEqual([d.is_lwp for d in leave.days.order_by("date")], [False, False, False, False, True])

    def test_the_status_stays_and_nothing_is_deducted(self):
        self.add(WED)
        self.assertEqual(self.refreshed(self.leave).status, Status.HOD_PENDING)
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).used, 0)
        self.assertEqual(BalanceTransaction.objects.count(), 0)

    def test_the_application_logs_what_happened(self):
        self.add(WED, "Founders Day")
        row = self.adjust_logs(self.leave)[0]
        self.assertEqual(row.action_by, self.admin)
        self.assertIn("Founders Day", row.remarks)
        self.assertIn("no longer counts", row.remarks)

    def test_the_summary_counts_what_changed(self):
        summary = self.add(WED).adjustment
        self.assertEqual(summary, {"recalculated": 1, "flagged": 0, "cancelled": 0})

    def test_the_other_days_and_other_dates_are_not_touched(self):
        self.add(WED)
        self.assertTrue(self.day(self.leave, TUE).is_counted)
        outside = self.add(datetime.date(2026, 12, 1))  # no leave on that date
        self.assertEqual(outside.adjustment["recalculated"], 0)

    def test_every_leave_on_the_date_is_adjusted(self):
        other = self.pending_hod(self.ben)
        summary = self.add(WED).adjustment
        self.assertEqual(summary["recalculated"], 2)
        self.assertFalse(self.day(other, WED).is_counted)

    def test_a_sunday_holiday_changes_nothing(self):
        leave = self.pending_hod(self.chitra, start_date=THU.isoformat(), end_date=SUN.isoformat())
        summary = self.add(SUN).adjustment
        self.assertEqual(summary, {"recalculated": 0, "flagged": 0, "cancelled": 0})
        self.assertEqual(self.adjust_logs(leave), [])


class CoverTests(AdjustCase):
    def test_cover_requests_for_the_day_are_closed_but_kept(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assign(leave, self.ben)
        self.add(TUE)
        statuses = {r.date: (r.status, r.is_deleted) for r in self.rows(leave)}
        self.assertEqual(statuses[TUE], (W.CANCELLED, False))
        self.assertEqual(statuses[MON], (W.PENDING, False))

    def test_the_application_moves_on_when_that_was_the_only_cover_missing(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assign(leave, self.ben, [MON])
        self.assign(leave, self.chitra, [TUE])
        workload.decide_workload(workload=self.rows(leave, date=MON).get(), decision="accept", remarks="", actor=self.ben.user)
        self.assertEqual(self.refreshed(leave).status, Status.WORKLOAD_PENDING)
        self.add(TUE)  # Tuesday no longer needs cover, and Monday is already accepted
        self.assertEqual(self.refreshed(leave).status, Status.HOD_PENDING)
        self.assertIn("moved on", self.adjust_logs(leave)[0].remarks)

    def test_it_keeps_waiting_when_other_cover_is_still_missing(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=WED.isoformat())
        self.assign(leave, self.ben, [MON, TUE])
        self.add(WED)
        self.assertEqual(self.refreshed(leave).status, Status.WORKLOAD_PENDING)


class NoWorkingDayLeftTests(AdjustCase):
    def setUp(self):
        super().setUp()
        self.leave = self.apply(start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assign(self.leave, self.ben)

    def test_the_application_is_cancelled(self):
        summary = self.add(WED).adjustment
        self.assertEqual(summary, {"recalculated": 0, "flagged": 0, "cancelled": 1})
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.status, Status.CANCELLED)
        self.assertEqual((self.leave.total_days_counted, self.leave.total_days_paid), (D("0"), D("0")))
        self.assertIsNotNone(self.leave.decided_at)

    def test_its_days_are_cancelled_and_free_and_cover_is_closed(self):
        self.add(WED)
        days = self.leave.days.all()
        self.assertEqual({d.status for d in days}, {LeaveDay.Status.CANCELLED})
        self.assertFalse(days.filter(blocks_overlap=True).exists())
        self.assertEqual(self.rows(self.leave).get().status, W.CANCELLED)

    def test_the_reason_is_in_the_log(self):
        self.add(WED)
        self.assertIn("cancelled", self.adjust_logs(self.leave)[0].remarks)


class ApprovedLeaveTests(AdjustCase):
    def setUp(self):
        super().setUp()
        self.leave = self.pending_principal()
        self.decide(self.leave, self.principal, "approve")
        self.leave.refresh_from_db()

    def test_the_day_is_only_flagged(self):
        holiday = self.add(WED)
        day = self.day(self.leave, WED)
        self.assertEqual(day.holiday, holiday)
        self.assertEqual((day.is_counted, day.is_holiday, day.status), (True, False, LeaveDay.Status.APPROVED))
        self.assertEqual(holiday.adjustment, {"recalculated": 0, "flagged": 1, "cancelled": 0})

    def test_the_balance_and_the_ledger_are_not_changed(self):
        used = StaffLeaveBalance.objects.get(staff=self.asha).used
        count = BalanceTransaction.objects.count()
        self.add(WED)
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).used, used)
        self.assertEqual(BalanceTransaction.objects.count(), count)
        self.assertEqual(self.day(self.leave, WED).paid_deducted, D("1"))
        self.assertEqual(self.refreshed(self.leave).total_days_paid, D("5"))

    def test_the_log_says_the_balance_was_not_changed(self):
        self.add(WED)
        self.assertIn("balance was not changed", self.adjust_logs(self.leave)[0].remarks)

    def test_a_flagged_day_can_still_be_reversed_by_the_principal(self):
        from unittest import mock as m
        self.add(WED)
        with m.patch("leaves.reversal.today", return_value=TUE):
            from leaves import reversal
            result = reversal.reverse_days(
                application=self.leave,
                data={"days": [str(self.day(self.leave, WED).pk)], "remarks": "Holiday"}, actor=self.principal.user,
            )
        self.assertEqual(result["restored"], D("1"))

    def test_a_reversed_day_is_left_alone(self):
        LeaveDay.objects.filter(leave=self.leave, date=WED).update(
            status=LeaveDay.Status.REVERSED, blocks_overlap=False
        )
        self.assertEqual(self.add(WED).adjustment["flagged"], 0)
        self.assertIsNone(self.day(self.leave, WED).holiday)


class LeaveNotTouchedTests(AdjustCase):
    def test_rejected_and_cancelled_applications_are_left_alone(self):
        rejected = self.pending_hod()
        self.decide(rejected, self.hod, "reject", "No")
        cancelled = self.apply(self.ben)
        from leaves import cancellation
        cancellation.cancel_leave(application=cancelled, remarks="", actor=self.ben.user)
        summary = self.add(WED).adjustment
        self.assertEqual(summary, {"recalculated": 0, "flagged": 0, "cancelled": 0})
        self.assertEqual(self.adjust_logs(rejected) + self.adjust_logs(cancelled), [])

    def test_removing_a_holiday_does_not_undo_anything(self):
        leave = self.pending_hod()
        holiday = self.add(WED)
        services.delete_holiday(holiday=holiday, actor=self.admin)
        self.assertTrue(self.day(leave, WED).is_holiday)
        self.assertFalse(self.day(leave, WED).is_counted)


class HolidayServiceTests(AdjustCase):
    def test_adding_the_holiday_and_adjusting_leave_stand_or_fall_together(self):
        leave = self.pending_hod()
        with mock.patch("leaves.holiday_adjustment._recalculate", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.add(WED)
        self.assertFalse(Holiday.objects.filter(date=WED, is_deleted=False).exists())
        self.assertTrue(self.day(leave, WED).is_counted)
        self.add(WED)  # and trying again works
        self.assertFalse(self.day(leave, WED).is_counted)

    def test_a_duplicate_date_is_still_refused_without_touching_leave(self):
        leave = self.pending_hod()
        self.add(WED)
        with self.assertRaises(DomainError):
            self.add(WED)
        self.assertEqual(len(self.adjust_logs(leave)), 1)

    def test_only_the_administrator_can_add_a_holiday(self):
        from django.core.exceptions import PermissionDenied
        with self.assertRaises(PermissionDenied):
            services.create_holiday(
                data={"academic_year": str(self.year.pk), "name": "X", "date": WED.isoformat()}, actor=self.hod.user
            )

    def test_moving_a_holiday_adjusts_the_new_date_only(self):
        leave = self.pending_hod()
        holiday = self.add(WED)
        updated = services.update_holiday(
            holiday=holiday, data={"name": "Founders Day", "date": THU.isoformat()}, actor=self.admin
        )
        self.assertEqual(updated.adjustment["recalculated"], 1)
        self.assertFalse(self.day(leave, THU).is_counted)
        self.assertTrue(self.day(leave, WED).is_holiday)  # the old date is not undone

    def test_renaming_a_holiday_adjusts_nothing(self):
        self.pending_hod()
        holiday = self.add(WED)
        updated = services.update_holiday(
            holiday=holiday, data={"name": "New name", "date": WED.isoformat()}, actor=self.admin
        )
        self.assertEqual(updated.adjustment, {"recalculated": 0, "flagged": 0, "cancelled": 0})

    def test_the_affected_leaves_are_locked(self):
        self.pending_hod()
        from leaves.models import LeaveApplication as LA
        with mock.patch.object(LA.objects, "select_for_update", wraps=LA.objects.select_for_update) as locked:
            self.add(WED)
        locked.assert_called()

    def test_the_description_for_the_screen(self):
        self.assertEqual(services.describe_adjustment({"recalculated": 0, "flagged": 0, "cancelled": 0}), "")
        text = services.describe_adjustment({"recalculated": 2, "flagged": 1, "cancelled": 1})
        self.assertIn("2 pending application(s) recalculated", text)
        self.assertIn("1 approved day(s) flagged, balances unchanged", text)
        self.assertIn("1 cancelled", text)


class HolidayScreenTests(AdjustCase):
    def setUp(self):
        super().setUp()
        self.client.logout()
        self.client.force_login(self.admin)

    def test_the_message_says_what_was_adjusted(self):
        self.pending_hod()
        response = self.client.post(reverse("holiday_create"), {
            "academic_year": str(self.year.pk), "name": "Founders Day", "date": WED.isoformat(),
        })
        self.assertEqual(response.status_code, 302)
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertIn("1 pending application(s) recalculated", messages[0])

    def test_a_plain_holiday_gets_the_plain_message(self):
        response = self.client.post(reverse("holiday_create"), {
            "academic_year": str(self.year.pk), "name": "Founders Day", "date": WED.isoformat(),
        })
        self.assertEqual([str(m) for m in response.wsgi_request._messages], ["Holiday “Founders Day” added."])

    def test_the_leave_page_shows_the_flag_to_the_applicant_and_reviewers_only(self):
        leave = self.pending_principal()
        self.decide(leave, self.principal, "approve")
        self.add(WED, "Founders Day")
        url = reverse("leave_detail", args=[leave.pk])
        for person in (self.asha, self.hod, self.principal):
            self.sign_in(person)
            self.assertContains(self.client.get(url), "Holiday added after approval: Founders Day")
        self.sign_in(self.ben)
        self.assertEqual(self.client.get(url).status_code, 404)  # not asked to cover, so no access at all
