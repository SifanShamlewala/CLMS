import datetime
from unittest import mock

from django.core import mail
from django.db import transaction
from django.urls import reverse

from academics import services as academic
from academics.models import PolicyConfig
from core.testutils import make_admin
from core.validation import DomainError
from leaves import applications, cancellation, notifications, reversal, workload
from leaves.models import LeaveApplication, LeaveWorkload, Notification
from leaves.testutils import MON, TUE, WED, NotifyTestCase

Kind = Notification.Kind
Status = LeaveApplication.Status
Email = Notification.EmailStatus


class CoreTests(NotifyTestCase):
    def setUp(self):
        super().setUp()
        self.leave = self.pending_hod(self.ben)

    def test_one_row_per_recipient_for_users_or_profiles(self):
        rows = notifications.notify([self.ben, self.chitra.user], Kind.COVER_CLOSED, "T", "M", leave=self.leave)
        self.assertEqual({r.recipient for r in rows}, {self.ben.user, self.chitra.user})
        self.assertEqual({r.url for r in rows}, {reverse("leave_detail", args=[self.leave.pk])})

    def test_nobody_is_told_about_their_own_action(self):
        rows = notifications.notify([self.ben, self.chitra], Kind.COVER_CLOSED, "T", "M", actor=self.ben.user)
        self.assertEqual([r.recipient for r in rows], [self.chitra.user])

    def test_switched_off_accounts_and_duplicates_are_skipped(self):
        self.chitra.user.is_active = False
        self.chitra.user.save()
        rows = notifications.notify([self.chitra, self.ben, self.ben], Kind.COVER_CLOSED, "T", "M")
        self.assertEqual([r.recipient for r in rows], [self.ben.user])

    def test_long_text_is_trimmed_not_refused(self):
        row = notifications.notify([self.ben], Kind.COVER_CLOSED, "T" * 300, "M" * 900)[0]
        row.refresh_from_db()
        self.assertEqual((len(row.title), len(row.message)), (120, 400))

    def test_a_new_alert_is_unread(self):
        row = notifications.notify([self.ben], Kind.COVER_CLOSED, "T", "M")[0]
        self.assertEqual((row.is_read, row.read_at, row.email_status), (False, None, Email.PENDING))

    def test_nothing_to_send_means_nothing_scheduled(self):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            notifications.notify([self.ben], Kind.COVER_CLOSED, "T", "M", actor=self.ben.user)
        self.assertEqual(callbacks, [])


