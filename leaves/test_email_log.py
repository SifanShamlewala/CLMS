"""The administrator's email history, and sending failed emails again (changes request section 9)."""
import datetime
import html
from unittest import mock

from django.core import mail
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.utils import timezone

from core.testutils import login, make_admin, make_staff
from core.validation import DomainError
from leaves import notifications
from leaves.models import Notification

Email = Notification.EmailStatus
Kind = Notification.Kind
URL = "/notifications/emails/"


def text(response):
    return html.unescape(response.content.decode())


class LogBase(TestCase):
    def setUp(self):
        self.admin = make_admin()
        self.asha = make_staff("asha")
        self.asha.user.first_name = "Asha"
        self.asha.user.email = "asha@example.edu"
        self.asha.user.save()
        self.ben = make_staff("ben")
        self.ben.user.email = "ben@example.edu"
        self.ben.user.save()
        login(self.client, self.admin)

    def make(self, status=Email.SENT, who=None, kind=Kind.COVER_REQUESTED, title="Asked", when=None, **extra):
        who = who or self.asha
        fields = dict(email_to=who.user.email, email_subject=f"[VSCLMS] {title}")
        fields.update(extra)
        row = Notification.objects.create(
            recipient=who.user, kind=kind, title=title, message="Please cover.", url="/workload/", email_status=status, **fields,
        )
        if when:
            Notification.objects.filter(pk=row.pk).update(created_at=when)
        return row


class AccessTests(LogBase):
    def test_anonymous_is_sent_to_login(self):
        c = Client()
        self.assertEqual(c.get(URL).status_code, 302)
        row = self.make(Email.FAILED)
        self.assertEqual(c.post(f"{URL}{row.pk}/retry/").status_code, 302)
        self.assertEqual(c.post(f"{URL}retry-failed/").status_code, 302)

    def test_nobody_but_the_administrator(self):
        row = self.make(Email.FAILED)
        for role in ("STAFF", "HOD", "PRINCIPAL"):
            c = Client()
            login(c, make_staff(f"p-{role}", role=role).user)
            self.assertEqual(c.get(URL).status_code, 403, role)
            self.assertEqual(c.post(f"{URL}{row.pk}/retry/").status_code, 403, role)
            self.assertEqual(c.post(f"{URL}retry-failed/").status_code, 403, role)
        row.refresh_from_db()
        self.assertEqual((row.email_status, row.email_attempts), (Email.FAILED, 0))

    def test_methods_and_csrf(self):
        row = self.make(Email.FAILED)
        self.assertEqual(self.client.post(URL).status_code, 405)
        self.assertEqual(self.client.get(f"{URL}{row.pk}/retry/").status_code, 405)
        self.assertEqual(self.client.get(f"{URL}retry-failed/").status_code, 405)
        c = Client(enforce_csrf_checks=True)
        login(c, self.admin)
        self.assertEqual(c.post(f"{URL}{row.pk}/retry/").status_code, 403)

    def test_the_services_check_the_actor_again(self):
        row = self.make(Email.FAILED)
        with self.assertRaises(PermissionDenied):
            notifications.retry_delivery(row, self.asha.user)
        with self.assertRaises(PermissionDenied):
            notifications.retry_all_failed(self.asha.user)

    def test_the_sidebar_link_is_for_the_administrator_only(self):
        self.assertContains(self.client.get("/"), 'href="/notifications/emails/"')
        c = Client()
        login(c, self.asha.user)
        self.assertNotContains(c.get("/"), 'href="/notifications/emails/"')


