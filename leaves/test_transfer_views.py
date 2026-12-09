from core.testutils import login, make_admin
from leaves import dashboard, transfer
from leaves.models import LeaveApplication, LeaveWorkload
from leaves.testutils import NEXT_MON, NEXT_TUE, TransferTestCase

WS = LeaveWorkload.Status


def messages_of(response):
    return [str(m) for m in response.context["messages"]]


class TransferPostTests(TransferTestCase):
    def url(self, leave=None):
        return f"/leaves/{(leave or self.chitra_leave).pk}/workload/transfer/"

    def data(self, dates=(NEXT_MON,), to=None, **extra):
        data = {
            "assignee": str((to or self.asha).pk), "remarks": "Ben is unwell",
            "workloads": [str(self.row(d).pk) for d in dates],
        }
        data.update(extra)
        return data

    def test_the_head_hands_over_and_is_sent_back_to_the_leave(self):
        self.sign_in(self.hod)
        response = self.client.post(self.url(), self.data([NEXT_MON, NEXT_TUE]))
        self.assertRedirects(response, f"/leaves/{self.chitra_leave.pk}/", fetch_redirect_response=False)
        follow = self.client.get(response["Location"])
        self.assertIn("Handed over 2 dates to Asha", " ".join(messages_of(follow)))
        self.assertEqual(self.rows(self.chitra_leave, assigned_staff=self.asha).count(), 2)

    def test_one_date_reads_in_the_singular(self):
        self.sign_in(self.principal)
        follow = self.client.get(self.client.post(self.url(), self.data())["Location"])
        self.assertIn("Handed over 1 date to Asha", " ".join(messages_of(follow)))

    def test_the_administrator_may(self):
        self.client.logout()
        login(self.client, make_admin())
        self.assertEqual(self.client.post(self.url(), self.data()).status_code, 302)

    def test_a_mistake_shows_the_leave_again_with_the_error_and_the_ticks_kept(self):
        self.sign_in(self.hod)
        response = self.client.post(self.url(), self.data([NEXT_MON, NEXT_TUE], remarks=""))
        page = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("Reason is required.", page)
        self.assertRegex(page, rf'value="{self.row(NEXT_MON).pk}"[^>]*checked')
        self.assertEqual(self.rows(self.chitra_leave, status=WS.TRANSFERRED).count(), 0)

    def test_a_refusal_from_a_rule_is_shown(self):
        self.sign_in(self.hod)
        page = self.client.post(self.url(), self.data(to=self.ben)).content.decode()
        self.assertIn("already covering", page)

    def test_people_who_may_not_get_403(self):
        for person in (self.chitra, self.ben, self.maths_hod):
            self.sign_in(person)
            response = self.client.post(self.url(), self.data())
            self.assertIn(response.status_code, (403, 404), person)
        self.assertEqual(self.rows(self.chitra_leave, status=WS.TRANSFERRED).count(), 0)

    def test_a_colleague_covering_the_leave_gets_403_not_404(self):
        self.sign_in(self.ben)
        self.assertEqual(self.client.post(self.url(), self.data()).status_code, 403)

    def test_someone_unrelated_gets_404(self):
        self.sign_in(self.dev)
        self.assertEqual(self.client.post(self.url(), self.data()).status_code, 404)

    def test_get_is_not_allowed_and_anonymous_goes_to_login(self):
        self.sign_in(self.hod)
        self.assertEqual(self.client.get(self.url()).status_code, 405)
        self.client.logout()
        response = self.client.post(self.url(), self.data())
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])


