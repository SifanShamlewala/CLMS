from decimal import Decimal as D

from django.urls import reverse

from leaves import workload
from leaves.models import LeaveApplication, LeaveDay, StaffLeaveBalance
from leaves.testutils import FRI, MON, THU, TUE, WED, ReversalTestCase

Status = LeaveApplication.Status


class ReversalViewCase(ReversalTestCase):
    def setUp(self):
        super().setUp()
        self.detail = reverse("leave_detail", args=[self.leave.pk])
        self.url = reverse("leave_reverse", args=[self.leave.pk])

    def ids(self, *dates):
        return [str(self.day(d).pk) for d in dates]

    def flashed(self, response):
        return [str(m) for m in response.wsgi_request._messages]


class PanelTests(ReversalViewCase):
    def test_the_principal_sees_the_future_days_to_choose_from(self):
        self.sign_in(self.principal)
        page = self.client.get(self.detail)
        self.assertContains(page, "Reverse days")
        self.assertEqual([d.date for d in page.context["reversal"]["days"]], [WED, THU, FRI])
        self.assertContains(page, "paid, 1 returned")

    def test_nobody_else_sees_the_form(self):
        for person in (self.asha, self.hod):
            self.sign_in(person)
            page = self.client.get(self.detail)
            self.assertIsNone(page.context["reversal"])
            self.assertNotContains(page, "Reverse selected days")

    def test_no_form_for_a_leave_that_is_not_approved(self):
        pending = self.pending_hod(self.ben)
        self.sign_in(self.principal)
        self.assertIsNone(self.client.get(reverse("leave_detail", args=[pending.pk])).context["reversal"])

    def test_a_leave_with_nothing_left_to_reverse_says_so(self):
        self.move_today(FRI)
        self.sign_in(self.principal)
        page = self.client.get(self.detail)
        self.assertContains(page, "No day of this leave can be reversed now")
        self.assertNotContains(page, "Reverse selected days")

    def test_an_unpaid_day_is_labelled(self):
        self.give(self.ben, "3")
        leave = self.approved(self.ben)
        self.sign_in(self.principal)
        page = self.client.get(reverse("leave_detail", args=[leave.pk]))
        self.assertContains(page, "without pay")


class PostTests(ReversalViewCase):
    def setUp(self):
        super().setUp()
        self.sign_in(self.principal)

    def test_reversing_redirects_with_a_message_and_restores_the_balance(self):
        response = self.client.post(self.url, {"days": self.ids(WED, THU), "remarks": "Plans changed"})
        self.assertRedirects(response, self.detail)
        self.assertEqual(self.flashed(response)[0], "Reversed 2 days. 2 days returned to the balance.")
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).remaining, D("7"))

    def test_a_single_day_message(self):
        response = self.client.post(self.url, {"days": self.ids(WED), "remarks": "x"})
        self.assertEqual(self.flashed(response)[0], "Reversed 1 day. 1 day returned to the balance.")

    def test_an_unpaid_day_message(self):
        self.give(self.ben, "3")
        leave = self.approved(self.ben)
        ids = [str(leave.days.get(date=FRI).pk)]
        response = self.client.post(reverse("leave_reverse", args=[leave.pk]), {"days": ids, "remarks": "x"})
        self.assertIn("Nothing needed to be returned", self.flashed(response)[0])

    def test_errors_come_back_on_the_page_with_the_choices_kept(self):
        response = self.client.post(self.url, {"days": self.ids(WED), "remarks": ""})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Reason is required.")
        self.assertEqual(self.day(WED).status, LeaveDay.Status.APPROVED)

    def test_no_day_chosen(self):
        response = self.client.post(self.url, {"remarks": "x"})
        self.assertContains(response, "Choose at least one day to reverse.")

    def test_a_day_that_cannot_be_reversed_is_explained(self):
        response = self.client.post(self.url, {"days": self.ids(TUE), "remarks": "x"})
        self.assertContains(response, "can&#x27;t be reversed")
        self.assertEqual(self.day(TUE).status, LeaveDay.Status.APPROVED)

    def test_a_second_attempt_changes_nothing(self):
        self.client.post(self.url, {"days": self.ids(WED), "remarks": "x"})
        response = self.client.post(self.url, {"days": self.ids(WED), "remarks": "x"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).remaining, D("6"))

    def test_get_is_not_allowed_and_login_is_required(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.logout()
        response = self.client.post(self.url, {})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])


class PermissionTests(ReversalViewCase):
    def test_only_the_principal_may_post(self):
        data = {"days": self.ids(WED), "remarks": "x"}
        for person, code in ((self.asha, 403), (self.hod, 403), (self.maths_hod, 404), (self.ben, 404)):
            self.sign_in(person)
            self.assertEqual(self.client.post(self.url, data).status_code, code, person)
        self.assertEqual(self.day(WED).status, LeaveDay.Status.APPROVED)

    def test_a_covering_colleague_cannot_reverse_either(self):
        leave = self.apply(self.ben, start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assign(leave, self.chitra)
        workload.decide_workload(workload=self.rows(leave).get(), decision="accept", remarks="", actor=self.chitra.user)
        self.decide(leave, self.hod, "approve")
        self.decide(leave, self.principal, "approve")
        self.sign_in(self.chitra)
        data = {"days": [str(leave.days.get().pk)], "remarks": "x"}
        self.assertEqual(self.client.post(reverse("leave_reverse", args=[leave.pk]), data).status_code, 403)


class AfterReversalPageTests(ReversalViewCase):
    def setUp(self):
        super().setUp()
        self.sign_in(self.principal)
        self.client.post(self.url, {"days": self.ids(WED, THU), "remarks": "Plans changed"})

    def test_the_summary_shows_the_reversed_figures_separately(self):
        for person in (self.asha, self.hod, self.principal):
            self.sign_in(person)
            page = self.client.get(self.detail)
            totals = page.context["totals"]
            self.assertEqual((totals["counted"], totals["paid"], totals["reversed"], totals["restored"]),
                             (D("5"), D("5"), D("2"), D("2")))
            self.assertContains(page, "Returned to balance")

    def test_the_day_rows_show_the_reason(self):
        self.sign_in(self.asha)
        page = self.client.get(self.detail)
        self.assertContains(page, "Reversed")
        self.assertContains(page, "Plans changed")

    def test_the_history_records_the_reversal(self):
        self.sign_in(self.asha)
        self.assertContains(self.client.get(self.detail), "Leave Partially Reversed")

    def test_the_covering_colleague_sees_neither_the_reason_nor_the_figures(self):
        leave = self.apply(self.ben, start_date=FRI.isoformat(), end_date=FRI.isoformat())
        self.assign(leave, self.chitra)
        workload.decide_workload(workload=self.rows(leave).get(), decision="accept", remarks="", actor=self.chitra.user)
        self.decide(leave, self.hod, "approve")
        self.decide(leave, self.principal, "approve")
        self.sign_in(self.principal)
        self.client.post(reverse("leave_reverse", args=[leave.pk]), {"days": [str(leave.days.get().pk)], "remarks": "Private reason"})
        self.sign_in(self.chitra)
        page = self.client.get(reverse("leave_detail", args=[leave.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Private reason")
        self.assertNotContains(page, "Returned to balance")

    def test_the_balance_page_shows_the_restored_days(self):
        self.sign_in(self.asha)
        self.assertEqual(self.client.get(reverse("leave_mine")).status_code, 200)
        self.assertEqual(StaffLeaveBalance.objects.get(staff=self.asha).remaining, D("7"))
