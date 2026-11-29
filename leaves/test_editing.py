"""Editing and deleting a submitted application (decision D50)."""
import datetime
from decimal import Decimal as D
from unittest import mock

from django.core.exceptions import PermissionDenied

from academics import services as academic_services
from core.testutils import make_admin
from core.validation import DomainError
from leaves import editing, workload
from leaves.models import (
    BalanceTransaction, LeaveApplication, LeaveApprovalLog, LeaveDay, LeaveWorkload, Notification, StaffLeaveBalance,
)
from leaves.testutils import FRI, MON, NEXT_MON, THU, TUE, WED, EditTestCase

LD = LeaveDay.Status
WS = LeaveWorkload.Status


def actions(leave, name):
    return list(LeaveApprovalLog.objects.filter(leave=leave, action=name).order_by("id"))


class EditContentTests(EditTestCase):
    def test_changing_only_the_reason_keeps_days_and_cover(self):
        self.assign(self.leave, self.ben)
        ids = set(self.leave.days.values_list("pk", flat=True))
        result = self.edit(reason="A different reason")
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.reason, "A different reason")
        self.assertEqual(self.leave.status, "WORKLOAD_PENDING")
        self.assertEqual(set(self.leave.days.values_list("pk", flat=True)), ids)
        self.assertEqual(result["cover_closed"], 0)
        self.assertEqual(set(self.rows(self.leave).values_list("status", flat=True)), {WS.PENDING})

    def test_changing_only_the_leave_type_keeps_cover(self):
        self.assign(self.leave, self.ben)
        self.edit(leave_type=str(self.el.pk))
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.leave_type_id, self.el.pk)
        self.assertEqual(set(self.rows(self.leave).values_list("status", flat=True)), {WS.PENDING})

    def test_nothing_changed_is_refused_and_cover_is_not_touched(self):
        self.assign(self.leave, self.ben)
        with self.assertRaises(DomainError) as ctx:
            self.edit()
        self.assertEqual(ctx.exception.errors["form"], "You haven't changed anything.")
        self.assertEqual(set(self.rows(self.leave).values_list("status", flat=True)), {WS.PENDING})
        self.assertEqual(actions(self.leave, "LEAVE_UPDATED"), [])

    def test_shorter_range_deletes_dropped_days_without_history(self):
        result = self.edit(end_date=WED.isoformat())
        self.leave.refresh_from_db()
        self.assertEqual(self.live(), [MON, TUE, WED])
        self.assertEqual(set(self.all_days()), {MON, TUE, WED})  # THU and FRI were deleted
        self.assertEqual(result["removed"], [THU, FRI])
        self.assertEqual((self.leave.end_date, self.leave.total_days_counted), (WED, D("3")))

    def test_dropped_day_with_cover_history_is_retired_not_lost(self):
        self.assign(self.leave, self.ben)
        result = self.edit(end_date=WED.isoformat())
        self.assertEqual(self.live(), [MON, TUE, WED])
        thursday = self.all_days()[THU]
        self.assertEqual((thursday.status, thursday.is_counted, thursday.blocks_overlap, thursday.workload_required),
                         (LD.CANCELLED, False, False, False))
        self.assertTrue(thursday.workloads.exists())  # the cover history still points at it
        self.assertEqual(result["removed"], [THU, FRI])
        self.assertEqual(self.leave.days.filter(is_counted=True).count(), 3)

    def test_longer_range_adds_days(self):
        result = self.edit(end_date="2026-11-17")  # Tuesday of the next week
        self.leave.refresh_from_db()
        self.assertEqual(len(self.live()), 9)  # includes the weekend rows (not counted)
        self.assertEqual(result["added"][0], datetime.date(2026, 11, 14))
        self.assertEqual(self.leave.total_days_counted, D("8"))  # Saturday counts: only Sunday is always off

    def test_moving_the_dates_replaces_every_day(self):
        self.edit(start_date="2026-11-23", end_date="2026-11-24")
        self.assertEqual(self.live(), [datetime.date(2026, 11, 23), datetime.date(2026, 11, 24)])
        self.assertEqual(self.leave.days.filter(date=MON).count(), 0)  # the old dates had no cover, so they are gone

    def test_half_day_changes_the_fraction(self):
        self.edit(**{f"part_{MON.isoformat()}": "HALF_AM"})
        day = self.all_days()[MON]
        self.assertEqual((day.day_part, day.fraction), ("HALF_AM", D("0.5")))
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.total_days_counted, D("4.5"))

    def test_every_date_still_has_exactly_one_day(self):
        self.assign(self.leave, self.ben)
        self.edit(end_date=WED.isoformat())
        self.edit(end_date=FRI.isoformat())
        dates = list(self.leave.days.values_list("date", flat=True))
        self.assertEqual(len(dates), len(set(dates)))

    def test_snapshots_are_worked_out_again(self):
        StaffLeaveBalance.objects.filter(staff=self.asha).update(total=D("2"))
        self.edit(end_date=WED.isoformat())
        self.leave.refresh_from_db()
        self.assertEqual((self.leave.total_days_paid, self.leave.total_days_lwp, self.leave.balance_before),
                         (D("2"), D("1"), D("2")))
        self.assertEqual(self.leave.days.filter(is_lwp=True).count(), 1)

    def test_an_edit_never_touches_the_balance(self):
        self.edit(end_date=WED.isoformat())
        balance = StaffLeaveBalance.objects.get(staff=self.asha)
        self.assertEqual(balance.used, D("0"))
        self.assertFalse(BalanceTransaction.objects.exists())

    def test_the_applicant_stays_the_same(self):
        self.edit(reason="x")
        self.assertEqual(LeaveApplication.objects.get(pk=self.leave.pk).applicant_id, self.asha.pk)
        self.assertFalse(self.leave.days.exclude(staff=self.asha).exists())


