"""Staff upload from a CSV file (changes request section 1)."""
import html
import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from accounts import csv_import, services
from accounts.models import Department, Designation, StaffProfile
from core.testutils import PASSWORD, login, make_admin, make_department, make_staff
from leaves.models import LeaveApprovalLog

User = get_user_model()
HEADER = "username,first_name,last_name,email,employee_id,department,designation,role,phone,joined_on,password"
URL = "/setup/staff/import/"
GOOD = "Tr1cky-Pass-93"


def line(username="asha", first="Asha", last="K", email="", emp="E001", dept="Physics", desig="", role="", phone="", joined="", password=GOOD):
    return ",".join([username, first, last, email, emp, dept, desig, role, phone, joined, password])


def csv_bytes(*lines, header=HEADER, bom=False, newline="\n"):
    text = newline.join([header, *lines]) + newline
    return (("\ufeff" if bom else "") + text).encode("utf-8")


def upload(name="staff.csv", data=b""):
    return SimpleUploadedFile(name, data, content_type="text/csv")


def text(response):
    return html.unescape(response.content.decode())


class ImportBase(TestCase):
    def setUp(self):
        self.admin = make_admin()
        self.physics = make_department("Physics")
        self.maths = make_department("Mathematics")
        self.lecturer = Designation.objects.create(title="Lecturer")
        login(self.client, self.admin)

    def check(self, *lines, **kw):
        return self.client.post(URL, {"step": "upload", "file": upload(data=csv_bytes(*lines, **kw))})

    def confirm(self):
        return self.client.post(URL, {"step": "confirm"})

    def import_now(self, *lines, **kw):
        self.check(*lines, **kw)
        return self.confirm()


