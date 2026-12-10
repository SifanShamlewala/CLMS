"""What a notification email says (changes request section 9): subject, details, lectures, next step, link."""
import re

from django.core import mail

from leaves import email_content, notifications
from leaves.models import LeaveWorkload, Notification
from leaves.testutils import MON, TUE, TimetableTestCase

Kind = Notification.Kind
Email = Notification.EmailStatus


class ContentBase(TimetableTestCase):
    def setUp(self):
        super().setUp()
        self.chitra.user.email = "chitra@example.edu"
        self.chitra.user.save()
        self.leave = self.apply(self.asha)
        self.cover(self.leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})

    def row(self, kind=Kind.COVER_REQUESTED, who=None, leave="leave", message="Please cover.", title="Asked", url="/workload/"):
        return notifications.notify(
            [who or self.chitra], kind, title, message, leave=self.leave if leave == "leave" else None, url=url,
        )[0]

    def build(self, row=None, link="http://127.0.0.1:8000/workload/"):
        return email_content.build(row or self.row(), link)


class SubjectTests(ContentBase):
    def test_subject_names_the_leave(self):
        self.assertEqual(email_content.subject_for(self.row()), f"[VSCLMS] Asked (leave #{self.leave.pk})")

    def test_no_leave_no_suffix(self):
        self.assertEqual(email_content.subject_for(self.row(leave=None)), "[VSCLMS] Asked")

    def test_it_is_never_longer_than_the_field(self):
        row = self.row(title="x" * 120)
        self.assertLessEqual(len(email_content.subject_for(row)), 200)


class BodyTests(ContentBase):
    def test_text_has_every_part(self):
        subject, text, html = self.build()
        self.assertEqual(subject, f"[VSCLMS] Asked (leave #{self.leave.pk})")
        for part in (
            "Hello Chitra,", "Please cover.", "Leave details", f"Application: #{self.leave.pk} (Casual Leave)",
            "Staff member: Asha, Physics (employee ID EMP-asha)", "Dates: Mon 09 Nov 2026 to Fri 13 Nov 2026 (5 counted days)",
            "Current status: Workload pending", "Lectures and cover", "What to do next", "workload inbox",
            "Open it here: http://127.0.0.1:8000/workload/", "automated message",
        ):
            self.assertIn(part, text, part)

    def test_the_html_version_has_the_same_facts_and_a_button(self):
        _, _, html = self.build()
        for part in ("Hello Chitra,", "Please cover.", "Leave details", "EMP-asha", "Workload pending", "Open in VSCLMS", 'href="http://127.0.0.1:8000/workload/"'):
            self.assertIn(part, html, part)

    def test_the_text_version_has_no_html_tags(self):
        self.assertFalse(re.search(r"<[a-z/][^>]*>", self.build()[1]))

    def test_html_escapes_what_people_typed(self):
        row = self.row(message="Remarks: <script>alert(1)</script> & more")
        html = self.build(row)[2]
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&amp; more", html)

    def test_the_text_version_keeps_quotes_and_ampersands_readable(self):
        text = self.build(self.row(message="Tom & Jerry's “notes”"))[1]
        self.assertIn("Tom & Jerry's “notes”", text)

    def test_no_link_means_no_link_line_or_button(self):
        _, text, html = self.build(link="")
        self.assertNotIn("Open it here", text)
        self.assertNotIn("Open in VSCLMS", html)

    def test_a_row_without_a_leave_has_no_leave_block(self):
        _, text, html = self.build(self.row(kind=Kind.BALANCE_UPDATED, leave=None))
        self.assertNotIn("Leave details", text)
        self.assertNotIn("Leave details", html)

    def test_the_name_falls_back_to_the_username(self):
        self.chitra.user.first_name = ""
        self.chitra.user.last_name = ""
        self.chitra.user.save()
        self.assertIn("Hello chitra,", self.build(self.row())[1])

    def test_current_status_follows_the_leave_not_the_moment_it_was_queued(self):
        row = self.row()
        self.accept_all(self.leave)                       # the leave moves on to the head
        self.assertIn("Current status: HOD pending", self.build(row)[1])

    def test_every_kind_has_a_next_step_so_a_new_kind_cannot_be_forgotten(self):
        self.assertEqual(set(email_content.ACTIONS), set(Kind.values))
        for kind in Kind.values:
            self.assertTrue(email_content.ACTIONS[kind].strip(), kind)


