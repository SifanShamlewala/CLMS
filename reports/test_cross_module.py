"""Changes request, final expectation 9: changes in leave, balances, cover, approvals and transfers show up
correctly, and the same, in the dashboards and in the reports."""
import datetime
from decimal import Decimal as D
from unittest import mock

from django.urls import reverse

from core.testutils import login
from leaves import approvals, reversal, transfer_requests as tr, workload
from leaves.models import LeaveApplication, LeaveWorkload
from leaves.testutils import MON, TimetableTestCase
from reports import analytics, scope as sc, services

Status = LeaveApplication.Status


class OneLeaveThroughEveryStageTests(TimetableTestCase):
    def setUp(self):
        super().setUp()
        for target in ("leaves.transfer.today", "leaves.reversal.today", "leaves.dashboard.today"):
            patcher = mock.patch(target, return_value=MON)
            patcher.start()
            self.addCleanup(patcher.stop)

    # ---------------------------------------------------------------- helpers
    def report(self, slug, params=None, user=None):
        scope = sc.ReportScope(user or self.admin)
        f, errors = services.parse_filters(scope, params or {}, slug)
        self.assertEqual(errors, {}, slug)
        return services.build(slug, scope, f)

    def rep_rows(self, slug, params=None, user=None, index=0):
        return self.report(slug, params, user).tables[index].rows

    def dashboard(self, user=None):
        return analytics.build(getattr(user, "user", user) or self.admin, {})

    @staticmethod
    def kpi(data, label):
        return [k for k in data["kpis"] if k["label"] == label][0]["value"]

    def balance(self, who="EMP-asha"):
        return [r for r in self.rep_rows(sc.BALANCE_STAFF) if r["employee_id"] == who and r["leave_type"] == "CL"][0]

    # ------------------------------------------------------------------ story
    def test_the_whole_life_of_a_leave(self):
        # 1. Asha applies for a week; three lectures need a colleague and nobody was asked yet.
        leave = self.apply()
        pending = self.rep_rows(sc.COVERAGE_PENDING)
        self.assertEqual([r["state"] for r in pending], ["Nobody asked yet"] * 3)
        self.assertEqual(self.rep_rows(sc.LEAVE_PENDING)[0]["id"], leave.pk)
        self.assertEqual(self.kpi(self.dashboard(), "Pending"), 1)
        self.assertEqual(self.kpi(self.dashboard(), "Cover waiting for an answer"), 0)
        kinds = [c["kind"] for c in analytics.conflicts(sc.ReportScope(self.admin), datetime.date(2026, 11, 5))]
        self.assertIn("Cover not arranged", kinds)
        self.assertEqual(self.balance()["used"], D("0"))

        # 2. She asks colleagues; they have not answered.
        self.cover(leave, {self.mon_am: self.chitra, self.mon_lab: self.chitra, self.tue: self.ben})
        self.assertEqual({r["status"] for r in self.rep_rows(sc.COVERAGE_LECTURES)}, {"Waiting for answer"})
        self.assertEqual(self.kpi(self.dashboard(), "Cover waiting for an answer"), 3)
        self.assertEqual({r["state"] for r in self.rep_rows(sc.COVERAGE_PENDING)}, {"Waiting for the colleague's answer"})
        self.assertEqual(self.rep_rows(sc.WORKLOAD_STAFF, {"staff": str(self.chitra.pk)})[0]["pending"], 2)

        # 3. Everyone accepts: nothing is missing any more and the leave waits for the head.
        self.accept_all(leave)
        self.assertEqual(self.rep_rows(sc.COVERAGE_PENDING), [])
        self.assertEqual(self.kpi(self.dashboard(), "Cover waiting for an answer"), 0)
        chitra = [r for r in self.rep_rows(sc.COVERAGE_COLLEAGUE) if r["employee_id"] == "EMP-chitra"][0]
        self.assertEqual((chitra["accepted"], chitra["lectures"], chitra["hours"]), (2, 2, D("4.0")))  # 1 h + 3 h
        self.assertEqual(self.balance()["used"], D("0"))  # nothing is deducted before the final approval
        self.assertEqual(self.kpi(self.dashboard(self.hod), "Waiting for your decision"), 1)

        # 4. Head and Principal approve: five days are deducted and show everywhere.
        approvals.decide_leave(application=leave, decision="approve", remarks="", actor=self.hod.user)
        approvals.decide_leave(application=leave, decision="approve", remarks="", actor=self.principal.user)
        self.assertEqual([r["id"] for r in self.rep_rows(sc.LEAVE_APPROVED)], [leave.pk])
        self.assertEqual(self.rep_rows(sc.LEAVE_PENDING), [])
        row = self.balance()
        self.assertEqual((row["total"], row["used"], row["remaining"]), (D("10"), D("5"), D("5")))
        staff = self.dashboard(self.asha)
        self.assertEqual((self.kpi(staff, "Leave used"), self.kpi(staff, "Leave available")), ("5", "5"))
        self.assertEqual(self.kpi(self.dashboard(), "Approved"), 1)
        physics = [r for r in self.rep_rows(sc.DEPARTMENT_LEAVE) if r["department"] == self.physics.name][0]
        self.assertEqual((physics["approved"], physics["days"]), (1, D("5")))
        trends = self.report(sc.ANALYTICS_MONTHLY).tables[0].totals
        monthly = self.report(sc.MONTHLY).tables[0].totals
        self.assertEqual((trends["approved"], monthly["approved"]), (D("5"), D("5")))
        chart = [c for c in self.dashboard()["charts"] if c["id"] == "monthly"][0]
        self.assertEqual(sum(chart["datasets"][0]["data"]), 5.0)

        # 5. Ben asks to hand his Tuesday lecture on; the request shows in the queue, the report and the dashboard.
        request = tr.request_transfer(workload_row=self.rows_for(leave, self.tue), data={"assignee": str(self.hod.pk), "reason": "Clash"}, actor=self.ben.user)
        self.assertEqual(len(self.rep_rows(sc.TRANSFER_PENDING)), 1)
        self.assertEqual(self.kpi(self.dashboard(), "Transfer requests"), 1)
        self.assertEqual(self.rep_rows(sc.TRANSFER_HISTORY)[0]["status"], "Waiting for a decision")
        self.assertEqual(len(analytics.build(self.ben.user, {})["tables"][1]["rows"]), 1)

        # 6. The head approves; the new colleague has not accepted yet, so the lecture is missing again.
        tr.decide_transfer(transfer_request=request, decision="approve", remarks="", actor=self.hod.user)
        self.assertEqual(self.rep_rows(sc.TRANSFER_PENDING), [])
        self.assertEqual(self.rep_rows(sc.TRANSFER_HISTORY)[0]["status"], "Approved")
        self.assertEqual({r["state"] for r in self.rep_rows(sc.COVERAGE_PENDING)}, {"Handed over, waiting for the new colleague"})
        self.assertEqual(self.kpi(self.dashboard(), "Cover waiting for an answer"), 1)
        statuses = sorted(r["status"] for r in self.rep_rows(sc.COVERAGE_LECTURES) if r["lecture"].startswith("Optics"))
        self.assertEqual(statuses, ["Transferred", "Waiting for answer"])
        new_row = LeaveWorkload.objects.get(transferred_from__isnull=False)
        workload.decide_workload(workload=new_row, decision="accept", remarks="", actor=self.hod.user)
        self.assertEqual(self.rep_rows(sc.COVERAGE_PENDING), [])
        self.assertEqual([r for r in self.rep_rows(sc.COVERAGE_COLLEAGUE) if r["employee_id"] == self.hod.employee_id][0]["accepted"], 1)

        # 7. The Principal reverses Friday: one paid day is given back, and every figure follows.
        friday = leave.days.get(date=datetime.date(2026, 11, 13))
        reversal.reverse_days(application=leave, data={"days": [str(friday.pk)], "remarks": "Not needed"}, actor=self.principal.user)
        row = self.balance()
        self.assertEqual((row["used"], row["remaining"]), (D("4"), D("6")))
        yearly = self.rep_rows(sc.ANALYTICS_YEARLY)[-1]
        self.assertEqual((yearly["approved"], yearly["reversed"]), (D("4"), D("1")))
        staff = self.dashboard(self.asha)
        self.assertEqual(self.kpi(staff, "Leave available"), "6")

    def rows_for(self, leave, lecture):
        return LeaveWorkload.objects.get(leave_day__leave=leave, lecture=lecture)

    def test_a_dashboard_and_its_report_never_disagree_for_any_role(self):
        leave = self.full_cover()
        approvals.decide_leave(application=leave, decision="approve", remarks="", actor=self.hod.user)
        for person in (self.admin, self.principal.user, self.hod.user, self.asha.user):
            data = analytics.build(person, {})
            scope = sc.ReportScope(person)
            f, _ = services.parse_filters(scope, {}, sc.LEAVE_ALL)
            report_rows = services.build(sc.LEAVE_ALL, scope, f).tables[0].rows
            self.assertEqual(self.kpi(data, "Leave applications" if data["variant"] != "staff" else "My applications"), len(report_rows), person)
            approved = len([r for r in report_rows if r["status"] == "Approved"])
            self.assertEqual(self.kpi(data, "Approved"), approved, person)
