# VSCLMS: Project Tracker

**Plan:** original 13-day plan (dates ignored by choice)  |  **Tests:** 968 expected (after Day 11)
Legend: `[x]` done and tested, `[~]` partly done, `[ ]` not started, `(cut)` drop first if time runs out.

---

## 1. Day plan

| Day | Goal | Status |
|---|---|---|
| 1 | Foundation: project, custom login, rule tests | DONE |
| 2 | Master models, constraints, migrations, model tests | DONE |
| 3 | `core` helpers, permissions; Designation, Department, Leave type screens | DONE |
| 4 | Academic Year, Holiday and Staff (User + StaffProfile, HOD) screens | DONE |
| 5 | Balance model + screen, Policy screen, `seed_demo`, LeaveApplication/LeaveDay models, day engine + tests | DONE (code issued; user to install and verify) |
| 6 | Apply Leave page with day preview, overlap check, My Leaves and detail | DONE (code issued; user to install and verify) |
| 7 | Workload model, assignment per date, inbox, accept/reject, conflict checks | DONE (code issued; user to install, migrate and verify) |
| 8 | HOD queue, Principal queue, status transitions | DONE (code issued; user to install, migrate and verify) |
| 9 | Atomic final approval, deduction, cancellation (also: Principal's own leave auto-approved; Principal's Approve button) | DONE (code issued; user to install, migrate and verify) |
| 10 | Day reversal, holiday adjustment | DONE (code issued; user to install and verify; no migration) |
| 11 | Audit log, notifications, dashboard | DONE (code issued; user to install, migrate and verify) |
| 12 | Reports, CSV, full test run, README, `requirements.txt`, demo script | NEXT |
| 13 | Buffer, final check, handover | |

**Day 11 note:** built with seven default decisions (D43 to D49 in `docs/DECISIONS.md`): `LeaveApprovalLog` is now the audit trail for everything (leave optional, `target`, before/after JSON, 8 extra actions) written through `core/audit.py` in the same transaction as each change; all 31 former console audit lines are now rows; notifications are in-app inside the transaction and email after commit, with failures recorded and never undoing a change; a role-based dashboard; an administrator-only audit page. One migration to apply: `leaves/migrations/0005_audit_and_notifications.py` (shipped). Settings gained `DEFAULT_FROM_EMAIL` and `SITE_URL` (your existing `MAILERS` console mailer is used for email). Two bugs found by the new tests were fixed: the audit and history pages crashed on an entry with no person.

**Day 10 note:** built with five default decisions (D38 to D42 in `docs/DECISIONS.md`): only the Principal reverses days (with a reason), only future counted days of an approved leave (D14, with the policy flag for today), a paid day returns exactly its paid fraction with a RESTORE ledger row and leave without pay returns nothing; adding a holiday later recalculates pending applications (day stops counting, cover closed, totals redone, may move on, cancelled if no working day is left) and only flags approved days (balance never changed automatically). **No migration this day.** Please confirm D38 (who may reverse) with the stakeholder.

**Day 9 note:** built with five default decisions (D33 to D37 in `docs/DECISIONS.md`): the Principal's approval is the final approval (recompute from today's balance, deduct paid days once, one ledger row per paid day, never LWP); the Principal's own leave is approved automatically inside the submit transaction; the applicant may cancel only while nobody has acted (D13); **edit and delete are not built** (they need your answer on D37). One migration to apply: `leaves/migrations/0004_balancetransaction.py` (shipped). Five older tests changed because the Principal can now approve and the Principal's own leave is approved on submit.

**Day 8 note:** built with seven default decisions (D26 to D32 in `docs/DECISIONS.md`): the approval log table is built now (it holds reviewer remarks; append-only); the department's head decides at HOD_PENDING, never on their own leave, and the Principal does so for a head's own leave under the "Principal as HOD" route; rejecting needs remarks and frees the dates; the Principal can only **reject** until Day 9 (approving without the balance deduction is refused); each queue shows only what that person may act on; the Principal queue and detail page show an estimate of the balance effect. One migration to apply: `leaves/migrations/0003_leaveapprovallog.py` (shipped). You also confirmed the transfer default (D31).