class RetiredDaysTests(EditTestCase):
    def setUp(self):
        super().setUp()
        self.assign(self.leave, self.ben)
        self.edit(end_date=WED.isoformat())  # THU and FRI are retired

    def test_a_retired_date_is_free_for_another_leave(self):
        other = self.apply(self.asha, start_date=THU.isoformat(), end_date=FRI.isoformat(), requires_workload="")
        self.assertEqual(other.days.filter(is_counted=True).count(), 2)

    def test_editing_back_revives_the_same_rows(self):
        retired = {d: day.pk for d, day in self.all_days().items() if d in (THU, FRI)}
        self.edit(end_date=FRI.isoformat())
        again = {d: day.pk for d, day in self.all_days().items() if d in (THU, FRI)}
        self.assertEqual(retired, again)
        self.assertEqual(self.live(), [MON, TUE, WED, THU, FRI])
        self.assertEqual(self.all_days()[THU].status, LD.PENDING)
        self.assertTrue(self.all_days()[THU].blocks_overlap)

    def test_editing_back_is_refused_when_the_date_was_taken_meanwhile(self):
        self.apply(self.asha, start_date=THU.isoformat(), end_date=THU.isoformat(), requires_workload="")
        with self.assertRaises(DomainError) as ctx:
            self.edit(end_date=FRI.isoformat())
        self.assertIn("already have leave", ctx.exception.errors["start_date"])

    def test_retired_days_are_not_in_the_leave_page_or_totals(self):
        self.sign_in(self.asha)
        page = self.client.get(f"/leaves/{self.leave.pk}/").content.decode()
        self.assertIn("Wed, 11 Nov 2026", page)
        self.assertNotIn("Thu, 12 Nov 2026", page)

    def test_a_holiday_on_a_retired_date_changes_nothing(self):
        before = LeaveApprovalLog.objects.filter(action="HOLIDAY_ADJUSTED").count()
        holiday = academic_services.create_holiday(
            data={"date": THU.isoformat(), "name": "Founders day", "academic_year": str(self.year.pk)},
            actor=make_admin(),
        )
        self.assertEqual(LeaveApprovalLog.objects.filter(action="HOLIDAY_ADJUSTED").count(), before)
        self.assertEqual(self.all_days()[THU].status, LD.CANCELLED)

    def test_final_approval_leaves_retired_days_alone(self):
        self.edit(end_date=WED.isoformat(), requires_workload="")  # no cover needed: on to the head
        self.decide_leave(self.hod, "approve")
        self.decide_leave(self.principal, "approve")
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.status, "APPROVED")
        days = self.all_days()
        self.assertEqual((days[THU].status, days[FRI].status), (LD.CANCELLED, LD.CANCELLED))
        self.assertEqual(days[WED].status, LD.APPROVED)
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).used, D("3"))
        self.assertEqual(BalanceTransaction.objects.filter(leave=self.leave).count(), 3)

    def decide_leave(self, person, decision):
        from leaves import approvals
        return approvals.decide_leave(application=self.leave, decision=decision, remarks="", actor=person.user)


