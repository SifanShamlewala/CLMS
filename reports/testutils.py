"""A small college with leaves in every state, so each report figure can be counted by hand.

Year 2026-27 (active), Casual Leave (CL) with 10 days for Asha and Dev, no balance for Ben and Chitra.
'Today' is Tuesday 10 November 2026 (only the reversal rule looks at it).

Counted days (all dates are weekdays, no holidays):

* Asha, CL: Mon 9 to Fri 13 Nov approved (5 paid), then Fri 13 reversed (1 paid day returned).
  Result: requested 5, approved 4, paid 4, reversed 1. Balance used 4 of 10.
* Asha, EL: half day Mon 16 Nov, waiting for the head. No EL balance, so it is provisionally unpaid.
  Result: requested 0.5, pending 0.5.
* Ben, CL: Mon 16 and Tue 17 Nov approved with no balance, so 2 days without pay.
  Result: requested 2, approved 2, lwp 2, paid 0.
* Chitra, CL: Mon 23 and Tue 24 Nov, still arranging cover. Result: requested 2, pending 2.
* Dev (Mathematics), CL: Mon 30 Nov and Tue 1 Dec, rejected by the head, and Mon 7 Dec, cancelled by Dev.
  Result: requested 3, declined 3.

Cover for Chitra's leave: Ben was asked for both dates, accepted the 23rd, and the request for the
24th was withdrawn. The 23rd was then handed on to Asha (Ben's row TRANSFERRED, Asha's row PENDING
and linked to it), so the transfer history has something to show.
"""
import datetime
from decimal import Decimal as D

from core.testutils import make_staff
from leaves import approvals, cancellation, workload
from leaves.models import LeaveWorkload
from leaves.testutils import NEXT_MON, NEXT_TUE, FRI, ReversalTestCase

NOV_23 = datetime.date(2026, 11, 23)
NOV_24 = datetime.date(2026, 11, 24)
NOV_30 = datetime.date(2026, 11, 30)
DEC_1 = datetime.date(2026, 12, 1)


class ReportTestCase(ReversalTestCase):
    def setUp(self):
        super().setUp()  # Asha's approved Monday to Friday leave
        self.reverse([FRI])
        # Ben and Chitra (Physics) come from the workload base class; Dev works in Mathematics.
        self.dev = make_staff("dev", self.maths)
        self.dev.user.first_name = "Dev"
        self.dev.user.save()
        self.give(self.dev, "10")

        self.asha_el = self.apply(
            self.asha, requires_workload="", leave_type=str(self.el.pk),
            start_date=NEXT_MON.isoformat(), end_date=NEXT_MON.isoformat(),
            **{f"part_{NEXT_MON.isoformat()}": "HALF_AM"},
        )
        self.ben_leave = self.approved(
            self.ben, start_date=NEXT_MON.isoformat(), end_date=NEXT_TUE.isoformat()
        )
        self.chitra_leave = self.apply(
            self.chitra, start_date=NOV_23.isoformat(), end_date=NOV_24.isoformat()
        )
        self.dev_leave = self.pending_hod(
            self.dev, start_date=NOV_30.isoformat(), end_date=DEC_1.isoformat()
        )
        approvals.decide_leave(
            application=self.dev_leave, decision="reject", remarks="Exams that week", actor=self.maths_hod.user
        )
        self.dev_cancelled = self.apply(self.dev, start_date="2026-12-07", end_date="2026-12-07")
        cancellation.cancel_leave(application=self.dev_cancelled, remarks="Plans changed", actor=self.dev.user)

        # Cover: Ben for both dates; he accepts the 23rd; the 24th is withdrawn; the 23rd moves to Asha.
        self.assign(self.chitra_leave, self.ben)
        first, second = self.rows(self.chitra_leave)
        workload.decide_workload(workload=first, decision="accept", remarks="", actor=self.ben.user)
        workload.remove_workload(workload=second, actor=self.chitra.user)
        LeaveWorkload.objects.filter(pk=first.pk).update(status=LeaveWorkload.Status.TRANSFERRED)
        self.handed_on = LeaveWorkload.objects.create(
            leave_day=first.leave_day, assigned_staff=self.asha, date=first.date,
            status=LeaveWorkload.Status.PENDING, transferred_from=first, assigned_by=self.chitra.user,
        )
        self.ben_first, self.ben_second = first, second

    # -- helpers --------------------------------------------------------------
    def build(self, slug, person=None, params=None, user=None):
        """Build a report as ``person`` (a profile, default the Principal) or as a bare ``user``."""
        from reports import services
        from reports.scope import ReportScope
        scope = ReportScope(user or (person or self.principal).user)
        filters, errors = services.parse_filters(scope, params or {}, slug)
        return services.build(slug, scope, filters), errors

    @staticmethod
    def pick(table, **match):
        rows = [r for r in table.rows if all(r[k] == v for k, v in match.items())]
        assert len(rows) == 1, (match, rows)
        return rows[0]

    def figures(self, row, *keys):
        return {key: row[key] for key in keys}