**Day 7 note:** built with seven default decisions (D19 to D25 in `docs/DECISIONS.md`): only the applicant arranges cover; any active colleague except the applicant may be asked; a colleague on their own leave that date is refused (when asked and again when accepting); the applicant may withdraw an unanswered request; any rejection needs remarks, rejects the leave and cancels the other open requests (kept as history); completion = every counted date has at least one active request and all are ACCEPTED; a covering colleague can open the leave read-only but never sees balances. One migration to apply: `leaves/migrations/0002_leaveworkload.py` (shipped; run `python manage.py migrate`).

**Day 6 note:** built with ten default decisions (year rule, one row per date incl. non-counted days, two-step server-rendered preview, per-date half-day dropdown, workload box ticked by default, starting status by role, snapshots, detail visibility, administrator without profile cannot apply, pending applications not reserved). Full code issued on request; the user confirmed by asking to generate.

**Day 5 note:** the user attempted nothing from the starter first; full verified code was issued on request. Parts: day engine (pure Python), models + constraints, balance screens, policy screen, `seed_demo`.

**Cut order if time runs out (cut from the top):** email sending, workload transfer, admin balance
adjustment (D18), extra reports, day reversal, styling polish.
**Never cut:** LeaveDay engine, workflow transitions, transactional final approval, audit log, and their tests.

---

## 2. Phase checklist

### Phase 1: Foundation: DONE
- [x] Django 5.2 project, six apps, `uv`, no Admin; custom login/logout/dashboard; rule-guard test
- [x] Git, `.gitignore`, `docs/DECISIONS.md`
- [ ] `README.md`, `requirements.txt` (user will write at the end: Day 12)

### Phase 2: Setup/admin: DONE
- [x] Models + constraints + migrations (AcademicYear, Department, Designation, StaffProfile, LeaveType, Holiday, PolicyConfig) + 22 tests
- [x] `core` helpers: validation, lookup (`parse_object`), permissions, context processor, template filter, test utils
- [x] Screens: Designations, Leave types, Departments
- [x] **Academic Years:** create (starts inactive), edit (no overlap, holidays must stay inside), activate (switches the old year off in one transaction)
- [x] **Holidays:** calendar per year, add, edit, soft-delete, date must lie in the year, date free again after removal
- [x] **Staff:** create User + StaffProfile atomically, edit, activate/deactivate (login and profile together), reset password, filters + pagination, role rules (one Principal, one head per department, head belongs to department), cannot deactivate self
- [x] Template partials: field (with date/password types), select, pagination, toggle button, status badge
- [x] **Balances:** StaffLeaveBalance model; list (year, department, type, search, pagination), create, edit. Steps of 0.5 up to 366; `used` is never set by setup; changing a total needs a remark and cannot go below `used`; switched off by `PolicyConfig.admin_adjust_enabled`
- [x] **Policy screen:** weekly offs (Sunday locked on), cross-year, reversal-includes-today, Principal bypass, HOD route, admin adjustments. Changes affect new applications only
- [x] **`seed_demo`:** DEBUG only, idempotent, demo-labelled, reuses an existing year, never overwrites an administrator's totals, password prompted and hashed
- [x] Template partials: checkbox added (unticked box = missing key)

### Phase 3: Day engine
- [x] LeaveApplication, LeaveDay models with all approved additions and 14 database constraints
- [x] Day engine `leaves/day_engine.py`: one row per date; Sunday always off; policy weekly offs; holidays flagged; half days; chronological full-fraction paid/LWP allocation; missing balance = 0; 27 pure tests
- [x] Overlap backstop: partial unique `(staff, date)` where `blocks_overlap` (database level)
- [x] Preview service `leaves/applications.py` (`build_preview`): loads active year, holidays, policy weekly offs, balance (missing row = 0); runs the engine; warnings; writes nothing
- [x] Submit service (`submit_application`): re-prepares inside `atomic()` under a lock on the applicant's profile row, creates the application and one LeaveDay per date with `bulk_create`, snapshots, audit lines `LEAVE_CREATED` / `LEAVE_DAY_CREATED`; database constraint is the concurrency backstop
- [x] Overlap check with a friendly message naming the dates and the clashing application; rejected/cancelled days free the date
- [x] Rules: dates inside the active year (cross-year refused), no countable day refused, applicant always from the login, blockers (no active year, no active Principal, no head for staff, Principal bypass off)
- [x] Starting status by role/workload/policy (`leaves/workflow.py`): staff WORKLOAD_PENDING or HOD_PENDING; HOD per policy route; Principal PRINCIPAL_PENDING (auto-approval arrives Day 9)
- [x] Apply Leave page (two steps: form, then preview with per-date half-day choice), My leaves (own only, balances table, filters, pagination, totals from LeaveDay rows), leave detail (visibility rules, 404 for others)
- [x] Access rule `can_view_application`; nav links for people with a profile
- [x] Cancel while nothing has been acted on (Day 9, D36)
- [ ] Edit / delete while WORKLOAD_PENDING (not built; waits for the answer on D37)