class HandoverPanelTests(TransferTestCase):
    def page(self, person, leave=None):
        self.sign_in(person)
        return self.client.get(f"/leaves/{(leave or self.chitra_leave).pk}/").content.decode()

    def test_the_head_the_principal_and_the_administrator_see_the_form(self):
        for person in (self.hod, self.principal):
            page = self.page(person)
            self.assertIn("Hand cover over to another colleague", page, person)
            self.assertIn(f'action="/leaves/{self.chitra_leave.pk}/workload/transfer/"', page)
            self.assertIn(f'name="workloads" value="{self.row(NEXT_MON).pk}"', page)
        self.client.logout()
        login(self.client, make_admin())
        self.assertIn("Hand cover over", self.client.get(f"/leaves/{self.chitra_leave.pk}/").content.decode())

    def test_nobody_else_sees_it(self):
        for person in (self.chitra, self.ben):
            self.assertNotIn("Hand cover over", self.page(person), person)

    def test_the_form_lists_the_colleagues_of_the_applicants_department_who_can_take_over(self):
        # Changes request, answer 4: cover comes from the applicant's own department only. Dev is in
        # Mathematics, so he is not offered for Chitra's Physics leave.
        page = self.page(self.hod)
        self.assertIn("Asha", page)
        self.assertNotIn(">Dev (", page)
        self.assertNotIn(">Chitra (", page)  # the person on leave cannot cover their own work

    def test_it_is_not_shown_when_nothing_can_be_handed_over(self):
        from unittest import mock
        import datetime
        with mock.patch("leaves.transfer.today", return_value=datetime.date(2026, 12, 1)):
            self.assertNotIn("Hand cover over", self.page(self.hod))

    def test_it_is_not_shown_on_a_leave_that_is_not_approved(self):
        LeaveApplication.objects.filter(pk=self.chitra_leave.pk).update(status="PRINCIPAL_PENDING")
        self.assertNotIn("Hand cover over", self.page(self.hod))

    def test_the_history_is_shown_after_a_hand_over(self):
        self.transfer([NEXT_MON], self.asha)
        page = self.page(self.principal)
        self.assertIn("handed over from Ben", page)
        self.assertIn("Transferred", page)
        self.assertNotIn(f'name="workloads" value="{self.row(NEXT_MON).pk}"', page)  # no longer movable

    def test_the_approved_leave_page_no_longer_says_a_rejection_rejects_the_leave(self):
        self.assertNotIn("If anyone rejects, the leave is rejected", self.page(self.hod))


class NewColleagueTests(TransferTestCase):
    def setUp(self):
        super().setUp()
        self.new, = self.transfer([NEXT_MON], self.asha)

    def test_the_inbox_offers_accept_and_reject(self):
        self.sign_in(self.asha)
        page = self.client.get("/workload/").content.decode()
        self.assertIn(f'action="/workload/{self.new.pk}/decide/"', page)
        self.assertIn("Accept", page)

    def test_accepting_from_the_inbox(self):
        self.sign_in(self.asha)
        response = self.client.post(f"/workload/{self.new.pk}/decide/", {"decision": "accept"})
        follow = self.client.get(response["Location"])
        self.assertIn("You now cover this date", " ".join(messages_of(follow)))
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, WS.ACCEPTED)
        self.chitra_leave.refresh_from_db()
        self.assertEqual(self.chitra_leave.status, "APPROVED")

    def test_rejecting_needs_remarks_and_leaves_the_leave_alone(self):
        self.sign_in(self.asha)
        response = self.client.post(f"/workload/{self.new.pk}/decide/", {"decision": "reject", "remarks": ""})
        self.assertIn("Remarks", " ".join(messages_of(self.client.get(response["Location"]))))
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, WS.PENDING)
        response = self.client.post(f"/workload/{self.new.pk}/decide/", {"decision": "reject", "remarks": "Exams"})
        self.assertIn("turned down the hand-over", " ".join(messages_of(self.client.get(response["Location"]))))
        self.new.refresh_from_db()
        self.chitra_leave.refresh_from_db()
        self.assertEqual((self.new.status, self.chitra_leave.status), (WS.REJECTED, "APPROVED"))

    def test_someone_else_cannot_answer_it(self):
        for person in (self.ben, self.hod, self.dev):
            self.sign_in(person)
            self.assertEqual(self.client.post(f"/workload/{self.new.pk}/decide/", {"decision": "accept"}).status_code, 404)

    def test_the_dashboard_lists_it_as_cover_asked_of_me(self):
        info = dashboard._cover(self.asha)
        self.assertEqual(info["cover_total"], 1)
        self.assertEqual(info["cover"][0].pk, self.new.pk)

    def test_the_new_colleague_can_open_the_leave_read_only(self):
        self.sign_in(self.asha)
        response = self.client.get(f"/leaves/{self.chitra_leave.pk}/")
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertNotIn("Hand cover over", page)
        self.assertNotIn("Balance at submission", page)

    def test_the_old_colleague_loses_nothing_from_the_inbox_history(self):
        self.sign_in(self.ben)
        page = self.client.get("/workload/?status=").content.decode()
        self.assertIn("Transferred", page)
