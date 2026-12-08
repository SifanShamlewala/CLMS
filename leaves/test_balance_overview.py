"""Department-wise balances (changes request section 3)."""
import html
from decimal import Decimal as D

from django.test import Client

from accounts.models import StaffProfile
from core.testutils import login, make_staff
from leaves import balance_overview
from leaves.models import StaffLeaveBalance
from leaves.test_balances import BalanceTestCase

URL = "/setup/balances/overview/"


class OverviewBase(BalanceTestCase):
    def setUp(self):
        super().setUp()
        self.ben = make_staff("ben", self.physics)
        self.chitra = make_staff("chitra", self.maths)
        self.ben.user.first_name = "Ben"
        self.ben.user.save()

    def build(self, **kw):
        return balance_overview.build(self.year, **kw)


class AccessTests(OverviewBase):
    def test_anonymous_and_non_administrators(self):
        urls = [URL, "/setup/balances/export/"]
        c = Client()
        for url in urls:
            self.assertEqual(c.get(url).status_code, 302, url)
        for role in ("STAFF", "HOD", "PRINCIPAL"):
            who = Client()
            login(who, make_staff(f"p-{role}", self.maths, role=role).user)
            for url in urls:
                self.assertEqual(who.get(url).status_code, 403, (role, url))

    def test_only_get(self):
        self.assertEqual(self.client.post(URL).status_code, 405)

    def test_the_sidebar_and_the_old_list_link_to_it(self):
        self.assertContains(self.client.get("/"), 'href="/setup/balances/overview/"')
        self.assertContains(self.client.get("/setup/balances/"), 'href="/setup/balances/overview/')
        self.assertContains(self.client.get("/setup/balances/"), "Import from CSV")


class BuildTests(OverviewBase):
    def test_everyone_starts_at_zero(self):
        data = self.build()
        self.assertEqual(data["summary"], {"departments": 2, "staff": 3, "unset": 6})
        for block in data["departments"]:
            for row in block["rows"]:
                for cell in row["cells"]:
                    self.assertEqual((cell["total"], cell["used"], cell["remaining"], cell["is_set"]), (D(0), D(0), D(0), False))

    def test_display_writes_nothing(self):
        self.client.get(URL)
        self.assertEqual(StaffLeaveBalance.objects.count(), 0)

    def test_an_assigned_balance_shows_with_used_and_remaining(self):
        self.make_balance(self.asha, self.cl, total="12", used="2.5")
        cell = next(c for b in self.build()["departments"] for r in b["rows"] if r["staff"] == self.asha for c in r["cells"] if c["leave_type"] == self.cl)
        self.assertEqual((cell["total"], cell["used"], cell["remaining"], cell["is_set"]), (D("12"), D("2.5"), D("9.5"), True))

    def test_the_updated_balance_is_what_shows(self):
        b = self.make_balance(self.asha, self.cl, total="10")
        b.total = D("15")
        b.save()
        page = html.unescape(self.client.get(URL).content.decode())
        self.assertIn("of 15, used 0", page)

    def test_grouped_by_department_in_name_order(self):
        names = [b["department"].name for b in self.build()["departments"]]
        self.assertEqual(names, ["Mathematics", "Physics"])

    def test_department_totals_add_up_per_leave_type(self):
        dan = make_staff("dan", self.physics)
        self.make_balance(self.asha, self.cl, total="12", used="2")
        self.make_balance(dan, self.cl, total="8")
        physics = next(b for b in self.build()["departments"] if b["department"] == self.physics)
        cl_index = [t.pk for t in self.build()["leave_types"]].index(self.cl.pk)
        self.assertEqual(physics["totals"][cl_index], {"total": D("20"), "used": D("2"), "remaining": D("18")})

    def test_the_year_is_respected(self):
        import datetime
        from academics.models import AcademicYear
        other = AcademicYear.objects.create(name="2027-28", start_date=datetime.date(2027, 6, 1), end_date=datetime.date(2028, 5, 31))
        StaffLeaveBalance.objects.create(staff=self.asha, leave_type=self.cl, academic_year=other, total=D("30"))
        cell = next(c for b in self.build()["departments"] for r in b["rows"] if r["staff"] == self.asha for c in r["cells"] if c["leave_type"] == self.cl)
        self.assertEqual(cell["total"], D(0))

    def test_inactive_staff_and_inactive_types_are_left_out(self):
        self.ben.is_active = False
        self.ben.save()
        self.el.is_active = False
        self.el.save()
        data = self.build()
        people = [r["staff"] for b in data["departments"] for r in b["rows"]]
        self.assertNotIn(self.ben, people)
        self.assertEqual([t.code for t in data["leave_types"]], ["CL"])

    def test_a_department_with_no_active_staff_is_not_listed(self):
        make_staff("lonely", make_staff.__globals__["make_department"]("Empty")).is_active = True
        StaffProfile.objects.filter(user__username="lonely").update(is_active=False)
        self.assertNotIn("Empty", [b["department"].name for b in self.build()["departments"]])

    def test_filters(self):
        self.assertEqual([b["department"].name for b in self.build(department_id=self.maths.pk)["departments"]], ["Mathematics"])
        self.assertEqual([t.code for t in self.build(leave_type_id=self.el.pk)["leave_types"]], ["EL"])
        found = [r["staff"] for b in self.build(q="chitra")["departments"] for r in b["rows"]]
        self.assertEqual(found, [self.chitra])
        found = [r["staff"] for b in self.build(q="EMP-ben")["departments"] for r in b["rows"]]
        self.assertEqual(found, [self.ben])

    def test_a_person_in_a_department_with_no_head_is_still_listed(self):
        self.assertIn(self.asha, [r["staff"] for b in self.build()["departments"] for r in b["rows"]])


