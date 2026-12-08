"""Leave balances from a CSV file (changes request section 3)."""
import html
from decimal import Decimal as D
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from academics.models import PolicyConfig
from core.testutils import login, make_staff
from leaves import balance_import, services
from leaves.models import BalanceTransaction, LeaveApprovalLog, StaffLeaveBalance
from leaves.test_balances import BalanceTestCase

URL = "/setup/balances/import/"
HEADER = "employee_id,leave_type,total"


def csv_bytes(*lines, header=HEADER):
    return ("\n".join([header, *lines]) + "\n").encode()


def text(response):
    return html.unescape(response.content.decode())


class ImportBase(BalanceTestCase):
    def setUp(self):
        super().setUp()
        self.ben = make_staff("ben", self.physics)
        self.chitra = make_staff("chitra", self.maths)

    def check(self, *lines, remarks="", header=HEADER, year=None):
        data = {"step": "upload", "year": str((year or self.year).pk), "remarks": remarks,
                "file": SimpleUploadedFile("b.csv", csv_bytes(*lines, header=header), content_type="text/csv")}
        return self.client.post(URL, data)

    def confirm(self, year=None):
        return self.client.post(URL, {"step": "confirm", "year": str((year or self.year).pk)})

    def run_import(self, *lines, **kw):
        self.check(*lines, **kw)
        return self.confirm()


class AccessTests(ImportBase):
    def test_anonymous_and_non_administrators(self):
        for url in (URL, URL + "template/"):
            self.assertEqual(Client().get(url).status_code, 302)
        for role in ("STAFF", "HOD", "PRINCIPAL"):
            who = Client()
            login(who, make_staff(f"p-{role}", self.maths, role=role).user)
            self.assertEqual(who.get(URL).status_code, 403, role)
            self.assertEqual(who.post(URL, {"step": "confirm"}).status_code, 403, role)
            self.assertEqual(who.get(URL + "template/").status_code, 403, role)

    def test_the_service_checks_the_actor_again(self):
        with self.assertRaises(PermissionDenied):
            balance_import.apply(rows=[], year=self.year, remarks="", actor=self.ben.user)

    def test_methods_and_csrf(self):
        self.assertEqual(self.client.put(URL).status_code, 405)
        c = Client(enforce_csrf_checks=True)
        login(c, self.admin)
        self.assertEqual(c.post(URL, {"step": "confirm"}).status_code, 403)

    def test_template_download(self):
        response = self.client.get(URL + "template/")
        self.assertEqual(response.content.decode("utf-8-sig").splitlines()[0], HEADER)
        self.assertIn("balance_import_template.csv", response["Content-Disposition"])


class FileProblemTests(ImportBase):
    def problem(self, data):
        return text(self.client.post(URL, {"step": "upload", "year": self.year.pk, "file": SimpleUploadedFile("b.csv", data)}))

    def test_no_file(self):
        self.assertIn("Choose a CSV file to upload.", text(self.client.post(URL, {"step": "upload", "year": self.year.pk})))

    def test_empty_header_only_columns(self):
        self.assertIn("The file is empty.", self.problem(b""))
        self.assertIn("no rows", self.problem(HEADER.encode()))
        self.assertIn("Missing column(s): total", self.problem(b"employee_id,leave_type\nE,CL\n"))
        self.assertIn("Unknown column(s): extra", self.problem(b"employee_id,leave_type,total,extra\nE,CL,1,2\n"))
        self.assertIn("appears twice", self.problem(b"employee_id,leave_type,total,total\nE,CL,1,2\n"))
        self.assertIn("not semicolons", self.problem(b"employee_id;leave_type;total\n"))

    def test_encoding_and_size_and_row_limit(self):
        self.assertIn("UTF-8", self.problem("employee_id,leave_type,total\nZo\u00eb,CL,1\n".encode("latin-1")))
        self.assertIn("larger than 1 MB", self.problem(b"x" * (balance_import.MAX_BYTES + 5)))
        rows = "\n".join(f"E{i},CL,1" for i in range(balance_import.MAX_ROWS + 1))
        self.assertIn("more than 2000 rows", self.problem((HEADER + "\n" + rows).encode()))

    def test_a_file_problem_keeps_no_session(self):
        self.problem(b"")
        self.assertNotIn("balance_import", self.client.session)

    def test_bom_crlf_blank_lines_and_case_of_headers(self):
        data = ("\ufeffEmployee ID,Leave Type,Total\r\nEMP-asha,cl,5\r\n\r\n").encode("utf-8")
        rows = balance_import.parse_upload(data)
        self.assertEqual((rows[0]["employee_id"], rows[0]["leave_type"], rows[0]["total"]), ("EMP-asha", "cl", "5"))


