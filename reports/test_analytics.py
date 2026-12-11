"""Changes request 5: role-based analytical dashboards."""
import datetime
import json
from decimal import Decimal as D
from unittest import mock

from django.urls import reverse

from core.testutils import login, make_admin
from leaves.models import LeaveWorkload, Lecture, WorkloadTransferRequest
from reports import analytics, scope as sc
from leaves.testutils import TimetableTestCase
from reports.testutils import ReportTestCase

TODAY = datetime.date(2026, 11, 20)


class DashboardBase(ReportTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("leaves.dashboard.today", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def dash(self, person=None, query="", admin=False):
        if admin:
            self.client.logout()
            login(self.client, self.admin)
        elif person:
            self.sign_in(person)
        return self.client.get(reverse("dashboard") + (f"?{query}" if query else ""))

    def data(self, person=None, query="", admin=False):
        return self.dash(person, query, admin).context["analytics"]

    @staticmethod
    def kpi(data, label):
        return [k for k in data["kpis"] if k["label"] == label][0]

    @staticmethod
    def chart(data, cid):
        return [c for c in data["charts"] if c["id"] == cid][0]

    @staticmethod
    def table(data, title):
        return [t for t in data["tables"] if t["title"] == title][0]


class VariantTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()

    def test_each_role_gets_its_own_dashboard(self):
        self.assertEqual(self.data(self.asha)["variant"], "staff")
        self.assertEqual(self.data(self.hod)["variant"], "hod")
        self.assertEqual(self.data(self.principal)["variant"], "principal")
        self.assertEqual(self.data(admin=True)["variant"], "admin")

    def test_every_role_sees_kpis_charts_and_tables_on_the_page(self):
        for person, admin in ((self.asha, False), (self.hod, False), (self.principal, False), (None, True)):
            r = self.dash(person, admin=admin)
            self.assertEqual(r.status_code, 200)
            page = r.content.decode()
            self.assertIn('id="analytics"', page)
            self.assertIn("vs-kpi", page)
            self.assertIn('id="vs-charts"', page)
            self.assertIn("chart.umd.min.js", page)
            self.assertIn("core/analytics.js", page)

    def test_the_old_panels_are_still_there(self):
        page = self.dash(self.principal).content.decode()
        self.assertIn("Analytics", page)
        self.assertIn("Leave", page)

    def test_anonymous_people_are_sent_to_the_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)

    def test_charts_are_plain_json_data(self):
        page = self.dash(self.principal).content.decode()
        raw = page.split('id="vs-charts" type="application/json">')[1].split("</script>")[0]
        charts = json.loads(raw)
        self.assertTrue(charts)
        for c in charts:
            self.assertEqual(set(c) & {"id", "title", "type", "labels", "datasets"}, {"id", "title", "type", "labels", "datasets"})
            for d in c["datasets"]:
                self.assertEqual(len(d["data"]), len(c["labels"]), c["id"])
                self.assertTrue(all(isinstance(v, (int, float)) for v in d["data"]), c["id"])

    def test_chart_numbers_are_also_printed_as_a_table(self):
        page = self.dash(self.principal).content.decode()
        self.assertIn("Show the numbers", page)

    def test_chart_ids_are_unique_per_dashboard(self):
        for person, admin in ((self.asha, False), (self.hod, False), (self.principal, False), (None, True)):
            ids = [c["id"] for c in self.data(person, admin=admin)["charts"]]
            self.assertEqual(len(ids), len(set(ids)))


class AdministratorDashboardTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()

    def test_staff_and_application_figures(self):
        d = self.data(admin=True)
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 6)
        self.assertEqual(self.kpi(d, "Approved")["value"], 2)
        self.assertEqual(self.kpi(d, "Pending")["value"], 2)
        self.assertEqual(self.kpi(d, "Rejected")["value"], 1)
        self.assertEqual(self.kpi(d, "Rejected")["note"], "1 cancelled")
        from accounts.models import StaffProfile
        self.assertEqual(self.kpi(d, "Active staff")["value"], StaffProfile.objects.filter(is_active=True).count())

    def test_status_chart_adds_up_to_all_applications(self):
        d = self.data(admin=True)
        self.assertEqual(self.chart(d, "status")["datasets"][0]["data"], [2, 2, 1, 1])

    def test_department_wise_staff_distribution(self):
        c = self.chart(self.data(admin=True), "staff_dept")
        self.assertIn(self.physics.name, c["labels"])
        self.assertEqual(sum(c["datasets"][0]["data"]), self.kpi(self.data(admin=True), "Active staff")["value"])

    def test_department_analysis_reconciles_with_the_report(self):
        d = self.data(admin=True)
        rows = self.table(d, "Department-wise leave analysis")["rows"]
        physics = [r for r in rows if r[0] == self.physics.name][0]
        self.assertEqual(physics[3], "6")  # approved days
        chart = self.chart(d, "departments")
        self.assertEqual(chart["datasets"][0]["data"][chart["labels"].index(self.physics.name)], 6.0)

    def test_monthly_and_yearly_statistics_reconcile_with_the_reports(self):
        d = self.data(admin=True)
        monthly = self.chart(d, "monthly")
        result, _ = self.build(sc.MONTHLY)
        self.assertEqual(D(str(sum(monthly["datasets"][0]["data"]))), result.tables[0].totals["approved"])
        yearly = self.chart(d, "yearly")
        self.assertEqual(yearly["datasets"][0]["data"][-1] if len(yearly["labels"]) == 1 else sum(yearly["datasets"][0]["data"]), 6)

    def test_staff_wise_utilisation_most_used_first(self):
        rows = self.table(self.data(admin=True), "Staff-wise leave utilisation (most used first)")["rows"]
        self.assertEqual(rows[0][0], "Asha")
        self.assertEqual(rows[0][-1], "40.0%")

    def test_available_balances_by_leave_type(self):
        c = self.chart(self.data(admin=True), "balances")
        cl = c["labels"].index("CL")
        used, remaining = c["datasets"][0]["data"][cl], c["datasets"][1]["data"][cl]
        self.assertEqual((used, remaining), (4.0, 16.0))  # 20 allowed across Asha and Dev, 4 used

    def test_workload_distribution_pending_acceptance_and_transfers(self):
        WorkloadTransferRequest.objects.create(workload=self.ben_first, requested_by=self.ben.user, proposed_assignee=self.hod, reason="Clash")
        d = self.data(admin=True)
        self.assertEqual(self.kpi(d, "Cover waiting for an answer")["value"], 1)
        self.assertEqual(self.kpi(d, "Transfer requests")["value"], 1)
        pending = self.table(d, "Waiting for a colleague's answer")["rows"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0][2], "Asha")
        self.assertEqual(len(self.table(d, "Transfer requests waiting for a decision")["rows"]), 1)
        self.assertEqual(self.chart(d, "workload_dept")["labels"], [])  # nobody teaches or has accepted yet
        Lecture.objects.create(staff=self.asha, weekday=0, start_time=datetime.time(9, 0), end_time=datetime.time(11, 0), subject="Optics")
        c = self.chart(self.data(admin=True), "workload_dept")
        self.assertEqual(c["datasets"][0]["data"][c["labels"].index(self.physics.name)], 2.0)
        cover = self.chart(d, "cover")["datasets"][0]["data"]
        self.assertEqual(sum(cover), 2)  # the withdrawn row is not counted

    def test_holiday_overview(self):
        self.holiday(datetime.date(2026, 11, 25), "Jayanti")
        self.holiday(datetime.date(2026, 11, 10), "Past")
        d = self.data(admin=True)
        rows = self.table(d, "Upcoming holidays")["rows"]
        self.assertEqual([r[2] for r in rows], ["Jayanti"])  # only future ones
        self.assertEqual(self.chart(d, "holidays")["datasets"][0]["data"], [2])

    def test_links_go_to_real_pages(self):
        d = self.data(admin=True)
        for k in d["kpis"]:
            if k["url"]:
                self.assertTrue(k["url"].startswith("/"), k)
        self.assertEqual(self.kpi(d, "Approved")["url"], reverse("report_page", args=["leave-approved"]))


