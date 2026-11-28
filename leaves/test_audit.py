import datetime
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth import get_user_model

from academics import services as academic
from academics.models import AcademicYear, Holiday, PolicyConfig
from accounts import services as accounts
from accounts.models import Department, Designation
from core import audit
from core.testutils import make_admin
from leaves import applications, cancellation, services as balances, workload
from leaves.models import BalanceTransaction, LeaveApplication, LeaveApprovalLog, LeaveWorkload, StaffLeaveBalance
from leaves.testutils import MON, TUE, WED, ApprovalTestCase, ReversalTestCase

Action = LeaveApprovalLog.Action
Status = LeaveApplication.Status
W = LeaveWorkload.Status


class AuditTestCase(ApprovalTestCase):
    def audit_rows(self, action, **filters):
        return list(LeaveApprovalLog.objects.filter(action=action, **filters).order_by("id"))

    def one(self, action, **filters):
        rows = self.audit_rows(action, **filters)
        self.assertEqual(len(rows), 1, f"{action}: {len(rows)} rows")
        return rows[0]


class RecordTests(AuditTestCase):
    def test_a_row_is_written_with_everything_given(self):
        leave = self.pending_hod()
        row = audit.record(
            "POLICY_UPDATED", actor=self.hod.user, leave=leave, target="x" * 200, remarks="y" * 400,
            before={"a": 1}, after={"b": 2},
        )
        row.refresh_from_db()
        self.assertEqual((row.action, row.action_by, row.leave), (Action.POLICY_UPDATED, self.hod.user, leave))
        self.assertEqual((len(row.target), len(row.remarks)), (120, 300))  # trimmed, never an error
        self.assertEqual((row.before, row.after), ({"a": 1}, {"b": 2}))

    def test_a_setup_event_belongs_to_no_leave(self):
        row = audit.record("HOLIDAY_ADDED", actor=make_admin(), target="Holiday: X")
        self.assertIsNone(row.leave)

    def test_dates_and_decimals_become_plain_json(self):
        row = audit.record("POLICY_UPDATED", after={"day": datetime.date(2026, 11, 9), "days": D("2.5")})
        row.refresh_from_db()
        self.assertEqual(row.after, {"day": "2026-11-09", "days": "2.5"})

    def test_an_unknown_action_is_a_programming_error(self):
        with self.assertRaises(ValueError):
            audit.record("NOT_AN_ACTION")
        self.assertEqual(LeaveApprovalLog.objects.filter(action="NOT_AN_ACTION").count(), 0)

    def test_the_actor_may_be_missing_for_system_events(self):
        self.assertIsNone(audit.record("HOLIDAY_ADJUSTED").action_by)

    def test_rows_stay_append_only(self):
        row = audit.record("POLICY_UPDATED")
        with self.assertRaises(RuntimeError):
            row.delete()


