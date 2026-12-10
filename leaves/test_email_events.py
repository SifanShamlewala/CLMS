"""The alerts and emails added for changes request section 9: who is told, when, and with what."""
import datetime
from unittest import mock

from django.core import mail

from core.testutils import make_admin
from leaves import approvals, balance_import, notifications, reversal, services
from leaves.models import LeaveApplication, Notification, StaffLeaveBalance
from leaves.test_transfer_requests import RequestBase
from leaves.testutils import MON, THU, TUE, WED, TimetableTestCase

Kind = Notification.Kind
Status = LeaveApplication.Status


class EventBase(TimetableTestCase):
    def setUp(self):
        super().setUp()
        self.admin.email = "admin@example.edu"      # an administrator who can be emailed
        self.admin.save()

    def got(self, who, kind=None, **filters):
        user = getattr(who, "user", who)
        rows = Notification.objects.filter(recipient=user, **filters)
        return rows.filter(kind=kind) if kind else rows

    def approve(self, leave):
        approvals.decide_leave(application=leave, decision="approve", remarks="", actor=self.hod.user)
        approvals.decide_leave(application=leave, decision="approve", remarks="", actor=self.principal.user)
        leave.refresh_from_db()
        return leave


class SubmittedTests(EventBase):
    def test_the_applicant_gets_a_confirmation_that_says_where_it_is(self):
        leave = self.apply(self.asha)
        alert = self.got(self.asha, Kind.LEAVE_SUBMITTED).get()
        self.assertEqual(alert.title, "Your leave application was submitted")
        self.assertIn(f"application #{leave.pk}", alert.message)
        self.assertIn("09 Nov to 13 Nov 2026", alert.message)
        self.assertIn("workload pending", alert.message)
        self.assertEqual(alert.leave, leave)

    def test_nobody_else_gets_the_confirmation(self):
        self.apply(self.asha)
        self.assertEqual(Notification.objects.filter(kind=Kind.LEAVE_SUBMITTED).count(), 1)

    def test_without_cover_it_says_the_head_is_next_and_the_head_is_asked(self):
        leave = self.apply(self.asha, requires_workload="")
        self.assertIn("hod pending", self.got(self.asha, Kind.LEAVE_SUBMITTED).get().message)
        self.assertTrue(self.got(self.hod, Kind.REVIEW_NEEDED, leave=leave).exists())

    def test_a_heads_and_the_principals_own_leave_are_confirmed_too(self):
        head_leave = self.apply(self.hod, requires_workload="", start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assertEqual(self.got(self.hod, Kind.LEAVE_SUBMITTED, leave=head_leave).count(), 1)
        principal_leave = self.apply(self.principal, start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assertIn("approved", self.got(self.principal, Kind.LEAVE_SUBMITTED, leave=principal_leave).get().message)

    def test_a_refused_application_sends_nothing(self):
        with self.assertRaises(Exception):
            self.apply(self.asha, start_date="2030-01-01", end_date="2030-01-02")
        self.assertFalse(Notification.objects.filter(kind=Kind.LEAVE_SUBMITTED).exists())

    def test_the_email_goes_out_after_the_save(self):
        self.asha.user.email = "asha@example.edu"
        self.asha.user.save()
        with self.captureOnCommitCallbacks(execute=True):
            leave = self.apply(self.asha)
        sent = [m for m in mail.outbox if m.to == ["asha@example.edu"]]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].subject, f"[VSCLMS] Your leave application was submitted (leave #{leave.pk})")
        self.assertIn("Current status: Workload pending", sent[0].body)


