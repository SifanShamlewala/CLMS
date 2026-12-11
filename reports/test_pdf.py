"""Changes request 7: PDF downloads. The PDF is drawn with plain (uncompressed, unembedded) text in these tests
so the words on the page can be read back from the bytes."""
import datetime
import re
from unittest import mock

from django.test import override_settings
from django.urls import reverse
from reportlab import rl_config

from reports import pdf_export, scope as sc, services
from reports.testutils import ReportTestCase


class PlainPdfMixin:
    def setUp(self):
        super().setUp()
        for patcher in (
            mock.patch.object(rl_config, "pageCompression", 0),
            mock.patch.object(rl_config, "useA85", 0),
            mock.patch.object(pdf_export, "_fonts", ("Helvetica", "Helvetica-Bold")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def pdf(self, slug, query="", person=None):
        self.sign_in(person or self.principal)
        return self.client.get(reverse("report_pdf", args=[slug]) + (f"?{query}" if query else ""))

    @staticmethod
    def words(response):
        """Every text run drawn on the pages, joined."""
        return " ".join(re.findall(rb"\((.*?)\) Tj", response.content)).replace("\\", "").encode().decode() if False else \
            b" ".join(re.findall(rb"\((.*?)\)\s*Tj", response.content)).decode("latin-1")


@override_settings(INSTITUTE_NAME="Vidya Test College", INSTITUTE_ADDRESS="1 College Road, Pune")
class PdfDownloadTests(PlainPdfMixin, ReportTestCase):
    def test_every_report_downloads_as_a_pdf(self):
        for slug in sc.ALL_REPORTS:
            r = self.pdf(slug)
            self.assertEqual(r.status_code, 200, slug)
            self.assertEqual(r["Content-Type"], "application/pdf", slug)
            self.assertTrue(r.content.startswith(b"%PDF-"), slug)
            self.assertIn(".pdf", r["Content-Disposition"])
            self.assertTrue(r["Content-Disposition"].startswith("attachment"))

    def test_the_page_carries_institute_title_dates_and_filters(self):
        text = self.words(self.pdf(sc.LEAVE_ALL, f"year={self.year.pk}&status=REJECTED&date_from=2026-11-01&date_to=2026-12-31"))
        for expected in ("Vidya", "Test", "College", "1 College Road", "All", "leave", "applications", "Date", "range",
                         "01 Nov 2026", "31 Dec 2026", "Generated", "Leave status", "Rejected", "Page 1 of 1"):
            self.assertIn(expected, text, expected)

    def test_without_a_date_range_the_academic_year_is_printed(self):
        text = self.words(self.pdf(sc.LEAVE_ALL))
        self.assertIn("whole academic year", text)
        self.assertIn(self.year.name, text)

    def test_the_table_figures_match_the_filters(self):
        everything = self.words(self.pdf(sc.LEAVE_ALL))
        rejected = self.words(self.pdf(sc.LEAVE_ALL, "status=REJECTED"))
        self.assertIn("EMP-asha", everything)
        self.assertNotIn("EMP-asha", rejected)
        self.assertIn("EMP-dev", rejected)

    def test_the_pdf_holds_the_same_rows_as_the_csv(self):
        self.sign_in(self.principal)
        csv_rows = self.client.get(reverse("report_csv", args=[sc.LEAVE_ALL])).content.decode("utf-8-sig").splitlines()[1:]
        text = self.words(self.pdf(sc.LEAVE_ALL))
        self.assertEqual(len(csv_rows), 6)
        for employee in ("EMP-asha", "EMP-ben", "EMP-chitra", "EMP-dev"):
            self.assertEqual(text.count(employee), sum(1 for row in csv_rows if employee in row), employee)

    def test_a_scoped_person_gets_a_scoped_pdf(self):
        text = self.words(self.pdf(sc.LEAVE_ALL, person=self.hod))
        self.assertNotIn("EMP-dev", text)
        self.assertIn("EMP-asha", text)
        own = self.words(self.pdf(sc.LEAVE_ALL, person=self.asha))
        self.assertNotIn("EMP-ben", own)

    def test_a_report_with_several_tables_can_be_downloaded_whole_or_by_table(self):
        whole = self.words(self.pdf(sc.ANALYTICS_PATTERN))
        for heading in ("By", "day", "leave", "type", "length", "department"):
            self.assertIn(heading, whole)
        one = self.words(self.pdf(sc.ANALYTICS_PATTERN, "table=1"))
        self.assertIn("type", one)
        self.assertNotIn("Share", one)  # the first table's column is not in the second table's file

    def test_a_missing_table_is_a_404(self):
        for bad in ("table=9", "table=-1", "table=x"):
            self.assertEqual(self.pdf(sc.LEAVE_ALL, bad).status_code, 404, bad)

    def test_a_wrong_filter_is_a_400_not_a_widened_pdf(self):
        self.assertEqual(self.pdf(sc.LEAVE_ALL, "status=NONSENSE").status_code, 400)
        self.assertEqual(self.pdf(sc.LEAVE_ALL, "year=99999").status_code, 400)
        self.assertEqual(self.pdf(sc.LEAVE_ALL, f"staff={self.dev.pk}", person=self.hod).status_code, 400)

    def test_permissions_match_the_page(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("report_pdf", args=[sc.LEAVE_ALL])).status_code, 302)
        for slug in sc.ALL_REPORTS:
            wanted = 200 if slug in sc.SELF_REPORTS else 403
            self.assertEqual(self.pdf(slug, person=self.asha).status_code, wanted, slug)

    def test_only_get_is_allowed(self):
        self.sign_in(self.principal)
        self.assertEqual(self.client.post(reverse("report_pdf", args=[sc.LEAVE_ALL])).status_code, 405)

    def test_an_unknown_report_is_a_404(self):
        self.sign_in(self.principal)
        self.assertEqual(self.client.get("/reports/not-a-report/pdf/").status_code, 404)

    def test_the_default_institute_name_is_used_when_none_is_set(self):
        with override_settings(INSTITUTE_NAME="College Leave Management System", INSTITUTE_ADDRESS=""):
            self.assertIn("Management", self.words(self.pdf(sc.LEAVE_ALL)))


class PdfRenderTests(PlainPdfMixin, ReportTestCase):
    def render(self, tables, **extra):
        args = dict(title="Test report", tables=tables, institute="Inst", address="", filter_lines=["Showing everything."],
                    date_line="all dates", generated_by="Admin", generated_at=datetime.datetime(2026, 12, 10, 9, 30), notes=())
        args.update(extra)
        return pdf_export.render(**args)

    def table(self, rows, totals=False):
        cols = [services.Column("name", "Name"), services.Column("days", "Days", "days")]
        t = services.Table("People", cols, rows)
        if totals:
            t.totals = {"days": sum(r["days"] for r in rows)}
        return t

    def test_many_rows_run_over_several_pages_with_numbers_and_a_repeated_header(self):
        from decimal import Decimal
        rows = [{"name": f"Person {i}", "days": Decimal(i)} for i in range(400)]
        data = self.render([self.table(rows, totals=True)])
        pages = len(re.findall(rb"/Type /Page\b", data))
        self.assertGreater(pages, 3)
        self.assertEqual(data.count(b"(Days)"), pages)  # the header row is drawn again on every page
        text = b" ".join(re.findall(rb"\((.*?)\)\s*Tj", data)).decode("latin-1")
        self.assertIn(f"Page {pages} of {pages}", text)
        self.assertIn("Page 1 of", text)
        self.assertIn("Total", text)

    def test_an_empty_table_says_so(self):
        text = b" ".join(re.findall(rb"\((.*?)\)\s*Tj", self.render([self.table([])]))).decode("latin-1")
        self.assertIn("Nothing", text)

    def test_special_characters_and_long_text_do_not_break_the_file(self):
        rows = [{"name": "A & B <script>x</script> \u00e9\u00f1", "days": "3"}, {"name": "x" * 5000, "days": "1"}]
        data = self.render([self.table(rows)])
        self.assertTrue(data.startswith(b"%PDF-"))
        text = b" ".join(re.findall(rb"\((.*?)\)\s*Tj", data)).decode("latin-1")
        self.assertIn("&", text)
        self.assertNotIn("x" * 700, text)  # cut at the cell limit

    def test_the_notes_and_table_notes_are_printed(self):
        t = self.table([{"name": "a", "days": "1"}])
        t.note = "Remember the Sundays."
        text = b" ".join(re.findall(rb"\((.*?)\)\s*Tj", self.render([t], notes=["Heavy means more."]))).decode("latin-1")
        self.assertIn("Sundays", text)
        self.assertIn("Heavy", text)

    def test_describe_filters_lists_only_what_was_chosen(self):
        from reports.views import describe_filters
        scope = sc.ReportScope(self.principal.user)
        f, errors = services.parse_filters(scope, {"department": str(self.physics.pk), "status": "ACCEPTED"}, sc.COVERAGE_LECTURES)
        lines, date_line = describe_filters(services.REPORTS[sc.COVERAGE_LECTURES], f, scope)
        joined = " ".join(lines)
        self.assertIn(self.physics.name, joined)
        self.assertIn("Cover status: Accepted", joined)
        self.assertNotIn("Leave type", joined)
        self.assertIn("whole academic year", date_line)

    def test_a_font_that_is_missing_falls_back_to_helvetica(self):
        with mock.patch.object(pdf_export, "_fonts", None), mock.patch.object(pdf_export, "FONT_CANDIDATES", [("/no/such.ttf", "/no/such-bold.ttf")]):
            self.assertEqual(pdf_export.fonts(), ("Helvetica", "Helvetica-Bold"))
