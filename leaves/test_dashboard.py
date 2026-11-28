import datetime
from decimal import Decimal as D
from unittest import mock

from django.urls import reverse

from academics.models import AcademicYear
from core.testutils import make_admin
from leaves import dashboard, workload
from leaves.models import LeaveApplication, StaffLeaveBalance
from leaves.testutils import MON, TUE, WED, NotifyTestCase

Status = LeaveApplication.Status
WORKING_DAYS = [f"2026-12-{d:02d}" for d in (7, 8, 9, 10, 11, 12, 14)]  # seven days, none a Sunday


class DashboardCase(NotifyTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("leaves.dashboard.today", return_value=TUE)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = reverse("dashboard")

    def page(self, person):
        self.sign_in(person)
        return self.client.get(self.url)


class StaffPanelTests(DashboardCase):
    def test_a_staff_member_sees_balances_upcoming_leave_and_alerts_but_no_queue(self):
        self.pending_hod()
        panels = self.page(self.asha).context
        self.assertNotIn("decisions_url", panels)
        self.assertEqual([(b.leave_type.code, b.remaining) for b in panels["balances"]], [("CL", D("10"))])
        self.assertEqual(len(panels["upcoming"]), 1)
        self.assertEqual(panels["cover_total"], 0)

    def test_the_balance_panel_shows_what_is_left_of_the_active_year(self):
        StaffLeaveBalance.objects.filter(staff=self.asha).update(used=D("3.5"))
        page = self.page(self.asha)
        self.assertContains(page, "6.5 of 10 days left")
        self.assertEqual(page.context["balance_year"], self.year)

    def test_only_the_active_years_balances_are_shown(self):
        other = AcademicYear.objects.create(name="2030-31", start_date="2030-06-01", end_date="2031-05-31", is_active=False)
        StaffLeaveBalance.objects.create(
            staff=self.asha, leave_type=StaffLeaveBalance.objects.get(staff=self.asha).leave_type, academic_year=other, total=D("99")
        )
        self.assertEqual([b.total for b in self.page(self.asha).context["balances"]], [D("10")])

    def test_no_active_year_means_an_empty_balance_panel(self):
        AcademicYear.objects.update(is_active=False)
        page = self.page(self.asha)
        self.assertIsNone(page.context["balance_year"])
        self.assertContains(page, "No balance has been set up for you in the active year.")

    def test_a_person_without_a_balance_sees_the_empty_message(self):
        self.assertContains(self.page(self.ben), "No balance has been set up")

    def test_upcoming_leave_is_soonest_first_and_skips_finished_and_dead_leave(self):
        finished = self.pending_hod(self.ben, start_date=MON.isoformat(), end_date=MON.isoformat())  # before "today"
        rejected = self.pending_hod(self.asha, start_date="2026-11-23", end_date="2026-11-23")
        self.decide(rejected, self.hod, "reject", "No")
        later = self.pending_hod(self.asha, start_date="2026-12-07", end_date="2026-12-07")
        soon = self.pending_hod(self.asha, start_date=WED.isoformat(), end_date=WED.isoformat())
        panels = self.page(self.asha).context
        self.assertEqual([l.pk for l in panels["upcoming"]], [soon.pk, later.pk])
        self.assertEqual(self.page(self.ben).context["upcoming"], [])  # Ben's only leave has finished
        self.assertNotIn(finished, self.page(self.ben).context["upcoming"])

    def test_a_leave_that_ends_today_still_counts_as_upcoming(self):
        leave = self.pending_hod(self.asha, start_date=MON.isoformat(), end_date=TUE.isoformat())
        self.assertEqual([l.pk for l in self.page(self.asha).context["upcoming"]], [leave.pk])

    def test_at_most_five_are_shown(self):
        for day in WORKING_DAYS:
            self.pending_hod(self.asha, start_date=day, end_date=day)
        self.assertEqual(len(self.page(self.asha).context["upcoming"]), 5)

    def test_cover_asked_of_me_lists_open_requests_only(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=WED.isoformat())
        self.assign(leave, self.ben)
        panels = self.page(self.ben).context
        self.assertEqual(panels["cover_total"], 3)
        self.assertEqual([w.date for w in panels["cover"]], [MON, TUE, WED])
        workload.decide_workload(workload=self.rows(leave, date=MON).get(), decision="accept", remarks="", actor=self.ben.user)
        self.assertEqual(self.page(self.ben).context["cover_total"], 2)

    def test_closed_cover_is_not_listed(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assign(leave, self.ben)
        from leaves import cancellation
        cancellation.cancel_leave(application=leave, remarks="", actor=self.asha.user)
        self.assertEqual(self.page(self.ben).context["cover_total"], 0)

    def test_recent_alerts_show_with_the_unread_count(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assign(leave, self.ben)
        page = self.page(self.ben)
        self.assertEqual(page.context["unread"], 1)
        self.assertContains(page, "You were asked to cover work")

    def test_the_page_never_shows_someone_elses_data(self):
        self.pending_hod()
        page = self.page(self.ben)
        self.assertEqual(page.context["upcoming"], [])
        self.assertNotContains(page, "Asha")


class ReviewerPanelTests(DashboardCase):
    def test_the_head_sees_the_departments_waiting_leave_and_a_link_to_the_queue(self):
        first = self.pending_hod()
        self.pending_hod(self.ben)
        panels = self.page(self.hod).context
        self.assertEqual(panels["decisions_total"], 2)
        self.assertEqual(panels["decisions"][0].pk, first.pk)
        self.assertEqual(panels["decisions_url"], "hod_queue")
        self.assertContains(self.page(self.hod), reverse("hod_queue"))

    def test_another_departments_head_sees_none_of_it(self):
        self.pending_hod()
        self.assertEqual(self.page(self.maths_hod).context["decisions_total"], 0)

    def test_the_principal_sees_what_waits_for_the_final_decision(self):
        leave = self.pending_principal()
        self.pending_hod(self.ben)  # still with the head: not the Principal's yet
        panels = self.page(self.principal).context
        self.assertEqual((panels["decisions_total"], panels["decisions_url"]), (1, "principal_queue"))
        self.assertEqual(panels["decisions"][0].pk, leave.pk)

    def test_the_principals_own_balance_and_leave_show_too(self):
        self.give(self.principal, "12")
        panels = self.page(self.principal).context
        self.assertEqual([b.total for b in panels["balances"]], [D("12")])

    def test_at_most_five_are_listed_but_the_total_counts_all(self):
        for day in WORKING_DAYS:
            self.pending_hod(self.asha, start_date=day, end_date=day)
        panels = self.page(self.hod).context
        self.assertEqual((len(panels["decisions"]), panels["decisions_total"]), (5, 7))

    def test_the_empty_state_is_friendly(self):
        self.assertContains(self.page(self.hod), "Nothing is waiting for you.")


class OtherPeopleTests(DashboardCase):
    def test_the_administrator_sees_alerts_and_the_setup_links_only(self):
        admin = make_admin("root")
        self.client.force_login(admin)
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        for panel in ("balances", "upcoming", "decisions_url", "cover"):
            self.assertNotIn(panel, page.context)
        self.assertContains(page, reverse("audit_list"))
        self.assertContains(page, "Recent alerts")

    def test_an_inactive_profile_sees_only_alerts(self):
        self.ben.is_active = False
        self.ben.save()
        panels = dashboard.build(self.ben.user)
        self.assertEqual(set(panels), {"alerts", "unread"})

    def test_the_dashboard_needs_a_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_a_dashboard_with_no_data_at_all_still_renders(self):
        self.assertEqual(self.page(self.chitra).status_code, 200)


class ClockTests(NotifyTestCase):
    def test_the_real_date_is_used_when_nothing_is_patched(self):
        from django.utils import timezone
        self.assertEqual(dashboard.today(), timezone.localdate())