class BalanceTests(EventBase):
    def test_a_new_balance_tells_its_owner_with_the_figures(self):
        services.create_balance(data={
            "staff": str(self.ben.pk), "leave_type": str(self.cl.pk), "academic_year": str(self.year.pk), "total": "12",
        }, actor=self.admin)
        alert = self.got(self.ben, Kind.BALANCE_UPDATED).get()
        self.assertEqual(alert.title, "Your leave balance was updated")
        self.assertIn("Casual Leave balance for 2026-27 is now 12 day(s) (12 in total, 0 used)", alert.message)
        self.assertEqual(Notification.objects.filter(kind=Kind.BALANCE_UPDATED).count(), 1)     # nobody else

    def test_a_change_by_the_administrator_gives_the_reason(self):
        balance = StaffLeaveBalance.objects.get(staff=self.asha, leave_type=self.cl)
        services.update_balance(balance=balance, data={"total": "15", "remarks": "Annual top-up"}, actor=self.admin)
        alert = self.got(self.asha, Kind.BALANCE_UPDATED).get()
        self.assertIn("now 15 day(s) (15 in total, 0 used)", alert.message)
        self.assertIn("Annual top-up", alert.message)

    def test_a_refused_change_tells_nobody(self):
        balance = StaffLeaveBalance.objects.get(staff=self.asha, leave_type=self.cl)
        with self.assertRaises(Exception):
            services.update_balance(balance=balance, data={"total": "15", "remarks": ""}, actor=self.admin)
        self.assertFalse(Notification.objects.filter(kind=Kind.BALANCE_UPDATED).exists())

    def test_the_csv_import_tells_each_person_once(self):
        rows = balance_import.parse_upload(
            f"employee_id,leave_type,total\n{self.ben.employee_id},CL,6\n{self.chitra.employee_id},CL,4\n".encode())
        balance_import.apply(rows=rows, year=self.year, remarks="", actor=self.admin)
        self.assertEqual(Notification.objects.filter(kind=Kind.BALANCE_UPDATED).count(), 2)
        self.assertEqual({n.recipient for n in Notification.objects.filter(kind=Kind.BALANCE_UPDATED)}, {self.ben.user, self.chitra.user})

    def test_final_approval_tells_the_owner_how_many_days_were_deducted(self):
        leave = self.approve(self.full_cover())
        alert = self.got(self.asha, Kind.BALANCE_UPDATED).get()
        self.assertEqual(leave.status, Status.APPROVED)
        self.assertIn("5 day(s) were deducted", alert.message)
        self.assertIn("now 5 day(s) (10 in total, 5 used)", alert.message)

    def test_unpaid_leave_changes_no_balance_so_no_balance_alert(self):
        leave = self.apply(self.ben, requires_workload="", start_date=WED.isoformat(), end_date=WED.isoformat())   # Ben has no balance
        self.approve(leave)
        self.assertFalse(self.got(self.ben, Kind.BALANCE_UPDATED).exists())

    def test_giving_days_back_tells_the_owner(self):
        leave = self.approve(self.full_cover())
        Notification.objects.all().delete()
        with mock.patch("leaves.reversal.today", return_value=MON - datetime.timedelta(days=1)):
            reversal.reverse_days(
                application=leave, data={"days": [str(leave.days.get(date=THU).pk)], "remarks": "Not needed"}, actor=self.principal.user)
        alert = self.got(self.asha, Kind.BALANCE_UPDATED).get()
        self.assertIn("1 day(s) were given back", alert.message)
        self.assertIn("now 6 day(s)", alert.message)

    def test_reversing_an_unpaid_day_changes_no_balance(self):
        leave = self.apply(self.ben, requires_workload="", start_date=WED.isoformat(), end_date=WED.isoformat())
        self.approve(leave)
        Notification.objects.all().delete()
        with mock.patch("leaves.reversal.today", return_value=MON):
            reversal.reverse_days(application=leave, data={"days": [str(leave.days.get().pk)], "remarks": "x"}, actor=self.principal.user)
        self.assertFalse(Notification.objects.filter(kind=Kind.BALANCE_UPDATED).exists())