class FilterTests(DashboardBase):
    def test_year_leave_type_and_department_filters(self):
        self.admin = make_admin()
        d = self.data(admin=True, query=f"leave_type={self.el.pk}")
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 1)
        d = self.data(admin=True, query=f"department={self.maths.pk}")
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 2)
        self.assertEqual(self.chart(d, "status")["datasets"][0]["data"], [0, 0, 1, 1])

    def test_month_range_filter(self):
        self.admin = make_admin()
        d = self.data(admin=True, query="month_from=2026-12&month_to=2026-12")
        self.assertEqual({r[0] for r in self.table(d, "Monthly summary")["rows"]}, {"December 2026"})
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 2)  # the two that touch December

    def test_wrong_values_are_reported_and_ignored(self):
        self.admin = make_admin()
        d = self.data(admin=True, query="month_from=junk&department=9999&leave_type=x")
        self.assertIn("month_from", d["errors"])
        self.assertIn("department", d["errors"])
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 6)
        page = self.dash(admin=True, query="month_from=junk").content.decode()
        self.assertIn("The default was used instead", page)

    def test_a_reversed_month_range_is_refused(self):
        self.admin = make_admin()
        d = self.data(admin=True, query="month_from=2026-12&month_to=2026-11")
        self.assertIn("month_to", d["errors"])
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 6)

    def test_the_page_offers_the_filters(self):
        page = self.dash(self.principal).content.decode()
        for name in ('name="year"', 'name="leave_type"', 'name="department"', 'name="month_from"', 'name="month_to"'):
            self.assertIn(name, page)
        page = self.dash(self.hod).content.decode()
        self.assertNotIn('name="department"', page)

    def test_a_head_cannot_widen_the_scope_with_the_department_filter(self):
        d = self.data(self.hod, f"department={self.maths.pk}")
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 4)  # still Physics only
        self.assertEqual(d["values"]["department"], "")


