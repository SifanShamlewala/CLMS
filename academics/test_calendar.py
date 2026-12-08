"""Holiday calendar (changes request section 2)."""
import datetime
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse

from academics import calendar as cal, services
from academics.models import AcademicYear, Holiday, PolicyConfig
from academics.test_holidays import make_holiday, make_year
from core.testutils import login, make_admin, make_staff
from leaves.models import LeaveApprovalLog

D = datetime.date
LIST = "/setup/holidays/"
ACTION = "/setup/holidays/calendar/"


class HelperTests(TestCase):
    def setUp(self):
        self.year = make_year()  # 2026-06-01 .. 2027-05-31

    def test_parse_month(self):
        self.assertEqual(cal.parse_month("2026-11"), D(2026, 11, 1))
        for bad in ("", None, "2026", "2026-13", "x-y", "2026-11-05", "2026-00"):
            self.assertIsNone(cal.parse_month(bad), bad)

    def test_month_for_uses_the_asked_month_inside_the_year(self):
        self.assertEqual(cal.month_for(self.year, "2026-09", D(2026, 11, 3)), D(2026, 9, 1))

    def test_month_for_falls_back_to_today_then_to_the_first_month(self):
        self.assertEqual(cal.month_for(self.year, "2030-01", D(2026, 11, 3)), D(2026, 11, 1))
        self.assertEqual(cal.month_for(self.year, "junk", D(2026, 11, 3)), D(2026, 11, 1))
        self.assertEqual(cal.month_for(self.year, None, D(2025, 1, 1)), D(2026, 6, 1))

    def test_the_grid_starts_on_monday_and_covers_whole_weeks(self):
        grid = cal.build_month(self.year, D(2026, 11, 1), {}, {6}, D(2026, 11, 3))
        self.assertEqual(grid["weekdays"][0], "Mon")
        self.assertTrue(all(len(week) == 7 for week in grid["weeks"]))
        self.assertEqual(grid["weeks"][0][0]["date"], D(2026, 10, 26))  # 1 Nov 2026 is a Sunday
        self.assertEqual(grid["label"], "November 2026")

    def test_cells_know_month_year_off_today_and_holiday(self):
        holiday = object()
        late = make_year("late-start", D(2026, 6, 3), D(2027, 5, 31))
        grid = cal.build_month(late, D(2026, 6, 1), {D(2026, 6, 10): holiday}, {6}, D(2026, 6, 2))
        cells = {c["date"]: c for w in grid["weeks"] for c in w}
        self.assertFalse(cells[D(2026, 6, 1)]["selectable"])           # inside the month, before the year starts
        self.assertTrue(cells[D(2026, 6, 3)]["selectable"])
        self.assertTrue(cells[D(2026, 7, 5)]["selectable"] and not cells[D(2026, 7, 5)]["in_month"])
        self.year = late
        self.assertTrue(cells[D(2026, 6, 7)]["is_off"])                 # a Sunday
        self.assertFalse(cells[D(2026, 6, 8)]["is_off"])
        self.assertTrue(cells[D(2026, 6, 2)]["is_today"])
        self.assertIs(cells[D(2026, 6, 10)]["holiday"], holiday)

    def test_navigation_stops_at_the_ends_of_the_year(self):
        first = cal.build_month(self.year, D(2026, 6, 1), {}, set(), D(2026, 6, 1))
        last = cal.build_month(self.year, D(2027, 5, 1), {}, set(), D(2026, 6, 1))
        middle = cal.build_month(self.year, D(2026, 12, 1), {}, set(), D(2026, 6, 1))
        self.assertIsNone(first["prev"])
        self.assertEqual(first["next"], "2026-07")
        self.assertIsNone(last["next"])
        self.assertEqual((middle["prev"], middle["next"]), ("2026-11", "2027-01"))

    def test_the_today_shortcut_points_at_the_month_holding_today(self):
        inside = cal.build_month(self.year, D(2026, 8, 1), {}, set(), D(2026, 11, 20))
        before = cal.build_month(self.year, D(2026, 8, 1), {}, set(), D(2026, 1, 5))
        after = cal.build_month(self.year, D(2026, 8, 1), {}, set(), D(2028, 1, 5))
        self.assertEqual(inside["today_value"], "2026-11")
        self.assertIsNone(before["today_value"])   # today is outside the academic year
        self.assertIsNone(after["today_value"])

    def test_navigation_crosses_the_new_year(self):
        grid = cal.build_month(self.year, D(2027, 1, 1), {}, set(), D(2026, 6, 1))
        self.assertEqual(grid["prev"], "2026-12")


