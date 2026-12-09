import datetime
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.urls import reverse

from core.validation import DomainError
from leaves import timetable, workload
from leaves.models import LeaveApplication, LeaveWorkload, Notification
from leaves.testutils import FRI, MON, THU, TUE, WED, TimetableTestCase

Status = LeaveApplication.Status


class SlotTests(TimetableTestCase):
    def slots(self, leave):
        return [(s.date, s.lecture.subject if s.lecture else None) for s in timetable.required_slots(leave)[0]]

    def test_one_slot_per_lecture_on_each_counted_date(self):
        leave = self.apply()
        self.assertEqual(self.slots(leave), [(MON, "Physics"), (MON, "Physics Lab"), (TUE, "Optics")])
        self.assertTrue(timetable.required_slots(leave)[1])

    def test_a_week_covers_the_same_weekday_twice(self):
        leave = self.apply(end_date="2026-11-17")  # Mon 9th to Tue 17th
        subjects = [s for _, s in self.slots(leave)]
        self.assertEqual(subjects.count("Physics"), 2)  # 9th and 16th

    def test_without_a_timetable_cover_stays_per_whole_date(self):
        leave = self.apply(self.chitra)
        slots, by_lecture = timetable.required_slots(leave)
        self.assertFalse(by_lecture)
        self.assertEqual(len(slots), 5)
        self.assertTrue(all(s.lecture is None for s in slots))

    def test_switched_off_lectures_do_not_count(self):
        self.mon_lab.is_active = False
        self.mon_lab.save()
        self.assertEqual(self.slots(self.apply()), [(MON, "Physics"), (TUE, "Optics")])

    def test_holidays_and_sundays_need_no_cover(self):
        self.holiday(MON, "Founders Day")
        self.assertEqual(self.slots(self.apply()), [(TUE, "Optics")])

    def test_morning_half_day_covers_only_morning_lectures(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat(), **{f"part_{MON.isoformat()}": "HALF_AM"})
        self.assertEqual(self.slots(leave), [(MON, "Physics")])

    def test_afternoon_half_day_covers_only_afternoon_lectures(self):
        leave = self.apply(start_date=MON.isoformat(), end_date=MON.isoformat(), **{f"part_{MON.isoformat()}": "HALF_PM"})
        self.assertEqual(self.slots(leave), [(MON, "Physics Lab")])

    def test_slot_text_and_key(self):
        slot = timetable.required_slots(self.apply())[0][0]
        self.assertEqual(slot.text, "Physics (FY) 09:00 to 10:00")
        self.assertEqual(slot.key, f"{slot.day.pk}_{slot.lecture.pk}")


