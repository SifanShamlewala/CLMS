"""Every figure below was counted by hand from the story in ``reports/testutils.py``."""
import datetime
from decimal import Decimal as D

from django.db.models import Sum

from academics.models import AcademicYear
from leaves.models import BalanceTransaction, LeaveApplication, LeaveDay, StaffLeaveBalance
from reports import scope as sc
from reports.testutils import NOV_23, NOV_30, DEC_1, ReportTestCase

MEASURES = ("requested", "pending", "approved", "paid", "lwp", "reversed", "declined")


def D_(*values):
    return tuple(D(v) for v in values)


class StaffSummaryTests(ReportTestCase):
    def summary(self, **kw):
        result, errors = self.build(sc.STAFF_SUMMARY, **kw)
        self.assertEqual(errors, {})
        return result.tables[0]

    def test_asha_casual_leave_after_a_reversal(self):
        row = self.pick(self.summary(), employee_id="EMP-asha", leave_type="CL")
        self.assertEqual(self.figures(row, *MEASURES), dict(zip(MEASURES, D_(5, 0, 4, 4, 0, 1, 0))))
        self.assertEqual((row["total"], row["used"], row["remaining"]), D_(10, 4, 6))
        self.assertEqual(row["check"], "OK")

    def test_half_day_counts_as_a_half(self):
        row = self.pick(self.summary(), employee_id="EMP-asha", leave_type="EL")
        self.assertEqual(self.figures(row, *MEASURES), dict(zip(MEASURES, D_("0.5", "0.5", 0, 0, 0, 0, 0))))

    def test_no_balance_row_means_everything_is_without_pay(self):
        row = self.pick(self.summary(), employee_id="EMP-ben")
        self.assertEqual(self.figures(row, *MEASURES), dict(zip(MEASURES, D_(2, 0, 2, 0, 2, 0, 0))))
        self.assertEqual((row["total"], row["used"], row["check"]), (D(0), D(0), "OK"))

    def test_pending_and_rejected_leave(self):
        table = self.summary()
        chitra = self.pick(table, employee_id="EMP-chitra")
        dev = self.pick(table, employee_id="EMP-dev")
        self.assertEqual(self.figures(chitra, *MEASURES), dict(zip(MEASURES, D_(2, 2, 0, 0, 0, 0, 0))))
        self.assertEqual(self.figures(dev, *MEASURES), dict(zip(MEASURES, D_(3, 0, 0, 0, 0, 0, 3))))
        self.assertEqual((dev["total"], dev["used"], dev["remaining"]), D_(10, 0, 10))

    def test_totals_row(self):
        totals = self.summary().totals
        self.assertEqual({k: totals[k] for k in MEASURES}, dict(zip(MEASURES, D_("12.5", "2.5", 6, 4, 2, 1, 3))))

    def test_people_with_a_balance_but_no_leave_still_appear(self):
        self.give(self.chitra, "3")
        row = self.pick(self.summary(), employee_id="EMP-chitra", leave_type="CL")
        self.assertEqual((row["total"], row["remaining"], row["requested"]), D_(3, 3, 2))
        self.give(self.ben, "4", leave_type=self.el)
        row = self.pick(self.summary(), employee_id="EMP-ben", leave_type="EL")
        self.assertEqual((row["total"], row["requested"], row["check"]), (D(4), D(0), "OK"))

    def test_the_days_must_equal_the_balance_used_and_a_difference_is_shown(self):
        StaffLeaveBalance.objects.filter(staff=self.asha, leave_type=self.cl).update(used=D("9"))
        row = self.pick(self.summary(), employee_id="EMP-asha", leave_type="CL")
        self.assertEqual(row["check"], "Mismatch")

    def test_paid_days_reconcile_with_the_balance_and_the_ledger(self):
        for balance in StaffLeaveBalance.objects.all():
            days = LeaveDay.objects.filter(
                staff=balance.staff, leave__leave_type=balance.leave_type, leave__academic_year=balance.academic_year,
                status=LeaveDay.Status.APPROVED,
            ).aggregate(t=Sum("paid_deducted"))["t"] or D(0)
            ledger = BalanceTransaction.objects.filter(balance=balance)
            net = sum((t.amount if t.type == "DEDUCT" else -t.amount for t in ledger if t.type != "ADJUST"), D(0))
            self.assertEqual(days, balance.used)
            self.assertEqual(net, balance.used)

    def test_figures_ignore_the_snapshots_kept_on_the_application(self):
        LeaveApplication.objects.update(total_days_paid=D("99"), total_days_lwp=D("99"), total_days_counted=D("99"))
        row = self.pick(self.summary(), employee_id="EMP-asha", leave_type="CL")
        self.assertEqual((row["paid"], row["requested"]), D_(4, 5))

    def test_head_sees_only_own_department(self):
        names = {r["employee_id"] for r in self.summary(person=self.hod).rows}
        self.assertEqual(names, {"EMP-asha", "EMP-ben", "EMP-chitra"})
        self.assertEqual({r["employee_id"] for r in self.summary(person=self.maths_hod).rows}, {"EMP-dev"})

    def test_staff_member_sees_only_own_rows_and_totals(self):
        table = self.summary(person=self.asha)
        self.assertEqual({r["employee_id"] for r in table.rows}, {"EMP-asha"})
        self.assertEqual(table.totals["requested"], D("5.5"))

    def test_leave_type_and_department_filters(self):
        result, errors = self.build(sc.STAFF_SUMMARY, params={"leave_type": str(self.el.pk)})
        self.assertEqual({r["employee_id"] for r in result.tables[0].rows}, {"EMP-asha"})
        result, errors = self.build(sc.STAFF_SUMMARY, params={"department": str(self.maths.pk)})
        self.assertEqual({r["employee_id"] for r in result.tables[0].rows}, {"EMP-dev"})

    def test_another_academic_year_is_empty(self):
        other = AcademicYear.objects.create(
            name="2027-28", start_date=datetime.date(2027, 6, 1), end_date=datetime.date(2028, 5, 31)
        )
        result, errors = self.build(sc.STAFF_SUMMARY, params={"year": str(other.pk)})
        self.assertEqual((errors, result.tables[0].rows), ({}, []))

    def test_a_wrong_filter_is_reported_and_replaced_by_the_default(self):
        result, errors = self.build(sc.STAFF_SUMMARY, params={"year": "999", "leave_type": "abc"})
        self.assertEqual(set(errors), {"year", "leave_type"})
        self.assertEqual(len(result.tables[0].rows), 5)

    def test_a_head_cannot_widen_the_scope_with_a_department_filter(self):
        result, errors = self.build(sc.STAFF_SUMMARY, person=self.hod, params={"department": str(self.maths.pk)})
        self.assertIn("department", errors)
        self.assertEqual({r["employee_id"] for r in result.tables[0].rows}, {"EMP-asha", "EMP-ben", "EMP-chitra"})

    def test_soft_deleted_applications_are_not_counted(self):
        LeaveApplication.objects.filter(pk=self.chitra_leave.pk).update(is_deleted=True)
        table = self.summary()
        self.assertFalse([r for r in table.rows if r["employee_id"] == "EMP-chitra"])
        self.assertEqual(table.totals["requested"], D("10.5"))

    def test_with_no_active_year_the_newest_year_is_used(self):
        AcademicYear.objects.update(is_active=False)
        result, errors = self.build(sc.STAFF_SUMMARY)
        self.assertEqual(errors, {})
        self.assertTrue(result.tables[0].rows)


