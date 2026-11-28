import datetime

from django.urls import reverse

from academics import services as academic
from core.testutils import make_admin
from leaves.models import LeaveApprovalLog
from leaves.testutils import NotifyTestCase

Action = LeaveApprovalLog.Action


class AuditPageCase(NotifyTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin("root")
        self.url = reverse("audit_list")
        self.leave = self.pending_hod()
        self.decide(self.leave, self.hod, "approve", "Fine")
        academic.create_holiday(
            data={"academic_year": str(self.year.pk), "name": "Founders Day", "date": "2026-12-01"}, actor=self.admin
        )
        self.client.logout()
        self.client.force_login(self.admin)


class AccessTests(AuditPageCase):
    def test_only_the_administrator_may_read_it(self):
        for person in (self.asha, self.hod, self.principal):
            self.sign_in(person)
            self.assertEqual(self.client.get(self.url).status_code, 403, person)
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_it_is_read_only(self):
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_the_administrator_finds_it_in_the_navigation(self):
        self.assertContains(self.client.get(reverse("dashboard")), self.url)


class ListTests(AuditPageCase):
    def test_everything_is_listed_newest_first_with_who_what_and_about(self):
        page = self.client.get(self.url)
        rows = list(page.context["page_obj"])
        self.assertEqual(rows[0].action, Action.HOLIDAY_ADDED)
        self.assertEqual([r.pk for r in rows], sorted((r.pk for r in rows), reverse=True))
        self.assertContains(page, "Holiday: Founders Day")
        self.assertContains(page, f"Leave #{self.leave.pk}")
        self.assertContains(page, "Head of department approved")
        self.assertContains(page, "Fine")
        self.assertContains(page, "root")

    def test_before_and_after_are_shown(self):
        self.assertContains(self.client.get(self.url), "2026-12-01")

    def test_filtering_by_what_happened(self):
        page = self.client.get(self.url + f"?action={Action.HOLIDAY_ADDED}")
        self.assertEqual({r.action for r in page.context["page_obj"]}, {Action.HOLIDAY_ADDED})

    def test_filtering_by_leave_number(self):
        page = self.client.get(self.url + f"?leave={self.leave.pk}")
        rows = list(page.context["page_obj"])
        self.assertTrue(rows)
        self.assertEqual({r.leave_id for r in rows}, {self.leave.pk})

    def test_both_filters_together(self):
        page = self.client.get(self.url + f"?action={Action.HOD_APPROVED}&leave={self.leave.pk}")
        self.assertEqual([r.action for r in page.context["page_obj"]], [Action.HOD_APPROVED])

    def test_nonsense_filters_are_ignored(self):
        everything = len(self.client.get(self.url).context["page_obj"])
        for query in ("?action=NOT_AN_ACTION", "?leave=abc", "?leave=-1", "?leave=%20"):
            self.assertEqual(len(self.client.get(self.url + query).context["page_obj"]), everything, query)

    def test_an_unknown_leave_number_shows_the_friendly_empty_page(self):
        self.assertContains(self.client.get(self.url + "?leave=99999"), "Nothing recorded for this filter.")

    def test_long_trails_are_paged(self):
        for _ in range(30):
            LeaveApprovalLog.objects.create(action=Action.POLICY_UPDATED, target="bulk")
        page = self.client.get(self.url)
        self.assertEqual(len(page.context["page_obj"]), 25)
        self.assertGreater(page.context["page_obj"].paginator.num_pages, 1)


class LeavePageHistoryTests(AuditPageCase):
    def setUp(self):
        super().setUp()
        self.detail = reverse("leave_detail", args=[self.leave.pk])

    def test_the_applicant_and_reviewers_read_the_leaves_story(self):
        for person in (self.asha, self.hod, self.principal):
            self.sign_in(person)
            page = self.client.get(self.detail)
            self.assertContains(page, "History")
            self.assertContains(page, "Leave Created")
            self.assertContains(page, "Head of department approved")

    def test_setup_events_never_appear_on_a_leave_page(self):
        self.sign_in(self.asha)
        self.assertNotContains(self.client.get(self.detail), "Holiday Added")

    def test_a_covering_colleague_sees_no_history(self):
        leave = self.apply(self.chitra, start_date="2026-11-16", end_date="2026-11-16")
        self.assign(leave, self.ben)
        self.sign_in(self.ben)
        page = self.client.get(reverse("leave_detail", args=[leave.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Leave Created")


class SystemEntryTests(AuditPageCase):
    """Entries with no person (a deleted account, or a system event) must still display."""

    def test_an_entry_without_a_person_shows_as_the_system(self):
        LeaveApprovalLog.objects.create(leave=self.leave, action=Action.HOLIDAY_ADJUSTED, remarks="Automatic")
        self.assertContains(self.client.get(self.url), "System")
        self.sign_in(self.asha)
        page = self.client.get(reverse("leave_detail", args=[self.leave.pk]))
        self.assertContains(page, "by the system")
