from django.core.exceptions import PermissionDenied

from core.testutils import make_admin
from reports import scope as sc
from reports.testutils import ReportTestCase


class ScopeKindTests(ReportTestCase):
    def test_principal_and_administrator_see_everything(self):
        self.assertEqual(sc.ReportScope(self.principal.user).kind, sc.ALL)
        self.assertEqual(sc.ReportScope(make_admin()).kind, sc.ALL)

    def test_head_is_limited_to_the_department(self):
        scope = sc.ReportScope(self.hod.user)
        self.assertEqual((scope.kind, scope.department_id), (sc.DEPARTMENT, self.physics.pk))

    def test_staff_member_sees_only_their_own(self):
        self.assertEqual(sc.ReportScope(self.asha.user).kind, sc.SELF)

    def test_staff_member_may_open_only_the_staff_summary(self):
        scope = sc.ReportScope(self.asha.user)
        self.assertEqual(scope.allowed_reports(), sc.SELF_REPORTS)
        self.assertIn(sc.STAFF_SUMMARY, sc.SELF_REPORTS)
        self.assertTrue(scope.can_see(sc.STAFF_SUMMARY))
        for slug in (sc.DEPARTMENT_USAGE, sc.MONTHLY, sc.LWP, sc.WORKLOAD):
            self.assertFalse(scope.can_see(slug))

    def test_head_and_principal_may_open_every_report(self):
        for person in (self.hod, self.principal):
            self.assertEqual(sc.ReportScope(person.user).allowed_reports(), sc.ALL_REPORTS)

    def test_a_login_without_a_profile_is_refused(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user("nobody", password="x")
        with self.assertRaises(PermissionDenied):
            sc.ReportScope(user)

    def test_an_inactive_profile_is_refused(self):
        self.asha.is_active = False
        self.asha.save()
        with self.assertRaises(PermissionDenied):
            sc.ReportScope(self.asha.user)

    def test_an_inactive_login_is_refused(self):
        self.asha.user.is_active = False
        self.asha.user.save()
        with self.assertRaises(PermissionDenied):
            sc.ReportScope(self.asha.user)

    def test_an_inactive_head_loses_department_access(self):
        self.hod.is_active = False
        self.hod.save()
        with self.assertRaises(PermissionDenied):
            sc.ReportScope(self.hod.user)


class ScopedRowsTests(ReportTestCase):
    def staff_ids(self, person):
        return set(sc.ReportScope(person.user).days().values_list("staff_id", flat=True))

    def test_principal_sees_every_counted_day(self):
        self.assertEqual(self.staff_ids(self.principal), {self.asha.pk, self.ben.pk, self.chitra.pk, self.dev.pk})

    def test_head_sees_only_own_department(self):
        self.assertEqual(self.staff_ids(self.hod), {self.asha.pk, self.ben.pk, self.chitra.pk})
        self.assertEqual(self.staff_ids(self.maths_hod), {self.dev.pk})

    def test_staff_member_sees_only_own_days(self):
        self.assertEqual(self.staff_ids(self.asha), {self.asha.pk})
        self.assertEqual(self.staff_ids(self.ben), {self.ben.pk})

    def test_uncounted_days_never_appear(self):
        # A Sunday row exists for a leave that crosses a weekend; it is not a counted day.
        from leaves.models import LeaveDay
        LeaveDay.objects.filter(pk=self.ben_leave.days.first().pk).update(is_counted=False)
        self.assertEqual(sc.ReportScope(self.principal.user).days().filter(leave=self.ben_leave).count(), 1)

    def test_soft_deleted_applications_are_left_out(self):
        from leaves.models import LeaveApplication
        LeaveApplication.objects.filter(pk=self.chitra_leave.pk).update(is_deleted=True)
        self.assertNotIn(self.chitra.pk, self.staff_ids(self.principal))
        self.assertEqual(sc.ReportScope(self.principal.user).workloads().filter(
            leave_day__leave=self.chitra_leave).count(), 0)

    def test_departments_offered_in_filters(self):
        self.assertEqual(sc.ReportScope(self.principal.user).departments().count(), 3)
        self.assertEqual(list(sc.ReportScope(self.hod.user).departments()), [self.physics])
        self.assertEqual(sc.ReportScope(self.asha.user).departments().count(), 0)

    def test_workloads_for_head_cover_assignee_or_applicant_department(self):
        physics = sc.ReportScope(self.hod.user).workloads().count()
        self.assertEqual(physics, 3)  # Ben's two rows (one withdrawn) and Asha's hand-over row
        self.assertEqual(sc.ReportScope(self.maths_hod.user).workloads().count(), 0)

    def test_a_colleague_from_another_department_is_visible_to_the_applicants_head(self):
        from leaves import workload
        workload.assign_workload(
            application=self.chitra_leave,
            data={"assignee": str(self.dev.pk), "dates": [self.chitra_leave.days.last().date.isoformat()]},
            actor=self.chitra.user,
        )
        self.assertEqual(sc.ReportScope(self.maths_hod.user).workloads().count(), 1)  # Dev is the assignee
        self.assertEqual(sc.ReportScope(self.hod.user).workloads().count(), 4)  # Chitra's own department

    def test_staff_member_has_no_workload_rows(self):
        self.assertEqual(sc.ReportScope(self.asha.user).workloads().count(), 0)

    def test_scopes_do_not_leak_between_departments(self):
        self.assertFalse(sc.ReportScope(self.maths_hod.user).days().filter(staff=self.asha).exists())
        self.assertFalse(sc.ReportScope(self.hod.user).days().filter(staff=self.dev).exists())
