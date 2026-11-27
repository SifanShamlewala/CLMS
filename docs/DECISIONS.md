# Decisions Log

## Stakeholder rules
- No Django Admin; custom interfaces only.
- No Django forms; custom HTML forms with server-side validation.

## Approved defaults (policy-configurable)
| ID | Decision | Default |
|----|----------|---------|
| D7 | Paid/LWP order | Chronological; a day is paid only if its full fraction is covered |
| D8 | Half-days | One day_part per date; no AM/PM split across applications |
| D9 | Non-working days | Sunday only; Saturday configurable |
| D10 | Cross-year leave | Rejected; submit two applications |
| D11 | Workload completion | All active assignments accepted; any rejection rejects the leave |
| D12 | Principal own leave | Auto-approved, bypasses workload and HOD |
| D13 | "No action taken" | WORKLOAD_PENDING and all workload rows PENDING |
| D14 | Future/unutilized | LeaveDay.date strictly after today |
| D15 | Notifications | In-app plus email after commit |
| D16 | Database | SQLite now, PostgreSQL later |
| D17 | Audit | Enumerated actions with before/after JSON |
| D18 | Admin balance adjust | Administrator only, remarks required, ledger entry |
| G2 | HOD's own leave | Skips HOD stage, goes to Principal |
| G3 | Department without HOD | Submission blocked |
| G5 | Transfer initiator | HOD, Principal or administrator |
| G6 | Missing balance row | Treated as zero, all LWP |
| G7 | Holiday added later | Pending recalculated; approved flagged only |

## Schema additions approved
LeaveDay.staff, blocks_overlap, day_part, paid_deducted, holiday, reversal fields;
LeaveDay.status adds REJECTED and CANCELLED; LeaveWorkload.date;
BalanceTransaction; Notification; PolicyConfig; Decimal for fractions.

## Spec notes
- §17 numbering starting at 7 and the duplicate §18 are typos (confirmed).
- Out of scope: login rate limiting (production would add it).

## Day 7 defaults (workload cover; change on request)
| ID | Decision | Default |
|----|----------|---------|
| D19 | Who arranges and who may be asked | Only the applicant arranges cover, only while the leave is WORKLOAD_PENDING. Any active staff member except the applicant may be asked (any role, any department). Several colleagues may share a date; one colleague may take several dates in one request |
| D20 | Workload conflicts | Refused when the colleague is on a live leave of their own on that date (checked when asked and again when accepting). Applying for leave on a date you already cover only warns; it never blocks |
| D21 | Withdrawing | The applicant may withdraw a request nobody has answered. It is soft-deleted (kept). Withdrawing the last unanswered request can complete the stage |
| D22 | Rejection | Any rejection needs remarks, rejects the leave, frees its dates (`blocks_overlap` off, days REJECTED) and closes every other open request as CANCELLED (kept as history). `LeaveWorkload.Status` gains CANCELLED beside the spec's four values |
| D23 | Completion (applies D11) | Every counted date has at least one active request and every active request is ACCEPTED. Then the leave moves to `stage_after_workload` (HOD_PENDING, or PRINCIPAL_PENDING for a head under the default route) |
| D24 | Visibility | A colleague asked to cover can open that leave read-only, but never sees the balance or the paid / unpaid split. Access stays after they answer and ends if the request is withdrawn |
| D25 | Audit lines | WORKLOAD_ASSIGNED, WORKLOAD_ACCEPTED, WORKLOAD_REJECTED, LEAVE_REJECTED; withdrawal and stage completion use LEAVE_UPDATED with a `detail=` field (no new action names) |