class InvariantTests(ReportTestCase):
    def test_columns_add_up_in_every_row_of_every_day_report(self):
        for slug in (sc.STAFF_SUMMARY, sc.DEPARTMENT_USAGE, sc.MONTHLY):
            for row in self.build(slug)[0].tables[0].rows:
                self.assertEqual(
                    row["requested"], row["pending"] + row["approved"] + row["reversed"] + row["declined"], (slug, row)
                )
                self.assertEqual(row["approved"], row["paid"] + row["lwp"], (slug, row))

    def test_the_three_reports_agree_on_the_totals(self):
        totals = [self.build(slug)[0].tables[0].totals for slug in (sc.STAFF_SUMMARY, sc.DEPARTMENT_USAGE, sc.MONTHLY)]
        for key in MEASURES:
            self.assertEqual(len({t[key] for t in totals}), 1, key)

    def test_requested_equals_a_direct_count_of_counted_days(self):
        direct = LeaveDay.objects.filter(is_counted=True).aggregate(t=Sum("fraction"))["t"]
        self.assertEqual(self.build(sc.MONTHLY)[0].tables[0].totals["requested"], direct)

    def test_sundays_and_holidays_are_never_counted(self):
        # Friday 13 to Monday 16 November would add a Saturday and a Sunday-free week; add a holiday too.
        day = LeaveDay.objects.get(leave=self.ben_leave, date=self.ben_leave.start_date)
        LeaveDay.objects.filter(pk=day.pk).update(is_counted=False, is_holiday=True)
        self.assertEqual(self.build(sc.STAFF_SUMMARY)[0].tables[0].totals["requested"], D("11.5"))


