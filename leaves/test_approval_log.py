from django.db import models

from leaves.models import LeaveApprovalLog
from leaves.testutils import ApprovalTestCase

Action = LeaveApprovalLog.Action


class ApprovalLogTests(ApprovalTestCase):
    def setUp(self):
        super().setUp()
        self.leave = self.pending_hod()

    def make(self, **extra):
        data = {"leave": self.leave, "action_by": self.hod.user, "action": Action.HOD_APPROVED}
        data.update(extra)
        return LeaveApprovalLog.objects.create(**data)

    def test_defaults(self):
        row = self.make()
        self.assertEqual((row.remarks, row.is_deleted), ("", False))
        self.assertIsNotNone(row.created_at)

    def test_rows_come_back_oldest_first(self):
        first = self.make(remarks="one")
        second = self.make(remarks="two")
        rows = self.leave.approval_logs.filter(action=Action.HOD_APPROVED)
        self.assertEqual(list(rows), [first, second])

    def test_the_approved_action_list_is_all_there_plus_the_documented_additions(self):
        self.assertEqual(len(Action.values), 45)  # 27 approved + 8 added on Day 11 + 3 for passwords and the staff import + 7 for the timetable and transfer requests
        for name in ("HOD_APPROVED", "HOD_REJECTED", "PRINCIPAL_APPROVED", "PRINCIPAL_REJECTED",
                     "PRINCIPAL_AUTO_APPROVED", "WORKLOAD_TRANSFERRED", "STAFF_ROLE_CHANGED",
                     "ACADEMIC_YEAR_CREATED", "ACADEMIC_YEAR_UPDATED", "HOLIDAY_UPDATED", "POLICY_UPDATED",
                     "STAFF_CREATED", "STAFF_UPDATED", "STAFF_ACTIVE_CHANGED", "STAFF_PASSWORD_RESET"):
            self.assertIn(name, Action.values)

    def test_the_labels_for_the_decisions_read_well(self):
        self.assertEqual(Action.HOD_APPROVED.label, "Head of department approved")
        self.assertEqual(Action.PRINCIPAL_REJECTED.label, "Principal rejected")

    def test_a_saved_row_cannot_be_changed(self):
        row = self.make()
        row.remarks = "edited"
        with self.assertRaises(RuntimeError):
            row.save()
        self.assertEqual(LeaveApprovalLog.objects.get(pk=row.pk).remarks, "")

    def test_a_row_cannot_be_deleted(self):
        row = self.make()
        count = LeaveApprovalLog.objects.count()
        with self.assertRaises(RuntimeError):
            row.delete()
        self.assertEqual(LeaveApprovalLog.objects.count(), count)

    def test_bulk_changes_are_refused_too(self):
        row = self.make()
        with self.assertRaises(RuntimeError):
            LeaveApprovalLog.objects.update(remarks="x")
        with self.assertRaises(RuntimeError):
            LeaveApprovalLog.objects.filter(pk=row.pk).delete()
        with self.assertRaises(RuntimeError):
            LeaveApprovalLog.objects.bulk_update([row], ["remarks"])
        self.assertEqual(LeaveApprovalLog.objects.get(pk=row.pk).remarks, "")

    def test_the_reviewer_may_be_removed_without_losing_the_row(self):
        row = self.make(action_by=self.hod.user)
        self.assertEqual(LeaveApprovalLog._meta.get_field("action_by").remote_field.on_delete, models.SET_NULL)
        self.assertTrue(LeaveApprovalLog._meta.get_field("action_by").null)
        self.assertEqual(row.action_by, self.hod.user)

    def test_the_leave_cannot_be_deleted_while_it_has_history(self):
        self.assertEqual(LeaveApprovalLog._meta.get_field("leave").remote_field.on_delete, models.PROTECT)
