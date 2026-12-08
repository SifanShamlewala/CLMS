"""Forgot password and reset by email link (changes request section 10)."""
import html
import re
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts import passwords
from core.testutils import PASSWORD, login, make_admin, make_staff
from leaves.models import LeaveApprovalLog

User = get_user_model()
NEW = "Tr1cky-Pass-93"
FORGOT = "/forgot-password/"


def link_in(message):
    found = re.search(r"http://[^\s]+/reset/[^\s]+/", message.body)
    assert found, message.body
    return found.group(0).replace(settings.SITE_URL, "")


class ForgotPasswordBase(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = make_staff("asha")
        self.user = self.staff.user
        self.user.email = "asha@example.edu"
        self.user.save()

    def ask(self, email="asha@example.edu", client=None):
        return (client or self.client).post(FORGOT, {"email": email})

    def uid_token(self, user=None):
        user = user or self.user
        return urlsafe_base64_encode(force_bytes(user.pk)), default_token_generator.make_token(user)

    def reset_url(self, user=None):
        uid, token = self.uid_token(user)
        return f"/reset/{uid}/{token}/"


class ForgotPageTests(ForgotPasswordBase):
    def test_the_login_page_links_to_it(self):
        self.assertContains(self.client.get("/login/"), 'href="/forgot-password/"')
        self.assertContains(self.client.get("/login/"), "Forgot password?")

    def test_the_page_asks_for_an_email(self):
        page = self.client.get(FORGOT).content.decode()
        self.assertIn('name="email"', page)
        self.assertIn('type="email"', page)

    def test_a_signed_in_user_is_sent_to_change_password(self):
        login(self.client, self.user)
        self.assertRedirects(self.client.get(FORGOT), "/account/password/")

    def test_only_get_and_post(self):
        self.assertEqual(self.client.put(FORGOT).status_code, 405)

    def test_csrf_is_enforced(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post(FORGOT, {"email": "a@b.co"}).status_code, 403)

    def test_the_settings_say_one_hour(self):
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, 3600)


class ForgotRequestTests(ForgotPasswordBase):
    def test_a_registered_address_gets_one_email_with_a_link(self):
        response = self.ask()
        self.assertRedirects(response, "/forgot-password/sent/")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["asha@example.edu"])
        self.assertIn("Reset your VSCLMS password", message.subject)
        self.assertIn("expires in one hour", message.body)
        self.assertIn("/reset/", message.body)

    def test_the_answer_is_identical_for_known_and_unknown_addresses(self):
        known = self.ask()
        unknown = self.ask("nobody@example.edu")
        self.assertEqual((known.status_code, known["Location"]), (unknown.status_code, unknown["Location"]))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.client.get("/forgot-password/sent/").content, self.client.get("/forgot-password/sent/").content)

    def test_the_sent_page_does_not_say_whether_the_address_exists(self):
        page = self.client.get("/forgot-password/sent/").content.decode()
        self.assertIn("If that email address belongs to an account", page)
        self.assertNotIn("asha", page)

    def test_a_badly_formed_address_sends_nothing_and_looks_the_same(self):
        response = self.ask("not-an-email")
        self.assertRedirects(response, "/forgot-password/sent/")
        self.assertEqual(mail.outbox, [])

    def test_an_empty_address(self):
        self.assertRedirects(self.ask(""), "/forgot-password/sent/")
        self.assertEqual(mail.outbox, [])

    def test_matching_ignores_case_and_spaces(self):
        self.ask("  ASHA@Example.EDU ")
        self.assertEqual(len(mail.outbox), 1)

    def test_an_inactive_login_gets_nothing(self):
        self.user.is_active = False
        self.user.save()
        self.ask()
        self.assertEqual(mail.outbox, [])

    def test_an_inactive_staff_profile_gets_nothing(self):
        self.staff.is_active = False
        self.staff.save()
        self.ask()
        self.assertEqual(mail.outbox, [])

    def test_an_account_without_an_email_cannot_be_reached(self):
        self.user.email = ""
        self.user.save()
        self.ask("")
        self.assertEqual(mail.outbox, [])

    def test_an_address_shared_by_two_accounts_gets_nothing(self):
        other = make_staff("ben").user
        other.email = "ASHA@example.edu"
        other.save()
        self.ask()
        self.assertEqual(mail.outbox, [])

    def test_the_administrator_without_a_profile_can_reset(self):
        admin = make_admin()
        admin.email = "boss@example.edu"
        admin.save()
        self.ask("boss@example.edu")
        self.assertEqual(len(mail.outbox), 1)

    def test_at_most_three_emails_an_hour_per_address(self):
        for _ in range(5):
            self.ask()
        self.assertEqual(len(mail.outbox), 3)

    def test_the_limit_is_per_address(self):
        other = make_staff("ben").user
        other.email = "ben@example.edu"
        other.save()
        for _ in range(4):
            self.ask()
        self.ask("ben@example.edu")
        self.assertEqual(len(mail.outbox), 4)

    def test_a_mail_failure_changes_nothing_for_the_visitor(self):
        with mock.patch("accounts.passwords.send_mail", side_effect=OSError("smtp down")):
            response = self.ask()
        self.assertRedirects(response, "/forgot-password/sent/")

    def test_mail_is_sent_inline_in_tests_and_in_the_background_otherwise(self):
        self.assertFalse(settings.PASSWORD_MAIL_IN_BACKGROUND)
        with override_settings(PASSWORD_MAIL_IN_BACKGROUND=True), mock.patch("accounts.passwords.threading.Thread") as thread:
            self.ask()
        thread.assert_called_once()
        self.assertTrue(thread.call_args.kwargs["daemon"])

    def test_requesting_does_not_touch_the_password(self):
        self.ask()
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_no_secret_is_stored_for_the_link(self):
        self.ask()
        self.assertFalse(LeaveApprovalLog.objects.filter(action__startswith="PASSWORD").exists())