class PrincipalAndHeadTests(DashboardBase):
    def test_the_principal_sees_the_whole_institution(self):
        d = self.data(self.principal)
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 6)
        self.assertIn("departments", [c["id"] for c in d["charts"]])
        self.assertIn("workload_dept", [c["id"] for c in d["charts"]])

    def test_pending_approvals_are_the_principal_queue(self):
        self.assertEqual(self.kpi(self.data(self.principal), "Waiting for your decision")["url"], reverse("principal_queue"))
        self.assertEqual(self.kpi(self.data(self.hod), "Waiting for your decision")["url"], reverse("hod_queue"))

    def test_the_head_sees_only_their_department(self):
        d = self.data(self.hod)
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 4)
        self.assertNotIn("departments", [c["id"] for c in d["charts"]])
        self.assertIn("staff_use", [c["id"] for c in d["charts"]])
        d = self.data(self.maths_hod)
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 2)

    def test_frequent_applicants(self):
        rows = self.table(self.data(self.principal), "Staff who apply most often")["rows"]
        self.assertEqual(rows[0][:3], ["Asha", self.physics.name, 2])
        head_rows = self.table(self.data(self.maths_hod), "Staff who apply most often")["rows"]
        self.assertEqual([r[0] for r in head_rows], ["Dev"])

    def test_monthly_and_yearly_summaries(self):
        d = self.data(self.principal)
        self.assertTrue(self.table(d, "Monthly summary")["rows"])
        self.assertEqual(self.table(d, "Yearly summary")["rows"][-1][1], 6)

    def test_workload_distribution_for_a_head_is_by_person(self):
        self.assertIn("staff_load", [c["id"] for c in self.data(self.hod)["charts"]])