class PageTests(OverviewBase):
    def test_page_shows_departments_people_zeros_and_set_links(self):
        page = html.unescape(self.client.get(URL).content.decode())
        for text in ("Physics", "Mathematics", "Asha", "Ben", "chitra", "not set", "Department total"):
            self.assertIn(text, page)
        self.assertIn(f"/setup/balances/new/?staff={self.asha.pk}&amp;leave_type={self.cl.pk}&amp;academic_year={self.year.pk}", self.client.get(URL).content.decode())

    def test_a_set_balance_shows_an_edit_link(self):
        b = self.make_balance(self.asha, self.cl, total="12")
        self.assertContains(self.client.get(URL), f'href="/setup/balances/{b.pk}/edit/"')

    def test_filters_on_the_page(self):
        page = self.client.get(f"{URL}?department={self.maths.pk}").content.decode()
        self.assertIn("chitra", page)
        self.assertNotIn("EMP-asha", page)
        empty = self.client.get(f"{URL}?q=nobody-here").content.decode()
        self.assertIn("No staff match these filters.", empty)

    def test_junk_filters_do_not_break_it(self):
        self.assertEqual(self.client.get(f"{URL}?department=x&leave_type=y&year=zz").status_code, 200)

    def test_no_year_and_no_staff(self):
        StaffProfile.objects.update(is_active=False)
        self.assertContains(self.client.get(URL), "There are no active staff members yet.")
        from academics.models import AcademicYear
        AcademicYear.objects.all().delete()
        self.assertContains(self.client.get(URL), "Add an academic year first")

    def test_the_create_form_is_prefilled_from_the_link_and_still_validates_on_post(self):
        page = self.client.get(f"/setup/balances/new/?staff={self.asha.pk}&leave_type={self.cl.pk}&academic_year={self.year.pk}").content.decode()
        self.assertRegex(page, rf'<option value="{self.asha.pk}"\s+selected')
        response = self.client.post("/setup/balances/new/", {"staff": "", "leave_type": self.cl.pk, "academic_year": self.year.pk, "total": "5"})
        self.assertEqual(response.status_code, 200)  # errors, nothing saved
        self.assertEqual(StaffLeaveBalance.objects.count(), 0)

    def test_the_create_form_ignores_junk_in_the_link(self):
        self.assertEqual(self.client.get("/setup/balances/new/?staff=abc&leave_type=--").status_code, 200)

    def test_the_balance_set_through_the_form_appears_straight_away(self):
        self.client.post("/setup/balances/new/", self.payload(total="7.5"))
        self.assertIn("of 7.5, used 0", self.client.get(URL).content.decode())


class ExportTests(OverviewBase):
    def test_the_export_lists_everyone_against_every_type_with_current_totals(self):
        self.make_balance(self.asha, self.cl, total="12")
        response = self.client.get(f"/setup/balances/export/?year={self.year.pk}")
        self.assertIn("text/csv", response["Content-Type"])
        self.assertIn("balances_2026-27.csv", response["Content-Disposition"])
        lines = response.content.decode("utf-8-sig").splitlines()
        self.assertEqual(lines[0], "employee_id,leave_type,total")
        self.assertEqual(len(lines), 1 + 3 * 2)
        self.assertIn("EMP-asha,CL,12", lines)
        self.assertIn("EMP-asha,EL,0", lines)

    def test_formula_like_ids_are_neutralised_and_survive_a_round_trip(self):
        StaffProfile.objects.filter(pk=self.ben.pk).update(employee_id="=1+1")
        text = self.client.get("/setup/balances/export/").content.decode("utf-8-sig")
        self.assertIn("'=1+1,CL,0", text)
        from leaves import balance_import
        rows = balance_import.parse_upload(text.encode())
        self.assertIn("=1+1", [r["employee_id"] for r in rows])

    def test_no_year_gives_404(self):
        from academics.models import AcademicYear
        AcademicYear.objects.all().delete()
        self.assertEqual(self.client.get("/setup/balances/export/").status_code, 404)