class LeaveEventTests(AuditTestCase):
    def test_creating_a_leave_records_it_and_its_days(self):
        leave = self.pending_hod()
        created = self.one(Action.LEAVE_CREATED, leave=leave)
        self.assertEqual(created.action_by, self.asha.user)
        self.assertEqual(created.after["status"], "HOD_PENDING")
        self.assertEqual((created.after["leave_type"], created.after["counted"]), ("CL", "5.0"))
        self.assertEqual(self.one(Action.LEAVE_DAY_CREATED, leave=leave).after, {"days": 5})

    def test_assigning_cover_records_who_and_which_dates(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assign(leave, self.ben)
        row = self.one(Action.WORKLOAD_ASSIGNED, leave=leave)
        self.assertEqual(row.after["dates"], ["2026-11-09", "2026-11-10"])
        self.assertEqual(row.action_by, self.asha.user)

    def test_an_accepted_request_records_the_answer_and_the_move_on(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assign(leave, self.ben)
        workload.decide_workload(workload=self.rows(leave).get(), decision="accept", remarks="Glad to", actor=self.ben.user)
        accepted = self.one(Action.WORKLOAD_ACCEPTED, leave=leave)
        self.assertEqual((accepted.remarks, accepted.action_by), ("Glad to", self.ben.user))
        self.assertEqual((accepted.before["status"], accepted.after["status"]), ("PENDING", "ACCEPTED"))
        moved = self.one(Action.LEAVE_UPDATED, leave=leave)
        self.assertEqual((moved.before["status"], moved.after["status"]), ("WORKLOAD_PENDING", "HOD_PENDING"))

    def test_a_rejected_request_records_both_the_answer_and_the_outcome(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assign(leave, self.ben)
        workload.decide_workload(workload=self.rows(leave).get(), decision="reject", remarks="Exams", actor=self.ben.user)
        self.assertEqual(self.one(Action.WORKLOAD_REJECTED, leave=leave).remarks, "Exams")
        outcome = self.one(Action.LEAVE_REJECTED, leave=leave)
        self.assertEqual((outcome.before["status"], outcome.after["status"]), ("WORKLOAD_PENDING", "REJECTED"))
        self.assertEqual(outcome.action_by, self.ben.user)

    def test_withdrawing_a_request_is_recorded(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assign(leave, self.ben)
        workload.remove_workload(workload=self.rows(leave).get(), actor=self.asha.user)
        row = self.one(Action.LEAVE_UPDATED, leave=leave)
        self.assertEqual(row.remarks, "Cover request withdrawn")

    def test_a_head_decision_records_the_status_change(self):
        leave = self.pending_hod()
        self.decide(leave, self.hod, "approve", "Fine")
        row = self.one(Action.HOD_APPROVED, leave=leave)
        self.assertEqual((row.before["status"], row.after["status"]), ("HOD_PENDING", "PRINCIPAL_PENDING"))

    def test_a_head_rejection_records_the_outcome_too(self):
        leave = self.pending_hod()
        self.decide(leave, self.hod, "reject", "No")
        self.assertEqual(self.one(Action.HOD_REJECTED, leave=leave).remarks, "No")
        self.assertEqual(self.one(Action.LEAVE_REJECTED, leave=leave).after["status"], "REJECTED")

    def test_final_approval_records_the_decision_the_outcome_and_the_balance(self):
        leave = self.pending_principal()
        self.decide(leave, self.principal, "approve", "Granted")
        self.assertEqual(self.one(Action.PRINCIPAL_APPROVED, leave=leave).remarks, "Granted")
        outcome = self.one(Action.LEAVE_APPROVED, leave=leave)
        self.assertEqual((outcome.after["paid"], outcome.after["lwp"], outcome.after["balance_after"]), ("5.0", "0", "5.0"))
        deducted = self.one(Action.BALANCE_DEDUCTED, leave=leave)
        self.assertEqual((deducted.before["remaining"], deducted.after["remaining"], deducted.after["deducted"]), ("10.0", "5.0", "5.0"))

    def test_an_all_unpaid_approval_records_no_balance_movement(self):
        leave = self.pending_principal(self.ben)
        self.decide(leave, self.principal, "approve")
        self.assertEqual(self.audit_rows(Action.BALANCE_DEDUCTED, leave=leave), [])
        self.assertEqual(self.one(Action.LEAVE_APPROVED, leave=leave).after["lwp"], "5.0")

    def test_the_principals_own_leave_records_the_automatic_approval(self):
        self.give(self.principal, "10")
        leave = applications.submit_application(user=self.principal.user, data=self.payload())
        self.assertEqual(
            [r.action for r in LeaveApprovalLog.objects.filter(leave=leave)],
            ["LEAVE_CREATED", "LEAVE_DAY_CREATED", "PRINCIPAL_AUTO_APPROVED", "LEAVE_APPROVED", "BALANCE_DEDUCTED"],
        )

    def test_cancelling_records_the_status_change(self):
        leave = self.apply()
        cancellation.cancel_leave(application=leave, remarks="Changed my mind", actor=self.asha.user)
        row = self.one(Action.LEAVE_CANCELLED, leave=leave)
        self.assertEqual((row.remarks, row.before["status"], row.after["status"]), ("Changed my mind", "WORKLOAD_PENDING", "CANCELLED"))

    def test_the_whole_story_of_one_leave_reads_in_order(self):
        leave = self.pending_principal()
        self.decide(leave, self.principal, "approve")
        actions = list(LeaveApprovalLog.objects.filter(leave=leave).values_list("action", flat=True))
        self.assertEqual(actions, [
            "LEAVE_CREATED", "LEAVE_DAY_CREATED", "HOD_APPROVED", "PRINCIPAL_APPROVED", "LEAVE_APPROVED", "BALANCE_DEDUCTED",
        ])


class ReversalAndHolidayEventTests(ReversalTestCase):
    def test_a_reversal_records_the_days_and_the_restored_balance(self):
        self.reverse([WED, self.TODAY.replace(day=12)], "Plans changed")
        row = LeaveApprovalLog.objects.get(action=Action.LEAVE_PARTIALLY_REVERSED)
        self.assertEqual(row.before["days"], ["2026-11-11", "2026-11-12"])
        self.assertEqual((row.after["status"], row.after["restored"]), ("REVERSED", "2.0"))
        restored = LeaveApprovalLog.objects.get(action=Action.BALANCE_RESTORED)
        self.assertEqual((restored.before["remaining"], restored.after["remaining"]), ("5.0", "7.0"))

    def test_reversing_only_unpaid_days_records_no_balance_movement(self):
        self.give(self.ben, "3")
        leave = self.approved(self.ben)
        self.reverse([WED.replace(day=13)], leave=leave)
        self.assertEqual(LeaveApprovalLog.objects.filter(action=Action.BALANCE_RESTORED).count(), 0)

    def test_a_holiday_adjustment_records_before_and_after(self):
        admin = make_admin()
        pending = self.pending_hod(self.ben)
        holiday = academic.create_holiday(
            data={"academic_year": str(self.year.pk), "name": "Founders Day", "date": WED.isoformat()}, actor=admin
        )
        row = LeaveApprovalLog.objects.get(action=Action.HOLIDAY_ADJUSTED, leave=pending)
        self.assertEqual((row.before["status"], row.after["outcome"], row.after["balance_changed"]), ("HOD_PENDING", "recalculated", False))
        self.assertEqual((row.action_by, row.target), (admin, "Holiday: Founders Day"))
        flagged = LeaveApprovalLog.objects.get(action=Action.HOLIDAY_ADJUSTED, leave=self.leave)
        self.assertEqual(flagged.after["outcome"], "flagged")
        self.assertEqual(holiday.adjustment["flagged"], 1)


class SetupEventTests(AuditTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin("root")

    def last(self, action):
        return LeaveApprovalLog.objects.filter(action=action).latest("id")

    def test_academic_year_events(self):
        year = academic.create_academic_year(
            data={"name": "2027-28", "start_date": "2027-06-01", "end_date": "2028-05-31"}, actor=self.admin
        )
        created = self.last(Action.ACADEMIC_YEAR_CREATED)
        self.assertEqual((created.target, created.after["name"], created.after["is_active"]), ("Academic year: 2027-28", "2027-28", False))
        academic.update_academic_year(
            year=year, data={"name": "2027-28", "start_date": "2027-06-02", "end_date": "2028-05-31"}, actor=self.admin
        )
        updated = self.last(Action.ACADEMIC_YEAR_UPDATED)
        self.assertEqual((updated.before["start_date"], updated.after["start_date"]), ("2027-06-01", "2027-06-02"))
        academic.activate_academic_year(year=year, actor=self.admin)
        activated = self.last(Action.ACADEMIC_YEAR_ACTIVATED)
        self.assertEqual(activated.after, {"active_years": ["2027-28"]})
        self.assertEqual(len(activated.before["active_years"]), 1)

    def test_activating_the_active_year_again_records_nothing(self):
        academic.activate_academic_year(year=self.year, actor=self.admin)
        count = LeaveApprovalLog.objects.filter(action=Action.ACADEMIC_YEAR_ACTIVATED).count()
        academic.activate_academic_year(year=self.year, actor=self.admin)
        self.assertEqual(LeaveApprovalLog.objects.filter(action=Action.ACADEMIC_YEAR_ACTIVATED).count(), count)

    def test_holiday_events(self):
        holiday = academic.create_holiday(
            data={"academic_year": str(self.year.pk), "name": "Founders Day", "date": "2026-12-01"}, actor=self.admin
        )
        added = self.last(Action.HOLIDAY_ADDED)
        self.assertEqual((added.target, added.after["date"], added.action_by), ("Holiday: Founders Day", "2026-12-01", self.admin))
        academic.update_holiday(holiday=holiday, data={"name": "Founders Day", "date": "2026-12-02"}, actor=self.admin)
        updated = self.last(Action.HOLIDAY_UPDATED)
        self.assertEqual((updated.before["date"], updated.after["date"]), ("2026-12-01", "2026-12-02"))
        academic.delete_holiday(holiday=holiday, actor=self.admin)
        deleted = self.last(Action.HOLIDAY_DELETED)
        self.assertEqual((deleted.before["is_deleted"], deleted.after["is_deleted"]), (False, True))

    def test_policy_changes_record_only_what_changed(self):
        policy = PolicyConfig.get()
        data = {"weekly_off_days": [str(d) for d in policy.weekly_off_days], "hod_own_leave_route": policy.hod_own_leave_route}
        for flag in academic.POLICY_FLAGS:
            if getattr(policy, flag):
                data[flag] = "on"
        before = LeaveApprovalLog.objects.filter(action=Action.POLICY_UPDATED).count()
        academic.update_policy(data=data, actor=self.admin)  # nothing changed
        self.assertEqual(LeaveApprovalLog.objects.filter(action=Action.POLICY_UPDATED).count(), before)
        data["reversal_includes_today"] = "" if data.get("reversal_includes_today") else "on"
        academic.update_policy(data=data, actor=self.admin)
        row = self.last(Action.POLICY_UPDATED)
        self.assertEqual(list(row.after), ["reversal_includes_today"])
        self.assertNotEqual(row.before["reversal_includes_today"], row.after["reversal_includes_today"])

    def test_staff_events_never_contain_a_password(self):
        dept = Department.objects.get(name="Physics")
        desig = Designation.objects.create(title="Lecturer")
        profile = accounts.create_staff(data={
            "username": "newbie", "first_name": "New", "last_name": "Person", "email": "n@example.edu",
            "employee_id": "E-900", "department": str(dept.pk), "designation": str(desig.pk), "role": "STAFF",
            "password": "Sup3r-secret-pw!", "password2": "Sup3r-secret-pw!",
        }, actor=self.admin)
        created = self.last(Action.STAFF_CREATED)
        self.assertEqual((created.target, created.after["role"], created.after["designation"]), ("Staff: New Person (E-900)", "STAFF", "Lecturer"))
        accounts.reset_staff_password(profile=profile, data={"password": "An0ther-secret-pw!", "password2": "An0ther-secret-pw!"}, actor=self.admin)
        reset = self.last(Action.STAFF_PASSWORD_RESET)
        self.assertEqual((reset.before, reset.after), (None, None))
        everything = " ".join(str(r.before) + str(r.after) + r.remarks + r.target for r in LeaveApprovalLog.objects.all())
        self.assertNotIn("secret", everything)

    def test_staff_changes_and_role_changes(self):
        accounts.set_staff_active(profile=self.ben, active=False, actor=self.admin)
        row = self.last(Action.STAFF_ACTIVE_CHANGED)
        self.assertEqual((row.before, row.after), ({"is_active": True}, {"is_active": False}))
        accounts.set_staff_active(profile=self.ben, active=True, actor=self.admin)
        data = {
            "first_name": "Ben", "last_name": "B", "email": "b@example.edu", "employee_id": self.ben.employee_id,
            "department": str(self.ben.department_id), "designation": "", "role": "STAFF", "phone": "", "joined_on": "",
        }
        accounts.update_staff(profile=self.ben, data=data, actor=self.admin)
        updated = self.last(Action.STAFF_UPDATED)
        self.assertEqual(updated.before["role"], updated.after["role"])
        self.assertEqual(LeaveApprovalLog.objects.filter(action=Action.STAFF_ROLE_CHANGED).count(), 0)

    def test_balance_events_and_the_administrators_ledger_entry(self):
        balance = StaffLeaveBalance.objects.get(staff=self.asha)
        balances.update_balance(balance=balance, data={"total": "12", "remarks": "Extra grant"}, actor=self.admin)
        row = self.last(Action.BALANCE_ADJUSTED)
        self.assertEqual((row.remarks, row.before["total"], row.after["total"]), ("Extra grant", "10.0", "12.0"))
        self.assertEqual((row.before["remaining"], row.after["remaining"]), ("10.0", "12.0"))
        ledger = BalanceTransaction.objects.get(type=BalanceTransaction.Type.ADJUST)
        self.assertEqual((ledger.amount, ledger.balance_before, ledger.balance_after), (D("2.0"), D("10.0"), D("12.0")))
        self.assertEqual((ledger.created_by, ledger.remarks, ledger.leave_id), (self.admin, "Extra grant", None))
        balances.update_balance(balance=balance, data={"total": "11", "remarks": "Correction"}, actor=self.admin)
        down = BalanceTransaction.objects.filter(type=BalanceTransaction.Type.ADJUST).latest("id")
        self.assertEqual((down.amount, down.balance_after), (D("1.0"), D("11.0")))

    def test_a_new_balance_is_recorded(self):
        ctype = self.asha_balance_type = StaffLeaveBalance.objects.get(staff=self.asha).leave_type
        row = balances.create_balance(
            data={"staff": str(self.ben.pk), "leave_type": str(ctype.pk), "academic_year": str(self.year.pk), "total": "8"},
            actor=self.admin,
        )
        created = self.last(Action.BALANCE_CREATED)
        self.assertEqual((D(str(created.after["total"])), D(str(created.after["used"]))), (D("8"), D("0")))
        self.assertIn("CL", created.target)


class AtomicityTests(AuditTestCase):
    def test_a_failed_change_leaves_no_audit_row(self):
        admin = make_admin("root")
        with mock.patch("academics.services._adjust_leave", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                academic.create_holiday(
                    data={"academic_year": str(self.year.pk), "name": "X", "date": "2026-12-03"}, actor=admin
                )
        self.assertFalse(Holiday.objects.filter(date=datetime.date(2026, 12, 3)).exists())
        self.assertEqual(LeaveApprovalLog.objects.filter(action=Action.HOLIDAY_ADDED).count(), 0)

    def test_a_failed_audit_write_undoes_the_change(self):
        admin = make_admin("root")
        with mock.patch("academics.services.audit.record", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                academic.create_holiday(
                    data={"academic_year": str(self.year.pk), "name": "X", "date": "2026-12-03"}, actor=admin
                )
        self.assertFalse(Holiday.objects.filter(date=datetime.date(2026, 12, 3)).exists())

    def test_a_refused_decision_leaves_no_row(self):
        leave = self.pending_hod()
        before = LeaveApprovalLog.objects.count()
        from core.validation import DomainError
        with self.assertRaises(DomainError):
            self.decide(leave, self.hod, "reject", "")
        self.assertEqual(LeaveApprovalLog.objects.count(), before)

    def test_every_log_line_in_the_code_goes_through_the_one_door(self):
        """Nothing writes 'audit action=' lines by hand any more: they would have no database row."""
        import pathlib
        offenders = []
        for path in pathlib.Path(".").rglob("*.py"):
            if "test_" in path.name or "migrations" in path.parts or path.name == "audit.py":
                continue
            if "audit action=" in path.read_text(encoding="utf-8", errors="ignore"):
                offenders.append(str(path))
        self.assertEqual(offenders, [])