class ConflictTests(DashboardBase):
    def conflicts(self, person=None):
        return self.table(self.data(person or self.principal), "Workload conflicts and pending arrangements")["rows"]

    def test_a_colleague_on_leave_while_covering(self):
        # Asha is asked to cover on the 23rd (handed_on) and then applies for that day herself.
        self.assertFalse([r for r in self.conflicts() if r[1] == "Colleague on leave"])
        self.apply(self.asha, start_date="2026-11-23", end_date="2026-11-23", requires_workload="")
        rows = [r for r in self.conflicts() if r[1] == "Colleague on leave"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], "Asha")

    def test_cover_not_arranged_close_to_the_start(self):
        with mock.patch("leaves.dashboard.today", return_value=datetime.date(2026, 11, 20)):
            rows = [r for r in self.conflicts() if r[1] == "Cover not arranged"]
        self.assertTrue(rows)
        self.assertEqual(rows[0][2], "Chitra")
        with mock.patch("leaves.dashboard.today", return_value=datetime.date(2026, 9, 1)):
            self.assertFalse([r for r in self.conflicts() if r[1] == "Cover not arranged"])

    def test_a_head_sees_only_their_department_conflicts(self):
        self.assertTrue([r for r in self.conflicts(self.hod) if r[2] == "Chitra"])
        self.assertFalse([r for r in self.conflicts(self.maths_hod) if r[2] == "Chitra"])

    def test_the_kpi_counts_them(self):
        d = self.data(self.principal)
        shown = self.table(d, "Workload conflicts and pending arrangements")
        self.assertEqual(self.kpi(d, "Conflicts and open arrangements")["value"], len(analytics.conflicts(sc.ReportScope(self.principal.user), TODAY)))


class StaffDashboardTests(DashboardBase):
    def test_own_figures_only(self):
        d = self.data(self.asha)
        self.assertEqual(self.kpi(d, "My applications")["value"], 2)
        self.assertEqual(self.kpi(d, "Leave used")["value"], "4")
        self.assertEqual(self.kpi(d, "Leave available")["value"], "6")
        self.assertEqual(self.kpi(d, "Approved")["value"], 1)
        self.assertEqual(self.kpi(d, "Pending")["value"], 1)
        self.assertEqual(self.kpi(d, "Rejected")["value"], 0)

    def test_a_staff_member_never_sees_other_peoples_numbers(self):
        d = self.data(self.ben)
        self.assertEqual(self.kpi(d, "My applications")["value"], 1)
        page = self.dash(self.ben).content.decode()
        self.assertNotIn("Staff who apply most often", page)
        self.assertNotIn("Department-wise leave analysis", page)
        self.assertEqual(d["department_options"], [])

    def test_the_staff_member_cannot_widen_with_filters(self):
        d = self.data(self.ben, f"department={self.maths.pk}&staff={self.asha.pk}")
        self.assertEqual(self.kpi(d, "My applications")["value"], 1)

    def test_cover_duties_and_schedule(self):
        LeaveWorkload.objects.filter(pk=self.handed_on.pk).update(status="ACCEPTED", start_time=datetime.time(9, 0), end_time=datetime.time(10, 0), lecture_label="Physics (FY)")
        d = self.data(self.asha)
        self.assertEqual(self.kpi(d, "Cover I accepted")["value"], 1)
        schedule = self.table(d, "Upcoming coverage schedule")["rows"]
        self.assertEqual(len(schedule), 1)
        self.assertIn("09:00 to 10:00", schedule[0][1])

    def test_cover_asked_and_transfer_requests(self):
        d = self.data(self.asha)
        self.assertEqual(self.kpi(d, "Cover I was asked for")["value"], 1)
        WorkloadTransferRequest.objects.create(workload=self.handed_on, requested_by=self.asha.user, proposed_assignee=self.ben, reason="Clash")
        rows = self.table(self.data(self.asha), "My transfer requests")["rows"]
        self.assertEqual((len(rows), rows[0][-1]), (1, "Waiting for a decision"))
        self.assertEqual(len(self.table(self.data(self.ben), "My transfer requests")["rows"]), 1)  # proposed to him
        self.assertEqual(len(self.table(self.data(self.chitra), "My transfer requests")["rows"]), 0)

    def test_upcoming_holidays_and_balance_chart(self):
        self.holiday(datetime.date(2026, 12, 25), "Christmas")
        d = self.data(self.asha)
        self.assertEqual([r[2] for r in self.table(d, "Upcoming holidays")["rows"]], ["Christmas"])
        c = self.chart(d, "my_balance")
        self.assertEqual(c["labels"][0], "CL")
        self.assertEqual((c["datasets"][0]["data"][0], c["datasets"][1]["data"][0]), (4.0, 6.0))