class AvailabilityTests(TimetableTestCase):
    def reason(self, person, index=0, leave=None):
        leave = leave or self.apply()
        slot = timetable.required_slots(leave)[0][index]
        return timetable.Availability([person], [slot.date]).reason(person, slot)

    def test_a_free_colleague(self):
        self.assertIsNone(self.reason(self.chitra))

    def test_a_colleague_with_a_lecture_at_that_time(self):
        self.assertEqual(self.reason(self.ben), "has a lecture at this time")

    def test_a_lecture_that_only_overlaps_partly_still_blocks(self):
        self.lecture(self.chitra, 0, "09:30", "10:30", "Late")
        self.assertEqual(self.reason(self.chitra), "has a lecture at this time")

    def test_a_lecture_right_after_does_not_block(self):
        self.lecture(self.chitra, 0, "10:00", "11:00", "After")
        self.assertIsNone(self.reason(self.chitra))

    def test_a_long_lab_blocks_any_lecture_inside_it(self):
        self.lecture(self.chitra, 0, "08:00", "11:00", "Long lab")
        self.assertEqual(self.reason(self.chitra), "has a lecture at this time")

    def test_a_switched_off_lecture_does_not_block(self):
        self.ben_mon.is_active = False
        self.ben_mon.save()
        self.assertIsNone(self.reason(self.ben))

    def test_a_lecture_on_another_weekday_does_not_block(self):
        self.lecture(self.chitra, 3, "09:00", "10:00", "Thu")
        self.assertIsNone(self.reason(self.chitra))

    def test_already_covering_at_the_same_time(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        other = self.apply(self.ben, start_date=MON.isoformat(), end_date=MON.isoformat())
        # Ben's own Monday lecture needs cover at 09:00 too; Chitra is taken then.
        slot = timetable.required_slots(other)[0][0]
        self.assertEqual(timetable.Availability([self.chitra], [MON]).reason(self.chitra, slot), "is already covering at this time")

    def test_covering_a_different_time_is_fine(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        self.assertIsNone(self.reason(self.chitra, index=1, leave=leave))

    def test_on_leave_that_day(self):
        self.apply(self.chitra, start_date=MON.isoformat(), end_date=MON.isoformat())
        self.assertEqual(self.reason(self.chitra), "is on leave that day")

    def test_colleagues_are_the_applicants_own_department_only(self):
        dev = self.dev = __import__("core.testutils", fromlist=["x"]).make_staff("dev", self.maths)
        ids = [p.pk for p in timetable.colleagues_of(self.asha)]
        self.assertNotIn(dev.pk, ids)
        self.assertNotIn(self.asha.pk, ids)
        self.assertIn(self.hod.pk, ids)
        self.assertIn(self.ben.pk, ids)

    def test_inactive_colleagues_are_left_out(self):
        self.ben.is_active = False
        self.ben.save()
        self.assertNotIn(self.ben.pk, [p.pk for p in timetable.colleagues_of(self.asha)])


class AssignCoverTests(TimetableTestCase):
    def test_saves_one_row_per_lecture_with_the_lecture_details(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})
        rows = list(self.rows(leave))
        self.assertEqual(len(rows), 3)
        row = rows[0]
        self.assertEqual((row.lecture, row.lecture_label, row.start_time), (self.mon_am, "Physics (FY)", datetime.time(9, 0)))
        self.assertEqual(row.status, "PENDING")
        self.assertEqual(row.slot_text, "Physics (FY) 09:00 to 10:00")

    def test_partial_saves_are_allowed_across_submits(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        self.cover(leave, {self.mon_lab: self.chitra, self.tue: self.ben})
        self.assertEqual(self.rows(leave).count(), 3)

    def test_nothing_chosen_is_an_error(self):
        leave = self.apply()
        with self.assertRaises(DomainError):
            workload.assign_cover(application=leave, data={}, actor=self.asha.user)

    def test_all_or_nothing_when_one_choice_is_bad(self):
        leave = self.apply()
        slots = timetable.required_slots(leave)[0]
        data = {f"cover_{slots[0].key}": str(self.chitra.pk), f"cover_{slots[1].key}": str(self.asha.pk)}
        with self.assertRaises(DomainError) as ctx:
            workload.assign_cover(application=leave, data=data, actor=self.asha.user)
        self.assertIn(f"cover_{slots[1].key}", ctx.exception.errors)
        self.assertEqual(self.rows(leave).count(), 0)

    def test_a_colleague_with_a_clashing_lecture_is_refused_on_the_server(self):
        leave = self.apply()
        with self.assertRaises(DomainError) as ctx:
            self.cover(leave, {self.mon_am: self.ben})
        self.assertIn("has a lecture at this time", " ".join(ctx.exception.errors.values()))
        self.assertEqual(self.rows(leave).count(), 0)

    def test_a_colleague_from_another_department_is_refused(self):
        from core.testutils import make_staff
        dev = make_staff("dev", self.maths)
        leave = self.apply()
        with self.assertRaises(DomainError):
            self.cover(leave, {self.mon_am: dev})

    def test_the_applicant_cannot_cover_themselves(self):
        leave = self.apply()
        with self.assertRaises(DomainError):
            self.cover(leave, {self.mon_am: self.asha})

    def test_an_inactive_colleague_is_refused(self):
        self.chitra.is_active = False
        self.chitra.save()
        with self.assertRaises(DomainError):
            self.cover(self.apply(), {self.mon_am: self.chitra})

    def test_a_colleague_on_leave_is_refused(self):
        self.apply(self.chitra, start_date=MON.isoformat(), end_date=MON.isoformat())
        with self.assertRaises(DomainError) as ctx:
            self.cover(self.apply(), {self.mon_am: self.chitra})
        self.assertIn("on leave", " ".join(ctx.exception.errors.values()))

    def test_a_lecture_already_covered_cannot_be_given_to_someone_else(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        with self.assertRaises(DomainError) as ctx:
            self.cover(leave, {self.mon_am: self.hod})
        self.assertIn("already has a colleague", " ".join(ctx.exception.errors.values()))

    def test_unknown_or_foreign_slot_keys_are_refused(self):
        leave = self.apply()
        for key in ("cover_999_999", "cover_x"):
            with self.assertRaises(DomainError):
                workload.assign_cover(application=leave, data={key: str(self.chitra.pk)}, actor=self.asha.user)

    def test_non_numeric_choice_is_refused(self):
        leave = self.apply()
        slot = timetable.required_slots(leave)[0][0]
        with self.assertRaises(DomainError):
            workload.assign_cover(application=leave, data={f"cover_{slot.key}": "abc"}, actor=self.asha.user)

    def test_only_the_applicant_arranges_cover(self):
        leave = self.apply()
        for person in (self.chitra, self.hod, self.principal):
            with self.assertRaises(PermissionDenied):
                self.cover(leave, {self.mon_am: self.chitra}, person=person)

    def test_only_while_waiting_for_cover(self):
        leave = self.full_cover()
        self.assertNotEqual(leave.status, Status.WORKLOAD_PENDING)
        with self.assertRaises(DomainError):
            self.cover(leave, {self.mon_am: self.chitra})

    def test_the_old_whole_date_form_is_refused_when_the_table_applies(self):
        leave = self.apply()
        with self.assertRaises(DomainError):
            self.assign(leave, self.chitra, days=[MON])

    def test_the_table_is_refused_without_a_timetable(self):
        leave = self.apply(self.chitra)
        with self.assertRaises(DomainError):
            workload.assign_cover(application=leave, data={"cover_1_0": str(self.ben.pk)}, actor=self.chitra.user)

    def test_one_audit_row_and_one_alert_per_colleague(self):
        from leaves.models import LeaveApprovalLog
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})
        self.assertEqual(LeaveApprovalLog.objects.filter(leave=leave, action="WORKLOAD_ASSIGNED").count(), 2)
        alert = Notification.objects.get(recipient=self.chitra.user, kind="COVER_REQUESTED")
        self.assertIn("Physics (FY) 09:00 to 10:00", alert.message)
        self.assertEqual(Notification.objects.filter(recipient=self.ben.user, kind="COVER_REQUESTED").count(), 1)


class CompletionRuleTests(TimetableTestCase):
    def test_stays_in_the_workload_stage_until_every_lecture_is_accepted(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra})
        self.accept_all(leave)
        self.assertEqual(leave.status, Status.WORKLOAD_PENDING)  # Tuesday's lecture has nobody
        self.assertEqual(workload.cover_summary(leave), (3, 2))

    def test_one_unanswered_lecture_keeps_the_leave_waiting(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})
        for row in self.rows(leave).exclude(lecture=self.tue):
            workload.decide_workload(workload=row, decision="accept", remarks="", actor=self.chitra.user)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Status.WORKLOAD_PENDING)
        self.assertFalse(workload.workload_complete(leave))

    def test_moves_to_the_head_when_all_lectures_are_accepted(self):
        leave = self.full_cover()
        self.assertEqual(leave.status, Status.HOD_PENDING)
        self.assertTrue(Notification.objects.filter(recipient=self.hod.user, kind="REVIEW_NEEDED").exists())

    def test_a_leave_on_days_without_lectures_goes_straight_to_review(self):
        leave = self.apply(start_date=WED.isoformat(), end_date=FRI.isoformat())
        self.assertEqual(leave.status, Status.HOD_PENDING)
        self.assertEqual(Notification.objects.filter(recipient=self.hod.user, kind="REVIEW_NEEDED").count(), 1)

    def test_all_dates_free_of_lectures_means_nothing_to_cover(self):
        leave = self.apply(start_date=WED.isoformat(), end_date=WED.isoformat())
        self.assertTrue(workload.workload_complete(leave))
        self.assertEqual(workload.cover_summary(leave), (0, 0))

    def test_no_timetable_still_needs_whole_date_cover(self):
        leave = self.apply(self.chitra)
        self.assertEqual(leave.status, Status.WORKLOAD_PENDING)
        self.assertFalse(workload.workload_complete(leave))

    def test_a_rejection_still_rejects_the_leave(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})
        row = self.rows(leave, lecture=self.tue).get()
        workload.decide_workload(workload=row, decision="reject", remarks="Away", actor=self.ben.user)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Status.REJECTED)
        self.assertEqual(self.rows(leave, status="CANCELLED").count(), 2)

    def test_withdrawing_the_last_open_request_does_not_finish_a_lecture_that_has_nobody(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        workload.remove_workload(workload=self.rows(leave).get(), actor=self.asha.user)
        self.assertEqual(self.refresh(leave).status, Status.WORKLOAD_PENDING)

    def refresh(self, leave):
        leave.refresh_from_db()
        return leave

    def test_editing_to_dates_without_lectures_moves_on(self):
        from leaves import editing
        leave = self.apply()
        result = editing.edit_application(
            application=leave, data=self.payload(start_date=WED.isoformat(), end_date=THU.isoformat()), actor=self.asha.user)
        self.assertEqual(result["leave"].status, Status.HOD_PENDING)
        self.assertTrue(result["moved_on"])


class CoverTableViewTests(TimetableTestCase):
    def detail(self, leave, person=None):
        if person:
            self.sign_in(person)
        return self.client.get(reverse("leave_detail", args=[leave.pk]))

    def test_the_applicant_sees_date_lecture_time_and_a_dropdown(self):
        leave = self.apply()
        self.sign_in(self.asha)
        page = self.detail(leave).content.decode()
        for text in ("Leave date", "Lecture time", "09:00 to 10:00", "14:00 to 17:00", "Physics Lab"):
            self.assertIn(text, page)
        slot = timetable.required_slots(leave)[0][0]
        self.assertIn(f'name="cover_{slot.key}"', page)
        self.assertIn("No lectures on", page)

    def test_a_busy_colleague_is_shown_disabled_with_a_note(self):
        leave = self.apply()
        self.sign_in(self.asha)
        page = self.detail(leave).content.decode()
        self.assertIn("Ben (has a lecture at this time)", page)
        self.assertIn("disabled", page)

    def test_other_departments_are_not_offered(self):
        from core.testutils import make_staff
        make_staff("dev", self.maths).user.__class__.objects.filter(username="dev").update(first_name="Devon")
        self.sign_in(self.asha)
        self.assertNotIn("Devon", self.detail(self.apply()).content.decode())

    def test_posting_the_table_saves_cover_and_redirects(self):
        leave = self.apply()
        self.sign_in(self.asha)
        slots = timetable.required_slots(leave)[0]
        r = self.client.post(reverse("workload_cover", args=[leave.pk]), {f"cover_{slots[0].key}": str(self.chitra.pk)})
        self.assertRedirects(r, reverse("leave_detail", args=[leave.pk]))
        self.assertEqual(self.rows(leave).count(), 1)

    def test_a_refused_choice_shows_the_error_on_its_row_and_keeps_other_choices(self):
        leave = self.apply()
        self.sign_in(self.asha)
        slots = timetable.required_slots(leave)[0]
        r = self.client.post(reverse("workload_cover", args=[leave.pk]), {
            f"cover_{slots[0].key}": str(self.ben.pk), f"cover_{slots[1].key}": str(self.chitra.pk)})
        page = r.content.decode()
        self.assertIn("Ben has a lecture at this time.", page)
        self.assertEqual(self.rows(leave).count(), 0)
        self.assertRegex(page, rf'value="{self.chitra.pk}" selected')

    def test_other_people_get_a_404_or_403_when_posting(self):
        leave = self.apply()
        slots = timetable.required_slots(leave)[0]
        data = {f"cover_{slots[0].key}": str(self.chitra.pk)}
        self.sign_in(self.chitra)  # nobody asked her yet, so she cannot even see the leave
        self.assertEqual(self.client.post(reverse("workload_cover", args=[leave.pk]), data).status_code, 404)
        self.sign_in(self.maths_hod)
        self.assertEqual(self.client.post(reverse("workload_cover", args=[leave.pk]), data).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.post(reverse("workload_cover", args=[leave.pk]), data).status_code, 302)
        self.assertEqual(self.rows(leave).count(), 0)

    def test_get_is_not_allowed_on_the_post_only_url(self):
        leave = self.apply()
        self.sign_in(self.asha)
        self.assertEqual(self.client.get(reverse("workload_cover", args=[leave.pk])).status_code, 405)

    def test_progress_is_shown_per_lecture(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        self.sign_in(self.asha)
        self.assertIn("0 of 3 lectures covered", self.detail(leave).content.decode())

    def test_a_person_without_a_timetable_still_gets_the_old_form(self):
        leave = self.apply(self.chitra)
        self.sign_in(self.chitra)
        page = self.detail(leave).content.decode()
        self.assertIn("Ask a colleague to cover", page)
        self.assertNotIn("Lecture time", page)

    def test_the_colleague_inbox_names_the_lecture(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        self.sign_in(self.chitra)
        page = self.client.get(reverse("workload_inbox")).content.decode()
        self.assertIn("Physics (FY) 09:00 to 10:00", page)
        self.assertIn("Lecture", page)

    def test_a_colleague_can_accept_through_the_view(self):
        leave = self.apply()
        self.cover(leave, {self.mon_am: self.chitra})
        row = self.rows(leave).get()
        self.sign_in(self.chitra)
        self.client.post(reverse("workload_decide", args=[row.pk]), {"decision": "accept"})
        row.refresh_from_db()
        self.assertEqual(row.status, "ACCEPTED")