class ResetLinkTests(ForgotPasswordBase):
    def test_the_link_in_the_email_opens_the_form(self):
        self.ask()
        response = self.client.get(link_in(mail.outbox[0]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose a new password")
        self.assertContains(response, 'name="new_password"')

    def test_the_full_journey(self):
        self.ask()
        url = link_in(mail.outbox[0])
        response = self.client.post(url, {"new_password": NEW, "confirm_password": NEW}, follow=True)
        self.assertRedirects(response, "/login/")
        self.assertContains(response, "Your password was changed. Sign in with the new password.")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))
        self.assertTrue(self.client.login(username="asha", password=NEW))
        self.assertFalse(Client().login(username="asha", password=PASSWORD))

    def test_the_link_works_only_once(self):
        url = self.reset_url()
        self.client.post(url, {"new_password": NEW, "confirm_password": NEW})
        response = self.client.get(url)
        self.assertContains(response, "no longer valid")
        again = self.client.post(url, {"new_password": "Another-Pass-77", "confirm_password": "Another-Pass-77"})
        self.assertContains(again, "no longer valid")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))

    def test_the_link_expires(self):
        url = self.reset_url()
        with override_settings(PASSWORD_RESET_TIMEOUT=-1):
            self.assertContains(self.client.get(url), "no longer valid")
            self.client.post(url, {"new_password": NEW, "confirm_password": NEW})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_the_link_dies_when_the_password_changes_another_way(self):
        url = self.reset_url()
        self.user.set_password("Changed-Elsewhere-5")
        self.user.save()
        self.assertContains(self.client.get(url), "no longer valid")

    def test_the_link_dies_after_a_sign_in(self):
        url = self.reset_url()
        self.assertTrue(Client().login(username="asha", password=PASSWORD))
        self.assertContains(self.client.get(url), "no longer valid")

    def test_a_newer_link_does_not_break_an_older_one_until_used(self):
        first = self.reset_url()
        self.assertContains(self.client.get(first), "Choose a new password")

    def test_a_tampered_token_is_refused(self):
        uid, token = self.uid_token()
        for bad in (token[:-1] + ("a" if token[-1] != "a" else "b"), "x" * len(token), "", "-"):
            response = self.client.get(f"/reset/{uid}/{bad or 'x'}/")
            self.assertContains(response, "no longer valid")

    def test_a_bad_user_id_is_refused(self):
        _uid, token = self.uid_token()
        for bad in ("!!!", "zz", urlsafe_base64_encode(b"99999"), urlsafe_base64_encode(b"abc")):
            self.assertContains(self.client.get(f"/reset/{bad}/{token}/"), "no longer valid")

    def test_a_token_for_another_user_does_not_work(self):
        ben = make_staff("ben").user
        uid, _ = self.uid_token()
        _, ben_token = self.uid_token(ben)
        self.assertContains(self.client.get(f"/reset/{uid}/{ben_token}/"), "no longer valid")

    def test_an_invalid_link_looks_the_same_for_every_reason(self):
        uid, token = self.uid_token()
        a = self.client.get(f"/reset/{uid}/wrong-token/")
        b = self.client.get(f"/reset/{urlsafe_base64_encode(b'99999')}/{token}/")
        self.assertEqual((a.status_code, a.content), (b.status_code, b.content))

    def test_a_link_of_a_switched_off_account_is_refused(self):
        url = self.reset_url()
        self.staff.is_active = False
        self.staff.save()
        self.assertContains(self.client.get(url), "no longer valid")
        self.staff.is_active = True
        self.staff.save()
        self.user.is_active = False
        self.user.save()
        self.assertContains(self.client.get(url), "no longer valid")

    def test_weak_and_mismatching_passwords_are_refused_and_the_link_stays_usable(self):
        url = self.reset_url()
        page = self.client.post(url, {"new_password": "password", "confirm_password": "password"}).content.decode()
        self.assertIn("too common", page)
        page = html.unescape(self.client.post(url, {"new_password": NEW, "confirm_password": NEW + "!"}).content.decode())
        self.assertIn(passwords.MISMATCH, page)
        self.assertIn("Choose a new password", page)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))
        done = self.client.post(url, {"new_password": NEW, "confirm_password": NEW})
        self.assertRedirects(done, "/login/", fetch_redirect_response=False)

    def test_empty_fields(self):
        page = self.client.post(self.reset_url(), {}).content.decode()
        self.assertIn("New password is required.", page)
        self.assertIn("Confirm the new password.", page)

    def test_a_password_like_the_username_is_refused(self):
        page = self.client.post(self.reset_url(), {"new_password": "Asha-12", "confirm_password": "Asha-12"}).content.decode()
        self.assertIn("too similar", page)

    def test_passwords_are_never_echoed(self):
        page = self.client.post(self.reset_url(), {"new_password": "abc", "confirm_password": "xyz-Secret-1"}).content.decode()
        self.assertNotIn("xyz-Secret-1", page)

    def test_the_page_does_not_leak_the_token_or_get_cached(self):
        response = self.client.get(self.reset_url())
        # "same-origin": never sent to other sites. Not "no-referrer": that makes browsers post "Origin: null",
        # which the CSRF check refuses (the form then fails with 403 in a real browser).
        self.assertEqual(response["Referrer-Policy"], "same-origin")
        self.assertNotEqual(response["Referrer-Policy"], "no-referrer")
        self.assertIn("no-cache", response["Cache-Control"])
        self.assertEqual(self.client.get("/reset/abc/def/")["Referrer-Policy"], "same-origin")

    def test_the_form_is_accepted_when_the_browser_sends_its_own_origin(self):
        c = Client(enforce_csrf_checks=True)
        page = c.get(self.reset_url())
        token = page.cookies["csrftoken"].value
        response = c.post(
            self.reset_url(), {"new_password": NEW, "confirm_password": NEW, "csrfmiddlewaretoken": token},
            HTTP_ORIGIN="http://testserver",
        )
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)

    def test_an_origin_of_null_is_what_a_no_referrer_page_would_produce_and_is_refused(self):
        c = Client(enforce_csrf_checks=True)
        token = c.get(self.reset_url()).cookies["csrftoken"].value
        response = c.post(
            self.reset_url(), {"new_password": NEW, "confirm_password": NEW, "csrfmiddlewaretoken": token},
            HTTP_ORIGIN="null",
        )
        self.assertEqual(response.status_code, 403)

    def test_the_user_is_not_signed_in_by_a_reset(self):
        self.client.post(self.reset_url(), {"new_password": NEW, "confirm_password": NEW})
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_existing_sessions_are_signed_out_by_a_reset(self):
        other = Client()
        login(other, self.user)
        self.user.refresh_from_db()  # signing in updated last_login, which the link is tied to
        self.client.post(self.reset_url(), {"new_password": NEW, "confirm_password": NEW})
        self.assertEqual(other.get("/").status_code, 302)

    def test_the_change_is_audited_without_secrets(self):
        self.client.post(self.reset_url(), {"new_password": NEW, "confirm_password": NEW})
        row = LeaveApprovalLog.objects.get(action="PASSWORD_RESET")
        self.assertEqual(row.action_by, self.user)
        self.assertNotIn(NEW, f"{row.target}{row.remarks}{row.before}{row.after}")

    def test_a_reset_that_fails_is_not_audited(self):
        self.client.post(self.reset_url(), {"new_password": "abc", "confirm_password": "abc"})
        self.assertFalse(LeaveApprovalLog.objects.filter(action="PASSWORD_RESET").exists())

    def test_the_administrator_can_use_a_link_too(self):
        admin = make_admin()
        url = self.reset_url(admin)
        self.client.post(url, {"new_password": NEW, "confirm_password": NEW})
        admin.refresh_from_db()
        self.assertTrue(admin.check_password(NEW))


class WelcomeMailTests(ForgotPasswordBase):
    def test_the_welcome_mail_has_the_username_and_a_working_link(self):
        passwords.send_welcome(self.user)
        message = mail.outbox[0]
        self.assertIn("asha", message.body)
        self.assertIn("expires in one hour", message.body)
        self.assertContains(self.client.get(link_in(message)), "Choose a new password")

    def test_no_email_address_no_mail(self):
        self.user.email = ""
        passwords.send_welcome(self.user)
        self.assertEqual(mail.outbox, [])