### Phase 4: Workload
- [x] LeaveWorkload model (status PENDING/ACCEPTED/REJECTED/TRANSFERRED + CANCELLED, remarks, `date`, `assigned_by`, `transferred_from`, soft delete); partial unique `(leave_day, assigned_staff)` for active rows; index `(assigned_staff, date, status)`; migration 0002
- [x] Assignment per date (`assign_workload`): applicant only, WORKLOAD_PENDING only, all-or-nothing, no self-assignment, no duplicates, inactive colleague refused, colleague's own leave on that date refused, row lock on the leave, `IntegrityError` mapped to a friendly message
- [x] Withdraw an unanswered request (`remove_workload`, soft delete); withdrawing the last unanswered one can finish the stage
- [x] Workload inbox `/workload/` (default: waiting for me; filter by status; paginated); accept (remarks optional) / reject (remarks required) in one transaction under a lock on the leave
- [x] Rejection rejects the leave (D11): days REJECTED and free, other open requests CANCELLED and kept; completion rule moves the leave to HOD_PENDING / PRINCIPAL_PENDING per `stage_after_workload`
- [x] Leave detail: workload panel (per-date assignments, ask-a-colleague form, withdraw); covering colleagues may open it read-only, without balances or paid/unpaid split (`can_see_balance_details`)
- [x] Preview warning when the applicant is covering a colleague on the requested dates (warns, never blocks)
- [x] Nav link and dashboard link to the inbox
- [ ] (cut) Transfer (G5): model fields exist (`transferred_from`, TRANSFERRED), no screen or service

### Phase 5: Approval workflow
- [x] `LeaveApprovalLog` model + migration 0003 (moved forward from Day 11): append-only (single save, no delete, bulk update/delete refused), full approved action list
- [x] HOD queue `/hod/` (department-scoped, default waiting, status filter, paginated, own leave and Principal applicants excluded); HOD's own leave route (G2) honoured: the Principal decides at the head stage under "Principal as HOD"; no-HOD block (G3) was Day 6
- [x] HOD approve (to PRINCIPAL_PENDING, remarks optional) and reject (remarks required, leave REJECTED, days freed, cover cancelled), both logged with remarks
- [x] Principal queue `/principal/` with "if approved now" balance estimate (`final_effect`); reject at the final stage; Principal's own leave excluded
- [x] One decision endpoint `/leaves/<pk>/decide/` (POST) used by both queues and the detail page; decision panel and review history on the detail page (history hidden from colleagues who only cover)
- [x] Every valid and invalid transition tested; applicant never decides own leave; wrong department 404/403; double decisions refused
- [x] Principal APPROVE with the balance deduction (Day 9, `leaves/final_approval.py`)
- [x] Principal's own leave auto-approved (D12) (Day 9, same transaction as submitting)

