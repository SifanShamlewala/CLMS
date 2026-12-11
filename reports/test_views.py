from unittest import mock

from django.contrib.auth import get_user_model

from core.testutils import PASSWORD, login, make_admin
from reports import scope as sc
from reports.testutils import ReportTestCase

ALL_SLUGS = sc.ALL_REPORTS


class AccessMatrixTests(ReportTestCase):
    def get(self, path, person=None):
        self.client.logout()
        if person is not None:
            self.sign_in(person)
        return self.client.get(path)

    def test_anonymous_is_sent_to_login_everywhere(self):
        for path in ["/reports/"] + [f"/reports/{s}/" for s in ALL_SLUGS]:
            response = self.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn("/login/", response["Location"])

    def test_principal_and_head_open_every_report(self):
        for person in (self.principal, self.hod):
            for slug in ALL_SLUGS:
                self.assertEqual(self.get(f"/reports/{slug}/", person).status_code, 200, (person, slug))

    def test_administrator_without_a_profile_opens_every_report(self):
        admin = make_admin()
        self.client.logout()
        login(self.client, admin)
        for slug in ALL_SLUGS:
            self.assertEqual(self.client.get(f"/reports/{slug}/").status_code, 200, slug)
        page = self.client.get("/reports/staff-summary/").content.decode()
        self.assertIn("EMP-dev", page)
        self.assertIn("EMP-asha", page)

    def test_staff_member_opens_only_the_reports_about_their_own_leave_and_public_facts(self):
        # Changes request 7: a staff member also reads their own leave, balance and the holidays.
        for slug in ALL_SLUGS:
            wanted = 200 if slug in sc.SELF_REPORTS else 403
            self.assertEqual(self.get(f"/reports/{slug}/", self.asha).status_code, wanted, slug)

    def test_a_login_without_a_profile_is_refused_everywhere(self):
        user = get_user_model().objects.create_user("plain", password=PASSWORD)
        self.client.logout()
        login(self.client, user)
        for path in ["/reports/"] + [f"/reports/{s}/" for s in ALL_SLUGS]:
            self.assertEqual(self.client.get(path).status_code, 403, path)

    def test_an_inactive_profile_is_refused(self):
        self.sign_in(self.asha)
        self.asha.is_active = False
        self.asha.save()
        self.assertEqual(self.client.get("/reports/staff-summary/").status_code, 403)

    def test_unknown_report_is_404_and_writes_are_refused(self):
        self.assertEqual(self.get("/reports/nothing/", self.principal).status_code, 404)
        for path in ("/reports/", "/reports/monthly/"):
            self.assertEqual(self.client.post(path).status_code, 405, path)

    def test_the_tampered_filter_cannot_widen_a_heads_view(self):
        page = self.get(f"/reports/staff-summary/?department={self.maths.pk}", self.hod).content.decode()
        self.assertIn("Choose a valid department.", page)
        self.assertNotIn("EMP-dev", page)
        self.assertIn("EMP-asha", page)

    def test_a_staff_member_cannot_widen_the_view_either(self):
        page = self.get(f"/reports/staff-summary/?department={self.maths.pk}", self.asha).content.decode()
        self.assertNotIn("EMP-dev", page)
        self.assertNotIn("EMP-ben", page)


