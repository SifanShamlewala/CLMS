import datetime
import io

from django.db import IntegrityError, transaction
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from core.testutils import make_admin, login
from core.validation import DomainError
from leaves import timetable, timetable_import
from leaves.models import LeaveApprovalLog, Lecture
from leaves.testutils import TimetableTestCase

T = datetime.time


class LectureModelTests(TimetableTestCase):
    def test_a_lecture_must_start_before_it_ends(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.lecture(self.chitra, 2, "10:00", "10:00")

    def test_sunday_cannot_hold_a_lecture(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.lecture(self.chitra, 6, "09:00", "10:00")

    def test_one_lecture_per_person_day_and_start(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.lecture(self.asha, 0, "09:00", "09:30")

    def test_label_and_time_text(self):
        self.assertEqual(self.mon_am.label, "Physics (FY)")
        self.assertEqual(self.mon_am.time_text, "09:00 to 10:00")
        self.assertEqual(self.lecture(self.chitra, 3, "09:00", "10:00", "Maths").label, "Maths")


class LectureServiceTests(TimetableTestCase):
    def data(self, **extra):
        d = {"staff": str(self.chitra.pk), "weekday": "2", "start_time": "09:00", "end_time": "10:00",
             "subject": "Maths", "class_name": "FY"}
        d.update(extra)
        return d

    def create(self, **extra):
        return timetable.create_lecture(data=self.data(**extra), actor=self.admin)

    def test_the_administrator_creates_a_lecture_and_it_is_audited(self):
        lec = self.create()
        self.assertEqual((lec.weekday, lec.start_time, lec.end_time), (2, T(9, 0), T(10, 0)))
        self.assertTrue(LeaveApprovalLog.objects.filter(action="LECTURE_CREATED").exists())

    def test_nobody_else_may_create_one(self):
        for person in (self.asha, self.hod, self.principal):
            with self.assertRaises(PermissionDenied):
                timetable.create_lecture(data=self.data(), actor=person.user)
        self.assertFalse(Lecture.objects.filter(subject="Maths").exists())

    def test_times_must_be_valid_and_in_order(self):
        for bad in ({"start_time": "9am"}, {"end_time": ""}, {"end_time": "08:00"}, {"end_time": "09:00"}):
            with self.assertRaises(DomainError, msg=bad):
                self.create(**bad)

    def test_weekday_must_be_monday_to_saturday(self):
        for bad in ("6", "7", "", "x"):
            with self.assertRaises(DomainError):
                self.create(weekday=bad)
        self.create(weekday="5")  # Saturday is a working day

    def test_subject_is_required_and_limited(self):
        with self.assertRaises(DomainError):
            self.create(subject=" ")
        with self.assertRaises(DomainError):
            self.create(subject="x" * 81)
        with self.assertRaises(DomainError):
            self.create(class_name="x" * 61)

    def test_inactive_or_unknown_staff_are_refused(self):
        self.chitra.is_active = False
        self.chitra.save()
        with self.assertRaises(DomainError):
            self.create()
        with self.assertRaises(DomainError):
            self.create(staff="9999")

    def test_overlapping_lectures_of_one_person_are_refused(self):
        self.create()
        for start, end in (("09:30", "10:30"), ("08:00", "09:30"), ("08:00", "11:00"), ("09:00", "10:00")):
            with self.assertRaises(DomainError, msg=(start, end)):
                self.create(start_time=start, end_time=end)

    def test_back_to_back_lectures_are_fine(self):
        self.create()
        self.create(start_time="10:00", end_time="11:00")
        self.create(start_time="08:00", end_time="09:00")

    def test_a_lab_over_several_periods_is_one_lecture(self):
        lec = self.create(start_time="14:00", end_time="17:00", subject="Lab")
        self.assertEqual(lec.time_text, "14:00 to 17:00")

    def test_update_changes_the_lecture_but_not_the_person(self):
        lec = timetable.update_lecture(lecture=self.mon_am, data=self.data(
            weekday="3", start_time="10:00", end_time="11:00", subject="Waves", staff=str(self.ben.pk)), actor=self.admin)
        lec.refresh_from_db()
        self.assertEqual((lec.staff, lec.weekday, lec.subject), (self.asha, 3, "Waves"))
        self.assertTrue(LeaveApprovalLog.objects.filter(action="LECTURE_UPDATED").exists())

    def test_update_does_not_clash_with_itself_but_does_with_others(self):
        timetable.update_lecture(lecture=self.mon_am, data=self.data(weekday="0", end_time="09:30"), actor=self.admin)
        with self.assertRaises(DomainError):
            timetable.update_lecture(lecture=self.mon_am, data=self.data(weekday="0", end_time="14:30"), actor=self.admin)

    def test_update_needs_the_administrator(self):
        with self.assertRaises(PermissionDenied):
            timetable.update_lecture(lecture=self.mon_am, data=self.data(), actor=self.asha.user)

    def test_switching_off_and_on(self):
        timetable.set_lecture_active(lecture=self.mon_am, active=False, actor=self.admin)
        self.mon_am.refresh_from_db()
        self.assertFalse(self.mon_am.is_active)
        timetable.set_lecture_active(lecture=self.mon_am, active=True, actor=self.admin)
        self.mon_am.refresh_from_db()
        self.assertTrue(self.mon_am.is_active)

    def test_switching_on_cannot_create_an_overlap(self):
        timetable.set_lecture_active(lecture=self.mon_am, active=False, actor=self.admin)
        self.lecture(self.asha, 0, "09:30", "10:30", "Other")
        with self.assertRaises(DomainError):
            timetable.set_lecture_active(lecture=self.mon_am, active=True, actor=self.admin)

    def test_switching_needs_the_administrator(self):
        with self.assertRaises(PermissionDenied):
            timetable.set_lecture_active(lecture=self.mon_am, active=False, actor=self.hod.user)


class TimetableViewTests(TimetableTestCase):
    def test_only_the_administrator_may_open_the_screens(self):
        urls = [reverse("timetable_list"), reverse("timetable_create"), reverse("timetable_import"),
                reverse("timetable_edit", args=[self.mon_am.pk]), reverse("timetable_export")]
        for url in urls:
            self.client.logout()
            self.assertEqual(self.client.get(url).status_code, 302, url)
            for person in (self.asha, self.hod, self.principal):
                self.sign_in(person)
                self.assertEqual(self.client.get(url).status_code, 403, (url, person))
            self.client.logout()
            login(self.client, self.admin)
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_posts_are_refused_for_other_roles(self):
        self.sign_in(self.asha)
        self.assertEqual(self.client.post(reverse("timetable_toggle", args=[self.mon_am.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("timetable_create"), {"staff": self.asha.pk}).status_code, 403)
        self.mon_am.refresh_from_db()
        self.assertTrue(self.mon_am.is_active)

    def test_list_shows_lectures_and_people_without_a_timetable(self):
        login(self.client, self.admin)
        page = self.client.get(reverse("timetable_list")).content.decode()
        self.assertIn("Physics Lab", page)
        self.assertIn("09:00 to 10:00", page)
        self.assertIn("no lectures yet", page)

    def test_create_through_the_view(self):
        login(self.client, self.admin)
        r = self.client.post(reverse("timetable_create"), {
            "staff": self.chitra.pk, "weekday": "4", "start_time": "11:00", "end_time": "12:00", "subject": "Maths"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Lecture.objects.filter(staff=self.chitra, weekday=4).exists())

    def test_create_errors_keep_the_typed_values(self):
        login(self.client, self.admin)
        r = self.client.post(reverse("timetable_create"), {
            "staff": self.asha.pk, "weekday": "0", "start_time": "09:30", "end_time": "10:30", "subject": "Typed"})
        page = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertIn("This overlaps", page)
        self.assertIn('value="Typed"', page)

    def test_toggle_through_the_view(self):
        login(self.client, self.admin)
        self.client.post(reverse("timetable_toggle", args=[self.mon_am.pk]))
        self.mon_am.refresh_from_db()
        self.assertFalse(self.mon_am.is_active)
        page = self.client.get(reverse("timetable_list") + "?all=1").content.decode()
        self.assertIn("Off", page)

    def test_hidden_when_switched_off(self):
        self.mon_am.is_active = False
        self.mon_am.save()
        login(self.client, self.admin)
        self.assertNotIn("Physics (FY)", self.client.get(reverse("timetable_list") + "?q=asha").content.decode().replace("Physics Lab", ""))

    def test_export_round_trips(self):
        login(self.client, self.admin)
        text = self.client.get(reverse("timetable_export")).content.decode("utf-8-sig")
        self.assertIn("EMP-asha,Monday,09:00,10:00,Physics,FY", text)
        rows = timetable_import.parse_upload(text.encode())
        results = timetable_import.check_rows(rows)
        self.assertEqual({r.action for r in results}, {"unchanged"})


def csv_bytes(*lines, header="employee_id,weekday,start_time,end_time,subject,class_name"):
    return ("\n".join([header, *lines]) + "\n").encode()


class ImportServiceTests(TimetableTestCase):
    def check(self, *lines, replace=False, **kw):
        return timetable_import.check_rows(timetable_import.parse_upload(csv_bytes(*lines, **kw)), replace)

    def test_new_changed_and_unchanged_rows(self):
        results = self.check(
            "EMP-chitra,Wed,09:00,10:00,Maths,FY",
            "EMP-asha,Monday,09:00,10:00,Physics,FY",
            "EMP-asha,Monday,14:00,16:00,Physics Lab,SY",
        )
        self.assertEqual([r.action for r in results], ["create", "unchanged", "update"])

    def test_every_problem_is_reported_with_its_row(self):
        results = self.check(
            "NOPE,Mon,09:00,10:00,X,",
            "EMP-chitra,Sunday,09:00,10:00,X,",
            "EMP-chitra,Mon,9am,10:00,X,",
            "EMP-chitra,Mon,11:00,10:00,X,",
            "EMP-chitra,Mon,09:00,10:00,,",
        )
        self.assertTrue(all(not r.ok for r in results))
        self.assertEqual([r.number for r in results], [2, 3, 4, 5, 6])

    def test_overlap_inside_the_file_and_with_the_current_timetable(self):
        results = self.check(
            "EMP-chitra,Mon,09:00,10:00,A,", "EMP-chitra,Mon,09:30,10:30,B,",
            "EMP-asha,Mon,09:30,09:45,C,",
        )
        self.assertTrue(results[0].ok)
        self.assertIn("overlaps", results[1].errors[0])
        self.assertIn("current timetable", results[2].errors[0])

    def test_duplicate_start_in_file(self):
        results = self.check("EMP-chitra,Mon,09:00,10:00,A,", "EMP-chitra,Mon,09:00,10:30,B,")
        self.assertIn("another lecture", " ".join(results[1].errors))

    def test_replace_removes_clashes_with_lectures_it_switches_off(self):
        results = self.check("EMP-asha,Mon,09:30,10:30,New,", replace=True)
        self.assertTrue(results[0].ok)
        self.assertFalse(self.check("EMP-asha,Mon,09:30,10:30,New,")[0].ok)

    def test_header_problems(self):
        for bad in (b"", b"employee_id\nx", b"a;b;c\n1;2;3", csv_bytes("x", header="employee_id,weekday,start_time,end_time,subject,class_name,extra")):
            with self.assertRaises(DomainError):
                timetable_import.parse_upload(bad)
        with self.assertRaises(DomainError):
            timetable_import.parse_upload(b"employee_id,weekday,start_time,end_time,subject,class_name\n")
        with self.assertRaises(DomainError):
            timetable_import.parse_upload(b"\xff\xfe\x00bad")

    def test_size_limit(self):
        with self.assertRaises(DomainError):
            timetable_import.parse_upload(b"x" * (timetable_import.MAX_BYTES + 1))

    def test_apply_writes_everything_or_nothing(self):
        rows = timetable_import.parse_upload(csv_bytes("EMP-chitra,Wed,09:00,10:00,Maths,FY", "NOPE,Mon,09:00,10:00,X,"))
        with self.assertRaises(DomainError) as ctx:
            timetable_import.apply(rows=rows, replace=False, actor=self.admin)
        self.assertEqual(len(ctx.exception.results), 2)
        self.assertFalse(Lecture.objects.filter(staff=self.chitra).exists())

    def test_apply_adds_changes_and_audits(self):
        rows = timetable_import.parse_upload(csv_bytes("EMP-chitra,Wed,09:00,10:00,Maths,FY", "EMP-asha,Mon,14:00,16:00,Lab,SY"))
        timetable_import.apply(rows=rows, replace=False, actor=self.admin)
        self.assertTrue(Lecture.objects.filter(staff=self.chitra, weekday=2).exists())
        self.mon_lab.refresh_from_db()
        self.assertEqual(self.mon_lab.end_time, T(16, 0))
        self.assertTrue(LeaveApprovalLog.objects.filter(action="TIMETABLE_IMPORTED").exists())

    def test_replace_switches_off_the_rest_and_keeps_history(self):
        rows = timetable_import.parse_upload(csv_bytes("EMP-asha,Mon,09:00,10:00,Physics,FY"))
        timetable_import.apply(rows=rows, replace=True, actor=self.admin)
        self.mon_lab.refresh_from_db()
        self.tue.refresh_from_db()
        self.ben_mon.refresh_from_db()
        self.assertFalse(self.mon_lab.is_active)
        self.assertFalse(self.tue.is_active)
        self.assertTrue(self.ben_mon.is_active)  # people not in the file are untouched

    def test_only_the_administrator_applies(self):
        rows = timetable_import.parse_upload(csv_bytes("EMP-chitra,Wed,09:00,10:00,Maths,FY"))
        with self.assertRaises(PermissionDenied):
            timetable_import.apply(rows=rows, replace=False, actor=self.hod.user)

    def test_formula_cells_survive_a_download(self):
        self.lecture(self.chitra, 2, "09:00", "10:00", "=SUM(A1)")
        text = timetable_import.export_csv()
        self.assertIn("'=SUM(A1)", text)
        rows = timetable_import.parse_upload(text.encode())
        self.assertIn("=SUM(A1)", [r["subject"] for r in rows])


class ImportViewTests(TimetableTestCase):
    def post_file(self, content, **extra):
        f = io.BytesIO(content)
        f.name = "t.csv"
        return self.client.post(reverse("timetable_import"), {"file": f, "step": "upload", **extra})

    def test_check_then_confirm(self):
        login(self.client, self.admin)
        r = self.post_file(csv_bytes("EMP-chitra,Wed,09:00,10:00,Maths,FY"))
        self.assertContains(r, "Every row is valid")
        self.assertFalse(Lecture.objects.filter(staff=self.chitra).exists())
        r = self.client.post(reverse("timetable_import"), {"step": "confirm"})
        self.assertContains(r, "Applied")
        self.assertTrue(Lecture.objects.filter(staff=self.chitra).exists())

    def test_a_bad_file_cannot_be_confirmed(self):
        login(self.client, self.admin)
        r = self.post_file(csv_bytes("NOPE,Wed,09:00,10:00,Maths,FY"))
        self.assertContains(r, "No active staff member")
        r = self.client.post(reverse("timetable_import"), {"step": "confirm"})
        self.assertContains(r, "expired")

    def test_other_roles_cannot_upload(self):
        self.sign_in(self.hod)
        self.assertEqual(self.post_file(csv_bytes("EMP-chitra,Wed,09:00,10:00,Maths,FY")).status_code, 403)

    def test_template_download(self):
        login(self.client, self.admin)
        r = self.client.get(reverse("timetable_import_template"))
        self.assertIn("employee_id,weekday", r.content.decode("utf-8-sig"))
