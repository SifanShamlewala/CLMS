"""Change password (changes request section 8)."""
import html

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse

from accounts import passwords
from core.testutils import PASSWORD, login, make_admin, make_staff
from leaves.models import LeaveApprovalLog

User = get_user_model()
NEW = "Tr1cky-Pass-93"
URL = "/account/password/"


def form(**extra):
    base = {"current_password": PASSWORD, "new_password": NEW, "confirm_password": NEW}
    base.update(extra)
    return base


class ChangePasswordPageTests(TestCase):
    def setUp(self):
        self.staff = make_staff("asha")
        self.user = self.staff.user

    def test_anonymous_is_sent_to_login(self):
        self.assertRedirects(self.client.get(URL), f"/login/?next={URL}")
        self.assertRedirects(self.client.post(URL, form()), f"/login/?next={URL}")

    def test_every_signed_in_kind_of_user_can_open_it(self):
        for who in (self.user, make_admin(), make_staff("boss2", role="HOD").user):
            c = Client()
            login(c, who)
            self.assertEqual(c.get(URL).status_code, 200, who)

    def test_the_page_has_the_three_fields(self):
        login(self.client, self.user)
        page = self.client.get(URL).content.decode()
        for name in ("current_password", "new_password", "confirm_password"):
            self.assertIn(f'name="{name}"', page)
        self.assertEqual(page.count('type="password"'), 3)

    def test_only_get_and_post(self):
        login(self.client, self.user)
        self.assertEqual(self.client.put(URL).status_code, 405)
        self.assertEqual(self.client.delete(URL).status_code, 405)

    def test_the_sidebar_links_to_it(self):
        login(self.client, self.user)
        self.assertContains(self.client.get("/"), 'href="/account/password/"')

    def test_csrf_is_enforced(self):
        c = Client(enforce_csrf_checks=True)
        login(c, self.user)
        self.assertEqual(c.post(URL, form()).status_code, 403)

    def test_success_changes_the_password_and_keeps_the_session(self):
        login(self.client, self.user)
        response = self.client.post(URL, form(), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your password was changed.")
        self.assertTrue(response.context["user"].is_authenticated)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))
        self.assertFalse(self.user.check_password(PASSWORD))
        self.client.logout()
        self.assertTrue(self.client.login(username="asha", password=NEW))

    def test_the_password_is_stored_hashed(self):
        login(self.client, self.user)
        self.client.post(URL, form())
        self.user.refresh_from_db()
        self.assertNotIn(NEW, self.user.password)
        self.assertIn("$", self.user.password)

    def test_other_sessions_are_signed_out(self):
        other = Client()
        login(other, self.user)
        login(self.client, self.user)
        self.client.post(URL, form())
        self.assertEqual(other.get("/").status_code, 302)  # sent to the login page
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_a_wrong_current_password_changes_nothing(self):
        login(self.client, self.user)
        page = self.client.post(URL, form(current_password="Wr0ng-guess!")).content.decode()
        self.assertIn(passwords.WRONG_CURRENT, page)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_a_missing_current_password(self):
        login(self.client, self.user)
        self.assertContains(self.client.post(URL, form(current_password="")), "Enter your current password.")

    def test_the_two_new_passwords_must_match(self):
        login(self.client, self.user)
        page = html.unescape(self.client.post(URL, form(confirm_password=NEW + "x")).content.decode())
        self.assertIn(passwords.MISMATCH, page)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_a_missing_confirmation(self):
        login(self.client, self.user)
        self.assertContains(self.client.post(URL, form(confirm_password="")), "Confirm the new password.")

    def test_weak_passwords_are_refused(self):
        login(self.client, self.user)
        for weak, fragment in (
            ("short1!", "too short"),
            ("password", "too common"),
            ("19283746509", "entirely numeric"),
        ):
            page = self.client.post(URL, form(new_password=weak, confirm_password=weak)).content.decode()
            self.assertIn(fragment, page, weak)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_a_password_too_like_the_username_is_refused(self):
        login(self.client, self.user)
        page = self.client.post(URL, form(new_password="Asha-12", confirm_password="Asha-12")).content.decode()
        self.assertIn("too similar", page)

    def test_the_new_password_must_differ_from_the_current_one(self):
        login(self.client, self.user)
        page = self.client.post(URL, form(new_password=PASSWORD, confirm_password=PASSWORD)).content.decode()
        self.assertIn(passwords.SAME_AS_CURRENT, page)

    def test_every_problem_is_shown_together(self):
        login(self.client, self.user)
        page = html.unescape(self.client.post(URL, form(current_password="no", new_password="abc", confirm_password="xyz")).content.decode())
        self.assertIn(passwords.WRONG_CURRENT, page)
        self.assertIn("too short", page)
        self.assertIn(passwords.MISMATCH, page)

    def test_empty_form(self):
        login(self.client, self.user)
        page = self.client.post(URL, {}).content.decode()
        self.assertIn("Enter your current password.", page)
        self.assertIn("New password is required.", page)

    def test_no_password_is_echoed_back(self):
        login(self.client, self.user)
        page = self.client.post(URL, form(confirm_password="Different-9x!")).content.decode()
        for secret in (PASSWORD, NEW, "Different-9x!"):
            self.assertNotIn(secret, page)

    def test_an_audit_row_is_written_without_secrets(self):
        login(self.client, self.user)
        self.client.post(URL, form())
        row = LeaveApprovalLog.objects.get(action="PASSWORD_CHANGED")
        self.assertEqual(row.action_by, self.user)
        self.assertIn("asha", row.target)
        text = f"{row.remarks}{row.before}{row.after}{row.target}"
        self.assertNotIn(NEW, text)
        self.assertNotIn(PASSWORD, text)

    def test_a_failed_attempt_writes_no_audit_row(self):
        login(self.client, self.user)
        self.client.post(URL, form(current_password="nope"))
        self.assertFalse(LeaveApprovalLog.objects.filter(action="PASSWORD_CHANGED").exists())

    def test_someone_cannot_change_another_persons_password(self):
        victim = make_staff("victim").user
        login(self.client, self.user)
        self.client.post(URL, form(username="victim", user="victim", pk=victim.pk))
        victim.refresh_from_db()
        self.assertTrue(victim.check_password(PASSWORD))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))  # only their own was changed


class ChangePasswordServiceTests(TestCase):
    def test_anonymous_and_inactive_users_are_refused(self):
        from django.contrib.auth.models import AnonymousUser
        with self.assertRaises(PermissionDenied):
            passwords.change_password(user=AnonymousUser(), data=form())
        user = make_staff("gone").user
        user.is_active = False
        with self.assertRaises(PermissionDenied):
            passwords.change_password(user=user, data=form())

    def test_the_audit_row_belongs_to_the_same_transaction(self):
        from unittest import mock
        user = make_staff("asha").user
        with mock.patch("accounts.passwords.audit.record", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                passwords.change_password(user=user, data=form())
        user.refresh_from_db()
        self.assertTrue(user.check_password(PASSWORD))  # the change was rolled back with the failed audit