class RowCheckTests(ImportBase):
    def one(self, line, year=None):
        return balance_import.check_rows(balance_import.parse_upload(csv_bytes(line)), year or self.year)[0]

    def test_a_new_balance_is_a_create(self):
        r = self.one("EMP-asha,CL,12")
        self.assertEqual((r.errors, r.action, r.new_total, r.balance), ([], "create", D("12.0"), None))

    def test_a_different_total_is_an_update(self):
        self.make_balance(self.asha, self.cl, total="10")
        r = self.one("EMP-asha,CL,12")
        self.assertEqual((r.action, r.current_total, r.new_total), ("update", D("10"), D("12.0")))

    def test_the_same_total_is_unchanged(self):
        self.make_balance(self.asha, self.cl, total="10")
        self.assertEqual(self.one("EMP-asha,CL,10.0").action, "unchanged")

    def test_leave_type_by_code_or_name_and_employee_id_ignoring_case(self):
        self.assertEqual(self.one("emp-ASHA,casual leave,3").action, "create")
        self.assertEqual(self.one("EMP-asha,cl,3").action, "create")

    def test_unknown_inactive_and_blank_values(self):
        self.assertIn("No active staff member has the employee ID “NOPE”.", self.one("NOPE,CL,3").errors)
        self.assertTrue(any("Unknown or inactive leave type" in e for e in self.one("EMP-asha,ZZ,3").errors))
        self.ben.is_active = False
        self.ben.save()
        self.assertTrue(any("No active staff member" in e for e in self.one("EMP-ben,CL,3").errors))
        self.el.is_active = False
        self.el.save()
        self.assertTrue(any("Unknown or inactive" in e for e in self.one("EMP-asha,EL,3").errors))
        got = self.one(",,5").errors
        self.assertIn("Employee ID is required.", got)
        self.assertIn("Leave type is required.", got)

    def test_totals_follow_the_balance_rules(self):
        self.assertTrue(self.one("EMP-asha,CL,abc").errors)
        self.assertTrue(self.one("EMP-asha,CL,-1").errors)
        self.assertTrue(self.one("EMP-asha,CL,367").errors)
        self.assertIn("Total days must be in steps of 0.5, for example 7 or 7.5.", self.one("EMP-asha,CL,7.3").errors)
        self.assertEqual(self.one("EMP-asha,CL,7.5").new_total, D("7.5"))
        self.assertEqual(self.one("EMP-asha,CL,0").action, "create")

    def test_cannot_go_below_used(self):
        self.make_balance(self.asha, self.cl, total="10", used="4")
        r = self.one("EMP-asha,CL,3")
        self.assertIn("Total can't be below the 4 days already used.", r.errors)
        self.assertEqual(r.action, "")
        self.assertEqual(self.one("EMP-asha,CL,4").action, "update")

    def test_adjustments_switched_off(self):
        self.make_balance(self.asha, self.cl, total="10")
        policy = PolicyConfig.get()
        policy.admin_adjust_enabled = False
        policy.save()
        self.assertIn(balance_import.ADJUST_OFF, self.one("EMP-asha,CL,12").errors)
        self.assertEqual(self.one("EMP-ben,CL,12").action, "create")  # creating is not an adjustment

    def test_the_same_person_and_type_twice_in_a_file(self):
        results = balance_import.check_rows(balance_import.parse_upload(csv_bytes("EMP-asha,CL,3", "EMP-asha,cl,4")), self.year)
        self.assertEqual(results[0].errors, [])
        self.assertTrue(any("appear on row 2 as well" in e for e in results[1].errors))

    def test_extra_values(self):
        self.assertIn("This row has more values than the header has columns.", self.one("EMP-asha,CL,3,oops").errors)

    def test_checking_writes_nothing(self):
        balance_import.check_rows(balance_import.parse_upload(csv_bytes("EMP-asha,CL,3")), self.year)
        self.assertEqual(StaffLeaveBalance.objects.count(), 0)
        self.assertEqual(LeaveApprovalLog.objects.count(), 0)

    def test_summary_counts(self):
        self.make_balance(self.asha, self.cl, total="10")
        self.make_balance(self.ben, self.cl, total="5")
        results = balance_import.check_rows(balance_import.parse_upload(csv_bytes("EMP-asha,CL,12", "EMP-ben,CL,5", "EMP-chitra,CL,3", "NOPE,CL,1")), self.year)
        self.assertEqual(balance_import.summarize(results), {"total": 4, "bad": 1, "create": 1, "update": 1, "unchanged": 1})


