"""Changes request 7: the other reports, counted by hand against the small college in ``testutils``."""
import datetime
from decimal import Decimal as D

from django.urls import reverse

from core.testutils import login, make_admin
from leaves.models import Lecture, WorkloadTransferRequest
from reports import scope as sc, services
from reports.testutils import ReportTestCase


class MoreReportsBase(ReportTestCase):
    def table(self, slug, person=None, params=None, index=0, user=None):
        result, errors = self.build(slug, person, params, user)
        return result.tables[index], errors

    def lecture(self, staff, weekday, start, end, subject="Subject"):
        h1, m1 = map(int, start.split(":"))
        h2, m2 = map(int, end.split(":"))
        return Lecture.objects.create(staff=staff, weekday=weekday, start_time=datetime.time(h1, m1),
                                      end_time=datetime.time(h2, m2), subject=subject)


class LeaveReportTests(MoreReportsBase):
    def test_all_applications_are_listed_with_their_day_figures(self):
        table, _ = self.table(sc.LEAVE_ALL)
        self.assertEqual(len(table.rows), 6)
        asha_cl = [r for r in table.rows if r["employee_id"] == "EMP-asha" and r["leave_type"] == "CL"][0]
        self.assertEqual((asha_cl["days"], asha_cl["paid"], asha_cl["status"]), (D("5"), D("4"), "Approved"))
        ben = self.pick(table, employee_id="EMP-ben")
        self.assertEqual((ben["days"], ben["paid"], ben["lwp"]), (D("2"), D("0"), D("2")))
        self.assertEqual(table.totals["days"], D("12.5"))

    def test_each_status_report_holds_only_its_applications(self):
        counts = {sc.LEAVE_APPROVED: 2, sc.LEAVE_REJECTED: 1, sc.LEAVE_PENDING: 2}
        for slug, expected in counts.items():
            table, _ = self.table(slug)
            self.assertEqual(len(table.rows), expected, slug)
        self.assertEqual(len({r["id"] for r in self.table(sc.LEAVE_PENDING)[0].rows}), 2)

    def test_the_status_filter_of_the_all_report(self):
        table, errors = self.table(sc.LEAVE_ALL, params={"status": "CANCELLED"})
        self.assertEqual((len(table.rows), errors), (1, {}))
        table, errors = self.table(sc.LEAVE_ALL, params={"status": "NONSENSE"})
        self.assertIn("status", errors)
        self.assertEqual(len(table.rows), 6)  # the default (all) is used, nothing is hidden or widened

    def test_scope_limits_the_rows(self):
        self.assertEqual(len(self.table(sc.LEAVE_ALL, self.hod)[0].rows), 4)       # Physics only
        self.assertEqual(len(self.table(sc.LEAVE_ALL, self.maths_hod)[0].rows), 2)  # Mathematics only
        self.assertEqual({r["employee_id"] for r in self.table(sc.LEAVE_ALL, self.asha)[0].rows}, {"EMP-asha"})
        self.assertEqual(len(self.table(sc.LEAVE_ALL, user=make_admin())[0].rows), 6)

    def test_person_type_and_date_filters(self):
        self.assertEqual(len(self.table(sc.LEAVE_ALL, params={"staff": str(self.ben.pk)})[0].rows), 1)
        self.assertEqual(len(self.table(sc.LEAVE_ALL, params={"leave_type": str(self.el.pk)})[0].rows), 1)
        rows = self.table(sc.LEAVE_ALL, params={"date_from": "2026-11-30", "date_to": "2026-12-31"})[0].rows
        self.assertEqual({r["employee_id"] for r in rows}, {"EMP-dev"})
        self.assertEqual(self.table(sc.LEAVE_ALL, params={"date_from": "2027-01-01"})[0].rows, [])

    def test_a_head_cannot_pick_someone_from_another_department(self):
        table, errors = self.table(sc.LEAVE_ALL, self.hod, {"staff": str(self.dev.pk)})
        self.assertIn("staff", errors)
        self.assertEqual(len(table.rows), 4)

    def test_department_leave_summary(self):
        table, _ = self.table(sc.DEPARTMENT_LEAVE)
        physics = self.pick(table, department=self.physics.name, leave_type="CL")
        self.assertEqual(self.figures(physics, "applications", "approved", "pending", "days", "lwp"),
                         {"applications": 3, "approved": 2, "pending": 1, "days": D("6"), "lwp": D("2")})
        maths = self.pick(table, department=self.maths.name, leave_type="CL")
        self.assertEqual((maths["rejected"], maths["cancelled"], maths["days"]), (1, 1, D("0")))