## Day 8 defaults (HOD and Principal stages; change on request)
| ID | Decision | Default |
|----|----------|---------|
| D26 | Where reviewer remarks live | `LeaveApprovalLog` (spec model) is built on Day 8 instead of Day 11, because decisions need somewhere to keep remarks. Rows are only ever added (save, delete, update and bulk delete are refused). Day 8 writes HOD and Principal decisions; Day 11 adds the other actions and turns the `audit action=` log lines into rows. The `Action` list holds all 27 approved actions now, so Day 11 needs no migration for it |
| D27 | Who decides at the head stage | The head of the applicant's own department, never on their own leave. A head's own leave (route "Principal as HOD") is decided at that stage by the Principal. The status itself decides this, so a later policy change never strands a leave. A Principal in the same department is not reviewed by that head |
| D28 | Decision rules | Approving at the head stage needs no remarks (max 300) and moves the leave to PRINCIPAL_PENDING. Rejecting at any stage needs remarks (max 300), rejects the leave, frees its dates (days REJECTED, no longer blocking overlap) and cancels open cover requests, kept as history. Everything runs under a lock on the leave row, so two clicks or two reviewers cannot both succeed |
| D29 | Final approval is Day 9 | Until Day 9 the Principal can only reject (and approve a head's own leave at the head stage). Approving without the balance deduction would leave the books wrong, so it is refused with a clear message. The Principal's own leave still waits at PRINCIPAL_PENDING until Day 9 adds automatic approval (D12) |
| D30 | Queues | HOD queue: the department's leaves (default: waiting for the head; filter by waiting, with the Principal, approved, rejected). Principal queue: everything waiting for the Principal, which is final-stage leaves plus heads' leaves at the head stage, with a "if approved now" balance estimate (counted days allocated in date order against today's remaining balance, a day paid only if its whole fraction is covered). The estimate is recomputed under a lock at final approval (Day 9). Neither person ever sees their own leave in their queue |
| D31 | Transfer rejected after approval (for the future transfer build) | If the new colleague rejects a transferred assignment on an approved leave, the leave stays approved and the date goes back to the head as uncovered, so the head transfers it again |
| D32 | Leave with no active head after submitting | It waits and appears in the queue as soon as a head is set for the department (the queue follows the department's current head). No fallback to the Principal |

## Day 9 defaults (final approval, ledger, cancellation; change on request)
| ID | Decision | Default |
|----|----------|---------|
| D33 | Final approval | The Principal's approval is the final approval. In one transaction it locks the leave row, then the applicant's balance row, works out again which counted days the balance can pay for (in date order, against today's remaining balance, never the figure the applicant saw), marks the days APPROVED, deducts the paid days, and logs it. A day is paid only if its whole fraction is covered; leave without pay is never deducted. No balance row means every day is unpaid and no row is invented (G6). Lock order is always leave then balance |
| D34 | The balance ledger | `BalanceTransaction`: one DEDUCT row per paid day (amount always positive, with the days remaining before and after). The database allows only one DEDUCT and one RESTORE per day, so a retried or doubled request cannot take the days twice. The ledger is append-only. ADJUST is reserved for the administrator's balance adjustments (D18) |
| D35 | Principal's own leave (applies D12) | It is approved automatically, inside the same transaction as submitting it, using the same final approval: the balance is deducted, the log says PRINCIPAL_AUTO_APPROVED, and if anything fails nothing is saved. The preview says so |
| D36 | Cancelling (applies D13) | Only the applicant, only while the leave is waiting for cover and every cover request is still unanswered. The leave becomes CANCELLED, its dates are free, open cover requests are closed as CANCELLED (kept), the balance is untouched, and the reason (optional, max 300) is logged. A leave that needed no cover starts at the head stage, so by this rule the applicant cannot cancel it. Confirm this with the stakeholder |
| D37 | Edit and delete are not built yet | Cover requests belong to specific days, so editing dates needs a rule for requests that are still unanswered. Proposed default: editing retires those requests and the applicant asks again. Not built until you confirm |

## Day 10 defaults (day reversal and holiday adjustment; change on request)
| ID | Decision | Default |
|----|----------|---------|
| D38 | Who reverses | Only the Principal, with a reason (required, max 300). Not the head, not the applicant, not the administrator. Staff who want a day reversed ask the Principal. Confirm with the stakeholder |
| D39 | What reversing does | Only counted days of an APPROVED leave, in the future (D14: strictly after today, or today too when the policy flag allows it). Several days at once, all or none. Each day becomes REVERSED and frees its date. A paid day returns exactly its paid fraction to the balance with one RESTORE row in the ledger; leave without pay returns nothing. Cover requests for the day are retired (kept). The leave stays APPROVED and keeps the figures it was approved with; reversed and returned days are shown separately, never subtracted |
| D40 | The Principal's own leave | The Principal may reverse days of their own leave (it was approved by themselves anyway) |
| D41 | Holiday added later (applies G7) | Adding a holiday adjusts existing leave in the same transaction. Pending applications: the day stops counting (a whole uncounted holiday row, as a new application would have), its cover requests are closed, the paid / unpaid split and totals are worked out again from today's balance, and an application that was only missing that day's cover moves on. An application left with no counted day is cancelled. Approved days are only flagged (they point at the holiday); the balance is never changed automatically; the Principal may reverse the day. Rejected, cancelled and reversed days are not touched. Every affected application gets a HOLIDAY_ADJUSTED log row |
| D42 | Removing or moving a holiday | Removing a holiday, or moving it off a date, does not undo earlier adjustments. Moving a holiday onto a new date adjusts that date like a new holiday. Renaming adjusts nothing |