class EditCoverTests(EditTestCase):
    def test_changing_the_days_closes_all_cover_and_tells_colleagues(self):
        self.assign(self.leave, self.ben)
        self.assign(self.leave, self.chitra, days=[MON])
        result = self.edit(end_date=WED.isoformat())
        self.assertEqual(result["cover_closed"], 6)
        self.assertEqual(set(self.rows(self.leave).values_list("status", flat=True)), {WS.CANCELLED})
        for person in (self.ben, self.chitra):
            self.assertTrue(Notification.objects.filter(recipient=person.user, kind="COVER_CLOSED").exists())
        self.assertIn("changed the leave", Notification.objects.filter(recipient=self.ben.user, kind="COVER_CLOSED").latest("id").message)

    def test_accepted_cover_is_closed_too(self):
        self.assign(self.leave, self.ben)
        first = self.rows(self.leave).first()
        workload.decide_workload(workload=first, decision="accept", remarks="", actor=self.ben.user)
        self.edit(start_date=TUE.isoformat())
        self.assertEqual(self.rows(self.leave).get(pk=first.pk).status, WS.CANCELLED)

    def test_nobody_is_asked_again_automatically(self):
        self.assign(self.leave, self.ben)
        self.edit(end_date=WED.isoformat())
        self.assertFalse(self.rows(self.leave, status=WS.PENDING).exists())

    def test_a_half_day_counts_as_a_change_to_the_days(self):
        self.assign(self.leave, self.ben)
        result = self.edit(**{f"part_{MON.isoformat()}": "HALF_PM"})
        self.assertEqual(result["cover_closed"], 5)

    def test_ticking_no_cover_sends_the_leave_to_the_head(self):
        self.assign(self.leave, self.ben)
        result = self.edit(requires_workload="")
        self.leave.refresh_from_db()
        self.assertTrue(result["moved_on"])
        self.assertEqual((self.leave.status, self.leave.requires_workload), ("HOD_PENDING", False))
        self.assertFalse(self.leave.days.filter(workload_required=True).exists())
        self.assertEqual(set(self.rows(self.leave).values_list("status", flat=True)), {WS.CANCELLED})
        self.assertTrue(Notification.objects.filter(recipient=self.hod.user, kind="REVIEW_NEEDED").exists())

    def test_a_head_editing_their_own_leave(self):
        leave = self.apply(self.hod)
        self.assertEqual(leave.status, "WORKLOAD_PENDING")
        self.edit(leave=leave, reason="Changed")
        leave.refresh_from_db()
        self.assertEqual(leave.reason, "Changed")