class PreviewPageTests(ImportBase):
    def test_valid_file_shows_the_table_and_a_confirm_button_and_saves_nothing(self):
        self.make_balance(self.asha, self.cl, total="10", used="2")
        page = text(self.check("EMP-asha,CL,12", "EMP-ben,CL,6", "EMP-chitra,EL,4", remarks="Annual top-up"))
        for cell in ("3 rows checked", "Every row is valid. Nothing has been saved yet.", "Apply 3 changes",
                     "EMP-asha", "Physics", "Mathematics", "Change", "Create", "2 to create"):
            self.assertIn(cell, page)
        self.assertEqual(StaffLeaveBalance.objects.count(), 1)
        self.assertIn("balance_import", self.client.session)

    def test_a_file_with_a_problem_shows_it_and_no_confirm_button(self):
        page = text(self.check("EMP-asha,CL,12", "NOPE,CL,1"))
        self.assertIn("1 with problems", page)
        self.assertIn("No active staff member has the employee ID “NOPE”.", page)
        self.assertNotIn('value="confirm"', page)
        self.assertNotIn("balance_import", self.client.session)

    def test_changing_an_existing_balance_needs_a_remark(self):
        self.make_balance(self.asha, self.cl, total="10")
        page = text(self.check("EMP-asha,CL,12"))
        self.assertIn("Remarks are required when existing balances change.", page)
        self.assertNotIn('value="confirm"', page)
        self.assertNotIn("balance_import", self.client.session)

    def test_creating_only_needs_no_remark(self):
        self.assertIn('value="confirm"', text(self.check("EMP-asha,CL,12")))

    def test_a_remark_is_limited_to_300_characters(self):
        self.assertIn("at most 300 characters", text(self.check("EMP-asha,CL,12", remarks="x" * 301)))

    def test_the_table_escapes_the_file(self):
        page = self.check("<b>x</b>,CL,1").content.decode()
        self.assertNotIn("<b>x</b>", page)

    def test_all_zero_unchanged_rows_can_be_confirmed(self):
        self.make_balance(self.asha, self.cl, total="10")
        page = text(self.check("EMP-asha,CL,10"))
        self.assertIn("No change", page)
        self.assertIn("Apply 0 changes", page)