class DepartmentUsageTests(ReportTestCase):
    def table(self, **kw):
        return self.build(sc.DEPARTMENT_USAGE, **kw)[0].tables[0]

    def test_physics(self):
        row = self.pick(self.table(), department="Physics")
        self.assertEqual(self.figures(row, *MEASURES), dict(zip(MEASURES, D_("9.5", "2.5", 6, 4, 2, 1, 0))))
        self.assertEqual(row["pending_applications"], 2)  # Asha's half day and Chitra's leave

    def test_mathematics(self):
        row = self.pick(self.table(), department="Mathematics")
        self.assertEqual(self.figures(row, *MEASURES), dict(zip(MEASURES, D_(3, 0, 0, 0, 0, 0, 3))))
        self.assertEqual(row["pending_applications"], 0)

    def test_a_department_with_no_leave_still_has_a_row(self):
        row = self.pick(self.table(), department="Administration")
        self.assertEqual((row["requested"], row["pending_applications"]), (D(0), 0))

    def test_head_sees_a_single_row(self):
        self.assertEqual([r["department"] for r in self.table(person=self.hod).rows], ["Physics"])

    def test_waiting_applications_are_counted_once_each(self):
        self.assertEqual(self.table().totals["pending_applications"], 2)


class MonthlyTests(ReportTestCase):
    def test_days_land_in_the_month_of_their_own_date(self):
        table = self.build(sc.MONTHLY)[0].tables[0]
        november = self.pick(table, month=datetime.date(2026, 11, 1))
        december = self.pick(table, month=datetime.date(2026, 12, 1))
        self.assertEqual(self.figures(november, *MEASURES), dict(zip(MEASURES, D_("10.5", "2.5", 6, 4, 2, 1, 1))))
        self.assertEqual(self.figures(december, *MEASURES), dict(zip(MEASURES, D_(2, 0, 0, 0, 0, 0, 2))))
        self.assertEqual([r["month"] for r in table.rows], sorted(r["month"] for r in table.rows))

    def test_department_scope_and_filter(self):
        table = self.build(sc.MONTHLY, person=self.maths_hod)[0].tables[0]
        self.assertEqual([r["requested"] for r in table.rows], [D(1), D(2)])
        table = self.build(sc.MONTHLY, params={"leave_type": str(self.el.pk)})[0].tables[0]
        self.assertEqual([(r["requested"], r["pending"]) for r in table.rows], [D_("0.5", "0.5")])


class LwpTests(ReportTestCase):
    def test_default_is_approved_days_without_pay(self):
        result, errors = self.build(sc.LWP)
        summary, days = result.tables
        self.assertEqual([(r["employee_id"], r["days"], r["day_count"]) for r in summary.rows], [("EMP-ben", D(2), 2)])
        self.assertEqual([(r["date"], r["fraction"], r["status"], r["leave"]) for r in days.rows], [
            (self.ben_leave.start_date, D(1), "Approved", self.ben_leave.pk),
            (self.ben_leave.end_date, D(1), "Approved", self.ben_leave.pk),
        ])

    def test_pending_days_are_provisional_and_listed_on_request(self):
        result, errors = self.build(sc.LWP, params={"status": "PENDING"})
        summary, days = result.tables
        self.assertEqual({r["employee_id"]: r["days"] for r in summary.rows}, {"EMP-asha": D("0.5"), "EMP-chitra": D(2)})
        half = [r for r in days.rows if r["employee_id"] == "EMP-asha"][0]
        self.assertEqual((half["fraction"], half["part"], half["leave_type"]), (D("0.5"), "Morning half", "EL"))
        self.assertTrue(result.notes)

    def test_reversed_paid_days_are_not_without_pay(self):
        result, errors = self.build(sc.LWP, params={"status": "REVERSED"})
        self.assertEqual(result.tables[0].rows, [])

    def test_all_statuses_together(self):
        result, errors = self.build(sc.LWP, params={"status": ""})
        self.assertEqual(result.tables[0].totals["days"], D("4.5"))

    def test_rejected_days_never_appear(self):
        result, errors = self.build(sc.LWP, params={"status": ""})
        self.assertNotIn("EMP-dev", {r["employee_id"] for r in result.tables[0].rows})

    def test_a_status_that_is_not_offered_is_refused(self):
        result, errors = self.build(sc.LWP, params={"status": "REJECTED"})
        self.assertIn("status", errors)
        self.assertEqual(result.tables[0].totals["days"], D(2))  # back to the default

    def test_head_of_another_department_sees_nothing(self):
        result, errors = self.build(sc.LWP, person=self.maths_hod, params={"status": ""})
        self.assertEqual(result.tables[1].rows, [])


