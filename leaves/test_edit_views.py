import re

from core.testutils import login, make_admin
from leaves import workload
from leaves.models import LeaveApplication
from leaves.testutils import FRI, MON, THU, WED, EditTestCase


def messages_of(response):
    return [str(m) for m in response.context["messages"]]


class EditPageTests(EditTestCase):
    def url(self, leave=None):
        return f"/leaves/{(leave or self.leave).pk}/edit/"

    def post(self, step, **changes):
        data = self.data(**changes)
        data["step"] = step
        return self.client.post(self.url(), data)

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        for response in (self.client.get(self.url()), self.client.post(self.url(), {})):
            self.assertEqual(response.status_code, 302)
            self.assertIn("/login/", response["Location"])

    def test_the_form_is_filled_in_with_what_was_saved(self):
        self.sign_in(self.asha)
        page = self.client.get(self.url()).content.decode()
        self.assertIn(f"Edit leave application #{self.leave.pk}", page)
        self.assertIn("Family function", page)
        self.assertIn('value="2026-11-09"', page)
        self.assertIn('value="2026-11-13"', page)
        self.assertRegex(page, r'name="requires_workload"[^>]*checked')
        self.assertIn("Nothing is saved until you confirm", page)

    def test_half_days_travel_with_the_form(self):
        self.edit(**{f"part_{MON.isoformat()}": "HALF_AM"})
        self.sign_in(self.asha)
        page = self.client.get(self.url()).content.decode()
        self.assertIn(f'name="part_{MON.isoformat()}" value="HALF_AM"', page)

    def test_preview_shows_the_changes_and_saves_nothing(self):
        self.sign_in(self.asha)
        response = self.post("preview", end_date=WED.isoformat())
        page = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("Check your changes", page)
        self.assertIn("Save changes", page)
        self.assertNotIn("Submit application", page)
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.end_date, FRI)

    def test_saving_updates_the_leave_and_goes_back_to_it(self):
        self.sign_in(self.asha)
        response = self.post("submit", end_date=WED.isoformat(), reason="Shorter trip")
        self.assertRedirects(response, f"/leaves/{self.leave.pk}/", fetch_redirect_response=False)
        self.leave.refresh_from_db()
        self.assertEqual((self.leave.end_date, self.leave.reason), (WED, "Shorter trip"))
        follow = self.client.get(f"/leaves/{self.leave.pk}/")
        self.assertIn("updated", " ".join(messages_of(follow)))

    def test_the_message_says_when_cover_was_closed(self):
        self.assign(self.leave, self.ben)
        self.sign_in(self.asha)
        follow = self.client.get(self.post("submit", end_date=WED.isoformat())["Location"])
        self.assertIn("ask your colleagues again", " ".join(messages_of(follow)))

    def test_the_full_path_from_the_form_to_the_saved_leave(self):
        self.sign_in(self.asha)
        form = self.client.get(self.url())
        self.assertEqual(form.status_code, 200)
        preview = self.post("preview", end_date=THU.isoformat())
        self.assertContains(preview, "Check your changes")
        saved = self.post("submit", end_date=THU.isoformat())
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self.live()[-1], THU)

    def test_a_bad_value_shows_the_form_again_with_the_error(self):
        self.sign_in(self.asha)
        for step in ("preview", "submit"):
            page = self.post(step, reason="").content.decode()
            self.assertIn("Reason is required.", page)
            self.assertIn(f"Edit leave application #{self.leave.pk}", page)
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.reason, "Family function")

    def test_edit_details_goes_back_to_the_form_with_what_was_typed(self):
        self.sign_in(self.asha)
        page = self.post("edit", reason="Typed again").content.decode()
        self.assertIn("Typed again", page)
        self.assertIn("Edit leave application", page)

    def test_someone_who_can_see_it_but_does_not_own_it_gets_403(self):
        self.assign(self.leave, self.ben)
        for person in (self.hod, self.principal, self.ben):
            self.sign_in(person)
            self.assertEqual(self.client.get(self.url()).status_code, 403, person)
            self.assertEqual(self.post("submit", reason="Hijack").status_code, 403, person)
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.reason, "Family function")

    def test_someone_who_cannot_see_it_gets_404(self):
        self.sign_in(self.maths_hod)
        self.assertEqual(self.client.get(self.url()).status_code, 404)

    def test_an_administrator_without_a_profile_gets_403(self):
        self.client.logout()
        login(self.client, make_admin())
        self.assertEqual(self.client.get(self.url()).status_code, 403)

    def test_a_leave_that_moved_on_redirects_with_an_explanation(self):
        LeaveApplication.objects.filter(pk=self.leave.pk).update(status="HOD_PENDING")
        self.sign_in(self.asha)
        response = self.client.get(self.url())
        self.assertRedirects(response, f"/leaves/{self.leave.pk}/", fetch_redirect_response=False)
        follow = self.client.get(response["Location"])
        self.assertIn("can no longer be edited", " ".join(messages_of(follow)))
        self.assertEqual(self.post("submit", reason="x").status_code, 302)
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.reason, "Family function")

    def test_a_deleted_leave_is_gone(self):
        self.delete()
        self.sign_in(self.asha)
        self.assertEqual(self.client.get(self.url()).status_code, 404)