class ApplyTests(ImportBase):
    def test_creates_and_updates_through_the_same_services(self):
        self.make_balance(self.asha, self.cl, total="10", used="2")
        response = self.run_import("EMP-asha,CL,14", "EMP-ben,CL,6.5", "EMP-chitra,EL,4", remarks="Annual top-up")
        page = text(response)
        self.assertIn("Applied.", page)
        self.assertIn("Created", page)
        self.assertIn("Changed", page)
        asha = StaffLeaveBalance.objects.get(staff=self.asha, leave_type=self.cl)
        self.assertEqual((asha.total, asha.used), (D("14.0"), D("2.0")))   # used never moves
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.ben, leave_type=self.cl).total, D("6.5"))
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.chitra, leave_type=self.el).total, D("4.0"))
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.ben, leave_type=self.cl).used, D(0))

    def test_audit_ledger_and_remarks_are_written_like_the_form_does(self):
        self.make_balance(self.asha, self.cl, total="10")
        self.run_import("EMP-asha,CL,14", "EMP-ben,CL,6", remarks="Annual top-up")
        self.assertEqual(LeaveApprovalLog.objects.filter(action="BALANCE_CREATED").count(), 1)
        adjusted = LeaveApprovalLog.objects.get(action="BALANCE_ADJUSTED")
        self.assertEqual(adjusted.remarks, "Annual top-up")
        self.assertEqual(adjusted.action_by, self.admin)
        ledger = BalanceTransaction.objects.get(type=BalanceTransaction.Type.ADJUST)
        self.assertEqual((ledger.amount, ledger.remarks), (D("4.0"), "Annual top-up"))

    def test_the_success_message(self):
        response = self.run_import("EMP-ben,CL,6", "EMP-chitra,CL,5")
        self.assertIn("Balances for 2026-27: 2 created, 0 updated, 0 unchanged.", [str(m) for m in response.context["messages"]])

    def test_the_results_show_after_applying_and_the_overview_has_the_new_numbers(self):
        self.run_import("EMP-ben,CL,6")
        self.assertIn("of 6, used 0", self.client.get("/setup/balances/overview/").content.decode())

    def test_confirming_twice_applies_once(self):
        self.check("EMP-ben,CL,6")
        self.confirm()
        self.assertIn("expired", text(self.confirm()))
        self.assertEqual(StaffLeaveBalance.objects.count(), 1)

    def test_confirm_without_an_upload(self):
        self.assertIn("That upload has expired", text(self.confirm()))

    def test_expiry(self):
        import time
        from leaves import balance_views
        self.check("EMP-ben,CL,6")
        with mock.patch("leaves.balance_views.time.time", return_value=time.time() + balance_views.KEEP_SECONDS + 5):
            self.assertIn("expired", text(self.confirm()))
        self.assertEqual(StaffLeaveBalance.objects.count(), 0)

    def test_checked_again_at_confirm(self):
        self.check("EMP-ben,CL,6", "EMP-chitra,CL,5")
        self.make_balance(self.chitra, self.cl, total="9", used="9")   # changed in the meantime
        page = text(self.confirm())
        self.assertIn("The file has problems, nothing was applied.", page)
        self.assertEqual(StaffLeaveBalance.objects.filter(staff=self.ben).count(), 0)

    def test_a_failure_while_writing_undoes_everything(self):
        self.check("EMP-ben,CL,6", "EMP-chitra,CL,5", "EMP-asha,CL,3")
        real = services.create_balance
        calls = {"n": 0}

        def flaky(**kw):
            calls["n"] += 1
            if calls["n"] == 3:
                raise services.DomainError({"form": "boom"})
            return real(**kw)

        with mock.patch("leaves.balance_import.services.create_balance", side_effect=flaky):
            page = text(self.confirm())
        self.assertIn("Row 4 could not be saved, nothing was applied: boom", page)
        self.assertEqual(StaffLeaveBalance.objects.count(), 0)
        self.assertEqual(LeaveApprovalLog.objects.filter(action="BALANCE_CREATED").count(), 0)

    def test_a_database_conflict_undoes_everything(self):
        from django.db import IntegrityError
        self.check("EMP-ben,CL,6", "EMP-chitra,CL,5")
        real = services.create_balance
        calls = {"n": 0}

        def flaky(**kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise IntegrityError("race")
            return real(**kw)

        with mock.patch("leaves.balance_import.services.create_balance", side_effect=flaky):
            page = text(self.confirm())
        self.assertIn("saved at the same time", page)
        self.assertEqual(StaffLeaveBalance.objects.count(), 0)

    def test_the_session_is_cleared_after_applying(self):
        self.run_import("EMP-ben,CL,6")
        self.assertNotIn("balance_import", self.client.session)

    def test_the_apply_function_refuses_updates_without_remarks(self):
        self.make_balance(self.asha, self.cl, total="10")
        rows = balance_import.parse_upload(csv_bytes("EMP-asha,CL,12"))
        with self.assertRaises(services.DomainError) as raised:
            balance_import.apply(rows=rows, year=self.year, remarks="  ", actor=self.admin)
        self.assertIn("remarks", raised.exception.errors)
        self.assertEqual(StaffLeaveBalance.objects.get().total, D("10"))

    def test_the_year_on_the_form_decides_where_balances_go(self):
        import datetime
        from academics.models import AcademicYear
        other = AcademicYear.objects.create(name="2027-28", start_date=datetime.date(2027, 6, 1), end_date=datetime.date(2028, 5, 31))
        self.check("EMP-ben,CL,6", year=other)
        self.confirm(year=other)
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.ben).academic_year, other)

    def test_balances_stay_per_staff_and_per_department(self):
        self.run_import("EMP-ben,CL,6", "EMP-chitra,CL,5")
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.ben).staff.department, self.physics)
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.chitra).staff.department, self.maths)