class WorkloadTests(ReportTestCase):
    def tables(self, **kw):
        result, errors = self.build(sc.WORKLOAD, **kw)
        self.assertEqual(errors, {}, errors)
        return result.tables

    COUNTS = ("requests", "pending", "accepted", "rejected", "transferred", "cancelled", "withdrawn", "received")

    def test_summary_by_colleague(self):
        summary = self.tables()[0]
        ben = self.pick(summary, employee_id="EMP-ben")
        asha = self.pick(summary, employee_id="EMP-asha")
        self.assertEqual(self.figures(ben, *self.COUNTS), dict(zip(self.COUNTS, (2, 0, 0, 0, 1, 0, 1, 0))))
        self.assertEqual(self.figures(asha, *self.COUNTS), dict(zip(self.COUNTS, (1, 1, 0, 0, 0, 0, 0, 1))))
        self.assertEqual(summary.totals["requests"], 3)

    def test_detail_keeps_the_transfer_history_both_ways(self):
        detail = self.tables()[1]
        self.assertEqual(len(detail.rows), 3)
        old = self.pick(detail, employee_id="EMP-ben", date=NOV_23)
        new = self.pick(detail, employee_id="EMP-asha")
        withdrawn = self.pick(detail, employee_id="EMP-ben", date=datetime.date(2026, 11, 24))
        self.assertEqual((old["status"], old["transferred_to"], old["transferred_from"]), ("Transferred", "Asha", ""))
        self.assertEqual((new["status"], new["transferred_from"], new["transferred_to"]), ("Waiting for answer", "Ben", ""))
        self.assertEqual(withdrawn["status"], "Withdrawn")
        self.assertEqual((old["applicant"], old["leave"]), ("Chitra", self.chitra_leave.pk))
        self.assertEqual([r["date"] for r in detail.rows], sorted(r["date"] for r in detail.rows))

    def test_status_filter_includes_withdrawn(self):
        detail = self.tables(params={"status": "WITHDRAWN"})[1]
        self.assertEqual([r["status"] for r in detail.rows], ["Withdrawn"])
        detail = self.tables(params={"status": "PENDING"})[1]
        self.assertEqual([r["employee_id"] for r in detail.rows], ["EMP-asha"])  # the withdrawn row is not "waiting"
        detail = self.tables(params={"status": "TRANSFERRED"})[1]
        self.assertEqual([r["employee_id"] for r in detail.rows], ["EMP-ben"])

    def test_date_range_filter(self):
        detail = self.tables(params={"date_from": "2026-11-24", "date_to": "2026-11-30"})[1]
        self.assertEqual([r["date"] for r in detail.rows], [datetime.date(2026, 11, 24)])

    def test_a_backwards_date_range_is_refused(self):
        result, errors = self.build(sc.WORKLOAD, params={"date_from": "2026-12-01", "date_to": "2026-11-01"})
        self.assertIn("date_to", errors)
        self.assertEqual(len(result.tables[1].rows), 3)

    def test_a_bad_date_is_reported(self):
        result, errors = self.build(sc.WORKLOAD, params={"date_from": "tomorrow"})
        self.assertIn("date_from", errors)

    def test_leave_type_filter(self):
        self.assertEqual(self.tables(params={"leave_type": str(self.el.pk)})[1].rows, [])

    def test_department_filter_matches_colleague_or_applicant(self):
        self.assertEqual(len(self.tables(params={"department": str(self.physics.pk)})[1].rows), 3)
        self.assertEqual(self.tables(params={"department": str(self.maths.pk)})[1].rows, [])

    def test_maths_head_sees_nothing_from_physics(self):
        summary, detail = self.tables(person=self.maths_hod)
        self.assertEqual((summary.rows, detail.rows), ([], []))

    def test_rejected_cover_shows_as_rejected_and_the_others_as_cancelled(self):
        from leaves import workload
        leave = self.apply(self.chitra, start_date="2026-12-07", end_date="2026-12-08")
        self.assign(leave, self.ben)
        first = self.rows(leave)[0]
        workload.decide_workload(workload=first, decision="reject", remarks="Away", actor=self.ben.user)
        summary = self.tables()[0]
        ben = self.pick(summary, employee_id="EMP-ben")
        self.assertEqual((ben["rejected"], ben["cancelled"]), (1, 1))

    def test_soft_deleted_applications_leave_the_report(self):
        LeaveApplication.objects.filter(pk=self.chitra_leave.pk).update(is_deleted=True)
        summary, detail = self.tables()
        self.assertEqual((summary.rows, detail.rows), ([], []))