class AccessTests(TestCase):
    def setUp(self):
        self.year = make_year(active=True)

    def test_anonymous_is_sent_to_login(self):
        self.assertRedirects(self.client.post(ACTION, {}), f"/login/?next={ACTION}")

    def test_staff_head_and_principal_get_403(self):
        for role in ("STAFF", "HOD", "PRINCIPAL"):
            c = Client()
            login(c, make_staff(f"p-{role}", role=role).user)
            response = c.post(ACTION, {"action": "add", "academic_year": self.year.pk, "dates": ["2026-08-15"], "name": "X"})
            self.assertEqual(response.status_code, 403, role)
        self.assertEqual(Holiday.objects.count(), 0)

    def test_get_is_not_allowed(self):
        login(self.client, make_admin())
        self.assertEqual(self.client.get(ACTION).status_code, 405)

    def test_csrf_is_enforced(self):
        c = Client(enforce_csrf_checks=True)
        login(c, make_admin())
        self.assertEqual(c.post(ACTION, {"action": "add"}).status_code, 403)

    def test_the_services_check_the_actor_again(self):
        user = make_staff("plain").user
        data = {"academic_year": str(self.year.pk), "dates": ["2026-08-15"], "name": "X"}
        with self.assertRaises(PermissionDenied):
            services.add_holidays(data=data, actor=user)
        with self.assertRaises(PermissionDenied):
            services.remove_holidays(data=data, actor=user)