### Phase 6: Balance and reversal
- [x] BalanceTransaction ledger (migration 0004): append-only; unique DEDUCT and RESTORE per day; positive amount; DEDUCT/RESTORE need a day
- [x] Atomic final approval (`finalize_approval`): lock leave then balance, recompute from today's balance, deduct paid days once, ledger row per paid day, LWP never deducted, days APPROVED, snapshots (`total_days_paid/lwp`, `balance_after`) set, log row; rolls back as a whole on any failure
- [x] Cancellation under the no-action rule (D13): `leaves/cancellation.py`, button on the leave page, dates freed, cover closed, logged
- [x] Day reversal (`leaves/reversal.py`): Principal only, reason required, future counted days of an approved leave, all-or-none, paid fraction restored once (RESTORE ledger row, one per day by constraint), LWP never restored, date freed, cover retired, log row; reversed and returned figures shown separately on the leave page
- [x] Holiday adjustment (`leaves/holiday_adjustment.py`, hooked into `create_holiday` and `update_holiday` in one transaction): pending applications recalculated (day becomes a holiday row, cover closed, totals redone, may move on, cancelled when no working day is left); approved days only flagged, balance untouched; HOLIDAY_ADJUSTED log rows; the screen says what was adjusted
- [x] Retry and double-click safety tests (second approval refused, database refuses a second deduction, rollback then retry works, two leaves competing for one balance)

### Phase 7: Notifications, audit, reports
- [x] LeaveApprovalLog as the audit trail (append-only): `leave` optional, `target`, `before`/`after` JSON, 35 actions; `core/audit.py` writes rows in the same transaction; all 31 console audit lines converted; guard test against hand-written lines; passwords never recorded; admin balance adjustment also a ledger ADJUST row
- [x] Notification model (migration 0005); in-app inbox `/notifications/` (list, unread filter, open, mark all read, unread badge in the navigation); email after commit with SENT / FAILED / SKIPPED recorded; events for review needed, cover requested/answered/closed, head approval, rejection, approval, cancellation by the system, day reversal, holiday adjustment
- [x] Dashboard (decisions waiting, balance, upcoming leave, cover asked of me, recent alerts) and an administrator-only read-only audit page `/audit/` with filters; history of a leave shown to people who may see its balance details
- [ ] Reports + CSV; totals reconcile to LeaveDay

---

## 3. Test log