class BalanceReportTests(MoreReportsBase):
    def test_staff_balance_with_a_missing_balance_shown_as_zero(self):
        table, _ = self.table(sc.BALANCE_STAFF)
        asha = self.pick(table, employee_id="EMP-asha", leave_type="CL")
        self.assertEqual(self.figures(asha, "total", "used", "remaining", "pct"),
                         {"total": D("10"), "used": D("4"), "remaining": D("6"), "pct": D("40.0")})
        ben = self.pick(table, employee_id="EMP-ben", leave_type="CL")
        self.assertEqual((ben["total"], ben["used"], ben["pct"]), (D("0"), D("0"), D("0")))

    def test_department_balance_adds_up_the_people(self):
        table, _ = self.table(sc.BALANCE_DEPARTMENT)
        physics = self.pick(table, department=self.physics.name, leave_type="CL")
        self.assertEqual((physics["total"], physics["used"], physics["remaining"]), (D("10"), D("4"), D("6")))
        maths = self.pick(table, department=self.maths.name, leave_type="CL")
        self.assertEqual((maths["total"], maths["used"]), (D("10"), D("0")))

    def test_utilisation_puts_the_most_used_first(self):
        table, _ = self.table(sc.BALANCE_UTILISATION)
        self.assertEqual(table.rows[0]["employee_id"], "EMP-asha")
        self.assertEqual(table.rows[0]["pct"], D("40.0"))
        self.assertEqual([r["pct"] for r in table.rows], sorted((r["pct"] for r in table.rows), reverse=True))

    def test_a_staff_member_sees_only_their_own_balance(self):
        table, _ = self.table(sc.BALANCE_STAFF, self.asha)
        self.assertEqual({r["employee_id"] for r in table.rows}, {"EMP-asha"})
        table, _ = self.table(sc.BALANCE_UTILISATION, self.asha)
        self.assertEqual(len(table.rows), 1)

    def test_the_balance_agrees_with_the_staff_summary_report(self):
        summary, _ = self.table(services.scopes.STAFF_SUMMARY)
        balance, _ = self.table(sc.BALANCE_STAFF)
        row_s = self.pick(summary, employee_id="EMP-asha", leave_type="CL")
        row_b = self.pick(balance, employee_id="EMP-asha", leave_type="CL")
        self.assertEqual((row_s["total"], row_s["used"]), (row_b["total"], row_b["used"]))


class StaffReportTests(MoreReportsBase):
    def test_staff_list_and_scope(self):
        everyone = {r["employee_id"] for r in self.table(sc.STAFF_LIST)[0].rows}
        self.assertIn("EMP-dev", everyone)
        head = {r["employee_id"] for r in self.table(sc.STAFF_LIST, self.hod)[0].rows}
        self.assertIn("EMP-asha", head)
        self.assertNotIn("EMP-dev", head)

    def test_inactive_people_are_listed_with_their_status(self):
        self.ben.is_active = False
        self.ben.save()
        row = self.pick(self.table(sc.STAFF_LIST)[0], employee_id="EMP-ben")
        self.assertEqual(row["active"], "Inactive")

    def test_by_department(self):
        table, _ = self.table(sc.STAFF_BY_DEPARTMENT)
        physics = self.pick(table, department=self.physics.name)
        self.assertEqual(physics["head"], self.hod.user.get_full_name() or self.hod.user.get_username())
        self.assertEqual(physics["total"], physics["active"] + physics["inactive"])
        self.assertEqual(table.totals["total"], sum(r["total"] for r in table.rows))

    def test_details_for_one_person_include_teaching_and_leave(self):
        self.lecture(self.asha, 0, "09:00", "11:00")
        self.lecture(self.asha, 1, "10:00", "11:30")
        table, _ = self.table(sc.STAFF_DETAILS, self.asha)
        self.assertEqual(len(table.rows), 1)
        row = table.rows[0]
        self.assertEqual((row["lectures"], row["hours"], row["applications"], row["approved"], row["allowed"], row["remaining"]),
                         (2, D("3.5"), 2, D("4"), D("10"), D("6")))

    def test_department_statistics(self):
        self.lecture(self.asha, 0, "09:00", "10:00")
        table, _ = self.table(sc.DEPARTMENT_STAFF)
        physics = self.pick(table, department=self.physics.name)
        self.assertEqual((physics["with_timetable"], physics["applications"], physics["approved"]), (1, 4, D("6")))