class EditAuditTests(EditTestCase):
    def test_two_audit_rows_with_before_and_after(self):
        self.assign(self.leave, self.ben)
        self.edit(end_date=WED.isoformat(), reason="Shorter")
        updated = actions(self.leave, "LEAVE_UPDATED")[-1]
        self.assertEqual(updated.action_by, self.asha.user)
        self.assertEqual((updated.before["end_date"], updated.after["end_date"]), ("2026-11-13", "2026-11-11"))
        self.assertEqual((updated.before["reason"], updated.after["reason"]), ("Family function", "Shorter"))
        days = actions(self.leave, "LEAVE_DAY_UPDATED")[-1]
        self.assertEqual(days.after["removed"], ["2026-11-12", "2026-11-13"])
        self.assertEqual((days.after["added"], days.after["kept"], days.after["cover_closed"]), ([], 3, 5))
        self.assertEqual(days.before["dates"][0], "2026-11-09")

    def test_a_refused_edit_writes_nothing(self):
        with self.assertRaises(DomainError):
            self.edit()
        self.assertEqual(actions(self.leave, "LEAVE_DAY_UPDATED"), [])


class EditRulesTests(EditTestCase):
    def test_only_the_applicant_may_edit(self):
        for person in (self.ben, self.hod, self.principal, self.maths_hod):
            with self.assertRaises(PermissionDenied, msg=person):
                self.edit(person=person, reason="Hijacked")
        with self.assertRaises(PermissionDenied):
            editing.edit_application(application=self.leave, data=self.data(reason="x"), actor=make_admin())
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.reason, "Family function")

    def test_an_inactive_applicant_cannot_edit(self):
        self.asha.is_active = False
        self.asha.save()
        with self.assertRaises(PermissionDenied):
            self.edit(reason="x")

    def test_not_editable_once_it_moved_on(self):
        for status in ("HOD_PENDING", "PRINCIPAL_PENDING", "APPROVED", "REJECTED", "CANCELLED"):
            LeaveApplication.objects.filter(pk=self.leave.pk).update(status=status)
            with self.assertRaises(DomainError, msg=status) as ctx:
                self.edit(reason=f"After {status}")
            self.assertEqual(ctx.exception.errors["form"], editing.NOT_EDITABLE)

    def test_a_deleted_application_cannot_be_edited(self):
        self.delete()
        with self.assertRaises(DomainError):
            self.edit(reason="x")

    def test_the_principals_own_approved_leave_cannot_be_edited(self):
        leave = self.apply(self.principal, requires_workload="")
        self.assertEqual(leave.status, "APPROVED")
        with self.assertRaises(DomainError):
            self.edit(leave=leave, reason="x")

    def test_overlap_with_another_application_is_refused(self):
        self.apply(self.asha, start_date="2026-11-23", end_date="2026-11-24", requires_workload="")
        with self.assertRaises(DomainError) as ctx:
            self.edit(end_date="2026-11-23")
        self.assertIn("already have leave", ctx.exception.errors["start_date"])
        self.assertEqual(self.live()[-1], FRI)

    def test_the_leaves_own_days_never_clash_with_themselves(self):
        self.edit(reason="Same dates, new reason")  # would raise if its own days counted as an overlap

    def test_a_rejected_application_does_not_block_an_edit(self):
        other = self.apply(self.asha, start_date="2026-11-23", end_date="2026-11-24", requires_workload="")
        self.decide_reject(other)
        self.edit(end_date="2026-11-23")

    def decide_reject(self, leave):
        from leaves import approvals
        approvals.decide_leave(application=leave, decision="reject", remarks="No", actor=self.hod.user)

    def test_input_is_validated_like_a_new_application(self):
        cases = [
            ({"reason": ""}, "reason"), ({"start_date": "x"}, "start_date"), ({"end_date": "2026-11-01"}, "end_date"),
            ({"leave_type": "999"}, "leave_type"), ({"start_date": "2025-01-01"}, "start_date"),
            ({"end_date": "2027-08-01"}, "end_date"),
        ]
        for changes, field in cases:
            with self.assertRaises(DomainError, msg=changes) as ctx:
                self.edit(**changes)
            self.assertIn(field, ctx.exception.errors, changes)
        self.leave.refresh_from_db()
        self.assertEqual((self.leave.start_date, self.leave.end_date), (MON, FRI))

    def test_a_range_with_no_countable_day_is_refused(self):
        with self.assertRaises(DomainError):
            self.edit(start_date="2026-11-15", end_date="2026-11-15")  # a Sunday

    def test_a_failure_halfway_changes_nothing(self):
        self.assign(self.leave, self.ben)
        with mock.patch("leaves.editing.audit.record", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.edit(end_date=WED.isoformat())
        self.leave.refresh_from_db()
        self.assertEqual((self.leave.end_date, len(self.live())), (FRI, 5))
        self.assertEqual(set(self.rows(self.leave).values_list("status", flat=True)), {WS.PENDING})
        self.assertEqual(self.leave.days.count(), 5)

    def test_a_racing_duplicate_becomes_a_friendly_error(self):
        from django.db import IntegrityError
        with mock.patch("leaves.editing.LeaveDay.objects.bulk_update", side_effect=IntegrityError("dup")):
            with self.assertRaises(DomainError) as ctx:
                self.edit(**{f"part_{MON.isoformat()}": "HALF_AM"})
        self.assertIn("Another application", ctx.exception.errors["form"])

    def test_edit_preview_writes_nothing_and_checks_the_same_rules(self):
        preview = editing.build_edit_preview(user=self.asha.user, application=self.leave, data=self.data(end_date=WED.isoformat()))
        self.assertEqual(preview.summary["counted"], D("3"))
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.end_date, FRI)
        with self.assertRaises(PermissionDenied):
            editing.build_edit_preview(user=self.ben.user, application=self.leave, data=self.data())
        LeaveApplication.objects.filter(pk=self.leave.pk).update(status="HOD_PENDING")
        with self.assertRaises(DomainError):
            editing.build_edit_preview(user=self.asha.user, application=self.leave, data=self.data(reason="x"))

    def test_preview_does_not_warn_about_the_leave_itself(self):
        preview = editing.build_edit_preview(user=self.asha.user, application=self.leave, data=self.data(reason="x"))
        self.assertFalse([w for w in preview.warnings if "waiting for a decision" in w])

    def test_edit_values_describe_the_leave_including_half_days(self):
        self.edit(**{f"part_{MON.isoformat()}": "HALF_PM"})
        self.leave.refresh_from_db()
        values = editing.edit_values(self.leave)
        self.assertEqual(
            (values["leave_type"], values["start_date"], values["end_date"], values["requires_workload"]),
            (str(self.cl.pk), "2026-11-09", "2026-11-13", "on"),
        )
        self.assertEqual(values["part_2026-11-09"], "HALF_PM")
        self.assertNotIn("part_2026-11-10", values)