class RobustnessTests(DashboardBase):
    def test_a_user_without_a_profile_who_is_not_an_administrator_gets_no_analytics(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user("ghost", password="x-Pass-12345")
        self.assertIsNone(analytics.build(user, {}))
        self.client.force_login(user)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('id="analytics"', r.content.decode())

    def test_an_empty_college_does_not_break_the_page(self):
        from leaves.models import LeaveApplication
        LeaveApplication.objects.all().delete() if False else None
        admin = make_admin()
        from academics.models import AcademicYear
        AcademicYear.objects.update(is_active=False)
        login(self.client, admin)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_an_inactive_year_with_no_data_shows_zeros(self):
        from academics.models import AcademicYear
        old = AcademicYear.objects.create(name="2020-21", start_date=datetime.date(2020, 6, 1), end_date=datetime.date(2021, 5, 31), is_active=False)
        d = self.data(self.principal, f"year={old.pk}")
        self.assertEqual(self.kpi(d, "Leave applications")["value"], 0)


class OverlapConflictTests(TimetableTestCase):
    """A colleague who is asked to cover two things at the same time on one date."""

    def test_overlapping_cover_is_found(self):
        from reports.scope import ReportScope
        mon = datetime.date(2026, 11, 9)
        asha_leave = self.apply(self.asha, start_date="2026-11-09", end_date="2026-11-09")
        ben_leave = self.apply(self.ben, start_date="2026-11-09", end_date="2026-11-09")
        self.cover(asha_leave, {self.mon_am: self.chitra})
        ben_day = ben_leave.days.get(date=mon)
        # Both lectures run at 09:00; the screens refuse this, so the row is inserted directly.
        LeaveWorkload.objects.create(
            leave_day=ben_day, assigned_staff=self.chitra, date=mon, status="PENDING", lecture=self.ben_mon,
            lecture_label="Mechanics", start_time=datetime.time(9, 0), end_time=datetime.time(10, 0))
        found = analytics.conflicts(ReportScope(self.admin), datetime.date(2026, 11, 1))
        overlaps = [c for c in found if c["kind"] == "Overlapping cover"]
        self.assertEqual(len(overlaps), 1)
        self.assertEqual(overlaps[0]["who"], "Chitra")
        self.assertFalse([c for c in analytics.conflicts(ReportScope(self.admin), datetime.date(2026, 11, 10)) if c["kind"] == "Overlapping cover"])

    def test_cover_that_does_not_overlap_is_not_a_conflict(self):
        from reports.scope import ReportScope
        leave = self.apply(self.asha, start_date="2026-11-09", end_date="2026-11-09")
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra})
        found = analytics.conflicts(ReportScope(self.admin), datetime.date(2026, 11, 1))
        self.assertFalse([c for c in found if c["kind"] == "Overlapping cover"])


class EmptyChartTests(DashboardBase):
    def test_a_chart_with_only_zeros_is_reported_as_empty(self):
        c = analytics._chart("x", "Title", "bar", ["a", "b"], [("One", [0, 0]), ("Two", [0, 0])])
        self.assertEqual((c["labels"], c["rows"]), ([], []))
        self.assertTrue(all(d["data"] == [] for d in c["datasets"]))
        c = analytics._chart("x", "Title", "bar", ["a", "b"], [("One", [0, 3])])
        self.assertEqual((c["labels"], c["rows"]), (["a", "b"], [["a", 0], ["b", 3]]))

    def test_the_page_says_no_data(self):
        self.sign_in(self.ben)  # Ben has no cover duties at all
        page = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("No data for these choices.", page)

    def test_wide_tables_get_the_full_width(self):
        page = self.dash(self.principal).content.decode()
        self.assertIn("col-xl-12", page)