class WorkloadAndCoverageReportTests(MoreReportsBase):
    def test_staff_workload_counts_teaching_and_cover(self):
        self.lecture(self.asha, 0, "09:00", "10:30")
        table, _ = self.table(sc.WORKLOAD_STAFF)
        asha = self.pick(table, employee_id="EMP-asha")
        self.assertEqual((asha["lectures"], asha["hours"], asha["requests"], asha["pending"]), (1, D("1.5"), 1, 1))
        ben = self.pick(table, employee_id="EMP-ben")
        self.assertEqual((ben["requests"], ben["accepted"]), (1, 0))  # his only live row was handed on

    def test_department_workload(self):
        self.lecture(self.asha, 0, "09:00", "11:00")
        self.lecture(self.ben, 0, "09:00", "10:00")
        table, _ = self.table(sc.WORKLOAD_DEPARTMENT)
        physics = self.pick(table, department=self.physics.name)
        self.assertEqual((physics["lectures"], physics["hours"]), (2, D("3.0")))
        self.assertEqual(physics["needed"], 2)  # Chitra's two dates: one handed on, one transferred; the third is withdrawn

    def test_lecture_coverage_lists_every_row_with_its_status(self):
        table, _ = self.table(sc.COVERAGE_LECTURES)
        self.assertEqual(sorted(r["status"] for r in table.rows), ["Transferred", "Waiting for answer", "Withdrawn"])
        row = self.pick(table, colleague="Asha")
        self.assertEqual(row["from"], "Ben")

    def test_lecture_coverage_status_and_staff_filters(self):
        self.assertEqual(len(self.table(sc.COVERAGE_LECTURES, params={"status": "PENDING"})[0].rows), 1)
        self.assertEqual(len(self.table(sc.COVERAGE_LECTURES, params={"status": "WITHDRAWN"})[0].rows), 1)
        self.assertEqual(len(self.table(sc.COVERAGE_LECTURES, params={"staff": str(self.chitra.pk)})[0].rows), 3)
        self.assertEqual(len(self.table(sc.COVERAGE_LECTURES, params={"staff": str(self.dev.pk)})[0].rows), 0)

    def test_colleague_wise_coverage_leaves_withdrawn_out(self):
        table, _ = self.table(sc.COVERAGE_COLLEAGUE)
        self.assertEqual(table.totals["requests"], 2)
        self.assertEqual(self.pick(table, employee_id="EMP-ben")["transferred"], 1)

    def test_pending_coverage_names_what_is_missing(self):
        table, _ = self.table(sc.COVERAGE_PENDING)
        states = sorted(r["state"] for r in table.rows)
        self.assertEqual(states, ["Nobody asked yet", "Waiting for the colleague's answer"])

    def test_pending_coverage_for_a_lecture_without_a_colleague(self):
        from leaves.models import LeaveApplication
        self.lecture(self.chitra, 0, "09:00", "10:00", "Optics")
        leave = self.apply(self.chitra, start_date="2026-12-14", end_date="2026-12-14")
        self.assertEqual(leave.status, LeaveApplication.Status.WORKLOAD_PENDING)
        rows = [r for r in self.table(sc.COVERAGE_PENDING)[0].rows if r["leave"] == leave.pk]
        self.assertEqual([r["time"] for r in rows], ["Optics 09:00 to 10:00"])

    def test_cover_reports_are_closed_to_staff_and_scoped_for_heads(self):
        self.assertEqual(len(self.table(sc.COVERAGE_LECTURES, self.maths_hod)[0].rows), 0)
        self.assertEqual(len(self.table(sc.COVERAGE_LECTURES, self.hod)[0].rows), 3)


class TransferReportTests(MoreReportsBase):
    def setUp(self):
        super().setUp()
        self.request = WorkloadTransferRequest.objects.create(
            workload=self.ben_first, requested_by=self.ben.user, proposed_assignee=self.hod, reason="Clash")
        self.done = WorkloadTransferRequest.objects.create(
            workload=self.handed_on, requested_by=self.asha.user, proposed_assignee=self.ben, reason="Unwell",
            status="REJECTED", decided_by=self.hod.user, decision_remarks="Not needed")

    def test_history_holds_everything(self):
        table, _ = self.table(sc.TRANSFER_HISTORY)
        self.assertEqual(sorted(r["status"] for r in table.rows), ["Rejected", "Waiting for a decision"])
        row = self.pick(table, status="Rejected")
        self.assertEqual((row["from"], row["to"], row["remarks"]), ("Asha", "Ben", "Not needed"))

    def test_history_status_filter_and_pending_report(self):
        self.assertEqual(len(self.table(sc.TRANSFER_HISTORY, params={"status": "REJECTED"})[0].rows), 1)
        self.assertEqual(len(self.table(sc.TRANSFER_PENDING)[0].rows), 1)
        self.assertEqual(self.table(sc.TRANSFER_PENDING)[0].rows[0]["to"], self.hod.user.get_full_name() or self.hod.user.get_username())

    def test_scope(self):
        self.assertEqual(len(self.table(sc.TRANSFER_PENDING, self.hod)[0].rows), 1)
        self.assertEqual(len(self.table(sc.TRANSFER_PENDING, self.maths_hod)[0].rows), 0)

    def test_staff_cannot_open_them(self):
        self.sign_in(self.asha)
        self.assertEqual(self.client.get(reverse("report_page", args=[sc.TRANSFER_HISTORY])).status_code, 403)
        self.assertEqual(self.client.get(reverse("report_pdf", args=[sc.TRANSFER_PENDING])).status_code, 403)