class ListTests(LogBase):
    def test_empty(self):
        self.assertIn("No emails yet.", text(self.client.get(URL)))

    def test_rows_show_who_what_and_how_it_went_newest_first(self):
        old = self.make(Email.SENT, title="Old one", when=timezone.now() - datetime.timedelta(days=2), email_sent_at=timezone.now())
        self.make(Email.FAILED, who=self.ben, title="New one", email_error="OSError: Connection refused")
        page = text(self.client.get(URL))
        self.assertLess(page.index("New one"), page.index("Old one"))
        for part in ("ben@example.edu", "asha@example.edu", "[VSCLMS] New one", "Cover requested", "Failed", "OSError: Connection refused", "Sent"):
            self.assertIn(part, page, part)

    def test_it_shows_the_address_that_was_used_not_the_current_one(self):
        self.make(Email.SENT)
        self.asha.user.email = "changed@example.edu"
        self.asha.user.save()
        page = text(self.client.get(URL))
        self.assertIn("asha@example.edu", page)
        self.assertNotIn("changed@example.edu", page)

    def test_a_person_without_an_address(self):
        self.ben.user.email = ""
        self.ben.user.save()
        self.make(Email.SKIPPED, who=self.ben, email_to="")
        page = text(self.client.get(URL))
        self.assertIn("No address", page)
        self.assertIn("no address", page)

    def test_the_summary_counts(self):
        for status in (Email.SENT, Email.SENT, Email.FAILED, Email.SKIPPED, Email.PENDING):
            self.make(status)
        counts = self.client.get(URL).context["counts"]
        self.assertEqual(counts, {"sent": 2, "failed": 1, "skipped": 1, "pending": 1, "total": 5})

    def test_the_summary_follows_the_filters(self):
        self.make(Email.SENT)
        self.make(Email.FAILED, who=self.ben)
        counts = self.client.get(f"{URL}?q=ben").context["counts"]
        self.assertEqual((counts["total"], counts["failed"], counts["sent"]), (1, 1, 0))

    def test_filter_by_result_and_kind(self):
        self.make(Email.SENT, title="Fine")
        self.make(Email.FAILED, title="Broken", kind=Kind.BALANCE_UPDATED)
        self.assertEqual([n.title for n in self.client.get(f"{URL}?status=FAILED").context["page_obj"]], ["Broken"])
        self.assertEqual([n.title for n in self.client.get(f"{URL}?kind=COVER_REQUESTED").context["page_obj"]], ["Fine"])
        self.assertEqual(len(self.client.get(f"{URL}?status=SENT&kind=BALANCE_UPDATED").context["page_obj"]), 0)

    def test_search_by_name_username_address_and_subject(self):
        self.make(Email.SENT, who=self.ben, title="Alpha")
        self.make(Email.SENT, who=self.asha, title="Beta")
        for q, expected in (("ben", "Alpha"), ("Asha", "Beta"), ("asha@example", "Beta"), ("lph", "Alpha")):
            self.assertEqual([n.title for n in self.client.get(f"{URL}?q={q}").context["page_obj"]], [expected], q)

    def test_filter_by_date(self):
        today = timezone.now()
        self.make(Email.SENT, title="Recent", when=today)
        self.make(Email.SENT, title="Older", when=today - datetime.timedelta(days=10))
        day = (today - datetime.timedelta(days=5)).date().isoformat()
        self.assertEqual([n.title for n in self.client.get(f"{URL}?date_from={day}").context["page_obj"]], ["Recent"])
        self.assertEqual([n.title for n in self.client.get(f"{URL}?date_to={day}").context["page_obj"]], ["Older"])

    def test_junk_filters_are_ignored(self):
        self.make(Email.SENT)
        response = self.client.get(f"{URL}?status=zzz&kind=zzz&date_from=nope&date_to=2026-99-99&page=abc")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["page_obj"]), 1)

    def test_paging_keeps_the_filters(self):
        for i in range(30):
            self.make(Email.FAILED, title=f"Row {i:02d}")
        page = self.client.get(f"{URL}?status=FAILED&page=2")
        self.assertEqual(len(page.context["page_obj"]), 5)
        self.assertIn("status=FAILED&amp;page=1", page.content.decode())

    def test_no_match_message_and_clear_link(self):
        self.make(Email.SENT)
        page = text(self.client.get(f"{URL}?q=nobody"))
        self.assertIn("No emails match these filters.", page)
        self.assertIn('href="/notifications/emails/"', page)

    def test_send_again_buttons_only_for_failed_and_waiting(self):
        sent, failed, waiting, skipped = (self.make(s) for s in (Email.SENT, Email.FAILED, Email.PENDING, Email.SKIPPED))
        page = self.client.get(URL).content.decode()
        self.assertIn(f"/notifications/emails/{failed.pk}/retry/", page)
        self.assertIn(f"/notifications/emails/{waiting.pk}/retry/", page)
        self.assertNotIn(f"/notifications/emails/{sent.pk}/retry/", page)
        self.assertNotIn(f"/notifications/emails/{skipped.pk}/retry/", page)

    def test_the_failed_total_on_the_bulk_button(self):
        self.make(Email.FAILED)
        self.make(Email.FAILED)
        self.assertIn("Send all 2 failed again", text(self.client.get(URL)))

    def test_the_bulk_button_is_off_when_nothing_failed(self):
        self.make(Email.SENT)
        self.assertRegex(self.client.get(URL).content.decode(), r'<button class="btn btn-outline-danger" type="submit" disabled>')

    def test_an_attempt_count_shows_after_a_retry(self):
        self.make(Email.FAILED, email_attempts=3)
        self.assertIn("3 attempts", text(self.client.get(URL)))