class EmailTests(NotifyTestCase):
    def setUp(self):
        super().setUp()
        self.ben.user.email = "ben@example.edu"
        self.ben.user.save()

    def send(self, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            return notifications.notify([self.ben], Kind.COVER_REQUESTED, "Asked", "Please cover Mon.", url="/workload/", **kwargs)[0]

    def test_the_email_goes_out_only_after_the_commit(self):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            notifications.notify([self.ben], Kind.COVER_REQUESTED, "Asked", "Please cover Mon.")
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(len(callbacks), 1)
        for callback in callbacks:
            callback()
        self.assertEqual(len(mail.outbox), 1)

    def test_a_sent_email_is_recorded_with_a_link(self):
        row = self.send()
        row.refresh_from_db()
        self.assertEqual((row.email_status, row.email_error), (Email.SENT, ""))
        self.assertIsNotNone(row.email_sent_at)
        message = mail.outbox[0]
        self.assertEqual((message.subject, message.to), ("[VSCLMS] Asked", ["ben@example.edu"]))
        self.assertIn("Please cover Mon.", message.body)
        self.assertIn("http://127.0.0.1:8000/workload/", message.body)
        self.assertEqual(row.email_to, "ben@example.edu")
        self.assertEqual(row.email_subject, "[VSCLMS] Asked")
        self.assertEqual(row.email_attempts, 1)

    def test_a_person_without_an_email_address_gets_the_alert_but_no_email(self):
        self.ben.user.email = ""
        self.ben.user.save()
        row = self.send()
        row.refresh_from_db()
        self.assertEqual(row.email_status, Email.SKIPPED)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_failed_email_is_recorded_and_raises_nothing(self):
        with mock.patch("leaves.notifications.send_mail", side_effect=OSError("mail server down")):
            row = self.send()
        row.refresh_from_db()
        self.assertEqual(row.email_status, Email.FAILED)
        self.assertIn("mail server down", row.email_error)
        self.assertIsNone(row.email_sent_at)
        self.assertEqual(Notification.objects.filter(pk=row.pk).count(), 1)  # the in-app alert is still there

    def test_a_failure_for_one_person_does_not_stop_the_others(self):
        self.chitra.user.email = "chitra@example.edu"
        self.chitra.user.save()
        calls = []

        def flaky(subject, body, sender, to, **kwargs):
            calls.append(to)
            if to == ["ben@example.edu"]:
                raise OSError("boom")
            return 1

        with mock.patch("leaves.notifications.send_mail", side_effect=flaky):
            with self.captureOnCommitCallbacks(execute=True):
                rows = notifications.notify([self.ben, self.chitra], Kind.COVER_CLOSED, "T", "M")
        statuses = {r.recipient.username: Notification.objects.get(pk=r.pk).email_status for r in rows}
        self.assertEqual(statuses, {"ben": Email.FAILED, "chitra": Email.SENT})

    def test_a_decision_is_never_undone_by_a_mail_problem(self):
        leave = self.pending_hod(self.chitra)
        self.hod.user.email = "hod@example.edu"
        self.hod.user.save()
        with mock.patch("leaves.notifications.send_mail", side_effect=OSError("down")):
            with self.captureOnCommitCallbacks(execute=True):
                self.decide(leave, self.hod, "approve")
        self.assertEqual(self.refreshed(leave).status, Status.PRINCIPAL_PENDING)

    def test_a_rolled_back_change_sends_nothing_and_leaves_no_alert(self):
        leave = self.apply(self.asha, start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assign(leave, self.ben)
        mail.outbox.clear()
        Notification.objects.all().delete()
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with mock.patch("leaves.workload._advance_if_complete", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    workload.decide_workload(
                        workload=self.rows(leave).get(), decision="accept", remarks="", actor=self.ben.user
                    )
        self.assertEqual(callbacks, [])  # the answer alert was rolled back, so no email was scheduled
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_the_delivery_function_ignores_ids_that_do_not_exist(self):
        notifications.deliver([999999])
        self.assertEqual(len(mail.outbox), 0)


class WhoIsToldTests(NotifyTestCase):
    def test_applying_without_cover_tells_the_head_only(self):
        leave = self.pending_hod()
        self.assertEqual(self.everyone_alerted(), ["hod"])
        alert = self.alerts(self.hod)[0]
        self.assertEqual((alert.kind, alert.url, alert.leave), (Kind.REVIEW_NEEDED, reverse("hod_queue"), leave))
        self.assertIn("Asha", alert.message)

    def test_applying_with_cover_tells_nobody_yet(self):
        self.apply()
        self.assertEqual(self.everyone_alerted(), [])

    def test_a_heads_own_leave_goes_to_the_principal(self):
        self.apply(self.hod, requires_workload="")
        self.assertEqual(self.everyone_alerted(), ["principal"])
        self.assertEqual(self.alerts(self.principal)[0].url, reverse("principal_queue"))

    def test_a_heads_own_leave_under_principal_as_head_also_goes_to_the_principal(self):
        policy = PolicyConfig.get()
        policy.hod_own_leave_route = PolicyConfig.HodOwnLeaveRoute.PRINCIPAL_AS_HOD
        policy.save()
        self.apply(self.hod, requires_workload="")
        self.assertEqual(self.everyone_alerted(), ["principal"])
        self.assertEqual(self.alerts(self.principal)[0].url, reverse("principal_queue"))

    def test_the_principals_own_leave_tells_nobody(self):
        self.give(self.principal, "10")
        applications.submit_application(user=self.principal.user, data=self.payload())
        self.assertEqual(self.everyone_alerted(), [])

    def test_a_department_whose_head_left_meanwhile_tells_nobody_and_breaks_nothing(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assign(leave, self.ben)
        self.hod.is_active = False
        self.hod.save()
        workload.decide_workload(workload=self.rows(leave).get(), decision="accept", remarks="", actor=self.ben.user)
        self.assertEqual(self.refreshed(leave).status, Status.HOD_PENDING)
        self.assertEqual(self.alerts(self.hod), [])

    def test_asking_for_cover_tells_the_colleague_with_the_dates(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assign(leave, self.ben)
        alert = self.alerts(self.ben)[0]
        self.assertEqual((alert.kind, alert.url), (Kind.COVER_REQUESTED, reverse("workload_inbox")))
        self.assertIn("Mon 09 Nov, Tue 10 Nov", alert.message)
        self.assertEqual(self.everyone_alerted(), ["ben"])

    def test_an_answer_tells_the_applicant_and_the_last_one_tells_the_head(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assign(leave, self.ben, [MON])
        self.assign(leave, self.chitra, [TUE])
        workload.decide_workload(workload=self.rows(leave, date=MON).get(), decision="accept", remarks="Sure", actor=self.ben.user)
        answered = self.alerts(self.asha, Kind.COVER_ANSWERED)[0]
        self.assertIn("Ben accepted cover for Mon 09 Nov", answered.message)
        self.assertIn("Remarks: Sure", answered.message)
        self.assertEqual(self.alerts(self.hod), [])
        workload.decide_workload(workload=self.rows(leave, date=TUE).get(), decision="accept", remarks="", actor=self.chitra.user)
        self.assertEqual(self.alerts(self.hod)[0].kind, Kind.REVIEW_NEEDED)

    def test_a_rejection_tells_the_applicant_and_closes_the_others(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assign(leave, self.ben, [MON])
        self.assign(leave, self.chitra, [TUE])
        workload.decide_workload(workload=self.rows(leave, date=MON).get(), decision="reject", remarks="Exam duty", actor=self.ben.user)
        rejected = self.alerts(self.asha, Kind.LEAVE_REJECTED)[0]
        self.assertIn("Ben rejected cover for Mon 09 Nov", rejected.message)
        self.assertIn("Exam duty", rejected.message)
        closed = self.alerts(self.chitra, Kind.COVER_CLOSED)[0]
        self.assertIn("is closed", closed.message)
        self.assertEqual(self.alerts(self.ben, Kind.COVER_CLOSED), [])  # the rejecting colleague is not told

    def test_withdrawing_tells_the_colleague(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assign(leave, self.ben)
        workload.remove_workload(workload=self.rows(leave).get(), actor=self.asha.user)
        self.assertIn("the applicant withdrew it", self.alerts(self.ben, Kind.COVER_CLOSED)[0].message)

    def test_a_head_approval_tells_the_applicant_and_the_principal(self):
        leave = self.pending_hod()
        self.decide(leave, self.hod, "approve", "Fine")
        progress = self.alerts(self.asha, Kind.LEAVE_PROGRESS)[0]
        self.assertIn("approved by the head of department", progress.message)
        self.assertIn("Remarks: Fine", progress.message)
        self.assertEqual(self.alerts(self.principal)[0].kind, Kind.REVIEW_NEEDED)
        self.assertEqual(self.alerts(self.hod, Kind.LEAVE_PROGRESS), [])

    def test_a_rejection_by_the_head_or_the_principal_tells_the_applicant(self):
        first = self.pending_hod()
        self.decide(first, self.hod, "reject", "Exams")
        second = self.pending_principal(self.ben)
        self.decide(second, self.principal, "reject", "Not this month")
        self.assertIn("rejected by the head of department. Remarks: Exams", self.alerts(self.asha, Kind.LEAVE_REJECTED)[0].message)
        self.assertIn("rejected by the Principal. Remarks: Not this month", self.alerts(self.ben, Kind.LEAVE_REJECTED)[0].message)

    def test_the_final_approval_tells_the_applicant_what_was_paid(self):
        leave = self.pending_principal()
        self.decide(leave, self.principal, "approve")
        alert = self.alerts(self.asha, Kind.LEAVE_APPROVED)[0]
        self.assertIn("is approved: 5 paid day(s).", alert.message)
        self.assertEqual(alert.leave, leave)

    def test_unpaid_days_are_mentioned(self):
        leave = self.pending_principal(self.ben)
        self.decide(leave, self.principal, "approve")
        self.assertIn("0 paid day(s), 5 without pay.", self.alerts(self.ben, Kind.LEAVE_APPROVED)[0].message)

    def test_no_alert_ever_shows_a_balance(self):
        leave = self.pending_principal()
        self.decide(leave, self.principal, "approve")
        # Decision D45: alerts never show balances. The one exception is the "your balance was updated" message,
        # which goes to the person whose balance it is (decision D71).
        for row in Notification.objects.exclude(kind=Kind.BALANCE_UPDATED):
            self.assertNotIn("balance", (row.title + row.message).lower())
        for row in Notification.objects.filter(kind=Kind.BALANCE_UPDATED):
            self.assertEqual(row.recipient, self.asha.user)

    def test_cancelling_tells_the_colleagues_with_open_requests(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assign(leave, self.ben, [MON, TUE])
        cancellation.cancel_leave(application=leave, remarks="", actor=self.asha.user)
        alert = self.alerts(self.ben, Kind.COVER_CLOSED)[0]
        self.assertIn("the applicant cancelled the leave", alert.message)
        self.assertIn("Mon 09 Nov, Tue 10 Nov", alert.message)
        self.assertEqual(self.everyone_alerted(), ["ben"])

    def test_one_colleague_with_several_dates_gets_one_alert(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=WED.isoformat())
        self.assign(leave, self.ben)
        cancellation.cancel_leave(application=leave, remarks="", actor=self.asha.user)
        self.assertEqual(len(self.alerts(self.ben, Kind.COVER_CLOSED)), 1)


class ReversalAndHolidayAlertTests(NotifyTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("leaves.reversal.today", return_value=TUE)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.leave = self.approved()
        Notification.objects.all().delete()

    def reverse(self, dates, leave=None, actor=None):
        leave = leave or self.leave
        ids = [str(leave.days.get(date=d).pk) for d in dates]
        return reversal.reverse_days(
            application=leave, data={"days": ids, "remarks": "Plans changed"}, actor=(actor or self.principal).user
        )

    def test_a_reversal_tells_the_applicant_with_the_reason(self):
        self.reverse([WED])
        alert = self.alerts(self.asha, Kind.DAYS_REVERSED)[0]
        self.assertIn("The Principal reversed Wed 11 Nov of leave", alert.message)
        self.assertIn("Plans changed", alert.message)

    def test_the_principal_reversing_their_own_days_tells_nobody(self):
        self.give(self.principal, "10")
        own = applications.submit_application(
            user=self.principal.user, data=self.payload(start_date="2026-11-12", end_date="2026-11-12")
        )
        Notification.objects.all().delete()
        self.reverse([datetime.date(2026, 11, 12)], leave=own)
        self.assertEqual(self.alerts(self.principal), [])

    def test_a_reversal_closes_cover_for_that_day(self):
        leave = self.apply(self.ben, start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assign(leave, self.chitra)
        workload.decide_workload(workload=self.rows(leave).get(), decision="accept", remarks="", actor=self.chitra.user)
        self.decide(leave, self.hod, "approve")
        self.decide(leave, self.principal, "approve")
        self.reverse([WED], leave=leave)
        self.assertIn("the day was reversed", self.alerts(self.chitra, Kind.COVER_CLOSED)[-1].message)

    def test_a_holiday_tells_the_applicants_of_every_affected_leave(self):
        pending = self.pending_hod(self.ben)
        academic.create_holiday(
            data={"academic_year": str(self.year.pk), "name": "Founders Day", "date": WED.isoformat()}, actor=make_admin()
        )
        flagged = self.alerts(self.asha, Kind.HOLIDAY_ADJUSTED)[0]
        self.assertIn("Your leave was already approved, so your balance was not changed.", flagged.message)
        recalculated = self.alerts(self.ben, Kind.HOLIDAY_ADJUSTED)[0]
        self.assertIn("That day no longer counts.", recalculated.message)
        self.assertEqual(recalculated.leave, pending)

    def test_a_holiday_that_cancels_a_leave_says_so_and_closes_cover(self):
        leave = self.apply(self.chitra, start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assign(leave, self.ben)
        academic.create_holiday(
            data={"academic_year": str(self.year.pk), "name": "Founders Day", "date": WED.isoformat()}, actor=make_admin()
        )
        self.assertIn("it was cancelled", self.alerts(self.chitra, Kind.HOLIDAY_ADJUSTED)[0].message)
        self.assertIn("a holiday was added on that date", self.alerts(self.ben, Kind.COVER_CLOSED)[-1].message)

    def test_a_holiday_that_lets_a_leave_move_on_tells_the_applicant_and_the_head(self):
        leave = self.apply(self.chitra, start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assign(leave, self.ben, [MON])
        self.assign(leave, self.ben, [TUE])
        workload.decide_workload(workload=self.rows(leave, date=MON).get(), decision="accept", remarks="", actor=self.ben.user)
        Notification.objects.all().delete()
        academic.create_holiday(
            data={"academic_year": str(self.year.pk), "name": "Founders Day", "date": TUE.isoformat()}, actor=make_admin()
        )
        self.assertIn("your leave moved on", self.alerts(self.chitra, Kind.HOLIDAY_ADJUSTED)[0].message)
        self.assertEqual(self.alerts(self.hod)[0].kind, Kind.REVIEW_NEEDED)
