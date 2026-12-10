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

## Day 11 defaults (audit trail, notifications, dashboard; change on request)
| ID | Decision | Default |
|----|----------|---------|
| D43 | The audit trail | `LeaveApprovalLog` is the audit trail for everything. Its `leave` is now optional (setup events belong to no leave), and it gains `target` (what a setup event is about) and `before` / `after` JSON (D17). Eight actions were added to the approved 27 and are documented in the model: ACADEMIC_YEAR_CREATED, ACADEMIC_YEAR_UPDATED, HOLIDAY_UPDATED, POLICY_UPDATED, STAFF_CREATED, STAFF_UPDATED, STAFF_ACTIVE_CHANGED, STAFF_PASSWORD_RESET. Everything is written through `core/audit.py` inside the same transaction as the change it records, so both stand or fall together. Every former console `audit action=` line is now a row (a test fails if anyone writes one by hand again). Passwords are never recorded, not even in part |
| D44 | Balance adjustments (applies D18) | When the administrator changes a balance total, the change is a ledger row (type ADJUST, amount always positive, days remaining before and after, the reason) as well as an audit row |
| D45 | Notifications (applies D15) | The in-app alert is written in the same transaction as the change. The email goes out only after that transaction commits. A failed email is marked FAILED on the alert and never undoes the change; a person with no email address gets the alert only (SKIPPED). Nobody is told about their own action, and switched-off accounts are skipped. Alerts name people and dates but never balances. Failed emails are not retried automatically (there is no background job yet) |
| D46 | Who is told what | The head (or the Principal for a head's own leave) when a leave reaches their stage; a colleague when asked to cover, and when that request is later closed (withdrawn, leave rejected or cancelled, day reversed, holiday added) with the reason; the applicant when a colleague answers, when the head approves, when the leave is rejected, approved, cancelled by the system, partly reversed, or touched by a new holiday |
| D47 | Dashboard | Waiting for my decision (heads and Principal), my balance for the active year, upcoming leave (not finished, not rejected or cancelled), cover asked of me (open requests only), recent alerts. The administrator sees alerts and the setup links. Each person sees only their own data |
| D48 | Where the trail can be read | The administrator reads all of it, read-only, on one page with filters by action and leave number. On a leave's page the applicant, the head and the Principal read that leave's history; a colleague who only covers does not |
| D49 | Not built | Notification preferences or digests, automatic email retries, email for setup events, and read receipts. Demo accounts have `@example.invalid` addresses, so real email needs real addresses and a mail server in `MAILERS` |

## Reports step defaults (approved by the stakeholder)
| ID | Decision | Default |
|----|----------|---------|
| D50 | Edit and delete of a submitted application (applies D13, D37) | Edit only by the applicant and only while WORKLOAD_PENDING. Changing dates regenerates the leave days and cancels every open cover request (kept as history), so the applicant arranges cover again. Delete is a soft delete, only under the D13 no-action rule; it frees the dates, is audited (LEAVE_DELETED) and hides the application everywhere. Not built yet |
| D51 | Workload transfer (applies G5) | Built as in section 8.5 of the guide. The initiator is the applicant's head of department, the Principal or the administrator. Not built yet |
| D52 | Who sees which reports | The Principal and the administrator see the whole institution, a head of department sees their own department, and a staff member sees only their own summary (the staff leave summary, nothing else). Anyone without an active profile (and who is not the administrator) is refused. One scope object decides this for every page, every CSV file and every test. For cover (workload) figures a head sees a request when the colleague or the person on leave belongs to the department |
| D53 | Report columns | Requested = every counted day; Pending = counted days of a leave still waiting; Approved = counted days of an approved leave that were not reversed; Paid = the part of the approved days that was deducted from the balance; Without pay = approved days that were leave without pay; Reversed = days taken back after approval; Rejected / cancelled = days of leaves that ended that way. So requested = pending + approved + reversed + rejected/cancelled, and approved = paid + without pay. Reversed paid days are not consumed leave. In the staff summary, Paid must equal the balance used; a row where it does not is marked Mismatch. Only counted days of live (not deleted) applications take part, and nothing is read from the totals kept on the application |
| D54 | Monthly report | Each counted day belongs to the month of its own date. Filtered by academic year (default: the active year), leave type and department; the statuses are separate columns |
| D55 | CSV files | One file per table, UTF-8 with a byte order mark so Excel reads names correctly. Free-text cells that start with =, +, -, @, a tab or a carriage return get a leading apostrophe so a spreadsheet cannot run them as a formula. Totals are left out of the file. A wrong filter gives an error, never a file that differs from what was asked for. A page shows at most 500 rows per table; the file always holds every row |
| D56 | Day-record audit events | One LEAVE_DAY_UPDATED audit row per leave affected by a holiday adjustment or a day reversal (not one per day). Not built yet |
| D57 | Calendar | The holiday list per academic year is the calendar; no month grid |
| D58 | Out of scope | A staff member changing their own password and protection against repeated wrong logins. Listed in the README |
| D59 | Database | PostgreSQL is skipped for now. The row-lock tests stay marked as needing PostgreSQL, and the README says that on SQLite the database constraints are what protect against double deductions and overlapping leave |

## Edit, delete and transfer (D50 and D51 are now built)
| ID | Decision | Default |
|----|----------|---------|
| D60 | Answering a handed-over request (needed by D51) | The new colleague accepts or rejects from the workload inbox, even though the leave is already approved. Accepting covers the date. Rejecting needs remarks and never rejects the leave: the date is left without cover, the applicant and whoever handed it over are told, and that rejected request can itself be handed on again (its own status stays REJECTED and the new request links back to it). Please confirm with the stakeholder |
| D61 | Days dropped by an edit (applies D50) | A dropped day is deleted. If cover history points at it, it is kept as a retired row (cancelled, not counted, no overlap block, outside the leave's dates) so history is never erased. `LeaveApplication.live_days()` returns only the days inside the leave's dates and is what pages, final approval and edits use. Retired rows never count in totals or reports and do not block the dates; editing the dates back reuses the same rows |
| D62 | Edit rules (applies D50) | Applicant only, only while WORKLOAD_PENDING. It re-checks everything a new application checks (active year, no overlap, no countable day); the leave's own days never count as an overlap. Cover is closed only when the days change (a date, a half day, the range) or when cover is no longer needed; a change of reason or leave type keeps it. Unticking 'cover needed' closes cover and moves the leave on to review. An edit that changes nothing is refused. Balance figures kept on the application are worked out again; the balance itself is never touched. Audited as LEAVE_UPDATED (before and after) and LEAVE_DAY_UPDATED (dates added, removed, kept, cover closed) |
| D63 | Delete rules (applies D50) | Applicant only, same no-action rule as cancel (D13). Soft delete: the status is left as it was, the application disappears from every page and report, its dates are free again, open cover requests are closed and colleagues told, audited as LEAVE_DELETED with the optional reason. Nothing touches the balance |
| D64 | Transfer rules (applies D51) | A reason is required. Several dates can go to one colleague in one request, all or none, each date only once. Today counts as 'today or later'. The old request becomes TRANSFERRED (a rejected hand-over keeps its status), the new PENDING request links back to it, and one WORKLOAD_TRANSFERRED audit row is written per date with the old and the new colleague. The new colleague, the replaced colleague and the person on leave are notified. A head cannot hand over cover on their own leave. No migration |


## Changes phase (December 2026): Drop A, accounts
| ID | Decision |
|---|---|
| D58 (changed) | Self-service password change is now in scope (changes request section 8); login throttling is still out of scope |
| D68 | Staff CSV: the password column is optional. A blank password gives the person a one-hour link by email to choose one, so the email is then required. A password given in the file is hashed like any other and is kept in the session only until the import is confirmed or 30 minutes pass |
| D69 | Staff CSV is all or nothing: every row is checked first (nothing is written), the result is shown as a table, and only a file with no problem can be imported, in one transaction through `create_staff`. The check runs again at confirm |
| D74 | Reset links use Django's token generator: valid one hour, single use (they die when the password or last login changes), nothing stored. The request page gives the same answer for every address. A link is mailed only when exactly one active account has the address; the staff form is unchanged, so duplicate addresses are possible there, and those accounts get no mail. At most 3 reset emails per address per hour. Mail is sent from a background thread outside tests so response time reveals nothing |
| T0 | `test_the_form_lists_every_colleague_who_can_take_over` fails in the original code: `eligible_assignees` lists only the applicant's department, while D19 and this test expect any department. Left as it is until the stakeholder says which is right |


## Changes phase: Drop B1, calendar and balances
| ID | Decision |
|---|---|
| D77 | The holiday calendar sits on the Holidays page above the existing list; the Add holiday form and its pages are unchanged. Dates are ticked on the grid (works without JavaScript) and one name is given for all dates being added. Adding and removing run through `create_holiday` and `delete_holiday` in one transaction, all or nothing, so G7 (adjusting pending leave) and the audit rows behave exactly as with the form. At most 62 dates at a time; dates outside the academic year cannot be ticked |
| D78 | The sidebar and dashboard link "Balances" now opens the department-wise view (`/setup/balances/overview/`). The old flat list stays at `/setup/balances/` with a link in each direction. The view shows every active staff member against every active leave type; a missing balance row shows 0 and nothing is written (G6) |
| D79 | Balance CSV: columns `employee_id, leave_type, total`; leave type by code or name; the academic year and one remark are chosen on the form (D70). Rows are checked first and shown in a table (create, change, no change, problem); only a file with no problem is applied, in one transaction through `create_balance` and `update_balance`, so the 0.5 step, the "not below used" rule, the policy switch, the audit rows and the ledger entry all still apply. A remark is required only when existing balances change. "Download all as CSV" gives a file in the same layout with the current totals (0 where none is set) to edit and upload again |


## Changes phase: Drop C, timetable, cover table, locking and transfer requests
| ID | Decision |
|---|---|
| D80 | Weekly timetable. New `Lecture` (person, weekday Monday to Saturday, start, end, subject, class, active). It repeats every week; a lab over several periods is one lecture with a longer time. No two active lectures of one person may overlap (service check) and a person has one lecture per start time (constraint). Switching a lecture off keeps it as history because cover rows point at it. Administrator screens under Timetable (list, add, edit, switch on/off), CSV import with check table and confirm (columns `employee_id, weekday, start_time, end_time, subject, class_name`; optional Replace switches off the other lectures of the people in the file), CSV download. `seed_demo` adds a weekly timetable (Saturday mornings and a three-period lab) for the demo staff only, never overwriting edits |
| D81 | Slots. A leave needs one colleague per lecture the applicant teaches on each counted date; a date with no lecture needs no cover; a person with no timetable keeps the original whole-date cover. A half day covers the lectures that start before 13:00 (morning half) or from 13:00 (afternoon half); the split is `HALF_DAY_SPLIT` in `leaves/timetable.py`. Slots are worked out from the current timetable each time they are needed, so a timetable edit while a leave is open changes what is still required |
| D82 | Who can be chosen. Only active people from the applicant's own department, never the applicant, and only when free: not on leave that date, no lecture of their own overlapping that time, and not already covering something overlapping. One colleague per lecture (database constraint). The dropdown shows a busy colleague disabled with the reason; the same check runs again on the server when the table is saved. A colleague with a lecture at that time is shown, not hidden |
| D83 | Completion rule (extends D11). The leave moves to review only when every lecture slot has exactly one live colleague and all are ACCEPTED. If the applicant has a timetable but no lecture on any leave date, there is nothing to cover and the leave goes straight to review when it is submitted or edited. Any rejection still rejects the leave. The cover table can be saved a few lectures at a time; each save is all or nothing. The old per-date form is refused for a leave that has a timetable |
| D84 | Locking. `workload.lock_message` is the one rule behind every write path: accepted cover can't be rejected, withdrawn or re-assigned; cover on an approved leave is locked; cover with a transfer request waiting is frozen. It is enforced in the services (withdraw, answer, assign, cancel, edit, delete) and proven through the pages. Documented exceptions: the Principal reversing a day (retires that day's cover and cancels a waiting transfer request), and the applicant editing the dates of a leave that is still being arranged (closes cover and tells the colleagues). A holiday added over an approved leave only flags the day and leaves cover alone (G7) |
| D85 | Transfer request. Only the colleague who accepted can ask, for today or a later date, on a leave that is being arranged, under review or approved. They name another free colleague from the applicant's department and give a reason. The row stays ACCEPTED and frozen while the request waits. The applicant's head, the Principal or the administrator decides (D67); nobody decides a request on their own leave or one they made, so the Principal decides for a head's own leave. Rejecting needs remarks. Approval re-checks everything inside the transaction, moves the cover (old row TRANSFERRED, new PENDING row linked and carrying the lecture), and the new colleague accepts. The colleague can take a pending request back; a request whose cover is closed meanwhile is cancelled by the system |
| D86 | Transfers while a leave is still open. A hand-over row (one with `transferred_from`) can now be answered while the leave is WORKLOAD_PENDING, HOD_PENDING, PRINCIPAL_PENDING or APPROVED (D60 only covered APPROVED). If a transfer is approved, or the new colleague rejects, while the leave is under review, the leave goes back to the workload stage until the lecture has an accepted colleague again, because review may only go on when all cover is accepted; review then restarts at the head. A rejected hand-over never rejects the leave |
| D87 | The direct "Hand cover over" by the head, Principal or administrator stays (D73). It keeps the lecture on the new row, refuses a colleague who is busy at that time or has a request waiting, and as an authority override still lets the service accept someone outside the department (its dropdown offers the applicant's department only) |
| D88 | Answer 4 resolves the open question of T0: cover comes from the applicant's own department only. The test that expected a Mathematics colleague in the hand-over list was changed to expect the opposite. `is_handover`'s test was updated for D86 and the audit action count is now 45 (7 added: LECTURE_CREATED, LECTURE_UPDATED, TIMETABLE_IMPORTED, WORKLOAD_TRANSFER_REQUESTED, _APPROVED, _REJECTED, _CANCELLED). Notification kinds TRANSFER_REQUESTED and TRANSFER_DECIDED were added; e-mail wording for them is part of the e-mail drop |


## Changes phase: Drop D, email notifications and email history
| ID | Decision |
|---|---|
| D89 | Who is kept informed (answer to question 10): the Principal and every **active administrator who has an email address**. They get copies of: a leave reaching the Principal stage (administrators only, the Principal is already asked), cover completed, the outcome of every leave (approved or rejected, never the person who did it), a transfer request, and a workload conflict. An administrator without an address gets none of these, so existing set-ups see no change |
| D90 | The applicant is told "your leave application was submitted" with where it now is, even though they did the action. Notifications skip the actor by default; `notify(..., tell_actor=True)` is used only for confirmations like this one |
| D91 | "Balance updated" alerts: when a balance is set up or changed by the administrator (also by CSV, one alert per person), when final approval deducts paid days, and when a reversal gives days back. Only when a balance really changed (unpaid days change nothing). The text has the new figures and goes only to the owner; this is the one exception to D45 (decision D71) |
| D92 | Important workload conflict: someone applies for leave on dates when they are covering lectures on a live leave of a colleague. The colleague on leave, the people who approve transfers there, the Principal and the administrators are told, with the dates and lectures, and asked to arrange a transfer. Checked when the application is submitted, not when it is edited |
| D93 | Email layout: subject `[VSCLMS] <title> (leave #N)`; a plain-text and an HTML version in one message; the person's name, the message, a leave block (application number and type, staff member with department and employee ID, dates and counted days, **current status** read at sending time), the lectures involved (the reader's own if they have any, at most 12), what to do next, and a link. Every kind of alert must have a next-step text (a test guards this). The address used, the subject and the number of attempts are stored on the notification, so the history stays true if an address changes later |
| D94 | Email history (`/notifications/emails/`, administrator only): every alert with its email result (sent, failed with the reason, no address, waiting), filters by result, kind, text and dates, counts, paging. "Send again" works on failed and waiting emails, one at a time or all failed at once (at most 200 per click), uses the person's current address, never resends an email that went out, and returns only to pages of this site |