class AccessTests(ImportBase):
    def test_anonymous_is_sent_to_login(self):
        c = Client()
        for url in (URL, URL + "template/"):
            self.assertEqual(c.get(url).status_code, 302)
        self.assertEqual(c.post(URL, {"step": "confirm"}).status_code, 302)

    def test_a_non_administrator_gets_403_everywhere(self):
        c = Client()
        login(c, make_staff("plain", self.physics).user)
        self.assertEqual(c.get(URL).status_code, 403)
        self.assertEqual(c.get(URL + "template/").status_code, 403)
        self.assertEqual(c.post(URL, {"step": "upload", "file": upload(data=csv_bytes(line()))}).status_code, 403)
        self.assertEqual(c.post(URL, {"step": "confirm"}).status_code, 403)
        self.assertEqual(User.objects.filter(username="asha").count(), 0)

    def test_a_head_and_the_principal_get_403(self):
        for role in ("HOD", "PRINCIPAL"):
            c = Client()
            login(c, make_staff(f"p-{role}", self.maths, role=role).user)
            self.assertEqual(c.get(URL).status_code, 403, role)

    def test_the_service_checks_the_actor_again(self):
        with self.assertRaises(PermissionDenied):
            csv_import.import_rows(rows=[], actor=make_staff("plain", self.physics).user)

    def test_only_get_and_post(self):
        self.assertEqual(self.client.put(URL).status_code, 405)
        self.assertEqual(self.client.post(URL + "template/").status_code, 405)

    def test_csrf_is_enforced(self):
        c = Client(enforce_csrf_checks=True)
        login(c, self.admin)
        self.assertEqual(c.post(URL, {"step": "confirm"}).status_code, 403)

    def test_the_staff_list_offers_both_ways(self):
        page = self.client.get("/setup/staff/").content.decode()
        self.assertIn('href="/setup/staff/new/"', page)
        self.assertIn("Add staff member", page)
        self.assertIn('href="/setup/staff/import/"', page)

    def test_the_manual_form_still_works(self):
        response = self.client.post("/setup/staff/new/", {
            "username": "manual", "first_name": "Man", "last_name": "", "email": "", "password": GOOD, "password2": GOOD,
            "employee_id": "M1", "department": str(self.physics.pk), "designation": "", "role": "STAFF", "phone": "", "joined_on": "",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(username="manual").exists())


class TemplateTests(ImportBase):
    def test_the_template_is_a_csv_with_every_column_and_an_example(self):
        response = self.client.get(URL + "template/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        self.assertIn("staff_import_template.csv", response["Content-Disposition"])
        body = response.content.decode("utf-8-sig").splitlines()
        self.assertEqual(body[0], HEADER)
        self.assertEqual(len(body), 2)

    def test_the_template_itself_is_a_valid_upload_header(self):
        rows = csv_import.parse_upload(self.client.get(URL + "template/").content)
        self.assertEqual(len(rows), 1)


class FileProblemTests(ImportBase):
    def problem(self, data, name="staff.csv"):
        return text(self.client.post(URL, {"step": "upload", "file": upload(name, data)}))

    def test_no_file(self):
        self.assertIn("Choose a CSV file to upload.", text(self.client.post(URL, {"step": "upload"})))

    def test_empty_file(self):
        self.assertIn("The file is empty.", self.problem(b""))

    def test_header_only(self):
        self.assertIn("no staff rows", self.problem(HEADER.encode()))

    def test_missing_required_column(self):
        page = self.problem(b"username,first_name,department\nx,y,Physics\n")
        self.assertIn("Missing column(s): employee_id", page)

    def test_unknown_column(self):
        page = self.problem((HEADER + ",salary\n" + line() + ",9\n").encode())
        self.assertIn("Unknown column(s): salary", page)

    def test_repeated_column(self):
        page = self.problem((HEADER + ",phone\n" + line() + ",1\n").encode())
        self.assertIn("appears twice", page)

    def test_semicolons(self):
        self.assertIn("not semicolons or tabs", self.problem(HEADER.replace(",", ";").encode() + b"\n"))

    def test_not_utf8(self):
        self.assertIn("UTF-8", self.problem(csv_bytes(line(first="Zo\u00eb")).decode().encode("latin-1")))

    def test_too_big(self):
        self.assertIn("larger than 1 MB", self.problem(b"x" * (csv_import.MAX_BYTES + 5)))

    def test_too_many_rows(self):
        lines = [line(username=f"u{i}", emp=f"E{i}") for i in range(csv_import.MAX_ROWS + 1)]
        self.assertIn("more than 500 rows", self.problem(csv_bytes(*lines)))

    def test_exactly_the_limit_is_read(self):
        lines = [line(username=f"u{i}", emp=f"E{i}") for i in range(csv_import.MAX_ROWS)]
        self.assertEqual(len(csv_import.parse_upload(csv_bytes(*lines))), csv_import.MAX_ROWS)

    def test_a_file_problem_creates_nobody_and_no_session(self):
        self.problem(b"")
        self.assertNotIn("staff_import", self.client.session)

    def test_other_file_names_are_fine(self):
        page = text(self.client.post(URL, {"step": "upload", "file": upload("people.txt", csv_bytes(line()))}))
        self.assertIn("1 row checked", page)


class ReadingTests(ImportBase):
    def test_bom_crlf_blank_lines_and_spaces(self):
        data = csv_bytes(line(username=" asha ", first=" Asha "), "", ",,,,,,,,,,", line(username="ben", emp="E002"), bom=True, newline="\r\n")
        rows = csv_import.parse_upload(data)
        self.assertEqual([r["username"] for r in rows], ["asha", "ben"])
        self.assertEqual(rows[0]["first_name"], "Asha")

    def test_line_numbers_count_the_header(self):
        rows = csv_import.parse_upload(csv_bytes(line(), line(username="b", emp="E2")))
        self.assertEqual([r["_line"] for r in rows], [2, 3])

    def test_quoted_commas(self):
        rows = csv_import.parse_upload(csv_bytes(line(last='"Kulkarni, Jr"')))
        self.assertEqual(rows[0]["last_name"], "Kulkarni, Jr")

    def test_headers_are_case_and_space_insensitive(self):
        data = ("Username,First Name,Employee ID,Department\nasha,Asha,E1,Physics\n").encode()
        self.assertEqual(csv_import.parse_upload(data)[0]["first_name"], "Asha")

    def test_short_rows_are_filled_with_blanks(self):
        data = "username,first_name,employee_id,department,role\nasha,Asha,E1,Physics\n".encode()
        self.assertEqual(csv_import.parse_upload(data)[0]["role"], "")


class RowCheckTests(ImportBase):
    def errors(self, *lines, **kw):
        return [r.errors for r in csv_import.check_rows(csv_import.parse_upload(csv_bytes(*lines, **kw)))]

    def one(self, **kw):
        return self.errors(line(**kw))[0]

    def test_a_good_row(self):
        self.assertEqual(self.one(), [])

    def test_check_writes_nothing(self):
        self.errors(line(), line(username="ben", emp="E2"))
        self.assertEqual(User.objects.filter(username__in=["asha", "ben"]).count(), 0)
        self.assertEqual(LeaveApprovalLog.objects.count(), 0)

    def test_required_values(self):
        got = " ".join(self.one(username="", first="", emp="", dept=""))
        for fragment in ("Username is required", "First name is required", "Employee ID is required"):
            self.assertIn(fragment, got)

    def test_unknown_department_and_designation(self):
        got = self.one(dept="Chemistry", desig="Wizard")
        self.assertIn("Unknown department “Chemistry”.", got)
        self.assertIn("Unknown designation “Wizard”.", got)

    def test_department_and_designation_match_ignoring_case(self):
        self.assertEqual(self.one(dept="pHySiCs", desig="lecturer"), [])

    def test_an_inactive_department_is_refused(self):
        self.physics.is_active = False
        self.physics.save()
        self.assertTrue(any("inactive" in e for e in self.one()))

    def test_role_defaults_to_staff_and_accepts_lower_case(self):
        results = csv_import.check_rows(csv_import.parse_upload(csv_bytes(line(), line(username="b", emp="E2", role="hod"))))
        self.assertEqual([r.raw["role"] for r in results], ["STAFF", "HOD"])
        self.assertTrue(all(r.ok for r in results))

    def test_a_bad_role(self):
        self.assertTrue(any("Role must be one of" in e for e in self.one(role="BOSS")))

    def test_a_bad_email(self):
        self.assertIn("Enter a valid email address.", self.one(email="nope"))

    def test_no_password_needs_an_email(self):
        got = self.one(password="")
        self.assertTrue(any("Email is required when no password" in e for e in got))
        self.assertEqual(self.one(password="", email="asha@example.edu"), [])

    def test_a_blank_password_row_is_marked_for_a_link(self):
        result = csv_import.check_rows(csv_import.parse_upload(csv_bytes(line(password="", email="a@example.edu"))))[0]
        self.assertTrue(result.generated_password)

    def test_a_weak_password(self):
        self.assertTrue(any("too common" in e for e in self.one(password="password")))
        self.assertTrue(any("too short" in e for e in self.one(password="Ab1!")))

    def test_a_bad_date_and_phone(self):
        got = self.one(joined="01/02/2024", phone="abc")
        self.assertIn("Joining date must be a valid date.", got)
        self.assertTrue(any("Phone may contain only" in e for e in got))

    def test_username_and_employee_id_already_in_the_database(self):
        make_staff("asha", self.physics)
        got = self.one(emp="EMP-asha")
        self.assertIn(services.USERNAME_TAKEN, got)
        self.assertIn(services.EMPLOYEE_TAKEN, got)

    def test_the_taken_check_ignores_case(self):
        make_staff("asha", self.physics)
        self.assertIn(services.USERNAME_TAKEN, self.one(username="ASHA"))

    def test_an_email_already_in_use(self):
        other = make_staff("ben", self.physics).user
        other.email = "x@example.edu"
        other.save()
        self.assertIn(csv_import.EMAIL_TAKEN, self.one(email="X@example.edu"))

    def test_clashes_inside_the_file(self):
        got = self.errors(
            line(email="a@e.edu"),
            line(username="ASHA", emp="e001", email="A@e.edu"),
        )
        self.assertEqual(got[0], [])
        joined = " ".join(got[1])
        self.assertIn("username appears on row 2", joined)
        self.assertIn("employee ID appears on row 2", joined)
        self.assertIn("email address appears on row 2", joined)

    def test_two_principals_in_one_file(self):
        got = self.errors(line(role="PRINCIPAL"), line(username="b", emp="E2", role="PRINCIPAL"))
        self.assertEqual(got[0], [])
        self.assertTrue(any("Only one Principal" in e for e in got[1]))

    def test_a_principal_when_one_exists(self):
        make_staff("head", self.maths, role="PRINCIPAL")
        self.assertTrue(any("already the Principal" in e for e in self.one(role="PRINCIPAL")))

    def test_two_heads_of_one_department_in_one_file(self):
        got = self.errors(line(role="HOD"), line(username="b", emp="E2", role="HOD"))
        self.assertEqual(got[0], [])
        self.assertTrue(any("already the head of Physics" in e for e in got[1]))

    def test_a_head_when_the_department_has_one(self):
        make_staff("hod1", self.physics, role="HOD")
        self.physics.refresh_from_db()
        profile = StaffProfile.objects.get(user__username="hod1")
        self.physics.hod = profile
        self.physics.save()
        self.assertTrue(any("already heads Physics" in e for e in self.one(role="HOD")))

    def test_heads_of_different_departments_are_fine(self):
        got = self.errors(line(role="HOD"), line(username="b", emp="E2", dept="Mathematics", role="HOD"))
        self.assertEqual(got, [[], []])

    def test_extra_values_on_a_row(self):
        got = self.errors(line() + ",surprise")
        self.assertIn("This row has more values than the header has columns.", got[0])

    def test_one_bad_row_does_not_hide_another(self):
        got = self.errors(line(dept="Nope"), line(username="b", emp="E2"), line(username="c", emp="E3", role="X"))
        self.assertTrue(got[0] and not got[1] and got[2])

    def test_messages_are_not_repeated(self):
        got = self.one(username="", first="")
        self.assertEqual(len(got), len(set(got)))


class PreviewPageTests(ImportBase):
    def test_a_valid_file_shows_a_table_and_a_confirm_button_but_saves_nothing(self):
        response = self.check(line(email="a@e.edu"), line(username="ben", first="Ben", emp="E2", email="b@e.edu", password=""))
        page = text(response)
        self.assertIn("2 rows checked", page)
        self.assertIn("Every row is valid. Nothing has been saved yet.", page)
        self.assertIn("Import 2 staff members", page)
        self.assertIn("Password link by email", page)
        for cell in ("asha", "Asha K", "E001", "Physics", "STAFF"):
            self.assertIn(cell, page)
        self.assertEqual(User.objects.filter(username__in=["asha", "ben"]).count(), 0)
        self.assertIn("staff_import", self.client.session)

    def test_a_file_with_problems_shows_each_error_and_no_confirm_button(self):
        page = text(self.check(line(), line(username="b", emp="E2", dept="Nope")))
        self.assertIn("1 row with problems", page)
        self.assertIn("Unknown department “Nope”.", page)
        self.assertIn("Ready", page)
        self.assertNotIn('value="confirm"', page)
        self.assertNotIn("staff_import", self.client.session)

    def test_the_table_escapes_what_the_file_contains(self):
        page = self.check(line(first="<script>alert(1)</script>")).content.decode()
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_a_new_upload_replaces_the_pending_one(self):
        self.check(line())
        self.check(line(username="other", emp="E9"))
        self.confirm()
        self.assertTrue(User.objects.filter(username="other").exists())
        self.assertFalse(User.objects.filter(username="asha").exists())

    def test_opening_the_page_again_clears_a_pending_upload(self):
        self.check(line())
        self.client.get(URL)
        self.assertNotIn("staff_import", self.client.session)

    def test_the_passwords_never_appear_on_the_page(self):
        self.assertNotIn(GOOD, self.check(line()).content.decode())


class ImportTests(ImportBase):
    def test_confirm_creates_everyone_with_profile_and_hashed_password(self):
        response = self.import_now(
            line(email="a@e.edu", desig="Lecturer", phone="98765", joined="2024-06-01"),
            line(username="ben", first="Ben", last="", emp="E2", dept="Mathematics"),
        )
        self.assertRedirects(response, "/setup/staff/", fetch_redirect_response=False)
        asha = StaffProfile.objects.get(user__username="asha")
        self.assertEqual((asha.employee_id, asha.department, asha.designation, asha.role), ("E001", self.physics, self.lecturer, "STAFF"))
        self.assertEqual(asha.phone, "98765")
        self.assertEqual(str(asha.joined_on), "2024-06-01")
        self.assertEqual(asha.user.email, "a@e.edu")
        self.assertNotIn(GOOD, asha.user.password)
        self.assertEqual(StaffProfile.objects.filter(user__username__in=["asha", "ben"]).count(), 2)
        self.assertTrue(Client().login(username="asha", password=GOOD))

    def test_the_success_message_counts_people(self):
        self.import_now(line(), line(username="ben", emp="E2"))
        messages = [str(m) for m in self.client.get("/setup/staff/").context["messages"]]
        self.assertIn("Imported 2 staff members.", messages)

    def test_a_head_row_becomes_the_head_of_the_department(self):
        self.import_now(line(role="HOD"))
        self.physics.refresh_from_db()
        self.assertEqual(self.physics.hod.user.username, "asha")

    def test_a_principal_row(self):
        self.import_now(line(role="PRINCIPAL", dept="Mathematics"))
        self.assertEqual(StaffProfile.objects.get(role="PRINCIPAL").user.username, "asha")

    def test_blank_passwords_get_a_welcome_link_after_commit(self):
        self.check(line(password="", email="a@e.edu"), line(username="ben", emp="E2"))
        with self.captureOnCommitCallbacks(execute=True):
            self.confirm()
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["a@e.edu"])
        self.assertIn("asha", message.body)
        self.assertIn("/reset/", message.body)
        self.assertFalse(Client().login(username="asha", password=GOOD))  # not a password anyone knows

    def test_the_welcome_link_lets_the_person_choose_a_password(self):
        import re
        self.check(line(password="", email="a@e.edu"))
        with self.captureOnCommitCallbacks(execute=True):
            self.confirm()
        path = re.search(r"/reset/[^\s]+/", mail.outbox[0].body).group(0)
        c = Client()
        c.post(path, {"new_password": GOOD, "confirm_password": GOOD})
        self.assertTrue(Client().login(username="asha", password=GOOD))

    def test_no_mail_when_everyone_had_a_password(self):
        self.check(line(email="a@e.edu"))
        with self.captureOnCommitCallbacks(execute=True):
            self.confirm()
        self.assertEqual(mail.outbox, [])

    def test_the_message_mentions_welcome_emails(self):
        self.check(line(password="", email="a@e.edu"))
        with self.captureOnCommitCallbacks(execute=True):
            self.confirm()
        messages = [str(m) for m in self.client.get("/setup/staff/").context["messages"]]
        self.assertTrue(any("1 welcome email" in m for m in messages))

    def test_audit_rows_one_per_person_and_a_summary(self):
        self.import_now(line(), line(username="ben", emp="E2"))
        self.assertEqual(LeaveApprovalLog.objects.filter(action="STAFF_CREATED").count(), 2)
        summary = LeaveApprovalLog.objects.get(action="STAFF_IMPORTED")
        self.assertEqual(summary.action_by, self.admin)
        self.assertEqual(summary.after, {"count": 2})
        self.assertIn("2 staff", summary.target)
        self.assertEqual(summary.remarks, "staff.csv")
        self.assertNotIn(GOOD, f"{summary.before}{summary.after}{summary.target}{summary.remarks}")

    def test_confirming_twice_imports_once(self):
        self.check(line())
        self.confirm()
        again = self.confirm()
        self.assertIn("expired", text(again))
        self.assertEqual(User.objects.filter(username="asha").count(), 1)

    def test_confirm_without_an_upload(self):
        self.assertIn("That upload has expired", text(self.confirm()))
        self.assertEqual(StaffProfile.objects.count(), 0)

    def test_a_checked_file_expires_after_half_an_hour(self):
        self.check(line())
        later = time.time() + csv_import_keep() + 5
        with mock.patch("accounts.import_views.time.time", return_value=later):
            self.assertIn("expired", text(self.confirm()))
        self.assertFalse(User.objects.filter(username="asha").exists())

    def test_the_file_is_checked_again_at_confirm(self):
        self.check(line(), line(username="ben", emp="E2"))
        make_staff("ben", self.physics)  # someone took the username in the meantime
        page = text(self.confirm())
        self.assertIn("The file has problems, nobody was imported.", page)
        self.assertIn("This username is already taken.", page)
        self.assertFalse(User.objects.filter(username="asha").exists())
        self.assertNotIn("staff_import", self.client.session)

    def test_a_failure_while_writing_undoes_everything(self):
        self.check(line(), line(username="ben", emp="E2"), line(username="cy", emp="E3"))
        real = services.create_staff
        calls = {"n": 0}

        def flaky(**kw):
            calls["n"] += 1
            if calls["n"] == 3:
                raise services.DomainError({"form": "boom"})
            return real(**kw)

        with mock.patch("accounts.csv_import.services.create_staff", side_effect=flaky):
            page = text(self.confirm())
        self.assertIn("nobody was imported", page)
        self.assertEqual(User.objects.filter(username__in=["asha", "ben", "cy"]).count(), 0)
        self.assertFalse(LeaveApprovalLog.objects.filter(action__in=["STAFF_CREATED", "STAFF_IMPORTED"]).exists())

    def test_a_database_conflict_undoes_everything(self):
        from django.db import IntegrityError
        self.check(line(), line(username="ben", emp="E2"))
        real = services.create_staff
        calls = {"n": 0}

        def flaky(**kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise IntegrityError("race")
            return real(**kw)

        with mock.patch("accounts.csv_import.services.create_staff", side_effect=flaky):
            page = text(self.confirm())
        self.assertIn("saved at the same time", page)
        self.assertEqual(User.objects.filter(username__in=["asha", "ben"]).count(), 0)

    def test_an_all_or_nothing_file_with_one_bad_row_creates_nobody(self):
        response = self.check(line(), line(username="ben", emp="E2", dept="Nope"))
        self.assertNotIn('value="confirm"', response.content.decode())
        self.confirm()
        self.assertEqual(StaffProfile.objects.count(), 0)

    def test_the_session_does_not_keep_the_file_after_import(self):
        self.import_now(line())
        self.assertNotIn("staff_import", self.client.session)


def csv_import_keep():
    from accounts import import_views
    return import_views.KEEP_SECONDS
