import csv
import io
from decimal import Decimal as D

from django.http import HttpResponse

from reports import csv_export, services
from reports import scope as sc
from reports.formats import format_days, format_value
from reports.services import Column, Table
from reports.testutils import ReportTestCase


class SafeCellTests(ReportTestCase):
    def test_formula_starts_are_neutralised(self):
        for text in ("=1+1", "+1", "-2", "@SUM(A1)", "\tx", "\rx"):
            self.assertEqual(csv_export.safe_cell(text), "'" + text)

    def test_ordinary_text_is_untouched(self):
        for text in ("Asha", "A=B", "", "Dr. -Sen"):
            self.assertEqual(csv_export.safe_cell(text), text)

    def test_none_becomes_empty(self):
        self.assertEqual(csv_export.safe_cell(None), "")


class FormatTests(ReportTestCase):
    def test_days(self):
        self.assertEqual(format_days(D("5.0")), "5")
        self.assertEqual(format_days(D("2.5")), "2.5")
        self.assertEqual(format_days(D("10.0")), "10")
        self.assertEqual(format_days(D("0.0")), "0")

    def test_dates_and_months(self):
        import datetime
        day = datetime.date(2026, 11, 3)
        self.assertEqual(format_value("date", day, csv=True), "2026-11-03")
        self.assertEqual(format_value("date", day), "03 Nov 2026")
        self.assertEqual(format_value("month", day, csv=True), "2026-11")
        self.assertEqual(format_value("month", day), "November 2026")
        self.assertEqual(format_value("int", 4), "4")
        self.assertEqual(format_value("text", None), "")


class CsvResponseTests(ReportTestCase):
    def parse(self, response):
        text = response.content.decode("utf-8")
        self.assertTrue(text.startswith("\ufeff"))
        return list(csv.reader(io.StringIO(text[1:])))

    def test_response_headers(self):
        table = Table("T", [Column("a", "A")], [{"a": "x"}])
        response = csv_export.csv_response(table, "file.csv")
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="file.csv"')

    def test_only_free_text_is_neutralised_not_numbers(self):
        table = Table("T", [Column("name", "Name"), Column("n", "N", "days")], [{"name": "=cmd()", "n": D("-1.5")}])
        rows = self.parse(csv_export.csv_response(table, "f.csv"))
        self.assertEqual(rows, [["Name", "N"], ["'=cmd()", "-1.5"]])

    def test_totals_are_not_in_the_file(self):
        table = Table("T", [Column("n", "N", "days")], [{"n": D(1)}], totals={"n": D(1)})
        self.assertEqual(len(self.parse(csv_export.csv_response(table, "f.csv"))), 2)

    def test_a_real_report_round_trips(self):
        result, _ = self.build(sc.STAFF_SUMMARY)
        rows = self.parse(csv_export.csv_response(result.tables[0], "f.csv"))
        self.assertEqual(rows[0][:4], ["Employee ID", "Name", "Department", "Leave type"])
        self.assertEqual(len(rows), 1 + len(result.tables[0].rows))
        asha = [r for r in rows if r[0] == "EMP-asha" and r[3] == "CL"][0]
        header = rows[0]
        self.assertEqual(asha[header.index("Paid")], "4")
        self.assertEqual(asha[header.index("Reversed")], "1")
        self.assertEqual(asha[header.index("Remaining")], "6")

    def test_a_name_that_looks_like_a_formula_is_neutralised_end_to_end(self):
        self.asha.user.first_name = "=HYPERLINK(1)"
        self.asha.user.save()
        result, _ = self.build(sc.STAFF_SUMMARY)
        rows = self.parse(csv_export.csv_response(result.tables[0], "f.csv"))
        self.assertTrue(any(r[1] == "'=HYPERLINK(1)" for r in rows))


class CsvViewTests(ReportTestCase):
    def get(self, person, path):
        self.sign_in(person)
        return self.client.get(path)

    def test_download_is_utf8_with_bom_and_a_good_name(self):
        response = self.get(self.principal, "/reports/staff-summary/csv/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="vsclms-staff-summary-2026-27.csv"')
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))

    def test_second_table_has_its_own_name(self):
        response = self.get(self.principal, "/reports/workload/csv/?table=1")
        self.assertIn("request-by-request", response["Content-Disposition"])
        self.assertIn("Transferred from", response.content.decode("utf-8"))

    def test_filters_apply_to_the_file(self):
        response = self.get(self.principal, f"/reports/staff-summary/csv/?department={self.maths.pk}")
        text = response.content.decode("utf-8")
        self.assertIn("EMP-dev", text)
        self.assertNotIn("EMP-asha", text)

    def test_the_file_follows_the_scope(self):
        text = self.get(self.asha, "/reports/staff-summary/csv/").content.decode("utf-8")
        self.assertIn("EMP-asha", text)
        for other in ("EMP-ben", "EMP-dev", "EMP-chitra"):
            self.assertNotIn(other, text)
        text = self.get(self.maths_hod, "/reports/staff-summary/csv/").content.decode("utf-8")
        self.assertNotIn("EMP-asha", text)

    def test_a_bad_filter_gives_400_not_a_different_file(self):
        response = self.get(self.principal, "/reports/staff-summary/csv/?year=999")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response["Content-Type"], "text/plain")

    def test_a_bad_table_number_is_404(self):
        for value in ("5", "-1", "x"):
            self.assertEqual(self.get(self.principal, f"/reports/monthly/csv/?table={value}").status_code, 404)

    def test_staff_cannot_download_other_reports(self):
        for slug in ("department-usage", "monthly", "lwp", "workload"):
            self.assertEqual(self.get(self.asha, f"/reports/{slug}/csv/").status_code, 403, slug)

    def test_unknown_report_is_404_and_post_is_refused(self):
        self.assertEqual(self.get(self.principal, "/reports/nothing/csv/").status_code, 404)
        self.assertEqual(self.client.post("/reports/monthly/csv/").status_code, 405)

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        response = self.client.get("/reports/monthly/csv/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])