class PageContentTests(ReportTestCase):
    def page(self, path, person=None):
        self.sign_in(person or self.principal)
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_index_lists_what_each_role_may_open(self):
        staff = self.page("/reports/", self.asha)
        for slug in ALL_SLUGS:
            self.assertEqual(f"/reports/{slug}/" in staff, slug in sc.SELF_REPORTS, slug)
        principal = self.page("/reports/")
        for slug in ALL_SLUGS:
            self.assertIn(f"/reports/{slug}/", principal)

    def test_head_page_names_the_scope(self):
        self.assertIn("your department", self.page("/reports/", self.hod))
        self.assertIn("your own leave", self.page("/reports/", self.asha))

    def test_summary_shows_hand_counted_figures(self):
        page = self.page("/reports/staff-summary/")
        for name in ("Asha", "Ben", "Chitra", "Dev"):
            self.assertIn(name, page)
        self.assertRegex(page, r"Total")
        self.assertIn("12.5", page)

    def test_a_mismatch_is_shown_loudly(self):
        from decimal import Decimal
        from leaves.models import StaffLeaveBalance
        self.assertNotIn("Mismatch", self.page("/reports/staff-summary/"))
        StaffLeaveBalance.objects.filter(staff=self.asha, leave_type=self.cl).update(used=Decimal("9"))
        self.assertIn("Mismatch", self.page("/reports/staff-summary/"))

    def test_head_does_not_see_another_departments_people(self):
        page = self.page("/reports/staff-summary/", self.hod)
        self.assertNotIn("EMP-dev", page)
        page = self.page("/reports/department-usage/", self.hod)
        self.assertNotIn("Mathematics", page.split("<main")[1])

    def test_filter_controls_follow_the_scope(self):
        staff = self.page("/reports/staff-summary/", self.asha)
        self.assertNotIn("All departments", staff)
        head = self.page("/reports/staff-summary/", self.hod)
        self.assertIn("All departments", head)
        self.assertNotIn("Mathematics", head.split("<main")[1])
        principal = self.page("/reports/staff-summary/")
        self.assertIn("Mathematics", principal)

    def test_report_specific_filters_appear(self):
        self.assertIn('name="status"', self.page("/reports/lwp/"))
        self.assertIn('name="date_from"', self.page("/reports/workload/"))
        self.assertNotIn('name="status"', self.page("/reports/monthly/"))

    def test_chosen_filters_are_kept_in_the_form(self):
        page = self.page(f"/reports/workload/?leave_type={self.cl.pk}&date_from=2026-11-01&status=PENDING")
        self.assertRegex(page, r'value="2026-11-01"')
        self.assertRegex(page, r'<option value="PENDING" selected')

    def test_csv_links_keep_the_filters_and_name_the_table(self):
        page = self.page(f"/reports/workload/?leave_type={self.cl.pk}")
        self.assertIn(f"/reports/workload/csv/?leave_type={self.cl.pk}&amp;table=0", page)
        self.assertIn(f"/reports/workload/csv/?leave_type={self.cl.pk}&amp;table=1", page)

    def test_a_wrong_filter_shows_a_warning_and_still_renders(self):
        page = self.page("/reports/monthly/?year=999")
        self.assertIn("Choose a valid academic year.", page)
        self.assertIn("The default choice was used instead.", page)

    def test_empty_results_say_so(self):
        page = self.page("/reports/lwp/?status=REVERSED")
        self.assertIn("Nothing to show for these choices.", page)

    def test_long_tables_are_cut_on_the_page_but_the_file_is_complete(self):
        with mock.patch("reports.views.DISPLAY_LIMIT", 2):
            page = self.page("/reports/staff-summary/")
        self.assertIn("Showing the first 2 rows. 3 more are in the CSV file.", page)
        self.assertEqual(self.client.get("/reports/staff-summary/csv/").content.decode().count("EMP-"), 5)

    def test_leave_without_pay_page_notes_that_pending_days_are_provisional(self):
        note = "checked again at final approval"
        self.assertIn(note, self.page("/reports/lwp/?status=PENDING"))
        self.assertNotIn(note, self.page("/reports/lwp/"))

    def test_transfer_history_is_on_the_workload_page(self):
        page = self.page("/reports/workload/")
        self.assertIn("Transferred from", page)
        self.assertIn("Withdrawn", page)

    def test_special_characters_in_names_are_escaped(self):
        self.asha.user.first_name = "<script>x</script>"
        self.asha.user.save()
        page = self.page("/reports/staff-summary/")
        self.assertNotIn("<script>x</script>", page)
        self.assertIn("&lt;script&gt;", page)


class NavigationTests(ReportTestCase):
    def test_reports_link_is_in_the_navigation_and_on_the_dashboard(self):
        for person in (self.asha, self.hod, self.principal):
            self.sign_in(person)
            page = self.client.get("/").content.decode()
            self.assertIn('href="/reports/"', page)

    def test_administrator_sees_the_link_too(self):
        admin = make_admin()
        login(self.client, admin)
        self.assertIn('href="/reports/"', self.client.get("/").content.decode())