class HolidayReportTests(MoreReportsBase):
    def setUp(self):
        super().setUp()
        self.holiday(datetime.date(2026, 11, 11), "Diwali")
        self.holiday(datetime.date(2026, 11, 25), "Guru Nanak Jayanti")
        self.holiday(datetime.date(2026, 12, 25), "Christmas")

    def test_list_and_calendar(self):
        table, _ = self.table(sc.HOLIDAY_LIST)
        self.assertEqual([r["name"] for r in table.rows], ["Diwali", "Guru Nanak Jayanti", "Christmas"])
        self.assertEqual(table.rows[0]["day"], "Wednesday")
        cal, _ = self.table(sc.HOLIDAY_CALENDAR)
        self.assertEqual([r["count"] for r in cal.rows], [2, 1])
        self.assertIn("11 Wed Diwali", cal.rows[0]["holidays"])
        self.assertEqual(cal.totals["count"], 3)

    def test_date_range(self):
        table, _ = self.table(sc.HOLIDAY_LIST, params={"date_from": "2026-12-01"})
        self.assertEqual([r["name"] for r in table.rows], ["Christmas"])

    def test_deleted_holidays_are_left_out(self):
        from academics.models import Holiday
        Holiday.objects.filter(name="Diwali").update(is_deleted=True)
        self.assertEqual(len(self.table(sc.HOLIDAY_LIST)[0].rows), 2)

    def test_a_staff_member_can_read_them(self):
        self.assertEqual(len(self.table(sc.HOLIDAY_LIST, self.asha)[0].rows), 3)


class AnalyticalReportTests(MoreReportsBase):
    def test_monthly_trends_agree_with_the_monthly_report(self):
        trends, _ = self.table(sc.ANALYTICS_MONTHLY)
        monthly, _ = self.table(sc.MONTHLY)
        for key in ("requested", "approved", "pending"):
            self.assertEqual(trends.totals[key], monthly.totals[key], key)
        self.assertEqual(trends.totals["applications"], 6)

    def test_yearly_trends(self):
        table, _ = self.table(sc.ANALYTICS_YEARLY)
        row = table.rows[-1] if len(table.rows) == 1 else [r for r in table.rows if r["applications"]][0]
        self.assertEqual((row["applications"], row["approved_apps"], row["rejected"], row["cancelled"], row["approved"], row["lwp"]),
                         (6, 2, 1, 1, D("6"), D("2")))

    def test_pattern_by_weekday_adds_up_to_all_requested_days(self):
        result, _ = self.build(sc.ANALYTICS_PATTERN)
        by_day = result.tables[0]
        self.assertEqual(sum(r["requested"] for r in by_day.rows), D("12.5"))
        self.assertEqual(sum(r["share"] for r in by_day.rows).quantize(D("1")), D("100"))
        lengths = {r["length"]: r["applications"] for r in result.tables[2].rows}
        self.assertEqual(lengths["1 day or less"], 2)   # Asha's half day, Dev's cancelled day
        self.assertEqual(lengths["2 to 3 days"], 3)     # Ben, Chitra, Dev
        self.assertEqual(lengths["4 to 7 days"], 1)     # Asha's week
        self.assertTrue(result.notes)

    def test_workload_analysis_flags_heavy_and_light_loads(self):
        self.lecture(self.asha, 0, "09:00", "13:00")
        self.lecture(self.ben, 0, "09:00", "10:00")
        table, _ = self.table(sc.ANALYTICS_WORKLOAD)
        self.assertEqual(self.pick(table, employee_id="EMP-asha")["level"], "Heavy")
        self.assertEqual(self.pick(table, employee_id="EMP-chitra")["level"], "Light")
        self.assertEqual(table.rows[0]["employee_id"], "EMP-asha")  # heaviest first

    def test_workload_analysis_with_nobody_teaching_is_all_normal(self):
        table, _ = self.table(sc.ANALYTICS_WORKLOAD)
        self.assertEqual({r["level"] for r in table.rows}, {"Normal"})


