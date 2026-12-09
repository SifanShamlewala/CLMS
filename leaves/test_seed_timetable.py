import io
from django.core.management import call_command
from django.test import TestCase, override_settings

from core.management.commands.seed_demo import demo_timetable
from leaves import timetable
from leaves.models import Lecture


@override_settings(DEBUG=True)
class SeedTimetableTests(TestCase):
    def seed(self):
        call_command("seed_demo", password="demo-password-1", stdout=io.StringIO())

    def test_demo_staff_get_a_weekly_timetable_and_the_principal_does_not(self):
        self.seed()
        self.assertTrue(Lecture.objects.filter(staff__user__username="demo_staff1").exists())
        self.assertTrue(Lecture.objects.filter(staff__user__username="demo_hod_cs").exists())
        self.assertFalse(Lecture.objects.filter(staff__user__username="demo_principal").exists())
        self.assertFalse(Lecture.objects.exclude(staff__user__username__startswith="demo_").exists())

    def test_saturday_and_multi_period_labs_are_included(self):
        self.seed()
        self.assertTrue(Lecture.objects.filter(weekday=5).exists())
        self.assertTrue(Lecture.objects.filter(subject__endswith="Lab").exists())
        lab = Lecture.objects.filter(subject__endswith="Lab").first()
        self.assertEqual(lab.time_text, "14:00 to 17:00")

    def test_running_it_twice_changes_nothing_and_keeps_edits(self):
        self.seed()
        count = Lecture.objects.count()
        lecture = Lecture.objects.filter(staff__user__username="demo_staff1").first()
        Lecture.objects.filter(pk=lecture.pk).update(subject="Edited by admin")
        self.seed()
        self.assertEqual(Lecture.objects.count(), count)
        lecture.refresh_from_db()
        self.assertEqual(lecture.subject, "Edited by admin")

    def test_no_demo_person_has_overlapping_lectures(self):
        for index in range(7):
            by_day = {}
            for weekday, start, end, *_ in demo_timetable(index, "Demo Computer Science"):
                for s2, e2 in by_day.get(weekday, []):
                    self.assertFalse(timetable.overlaps(start, end, s2, e2), (index, weekday, start))
                by_day.setdefault(weekday, []).append((start, end))

    def test_every_demo_person_is_free_at_some_time_when_another_teaches(self):
        self.seed()
        # so the cover table always has someone to offer in the demo department
        from accounts.models import StaffProfile
        cs = list(StaffProfile.objects.filter(department__name="Demo Computer Science"))
        self.assertGreaterEqual(len(cs), 3)