class CalendarPageTests(TestCase):
    def setUp(self):
        self.year = make_year(active=True)
        self.admin = make_admin()
        login(self.client, self.admin)

    def test_the_holiday_page_opens_with_a_calendar_and_keeps_the_list(self):
        make_holiday(self.year, D(2026, 8, 15), "Independence Day")
        page = self.client.get(f"{LIST}?year={self.year.pk}&month=2026-08").content.decode()
        self.assertIn("August 2026", page)
        self.assertIn('name="dates" value="2026-08-15"', page)
        self.assertIn("Independence Day", page)
        self.assertIn("All holidays in 2026-27", page)
        self.assertIn('href="/setup/holidays/new/?year=', page)   # the existing Add holiday button is still there

    def test_the_existing_form_still_works(self):
        response = self.client.post("/setup/holidays/new/", {"academic_year": self.year.pk, "date": "2026-08-15", "name": "Old way"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Holiday.objects.filter(name="Old way").exists())

    def test_default_month_is_today_when_inside_the_year_else_the_first(self):
        with mock.patch("academics.views.timezone.localdate", return_value=D(2026, 11, 20)):
            self.assertEqual(self.client.get(LIST).context["calendar"]["value"], "2026-11")
        with mock.patch("academics.views.timezone.localdate", return_value=D(2020, 1, 1)):
            self.assertEqual(self.client.get(LIST).context["calendar"]["value"], "2026-06")

    def test_the_today_button_shows_only_when_another_month_is_open(self):
        with mock.patch("academics.views.timezone.localdate", return_value=D(2026, 11, 20)):
            elsewhere = self.client.get(f"{LIST}?month=2026-08").content.decode()
            here = self.client.get(f"{LIST}?month=2026-11").content.decode()
        self.assertIn(f"month=2026-11\">Today</a>", elsewhere)
        self.assertNotIn(">Today</a>", here)

    def test_the_grid_shows_neighbouring_month_days_but_never_lets_them_be_ticked(self):
        page = self.client.get(f"{LIST}?month=2026-11").content.decode()
        self.assertIn('value="2026-11-30"', page)
        self.assertNotIn('value="2026-10-26"', page)    # a day of October shown on the November grid
        self.assertIn('class="vs-cal-num">26</span>', page)

    def test_a_bad_month_value_does_not_break_the_page(self):
        self.assertEqual(self.client.get(f"{LIST}?month=banana").status_code, 200)

    def test_weekly_offs_follow_the_policy(self):
        policy = PolicyConfig.get()
        policy.weekly_off_days = "5,6"
        policy.save()
        grid = self.client.get(f"{LIST}?month=2026-11").context["calendar"]
        cells = {c["date"]: c for w in grid["weeks"] for c in w}
        self.assertTrue(cells[D(2026, 11, 14)]["is_off"])    # Saturday
        self.assertFalse(cells[D(2026, 11, 13)]["is_off"])

    def test_a_removed_holiday_is_not_on_the_calendar(self):
        h = make_holiday(self.year, D(2026, 8, 15), "Gone")
        services.delete_holiday(holiday=h, actor=self.admin)
        self.assertNotContains(self.client.get(f"{LIST}?month=2026-08"), "Gone")

    def test_dates_outside_the_year_have_no_checkbox(self):
        page = self.client.get(f"{LIST}?month=2026-06").content.decode()
        self.assertIn('value="2026-06-01"', page)
        self.assertNotIn('value="2026-05-31"', page)

    def test_a_holiday_cell_links_to_the_edit_form(self):
        h = make_holiday(self.year, D(2026, 8, 15), "Independence Day")
        self.assertContains(self.client.get(f"{LIST}?month=2026-08"), f'href="/setup/holidays/{h.pk}/edit/"')

    def test_the_other_years_calendar(self):
        other = make_year("2025-26", D(2025, 6, 1), D(2026, 5, 31))
        grid = self.client.get(f"{LIST}?year={other.pk}&month=2025-09").context["calendar"]
        self.assertEqual(grid["value"], "2025-09")

    def test_without_a_year_there_is_no_calendar(self):
        AcademicYear.objects.all().delete()
        self.assertIsNone(self.client.get(LIST).context["calendar"])
        self.assertContains(self.client.get(LIST), "Add an academic year first")


class AddFromCalendarTests(TestCase):
    def setUp(self):
        self.year = make_year(active=True)
        self.admin = make_admin()
        login(self.client, self.admin)

    def add(self, dates, name="Diwali", **extra):
        data = {"action": "add", "academic_year": self.year.pk, "month": "2026-11", "dates": dates, "name": name}
        data.update(extra)
        return self.client.post(ACTION, data, follow=True)

    def messages(self, response):
        return [str(m) for m in response.context["messages"]]

    def test_several_dates_become_holidays_with_one_name(self):
        response = self.add(["2026-11-08", "2026-11-09", "2026-11-10"])
        self.assertEqual(list(Holiday.objects.order_by("date").values_list("date", "name")),
                         [(D(2026, 11, 8), "Diwali"), (D(2026, 11, 9), "Diwali"), (D(2026, 11, 10), "Diwali")])
        self.assertIn("3 holidays added.", self.messages(response))
        self.assertEqual(response.redirect_chain[-1][0], f"{LIST}?year={self.year.pk}&month=2026-11")

    def test_one_date(self):
        self.assertIn("1 holiday added.", self.messages(self.add(["2026-11-08"])))

    def test_every_date_is_audited_like_the_form_does(self):
        self.add(["2026-11-08", "2026-11-09"])
        self.assertEqual(LeaveApprovalLog.objects.filter(action="HOLIDAY_ADDED").count(), 2)
        self.assertEqual(LeaveApprovalLog.objects.filter(action="HOLIDAY_ADDED").first().action_by, self.admin)

    def test_repeated_dates_count_once(self):
        self.add(["2026-11-08", "2026-11-08"])
        self.assertEqual(Holiday.objects.count(), 1)

    def test_a_name_is_required(self):
        response = self.add(["2026-11-08"], name="  ")
        self.assertEqual(Holiday.objects.count(), 0)
        self.assertIn("Name is required.", self.messages(response))

    def test_a_name_is_limited_to_100_characters(self):
        self.add(["2026-11-08"], name="x" * 101)
        self.assertEqual(Holiday.objects.count(), 0)

    def test_no_dates(self):
        response = self.add([])
        self.assertIn("Select at least one date on the calendar.", self.messages(response))

    def test_a_bad_date(self):
        response = self.add(["2026-11-08", "nonsense"])
        self.assertEqual(Holiday.objects.count(), 0)
        self.assertTrue(any("valid date" in m for m in self.messages(response)))

    def test_a_date_outside_the_year_stops_everything(self):
        response = self.add(["2026-11-08", "2027-06-02"])
        self.assertEqual(Holiday.objects.count(), 0)
        self.assertTrue(any("must fall inside 2026-27" in m for m in self.messages(response)))

    def test_an_existing_holiday_stops_everything(self):
        make_holiday(self.year, D(2026, 11, 9), "Already")
        response = self.add(["2026-11-08", "2026-11-09"])
        self.assertEqual(Holiday.objects.count(), 1)
        self.assertEqual(LeaveApprovalLog.objects.filter(action="HOLIDAY_ADDED").count(), 0)
        self.assertTrue(any("09 Nov 2026" in m for m in self.messages(response)))

    def test_too_many_dates(self):
        days = [(D(2026, 6, 1) + datetime.timedelta(days=i)).isoformat() for i in range(services.MAX_CALENDAR_DATES + 1)]
        response = self.add(days)
        self.assertEqual(Holiday.objects.count(), 0)
        self.assertTrue(any("at most" in m for m in self.messages(response)))

    def test_a_bad_year(self):
        response = self.client.post(ACTION, {"action": "add", "academic_year": "999", "dates": ["2026-11-08"], "name": "X"}, follow=True)
        self.assertEqual(Holiday.objects.count(), 0)
        self.assertTrue(self.messages(response))

    def test_an_unknown_action(self):
        response = self.client.post(ACTION, {"action": "explode", "academic_year": self.year.pk}, follow=True)
        self.assertIn("Choose Add or Remove.", self.messages(response))

    def test_the_failure_after_two_dates_rolls_back_the_first(self):
        real = services.create_holiday
        calls = {"n": 0}

        def flaky(**kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise services.DomainError({"date": "boom"})
            return real(**kw)

        with mock.patch("academics.services.create_holiday", side_effect=flaky):
            self.add(["2026-11-08", "2026-11-09"])
        self.assertEqual(Holiday.objects.count(), 0)
        self.assertEqual(LeaveApprovalLog.objects.filter(action="HOLIDAY_ADDED").count(), 0)

    def test_leave_adjustment_still_runs_for_each_new_holiday(self):
        with mock.patch("academics.services._adjust_leave", return_value={"recalculated": 1, "flagged": 0, "cancelled": 0}) as adjust:
            response = self.add(["2026-11-08", "2026-11-09"])
        self.assertEqual(adjust.call_count, 2)
        self.assertTrue(any("2 pending application(s) recalculated" in m for m in self.messages(response)))


class RemoveFromCalendarTests(TestCase):
    def setUp(self):
        self.year = make_year(active=True)
        self.admin = make_admin()
        login(self.client, self.admin)
        self.a = make_holiday(self.year, D(2026, 11, 8), "A")
        self.b = make_holiday(self.year, D(2026, 11, 9), "B")

    def remove(self, dates):
        return self.client.post(ACTION, {"action": "remove", "academic_year": self.year.pk, "month": "2026-11", "dates": dates}, follow=True)

    def test_removes_the_ticked_holidays_softly(self):
        response = self.remove(["2026-11-08", "2026-11-09"])
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.assertTrue(self.a.is_deleted and self.b.is_deleted)
        self.assertEqual(self.a.deleted_by, self.admin)
        self.assertIn("2 holidays removed.", [str(m) for m in response.context["messages"]])
        self.assertEqual(LeaveApprovalLog.objects.filter(action="HOLIDAY_DELETED").count(), 2)

    def test_a_date_with_no_holiday_stops_everything(self):
        response = self.remove(["2026-11-08", "2026-11-12"])
        self.a.refresh_from_db()
        self.assertFalse(self.a.is_deleted)
        self.assertTrue(any("No holiday on 12 Nov 2026." in str(m) for m in response.context["messages"]))

    def test_nothing_ticked(self):
        response = self.remove([])
        self.assertIn("Select at least one date on the calendar.", [str(m) for m in response.context["messages"]])

    def test_the_removed_date_can_be_added_again(self):
        self.remove(["2026-11-08"])
        self.client.post(ACTION, {"action": "add", "academic_year": self.year.pk, "dates": ["2026-11-08"], "name": "Again"})
        self.assertTrue(Holiday.objects.filter(date=D(2026, 11, 8), name="Again", is_deleted=False).exists())

    def test_a_holiday_of_another_year_is_not_touched(self):
        other = make_year("2027-28", D(2027, 6, 1), D(2028, 5, 31))
        make_holiday(other, D(2027, 11, 8), "Other")
        self.client.post(ACTION, {"action": "remove", "academic_year": self.year.pk, "dates": ["2027-11-08"]})
        self.assertFalse(Holiday.objects.get(name="Other").is_deleted)