class DeleteTests(EditTestCase):
    def test_delete_is_a_soft_delete_that_frees_the_dates(self):
        self.delete(remarks="Changed my mind")
        leave = LeaveApplication.objects.get(pk=self.leave.pk)
        self.assertEqual((leave.is_deleted, leave.deleted_by), (True, self.asha.user))
        self.assertIsNotNone(leave.deleted_at)
        self.assertEqual(leave.status, "WORKLOAD_PENDING")
        self.assertFalse(leave.days.filter(blocks_overlap=True).exists())
        self.assertEqual(set(leave.days.values_list("status", flat=True)), {LD.CANCELLED})
        again = self.apply(self.asha)  # the same dates again
        self.assertEqual(again.days.count(), 5)

    def test_delete_closes_unanswered_cover_and_tells_colleagues(self):
        self.assign(self.leave, self.ben)
        self.delete()
        self.assertEqual(set(self.rows(self.leave).values_list("status", flat=True)), {WS.CANCELLED})
        alert = Notification.objects.filter(recipient=self.ben.user, kind="COVER_CLOSED").latest("id")
        self.assertIn("deleted the leave", alert.message)

    def test_delete_is_audited(self):
        self.delete(remarks="Wrong dates")
        row = actions(self.leave, "LEAVE_DELETED")[0]
        self.assertEqual((row.action_by, row.remarks, row.after), (self.asha.user, "Wrong dates", {"deleted": True}))

    def test_delete_refused_after_a_colleague_answered(self):
        self.assign(self.leave, self.ben)
        workload.decide_workload(workload=self.rows(self.leave).first(), decision="accept", remarks="", actor=self.ben.user)
        with self.assertRaises(DomainError) as ctx:
            self.delete()
        self.assertIn("can no longer be deleted", ctx.exception.errors["form"])
        self.assertFalse(LeaveApplication.objects.get(pk=self.leave.pk).is_deleted)

    def test_delete_refused_after_it_moved_on(self):
        for status in ("HOD_PENDING", "PRINCIPAL_PENDING", "APPROVED", "REJECTED", "CANCELLED"):
            LeaveApplication.objects.filter(pk=self.leave.pk).update(status=status)
            with self.assertRaises(DomainError, msg=status):
                self.delete()

    def test_only_the_applicant_may_delete(self):
        for person in (self.ben, self.hod, self.principal):
            with self.assertRaises(PermissionDenied):
                self.delete(person=person)
        with self.assertRaises(PermissionDenied):
            editing.delete_application(application=self.leave, remarks="", actor=make_admin())
        self.assertFalse(LeaveApplication.objects.get(pk=self.leave.pk).is_deleted)

    def test_deleting_twice_is_refused(self):
        self.delete()
        with self.assertRaises(DomainError):
            self.delete()

    def test_the_reason_is_limited(self):
        with self.assertRaises(DomainError) as ctx:
            self.delete(remarks="x" * 301)
        self.assertIn("remarks", ctx.exception.errors)
        self.assertFalse(LeaveApplication.objects.get(pk=self.leave.pk).is_deleted)

    def test_delete_never_touches_the_balance(self):
        self.delete()
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).used, D("0"))
        self.assertFalse(BalanceTransaction.objects.exists())

    def test_a_failure_halfway_deletes_nothing(self):
        self.assign(self.leave, self.ben)
        with mock.patch("leaves.editing.audit.record", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.delete()
        leave = LeaveApplication.objects.get(pk=self.leave.pk)
        self.assertFalse(leave.is_deleted)
        self.assertTrue(leave.days.filter(blocks_overlap=True).exists())
        self.assertEqual(set(self.rows(self.leave).values_list("status", flat=True)), {WS.PENDING})

    def test_a_deleted_leave_leaves_every_list(self):
        self.sign_in(self.asha)
        self.assertIn(f"/leaves/{self.leave.pk}/", self.client.get("/leaves/mine/").content.decode())
        self.delete()
        self.assertNotIn(f"/leaves/{self.leave.pk}/", self.client.get("/leaves/mine/").content.decode())
        for person in (self.asha, self.hod, self.principal):
            self.sign_in(person)
            self.assertEqual(self.client.get(f"/leaves/{self.leave.pk}/").status_code, 404)

    def test_a_deleted_leave_is_left_out_of_reports(self):
        from reports import services
        from reports.scope import ReportScope
        scope = ReportScope(self.principal.user)
        filters, _ = services.parse_filters(scope, {}, "monthly")
        before = services.build("monthly", scope, filters).tables[0].totals["requested"]
        self.delete()
        after = services.build("monthly", scope, filters).tables[0].totals["requested"]
        self.assertEqual((before, after), (D("5"), D("0")))

    def test_the_audit_trail_survives_a_delete(self):
        self.delete()
        self.assertTrue(LeaveApprovalLog.objects.filter(leave=self.leave, action="LEAVE_CREATED").exists())