class DeletePageTests(EditTestCase):
    def url(self, leave=None):
        return f"/leaves/{(leave or self.leave).pk}/delete/"

    def test_the_owner_deletes_and_lands_on_the_list(self):
        self.sign_in(self.asha)
        response = self.client.post(self.url(), {"remarks": "Wrong dates"})
        self.assertRedirects(response, "/leaves/mine/", fetch_redirect_response=False)
        self.assertIn("deleted", " ".join(messages_of(self.client.get("/leaves/mine/"))))
        self.assertTrue(LeaveApplication.objects.get(pk=self.leave.pk).is_deleted)

    def test_get_is_not_allowed(self):
        self.sign_in(self.asha)
        self.assertEqual(self.client.get(self.url()).status_code, 405)

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.url()).status_code, 302)
        self.assertFalse(LeaveApplication.objects.get(pk=self.leave.pk).is_deleted)

    def test_others_cannot(self):
        self.assign(self.leave, self.ben)
        for person in (self.hod, self.principal, self.ben):
            self.sign_in(person)
            self.assertEqual(self.client.post(self.url()).status_code, 403, person)
        self.sign_in(self.maths_hod)
        self.assertEqual(self.client.post(self.url()).status_code, 404)
        self.assertFalse(LeaveApplication.objects.get(pk=self.leave.pk).is_deleted)

    def test_after_an_answer_the_page_says_so_and_nothing_is_deleted(self):
        self.assign(self.leave, self.ben)
        workload.decide_workload(workload=self.rows(self.leave).first(), decision="accept", remarks="", actor=self.ben.user)
        self.sign_in(self.asha)
        response = self.client.post(self.url())
        self.assertRedirects(response, f"/leaves/{self.leave.pk}/", fetch_redirect_response=False)
        follow = self.client.get(response["Location"])
        self.assertIn("can no longer be deleted", " ".join(messages_of(follow)))
        self.assertFalse(LeaveApplication.objects.get(pk=self.leave.pk).is_deleted)

    def test_deleting_twice_gives_404(self):
        self.sign_in(self.asha)
        self.client.post(self.url())
        self.assertEqual(self.client.post(self.url()).status_code, 404)


class DetailButtonsTests(EditTestCase):
    def page(self, person):
        self.sign_in(person)
        return self.client.get(f"/leaves/{self.leave.pk}/").content.decode()

    def test_the_owner_sees_edit_and_delete(self):
        page = self.page(self.asha)
        self.assertIn(f'href="/leaves/{self.leave.pk}/edit/"', page)
        self.assertIn(f'action="/leaves/{self.leave.pk}/delete/"', page)

    def test_nobody_else_sees_them(self):
        self.assign(self.leave, self.ben)
        for person in (self.hod, self.principal, self.ben):
            page = self.page(person)
            self.assertNotIn("/edit/", page, person)
            self.assertNotIn("/delete/", page, person)

    def test_after_an_answer_edit_stays_but_delete_goes(self):
        self.assign(self.leave, self.ben)
        workload.decide_workload(workload=self.rows(self.leave).first(), decision="accept", remarks="", actor=self.ben.user)
        page = self.page(self.asha)
        self.assertIn(f'href="/leaves/{self.leave.pk}/edit/"', page)
        self.assertNotIn("/delete/", page)

    def test_once_it_moved_on_neither_is_offered(self):
        LeaveApplication.objects.filter(pk=self.leave.pk).update(status="HOD_PENDING")
        page = self.page(self.asha)
        self.assertNotIn("/edit/", page)
        self.assertNotIn("/delete/", page)

    def test_the_cancel_form_is_still_there_next_to_delete(self):
        self.assertIn(f'action="/leaves/{self.leave.pk}/cancel/"', self.page(self.asha))