class OversightTests(EventBase):
    def test_who_is_kept_informed(self):
        users = [getattr(p, "user", p) for p in notifications.oversight()]
        self.assertIn(self.principal.user, users)
        self.assertIn(self.admin, users)

    def test_an_administrator_without_an_address_or_who_is_switched_off_is_left_out(self):
        quiet = make_admin("quiet")
        gone = make_admin("gone")
        gone.email = "gone@example.edu"
        gone.is_active = False
        gone.save()
        users = [getattr(p, "user", p) for p in notifications.oversight()]
        self.assertNotIn(quiet, users)
        self.assertNotIn(gone, users)

    def test_an_inactive_principal_is_left_out(self):
        self.principal.is_active = False
        self.principal.save()
        self.assertNotIn(self.principal.user, [getattr(p, "user", p) for p in notifications.oversight()])

    def test_the_administrator_hears_when_a_leave_reaches_the_principal(self):
        leave = self.full_cover()
        approvals.decide_leave(application=leave, decision="approve", remarks="", actor=self.hod.user)
        self.assertEqual(self.got(self.admin, Kind.REVIEW_NEEDED, leave=leave).count(), 1)
        self.assertEqual(self.got(self.principal, Kind.REVIEW_NEEDED, leave=leave).count(), 1)

    def test_but_not_at_the_head_stage(self):
        leave = self.full_cover()
        self.assertTrue(self.got(self.hod, Kind.REVIEW_NEEDED, leave=leave).exists())
        self.assertFalse(self.got(self.admin, Kind.REVIEW_NEEDED).exists())

    def test_an_approval_is_copied_to_the_administrator_but_not_to_the_one_who_did_it(self):
        leave = self.approve(self.full_cover())
        copy = self.got(self.admin, Kind.LEAVE_PROGRESS).get()
        self.assertEqual(copy.title, "A leave was approved")
        self.assertIn(f"leave #{leave.pk}", copy.message)
        self.assertIn("approved", copy.message)
        self.assertFalse(self.got(self.principal, Kind.LEAVE_PROGRESS, title="A leave was approved").exists())
        self.assertEqual(self.got(self.asha, Kind.LEAVE_APPROVED).count(), 1)

    def test_a_rejection_by_the_head_reaches_the_principal_and_the_administrator(self):
        leave = self.full_cover()
        approvals.decide_leave(application=leave, decision="reject", remarks="Not now", actor=self.hod.user)
        for who in (self.principal, self.admin):
            self.assertEqual(self.got(who, Kind.LEAVE_PROGRESS, title="A leave was rejected").count(), 1, who)
        self.assertFalse(self.got(self.hod, Kind.LEAVE_PROGRESS).exists())

    def test_a_rejection_by_the_principal_reaches_the_administrator_only(self):
        leave = self.full_cover()
        approvals.decide_leave(application=leave, decision="approve", remarks="", actor=self.hod.user)
        approvals.decide_leave(application=leave, decision="reject", remarks="No", actor=self.principal.user)
        self.assertEqual(self.got(self.admin, Kind.LEAVE_PROGRESS, title="A leave was rejected").count(), 1)
        self.assertFalse(self.got(self.principal, Kind.LEAVE_PROGRESS, title="A leave was rejected").exists())

    def test_an_administrator_without_an_address_is_not_copied(self):
        self.admin.email = ""
        self.admin.save()
        self.approve(self.full_cover())
        self.assertFalse(self.got(self.admin).exists())

    def test_the_principals_own_leave_is_copied_to_the_administrator(self):
        self.apply(self.principal, start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assertEqual(self.got(self.admin, Kind.LEAVE_PROGRESS, title="A leave was approved").count(), 1)
        self.assertFalse(self.got(self.principal, Kind.LEAVE_PROGRESS).exists())

    def test_the_copy_goes_out_by_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            leave = self.approve(self.full_cover())
        copies = [m for m in mail.outbox if m.to == ["admin@example.edu"] and "approved" in m.subject]
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].subject, f"[VSCLMS] A leave was approved (leave #{leave.pk})")