class EveryReportTests(MoreReportsBase):
    def test_every_row_has_every_column(self):
        for slug in sc.ALL_REPORTS:
            result, errors = self.build(slug)
            self.assertEqual(errors, {}, slug)
            for table in result.tables:
                for row in table.rows:
                    for column in table.columns:
                        self.assertIn(column.key, row, (slug, column.key))
                for column in table.columns:
                    self.assertIn(column.kind, ("text", "days", "int", "date", "month", "pct", "hours"))

    def test_every_spec_has_a_known_category_and_title(self):
        from reports import more
        for slug in sc.ALL_REPORTS:
            spec = services.REPORTS[slug]
            self.assertIn(spec.category, more.CATEGORIES, slug)
            self.assertTrue(spec.title and spec.summary)
        self.assertEqual(set(services.REPORTS), set(sc.ALL_REPORTS))
        self.assertEqual(set(services.BUILDERS), set(sc.ALL_REPORTS))

    def test_every_category_of_the_request_is_present(self):
        cats = {services.REPORTS[s].category for s in sc.ALL_REPORTS}
        self.assertEqual(cats, {"Staff Reports", "Leave Reports", "Leave Balance Reports", "Department Reports",
                                "Workload Reports", "Coverage Reports", "Transfer Reports", "Holiday Reports",
                                "Analytical Reports"})

    def test_no_ai_report_is_offered(self):
        titles = " ".join(services.REPORTS[s].title.lower() for s in sc.ALL_REPORTS)
        self.assertNotIn("prediction", titles)
        self.assertNotIn("anomaly", titles)

    def test_every_report_with_every_filter_does_not_fail(self):
        params = {"year": str(self.year.pk), "leave_type": str(self.cl.pk), "department": str(self.physics.pk),
                  "staff": str(self.asha.pk), "date_from": "2026-11-01", "date_to": "2026-12-31"}
        for slug in sc.ALL_REPORTS:
            result, errors = self.build(slug, params=params)
            self.assertEqual(errors, {}, slug)

    def test_the_wrong_filter_values_never_widen_the_scope(self):
        for slug in sc.ALL_REPORTS:
            result, errors = self.build(slug, self.hod, {"department": str(self.maths.pk), "staff": str(self.dev.pk)})
            self.assertTrue(errors or "department" not in services.REPORTS[slug].fields, slug)
            for table in result.tables:
                for row in table.rows:
                    self.assertNotIn("EMP-dev", row.values(), slug)

    def test_the_page_offers_the_filters_a_report_has(self):
        self.sign_in(self.principal)
        page = self.client.get(reverse("report_page", args=[sc.LEAVE_ALL])).content.decode()
        for name in ('name="year"', 'name="leave_type"', 'name="department"', 'name="staff"', 'name="status"',
                     'name="date_from"', 'name="date_to"', "Leave status"):
            self.assertIn(name, page, name)
        page = self.client.get(reverse("report_page", args=[sc.COVERAGE_LECTURES])).content.decode()
        self.assertIn("Cover status", page)
        page = self.client.get(reverse("report_page", args=[sc.ANALYTICS_YEARLY])).content.decode()
        self.assertNotIn('name="year"', page)

    def test_the_index_is_grouped_by_category_with_csv_and_pdf_buttons(self):
        self.sign_in(self.principal)
        page = self.client.get(reverse("report_index")).content.decode()
        for category in ("Staff Reports", "Coverage Reports", "Transfer Reports", "Analytical Reports"):
            self.assertIn(category, page)
        for slug in sc.ALL_REPORTS:
            self.assertIn(f"/reports/{slug}/csv/", page)
            self.assertIn(f"/reports/{slug}/pdf/", page)

    def test_csv_follows_the_filters_for_the_new_reports(self):
        self.sign_in(self.principal)
        text = self.client.get(reverse("report_csv", args=[sc.LEAVE_ALL]) + "?status=REJECTED").content.decode("utf-8-sig")
        self.assertEqual(len(text.strip().splitlines()), 2)  # header and Dev's rejected leave
        self.assertIn("EMP-dev", text)
        bad = self.client.get(reverse("report_csv", args=[sc.LEAVE_ALL]) + "?status=NONSENSE")
        self.assertEqual(bad.status_code, 400)
