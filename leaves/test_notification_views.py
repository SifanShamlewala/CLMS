from django.urls import reverse

from core.testutils import make_admin
from leaves import notifications
from leaves.models import Notification
from leaves.testutils import NotifyTestCase

Kind = Notification.Kind


class InboxCase(NotifyTestCase):
    def setUp(self):
        super().setUp()
        self.leave = self.pending_hod()  # alerts the head
        self.row = self.alerts(self.hod)[0]
        self.url = reverse("notification_list")
        self.sign_in(self.hod)


class ListTests(InboxCase):
    def test_login_is_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_it_lists_my_alerts_with_the_new_badge(self):
        page = self.client.get(self.url)
        self.assertEqual([n.pk for n in page.context["page_obj"]], [self.row.pk])
        self.assertContains(page, "A leave is waiting for your decision")
        self.assertContains(page, "New")
        self.assertEqual(page.context["unread_total"], 1)

    def test_it_never_lists_other_peoples_alerts(self):
        self.sign_in(self.asha)
        shown = list(self.client.get(self.url).context["page_obj"])
        # Asha sees only what was sent to her: the confirmation of her own application, none of the head's alerts.
        self.assertEqual([(n.recipient, n.kind) for n in shown], [(self.asha.user, Kind.LEAVE_SUBMITTED)])

    def test_the_unread_filter(self):
        read = notifications.notify([self.hod], Kind.COVER_CLOSED, "Old news", "Done")[0]
        Notification.objects.filter(pk=read.pk).update(is_read=True)
        self.assertEqual(len(self.client.get(self.url).context["page_obj"]), 2)
        unread = self.client.get(self.url + "?status=unread")
        self.assertEqual([n.pk for n in unread.context["page_obj"]], [self.row.pk])

    def test_newest_first(self):
        newer = notifications.notify([self.hod], Kind.COVER_CLOSED, "Newer", "Later")[0]
        self.assertEqual([n.pk for n in self.client.get(self.url).context["page_obj"]], [newer.pk, self.row.pk])

    def test_it_works_for_an_administrator_with_no_profile(self):
        admin = make_admin("root")
        notifications.notify([admin], Kind.COVER_CLOSED, "For admin", "Hello")
        self.client.logout()
        self.client.force_login(admin)
        self.assertContains(self.client.get(self.url), "For admin")

    def test_post_is_not_allowed_on_the_list(self):
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_long_lists_are_paged(self):
        for i in range(25):
            notifications.notify([self.hod], Kind.COVER_CLOSED, f"Alert {i}", "x")
        page = self.client.get(self.url)
        self.assertEqual(len(page.context["page_obj"]), 20)
        self.assertEqual(len(self.client.get(self.url + "?page=2").context["page_obj"]), 6)


class OpenTests(InboxCase):
    def open_url(self, row):
        return reverse("notification_open", args=[row.pk])

    def test_opening_marks_it_read_and_goes_to_the_record(self):
        response = self.client.post(self.open_url(self.row))
        self.assertRedirects(response, reverse("hod_queue"))
        self.row.refresh_from_db()
        self.assertTrue(self.row.is_read)
        self.assertIsNotNone(self.row.read_at)

    def test_opening_twice_keeps_the_first_read_time(self):
        self.client.post(self.open_url(self.row))
        self.row.refresh_from_db()
        first = self.row.read_at
        self.client.post(self.open_url(self.row))
        self.row.refresh_from_db()
        self.assertEqual(self.row.read_at, first)

    def test_an_alert_without_a_link_goes_back_to_the_list(self):
        row = notifications.notify([self.hod], Kind.COVER_CLOSED, "No link", "x")[0]
        Notification.objects.filter(pk=row.pk).update(url="")
        self.assertRedirects(self.client.post(self.open_url(row)), self.url)

    def test_an_address_outside_this_site_is_never_followed(self):
        for bad in ("https://evil.example/", "//evil.example/x", "javascript:alert(1)"):
            row = notifications.notify([self.hod], Kind.COVER_CLOSED, "Bad", "x")[0]
            Notification.objects.filter(pk=row.pk).update(url=bad)
            self.assertRedirects(self.client.post(self.open_url(row)), self.url)

    def test_someone_elses_alert_looks_like_a_missing_one(self):
        self.sign_in(self.asha)
        self.assertEqual(self.client.post(self.open_url(self.row)).status_code, 404)
        self.row.refresh_from_db()
        self.assertFalse(self.row.is_read)

    def test_a_missing_alert_is_a_404(self):
        self.assertEqual(self.client.post(reverse("notification_open", args=[99999])).status_code, 404)

    def test_get_is_not_allowed_and_login_is_required(self):
        self.assertEqual(self.client.get(self.open_url(self.row)).status_code, 405)
        self.client.logout()
        response = self.client.post(self.open_url(self.row))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])


class ReadAllTests(InboxCase):
    def test_marks_only_my_alerts(self):
        mine = notifications.notify([self.hod], Kind.COVER_CLOSED, "Second", "x")[0]
        theirs = notifications.notify([self.asha], Kind.COVER_CLOSED, "Hers", "x")[0]
        response = self.client.post(reverse("notification_read_all"))
        self.assertRedirects(response, self.url)
        for row in (self.row, mine):
            row.refresh_from_db()
            self.assertTrue(row.is_read)
        theirs.refresh_from_db()
        self.assertFalse(theirs.is_read)

    def test_get_is_not_allowed_and_login_is_required(self):
        self.assertEqual(self.client.get(reverse("notification_read_all")).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post(reverse("notification_read_all")).status_code, 302)

    def test_the_button_only_shows_when_something_is_unread(self):
        self.assertContains(self.client.get(self.url), "Mark all as read")
        self.client.post(reverse("notification_read_all"))
        self.assertNotContains(self.client.get(self.url), "Mark all as read")


class NavigationBadgeTests(InboxCase):
    def test_the_count_shows_beside_the_link_on_every_page(self):
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, reverse("notification_list"))
        self.assertEqual(page.context["unread_notifications"], 1)

    def test_it_goes_away_when_everything_is_read(self):
        self.client.post(reverse("notification_read_all"))
        self.assertEqual(self.client.get(reverse("dashboard")).context["unread_notifications"], 0)

    def test_each_person_sees_only_their_own_count(self):
        self.sign_in(self.asha)
        self.assertEqual(self.client.get(reverse("dashboard")).context["unread_notifications"], 1)   # her own confirmation only

    def test_the_login_page_works_without_a_user(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("login")).status_code, 200)