class CoverCompletedTests(EventBase):
    def test_the_last_acceptance_tells_the_principal_and_the_administrator(self):
        leave = self.apply(self.asha)
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})
        self.accept_all(leave)
        for who in (self.principal, self.admin):
            alert = self.got(who, Kind.COVER_COMPLETED).get()
            self.assertEqual(alert.title, "Cover is complete for a leave")
            self.assertIn("hod pending", alert.message)
            self.assertEqual(alert.leave, leave)
        self.assertTrue(self.got(self.hod, Kind.REVIEW_NEEDED).exists())     # the head is still asked to decide

    def test_not_while_anything_is_still_waiting(self):
        leave = self.apply(self.asha)
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})
        from leaves import workload
        first = self.rows(leave, status="PENDING", is_deleted=False).first()
        workload.decide_workload(workload=first, decision="accept", remarks="", actor=first.assigned_staff.user)
        self.assertFalse(Notification.objects.filter(kind=Kind.COVER_COMPLETED).exists())

    def test_the_colleague_who_accepted_last_is_not_told_about_their_own_action(self):
        leave = self.apply(self.asha)
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})
        self.accept_all(leave)
        self.assertFalse(self.got(self.chitra, Kind.COVER_COMPLETED).exists())
        self.assertFalse(self.got(self.ben, Kind.COVER_COMPLETED).exists())

    def test_a_leave_that_needs_no_cover_never_says_cover_is_complete(self):
        self.apply(self.asha, start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assertFalse(Notification.objects.filter(kind=Kind.COVER_COMPLETED).exists())

    def test_an_administrator_without_an_address_is_not_told(self):
        self.admin.email = ""
        self.admin.save()
        self.full_cover()
        self.assertFalse(self.got(self.admin).exists())
        self.assertTrue(self.got(self.principal, Kind.COVER_COMPLETED).exists())


class ConflictTests(EventBase):
    def setUp(self):
        super().setUp()
        self.leave = self.full_cover()          # Chitra covers Asha's Monday, Ben covers Tuesday

    def apply_for(self, person, date):
        return self.apply(person, requires_workload="", start_date=date.isoformat(), end_date=date.isoformat())

    def test_applying_for_leave_on_a_day_you_cover_is_a_conflict(self):
        new = self.apply_for(self.chitra, MON)
        for who in (self.asha, self.hod, self.principal, self.admin):
            alert = self.got(who, Kind.WORKLOAD_CONFLICT).get()
            self.assertEqual(alert.title, "Cover conflict: a colleague applied for leave", who)
            self.assertIn(f"leave #{new.pk}", alert.message)
            self.assertIn(f"leave #{self.leave.pk}", alert.message)
            self.assertIn("Mon 09 Nov", alert.message)
            self.assertEqual(alert.url, "/transfers/")
            self.assertEqual(alert.leave, self.leave)

    def test_the_lectures_are_named_in_the_email(self):
        self.chitra.user.email = "chitra@example.edu"
        self.chitra.user.save()
        with self.captureOnCommitCallbacks(execute=True):
            self.apply_for(self.chitra, MON)
        message = next(m for m in mail.outbox if m.to == ["admin@example.edu"] and "conflict" in m.subject.lower())
        self.assertIn("09:00", message.body)
        self.assertIn("Physics", message.body)
        self.assertIn("arrange another colleague", message.body)

    def test_the_person_who_applied_is_not_told_about_it(self):
        self.apply_for(self.chitra, MON)
        self.assertFalse(self.got(self.chitra, Kind.WORKLOAD_CONFLICT).exists())

    def test_a_day_without_duties_is_no_conflict(self):
        self.apply_for(self.chitra, WED)
        self.assertFalse(Notification.objects.filter(kind=Kind.WORKLOAD_CONFLICT).exists())

    def test_a_different_person_with_no_duties_is_no_conflict(self):
        self.apply_for(self.ben, MON)           # Ben covers Tuesday, not Monday
        self.assertFalse(Notification.objects.filter(kind=Kind.WORKLOAD_CONFLICT).exists())

    def test_closed_cover_is_not_a_conflict(self):
        from leaves.models import LeaveWorkload
        LeaveWorkload.objects.filter(assigned_staff=self.chitra).update(status="CANCELLED")
        self.apply_for(self.chitra, MON)
        self.assertFalse(Notification.objects.filter(kind=Kind.WORKLOAD_CONFLICT).exists())

    def test_a_rejected_leave_is_not_a_conflict(self):
        approvals.decide_leave(application=self.leave, decision="reject", remarks="No", actor=self.hod.user)
        Notification.objects.all().delete()
        self.apply_for(self.chitra, MON)
        self.assertFalse(Notification.objects.filter(kind=Kind.WORKLOAD_CONFLICT).exists())

    def test_each_covered_leave_gets_its_own_alert(self):
        second = self.apply(self.ben, requires_workload="", start_date=MON.isoformat(), end_date=MON.isoformat())
        # Ben has a lecture on Monday; Chitra now also covers Ben's leave on that day
        from leaves.models import LeaveWorkload
        LeaveWorkload.objects.create(
            leave_day=second.days.get(), assigned_staff=self.chitra, date=MON, status="ACCEPTED",
        )
        self.apply_for(self.chitra, MON)
        self.assertEqual(Notification.objects.filter(kind=Kind.WORKLOAD_CONFLICT, recipient=self.principal.user).count(), 2)

    def test_cover_conflicts_groups_by_leave(self):
        found = notifications.cover_conflicts(self.chitra, [MON, TUE])
        self.assertEqual(list(found), [self.leave])
        self.assertEqual(len(found[self.leave]), 2)          # the 09:00 lecture and the lab


class TransferCopyTests(RequestBase):
    def setUp(self):
        super().setUp()
        self.admin.email = "admin@example.edu"
        self.admin.save()

    def test_the_principal_and_the_administrator_are_told_of_a_request_the_head_decides(self):
        self.ask()
        for who in (self.principal.user, self.admin):
            alert = Notification.objects.filter(recipient=who, kind=Kind.TRANSFER_REQUESTED).get()
            self.assertEqual(alert.title, "A cover transfer was requested")
            self.assertIn("waiting for a decision", alert.message)
        head = Notification.objects.filter(recipient=self.hod.user, kind=Kind.TRANSFER_REQUESTED).get()
        self.assertEqual(head.title, "A cover transfer needs your decision")

    def test_nobody_is_told_twice(self):
        self.ask()
        for who in (self.hod.user, self.principal.user, self.admin):
            self.assertEqual(Notification.objects.filter(recipient=who, kind=Kind.TRANSFER_REQUESTED).count(), 1, who)

    def test_the_person_who_asked_gets_no_copy(self):
        self.ask()
        self.assertFalse(Notification.objects.filter(recipient=self.ben.user, kind=Kind.TRANSFER_REQUESTED).exists())