class LectureLinesTests(ContentBase):
    def test_a_colleague_sees_their_own_lectures(self):
        _, text, _ = self.build(self.row(who=self.ben))
        self.assertIn("Tue 10 Nov 2026, 11:00 to 12:00, Optics (TY)", text)
        self.assertNotIn("Physics Lab", text)

    def test_the_applicant_sees_all_live_cover(self):
        _, text, _ = self.build(self.row(who=self.asha))
        for part in ("09:00 to 10:00, Physics (FY)", "14:00 to 17:00, Physics Lab (SY)", "Optics (TY)", "Chitra", "Ben"):
            self.assertIn(part, text, part)

    def test_each_line_says_who_and_the_state(self):
        text = self.build(self.row(who=self.asha))[1]
        self.assertIn("(Chitra, Waiting for answer)", text)

    def test_closed_cover_is_not_listed(self):
        LeaveWorkload.objects.filter(assigned_staff=self.ben).update(status="CANCELLED")
        self.assertNotIn("Optics", self.build(self.row(who=self.asha))[1])

    def test_a_whole_day_row_says_so(self):
        LeaveWorkload.objects.filter(assigned_staff=self.ben).update(lecture=None, lecture_label="", start_time=None, end_time=None)
        self.assertIn("Tue 10 Nov 2026, whole day", self.build(self.row(who=self.asha))[1])

    def test_kinds_about_something_else_have_no_lecture_block(self):
        for kind in (Kind.LEAVE_APPROVED, Kind.LEAVE_SUBMITTED, Kind.BALANCE_UPDATED, Kind.HOLIDAY_ADJUSTED):
            self.assertNotIn("Lectures and cover", self.build(self.row(kind=kind, who=self.asha))[1], kind)

    def test_a_long_list_is_cut_with_a_count(self):
        import datetime
        from leaves.models import Lecture
        extra_day = self.leave.days.get(date=MON + datetime.timedelta(days=2))
        for i in range(14):
            lecture = Lecture.objects.create(
                staff=self.asha, weekday=2, start_time=datetime.time(8, i), end_time=datetime.time(8, i + 1), subject=f"S{i}",
            )
            LeaveWorkload.objects.create(
                leave_day=extra_day, lecture=lecture, lecture_label=f"S{i}", assigned_staff=self.ben, date=extra_day.date,
                status="ACCEPTED", start_time=lecture.start_time, end_time=lecture.end_time,
            )
        lines = email_content.lecture_lines(self.row(who=self.asha))
        self.assertEqual(len(lines), email_content.MAX_LINES + 1)
        self.assertRegex(lines[-1]["text"], r"^and \d+ more$")


class SendingTests(ContentBase):
    def send(self, row):
        with self.captureOnCommitCallbacks(execute=True):
            notifications.deliver([row.pk])
        row.refresh_from_db()
        return row

    def test_text_and_html_go_in_one_message(self):
        row = self.send(self.row())
        message = mail.outbox[0]
        self.assertEqual(message.subject, f"[VSCLMS] Asked (leave #{self.leave.pk})")
        self.assertIn("Leave details", message.body)
        self.assertEqual(message.alternatives[0][1], "text/html")
        self.assertIn("Open in VSCLMS", message.alternatives[0][0])
        self.assertEqual((row.email_status, row.email_to, row.email_subject, row.email_attempts), (Email.SENT, "chitra@example.edu", message.subject, 1))

    def test_the_address_used_is_kept_even_if_the_person_changes_it_later(self):
        row = self.send(self.row())
        self.chitra.user.email = "new@example.edu"
        self.chitra.user.save()
        row.refresh_from_db()
        self.assertEqual(row.email_to, "chitra@example.edu")

    def test_a_person_without_an_address_is_skipped_with_no_address_recorded(self):
        self.ben.user.email = ""
        self.ben.user.save()
        row = self.send(self.row(who=self.ben))
        self.assertEqual((row.email_status, row.email_to, row.email_attempts), (Email.SKIPPED, "", 1))
        self.assertEqual(len(mail.outbox), 0)

    def test_a_template_problem_is_recorded_as_a_failure_not_raised(self):
        from unittest import mock
        with mock.patch("leaves.email_content.render_to_string", side_effect=RuntimeError("template broke")):
            row = self.send(self.row())
        self.assertEqual(row.email_status, Email.FAILED)
        self.assertIn("template broke", row.email_error)
        self.assertEqual(len(mail.outbox), 0)