| Milestone | Tests |
|---|---|
| Day 1 | 10 |
| Day 2 | 32 |
| Day 3 | 118 |
| Day 4 | 230 (112 new: lookup 4, academic years, holidays, staff) |
| Day 5 | 342 expected (112 new: engine 27, model constraints 25, balances 30, policy 17, seed 13; sandbox total 320 without your 22 Day 2 model tests) |
| Day 6 | 465 expected (123 new: preview 42, submit 21, apply views 28, pages 23, workflow and access 9; sandbox total 443) |
| Day 7 | 578 expected (113 new: model constraints 8, assign and withdraw 33, accept and reject 28, views, visibility and preview warning 44; sandbox total 578 with all your tests) |
| Day 8 | 677 expected (99 new: approval log 9, decisions 32, queues and preview 22, views and detail page 36; sandbox total 677 with all your tests) |
| Day 9 | 753 expected (77 new: ledger 10, final approval 22, Principal's own leave 11, cancellation 18, new views 16; minus 1 old test replaced and 5 old tests rewritten; sandbox total 753 with all your tests) |
| Day 10 | 838 expected (85 new: reversal service 32, reversal screens 20, holiday adjustment 33; sandbox total 838 with all your tests) |
| Day 11 | **968** expected (130 new: audit trail 33, notifications 37, inbox screens 22, dashboard 23, audit page 15; ten old tests adjusted for the wider trail; sandbox total 968 with all your tests) |

---

## 4. Acceptance criteria (spec §16)

| Criterion | Status |
|---|---|
| Installs and runs from scratch using README and pinned requirements | [~] `uv.lock` pinned; README and `requirements.txt` pending |
| All roles and authorization boundaries work server-side | [x] administrator, applicant-only assignment, assignee-only answers, department-scoped head decisions, Principal-only final stage, nobody decides their own leave (all server-side, tested) |
| Every leave date has exactly one LeaveDay | [x] one row per date saved by the submit service, plus the database constraint; tested |
| Past and future leave follow the same workflow (Principal exception) | [~] same path for any date inside the active year; Principal auto-approval on Day 9 |
| Insufficient balance produces LWP, not a block | [x] preview and submit never block on balance; tested with 0, 0.5, partial and missing balances |
| Paid balance deducted exactly once; LWP never deducted | [x] one DEDUCT row per paid day (database unique), LWP never deducted (database check), restored once on reversal; tested incl. retries |
| Holiday adjustment, cancellation, reversal, transfer preserve history | [~] cancellation, reversal, holiday adjustment done (history kept in the approval log, ledger, soft deletes and cancelled rows); transfer not built |
| Overlap and workload conflicts safe under concurrent requests | [~] overlap: Python check + per-person row lock + database constraint (tested by beating the check); workload: duplicate protected by a partial unique constraint, answers and assignments serialised by a lock on the leave row (PostgreSQL only; SQLite relies on the constraint), clash with a colleague's own leave checked when asking and when accepting |
| All required notifications and audit events generated | [x] every audit event is a database row written with its change; notifications generated for each handover (D46); emails after commit; failures recorded; tested incl. rollback |
| All required reports derive from LeaveDay and reconcile | [ ] |
| Automated tests cover rules, permissions, transitions, concurrency-sensitive operations | [~] ongoing |

---

## 5. Traceability (spec → code → tests), done items

| Spec | Implemented in | Proved by |
|---|---|---|
| §4 Only one Principal | `staff_only_one_principal` constraint + service rule | `accounts/test_models.py`, `accounts/test_staff.py` |
| §9 AcademicYear: one active, start<end | model constraints; `activate_academic_year` | `academics/test_models.py`, `academics/test_years.py` |
| §9 Holiday unique per date+year, soft delete | `holiday_unique_active_date`; `delete_holiday` | `academics/test_models.py`, `academics/test_holidays.py` |
| §9 Department/HOD: HOD role and department must match | `_check_role_rules`, `_sync_department_head` | `accounts/test_staff.py` |
| §9 StaffProfile one-to-one User, role, active | `create_staff` (atomic), `set_staff_active` | `accounts/test_staff.py` |
| §7 Permissions enforced server-side | `core/permissions.py`, decorators, service checks | `core/tests.py` and every `test_*` permission matrix |
| §8.3 Paid/LWP flow: counted days only, full-fraction rule, chronological, never blocks | `leaves/day_engine.py` (`allocate_leave`) | `leaves/test_day_engine.py` |
| §4 No sandwich rule: Sundays and holidays not counted; Saturday only if the calendar says | `plan_days`, `PolicyConfig.weekly_off_days` | `test_day_engine.py`, `academics/test_policy.py` |
| §9 StaffLeaveBalance: unique per person/type/year, used >= 0 and <= total | model constraints, `leaves/services.py` | `leaves/test_models.py`, `leaves/test_balances.py` |
| §9 LeaveDay: one per date, half/full fractions, counted implies working, LWP never deducted | model constraints | `leaves/test_models.py` |
| §10 `(staff, date)` index and overlap protection (approved denormalised staff field) | `leaveday_no_overlap`, index on `(staff, date)` | `leaves/test_models.py` |
| §10 Decimal not Float for half days | `DecimalField(2,1)`, Decimal everywhere | `test_day_engine.py` |
| §11 Seeded data for local testing only, never presented as real | `seed_demo` | `core/test_seed_demo.py` |
| §8.1 Steps 1 to 2: validate year, range, type, overlap; create application and one LeaveDay per date; classify each date | `leaves/applications.py` | `leaves/test_preview.py`, `leaves/test_submit.py` |
| §8.2 Starting status and transition targets | `leaves/workflow.py` | `leaves/test_workflow_access.py`, `test_submit.py` |
| §8.3 Paid/LWP never blocks an application; missing balance treated as zero (G6) | `_prepare` | `test_preview.py` |
| §4 Rejected and soft-deleted applications do not block overlap | `blocks_overlap` rows, `_ensure_no_overlap` | `test_preview.py`, `test_submit.py` |
| §7 Apply: staff, HOD, Principal with an eligible profile; administrator only with a profile | `role_required`, `require_role` | `test_apply_views.py`, `test_submit.py` |
| §12 Apply Leave page with day-by-day preview; My Leaves / Detail (status, LeaveDay table, paid/LWP split) | `leaves/application_views.py`, templates | `test_apply_views.py`, `test_leave_pages.py` |
| §13 LEAVE_CREATED, LEAVE_DAY_CREATED (logged; database audit rows on Day 11) | submit service | covered by service tests (log lines not asserted) |
| §8.1 Steps 3 to 4: per-date assignment, no self-assignment or duplicates, any rejection rejects the leave, advance only when the completion rule holds | `leaves/workload.py` (`assign_workload`, `decide_workload`, `workload_complete`) | `test_workload_assign.py`, `test_workload_decide.py` |
| §8.2 WORKLOAD_PENDING to HOD_PENDING / REJECTED | `_advance_if_complete`, `_reject` | `test_workload_decide.py` |
| §7 Act on assigned workload (only the person asked; administrator only if also an assignee) | `decide_workload`, `workload_decide` view | `test_workload_decide.py` (guards), `test_workload_views.py` |
| §9 LeaveWorkload; active-assignment uniqueness separate from transfer history (§10) | `workload_one_active_per_person_day` | `test_workload_model.py` |
| §10 `(assigned_staff, date)` index via denormalised `LeaveWorkload.date` | model index | `test_workload_model.py` |
| §12 Workload Inbox (assignments by date; accept/reject with remarks) | `leaves/workload_views.py`, `workload_inbox.html` | `test_workload_views.py` |
| §13 WORKLOAD_ASSIGNED, WORKLOAD_ACCEPTED, WORKLOAD_REJECTED (logged; database rows Day 11) | `leaves/workload.py` | covered by service tests (log lines not asserted) |
| §11 No Admin / no Django forms (stakeholder rule) | settings, custom views | `config/test_rules.py` |
| §6 A Authentication & Staff | `accounts/views.py`, `services.py` | `accounts/tests.py`, `test_login_extras.py`, `test_staff.py` |
| §6 B Academic configuration | `accounts/`, `academics/` services and views | `test_setup.py`, `test_years.py` |
| §6 C Holiday calendar (add/remove part) | `academics/` holiday services | `academics/test_holidays.py` |
| §10 Handle IntegrityError for concurrent writes | services catch it outside `atomic()` | mocked-race tests |

---

## 6. Risks and open items

| Risk | Mitigation |
|---|---|
| Stakeholder expects every spec feature | Agree phase-1 scope; list cut items as phase 2 |
| Retyping code introduces typos | Use the zips; compare with PyCharm "Compare with..." |
| Concurrency cannot be proven on SQLite | Write the locking code; mark PostgreSQL-only tests; say so in the demo |
| Demo data mistaken for real records | `seed_demo` labels everything as demo and refuses when `DEBUG` is false |
| No "change my own password" page for staff | Administrator resets passwords for now; add a page if time allows |
| No forced password change on first login | Documented gap; admin shares the password securely |
| Login has no brute-force protection | Documented as out of scope for this build |
| Year-date edits after applications exist | Still allowed only if no holiday falls outside; blocking edits that would orphan leave days is not built |
| Who may reverse a day is a default (Principal only) | D38; confirm with the stakeholder; a request-a-reversal flow for staff is not built |
| Removing a holiday does not turn leave days back into working days | D42; confirm with the stakeholder |
| An application whose only working day became a holiday is cancelled automatically | D41; the applicant sees the reason in the review history |
| `temp_user` and test accounts left in the database | Delete before the demo |
| Policy changes do not touch leave days that already exist | Shown on the policy page; documented behaviour |
| Failed emails are not retried | D45/D49; the failure shows on the alert row; add a retry job later if a mail server is used |
| Demo accounts use `@example.invalid` addresses | Real email needs real addresses and an SMTP entry in `MAILERS`; set `VSCLMS_SITE_URL` for correct links |
| A leave that needed no cover cannot be cancelled by the applicant | D13 read strictly (it starts at the head stage); confirm with the stakeholder |
| Edit and delete of a submitted application are not built | Waits for the answer on D37 (what happens to unanswered cover requests when dates change) |
| Approval recomputes paid and unpaid days, so the figures can differ from the preview | Intended (spec 8.3); the Principal sees the estimate and the final message states what was deducted |
| The balance lock only bites on PostgreSQL | The database's unique constraint per paid day is the guard on SQLite; say so in the demo |
| A department with no active head after a leave was submitted | The leave waits and shows up once a head is set (D32) |
| The "if approved now" estimate can differ from what the applicant saw | Shown with a warning; Day 9 recomputes under a lock at approval |
| Leave across two academic years is refused (policy flag saved but unused) | Page text says "not available yet"; revisit if the stakeholder needs it |
| The per-person lock only bites on PostgreSQL; on SQLite the database constraint is the guard | Both tested; say so in the demo |
| Two pending applications each estimate against the full balance | By design (spec 8.3); final approval recalculates under a lock on Day 9 |
| `leaves` migrations: 0001 was generated by the user; 0002 (workload) is shipped | Run `python manage.py migrate`; commit the file. If `makemigrations --check` ever reports changes, regenerate rather than edit |
| A rejected workload cancels other open requests instead of deleting them | Intended (history kept); the inbox shows them as Cancelled |
| Colleagues are told about cover requests in the app and by email | Done on Day 11 (D46); the inbox is still the place to answer |
| The workload rule locks only bite on PostgreSQL | Partial unique constraint is the SQLite guard; say so in the demo |
| Anyone active may be asked to cover (any department, any role incl. Principal) | Default D19; tighten to same department if the stakeholder asks |
| Applying on a date you already cover only warns | D20; the approval stage (Day 8/9) is where a hard rule could be added |
| `verify_files.py` is not in the uploaded zip and was not updated | Re-create it from the Day 7 file list if you still use it |

---

## 7. Changelog

- **Day 11:** audit trail as database rows (`core/audit.py`, model extended, migration 0005); `Notification` model and delivery after commit (`leaves/notifications.py`); inbox pages and unread badge; role-based dashboard (`leaves/dashboard.py`); administrator audit page; history on the leave page; admin balance adjustment as an ADJUST ledger row (968 expected; 26 deliberate rule breaks each fail tests).
- **Day 10:** day reversal (`leaves/reversal.py`) with ledger restore; holiday adjustment (`leaves/holiday_adjustment.py`) hooked into the holiday screens; reverse form and reversed/returned figures on the leave page; holiday flag on approved days; shared `advance_if_complete` name in `workload.py`; no migration (838 expected; 26 deliberate rule breaks each fail tests).
- **Day 9:** BalanceTransaction ledger + migration 0004; `finalize_approval` (recompute, deduct once, ledger, snapshots, log); Principal's Approve button; Principal's own leave auto-approved on submit; cancellation under D13; `AppendOnlyModel` base shared by the two history tables; "Balance after approval" on the leave page (753 expected; 25 deliberate rule breaks each fail tests).
- **Day 8:** LeaveApprovalLog (append-only) + migration 0003; approval service (`leaves/approvals.py`: head and Principal decisions, queues, balance estimate); HOD queue, Principal queue, one decision endpoint; decision panel and review history on the leave page; shared `reject_leave` helper (cover rejection now uses it too); nav and dashboard links by role (677 expected; 23 of 25 deliberate rule breaks fail tests; of the other 2, one is a redundant safety check and one is a double-gated template (removing both gates fails tests)).
- **Day 7:** LeaveWorkload model + migration 0002, workload services (assign, withdraw, accept, reject, completion rule), Workload inbox, workload panel on the leave detail page, assignee read-only access without balances, preview warning, nav/dashboard links (578 expected; 21 deliberate rule breaks each fail tests).
- **Day 1:** project foundation, custom login, rule tests.
- **Day 2:** master models, constraints, 22 model tests.
- **Day 3:** `core` helpers, permissions, three setup screens, login hardening (118 tests).
- **Day 6:** Apply Leave (two-step preview), My leaves, leave detail, preview and submit services, workflow start statuses, access rules, nav links (465 expected; 11 deliberate rule breaks each fail tests).
- **Day 5:** day engine, LeaveApplication/LeaveDay/StaffLeaveBalance models with database constraints, balance screens, policy screen, `seed_demo` (342 expected; 8 deliberate rule breaks each fail tests).
- **Day 4:** Academic Year, Holiday and Staff screens, `parse_object` lookup, select and pagination partials (230 tests; mutation-checked: removing the year switch-off, Principal rule, one-head rule or holiday-in-year rule each fails tests).