class RetryTests(LogBase):
    def retry(self, row, **extra):
        return self.client.post(f"{URL}{row.pk}/retry/", extra, follow=True)

    def messages(self, response):
        return [str(m) for m in response.context["messages"]]

    def test_a_failed_email_is_sent_and_the_record_is_updated(self):
        row = self.make(Email.FAILED, email_error="OSError: down", email_attempts=1)
        response = self.retry(row)
        row.refresh_from_db()
        self.assertEqual((row.email_status, row.email_error, row.email_attempts), (Email.SENT, "", 2))
        self.assertIsNotNone(row.email_sent_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["asha@example.edu"])
        self.assertIn("The email to asha@example.edu was sent.", self.messages(response))

    def test_it_uses_the_address_the_person_has_now(self):
        row = self.make(Email.FAILED)
        self.asha.user.email = "fixed@example.edu"
        self.asha.user.save()
        self.retry(row)
        row.refresh_from_db()
        self.assertEqual((row.email_to, mail.outbox[0].to), ("fixed@example.edu", ["fixed@example.edu"]))

    def test_it_can_fail_again_and_says_why(self):
        row = self.make(Email.FAILED, email_attempts=1)
        with mock.patch("leaves.notifications.send_mail", side_effect=OSError("still down")):
            response = self.retry(row)
        row.refresh_from_db()
        self.assertEqual((row.email_status, row.email_attempts), (Email.FAILED, 2))
        self.assertIn("still down", row.email_error)
        self.assertTrue(any("It failed again" in m and "still down" in m for m in self.messages(response)))

    def test_a_waiting_email_can_be_sent(self):
        row = self.make(Email.PENDING)
        self.retry(row)
        row.refresh_from_db()
        self.assertEqual(row.email_status, Email.SENT)

    def test_a_person_who_has_lost_their_address_is_marked_skipped(self):
        row = self.make(Email.FAILED)
        self.asha.user.email = ""
        self.asha.user.save()
        response = self.retry(row)
        row.refresh_from_db()
        self.assertEqual((row.email_status, row.email_to), (Email.SKIPPED, ""))
        self.assertIn("That person has no email address, so nothing was sent.", self.messages(response))
        self.assertEqual(mail.outbox, [])

    def test_an_email_that_went_out_cannot_be_sent_twice(self):
        row = self.make(Email.SENT)
        response = self.retry(row)
        self.assertIn("Only an email that failed or was never sent can be sent again.", self.messages(response))
        self.assertEqual(mail.outbox, [])
        row.refresh_from_db()
        self.assertEqual(row.email_attempts, 0)

    def test_a_skipped_email_cannot_be_retried(self):
        row = self.make(Email.SKIPPED)
        self.assertIn("Only an email that failed", self.messages(self.retry(row))[0])

    def test_an_unknown_row_is_404(self):
        self.assertEqual(self.client.post(f"{URL}99999/retry/").status_code, 404)

    def test_it_goes_back_to_the_filtered_page_but_never_off_site(self):
        row = self.make(Email.FAILED)
        response = self.client.post(f"{URL}{row.pk}/retry/", {"back": f"{URL}?status=FAILED"})
        self.assertEqual(response["Location"], f"{URL}?status=FAILED")
        other = self.make(Email.FAILED)
        response = self.client.post(f"{URL}{other.pk}/retry/", {"back": "https://evil.example/"})
        self.assertEqual(response["Location"], URL)

    def test_the_retry_is_serialised_on_the_row(self):
        row = self.make(Email.FAILED)
        with mock.patch("leaves.notifications._deliver_one") as deliver:
            notifications.retry_delivery(row, self.admin)
        deliver.assert_called_once()


class RetryAllTests(LogBase):
    def test_every_failed_email_is_tried(self):
        rows = [self.make(Email.FAILED), self.make(Email.FAILED, who=self.ben)]
        self.make(Email.SENT)
        response = self.client.post(f"{URL}retry-failed/", follow=True)
        for row in rows:
            row.refresh_from_db()
            self.assertEqual(row.email_status, Email.SENT)
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn("Tried 2 failed emails: 2 sent, 0 failed again.", [str(m) for m in response.context["messages"]])

    def test_a_mixed_result_is_reported(self):
        self.make(Email.FAILED)
        self.make(Email.FAILED, who=self.ben)
        real = notifications.send_mail
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("down")
            return real(*args, **kwargs)

        with mock.patch("leaves.notifications.send_mail", side_effect=flaky):
            response = self.client.post(f"{URL}retry-failed/", follow=True)
        self.assertIn("Tried 2 failed emails: 1 sent, 1 failed again.", [str(m) for m in response.context["messages"]])

    def test_nothing_failed(self):
        self.make(Email.SENT)
        response = self.client.post(f"{URL}retry-failed/", follow=True)
        self.assertIn("There are no failed emails.", [str(m) for m in response.context["messages"]])

    def test_a_batch_has_a_limit(self):
        for _ in range(5):
            self.make(Email.FAILED)
        outcome = notifications.retry_all_failed(self.admin, limit=3)
        self.assertEqual(outcome, {"tried": 3, "sent": 3, "failed": 0})
        self.assertEqual(Notification.objects.filter(email_status=Email.FAILED).count(), 2)

    def test_pending_and_skipped_rows_are_left_alone(self):
        pending, skipped = self.make(Email.PENDING), self.make(Email.SKIPPED)
        notifications.retry_all_failed(self.admin)
        pending.refresh_from_db()
        skipped.refresh_from_db()
        self.assertEqual((pending.email_status, skipped.email_status), (Email.PENDING, Email.SKIPPED))

    def test_the_service_error_is_a_domain_error_for_a_row_that_went_out(self):
        row = self.make(Email.SENT)
        with self.assertRaises(DomainError):
            notifications.retry_delivery(row, self.admin)
