# VSCLMS: Project Context (handoff file)

Paste or upload this file at the start of a new conversation, together with the original
`VSCLMS_Development_Guide.pdf`. It contains everything needed to continue without the old chat.
Last updated after **Day 11** (968 tests expected). Next: **Day 12** (reports with CSV, README, `requirements.txt`, demo script, full test run).

---

## 1. Who and what

- **Project:** VSCLMS, College Leave Management System. Django web app for staff leave:
  application, workload handover, HOD review, Principal approval, balance posting, reporting.
- **Developer:** a student on an internship, **learning by doing**, and delivering for a stakeholder
  who expects a professional result. Deadline: **10 November 2026**.
- **Environment:** Windows, PyCharm, PowerShell, `uv` for packages (virtual env already active),
  Python 3.12, Django 6.1.2 (what `uv.lock` pins; the sandbox now uses the same version), SQLite for now (PostgreSQL later, "skip for now").
- **Repo:** GitHub `SifanShamlewala/CLMS` (GitHub blocks my fetch tool: ask the user to paste
  `git ls-files`, `git log --oneline` or file contents instead).

## 2. Hard stakeholder rules (never break)

1. **No Django Admin.** Build custom screens for everything. `django.contrib.admin` is not installed.
2. **No Django forms library.** Use plain HTML `<form method="post">` with `{% csrf_token %}`,
   read `request.POST`, validate server-side, re-render with errors and the typed values.
3. `config/test_rules.py` enforces both by scanning every `.py` file for the strings
   `django.contrib.admin`, `from django.contrib import admin`, `django.forms`,
   `from django import forms`. **Never write those strings anywhere, even in comments.**
4. Django built-in *authentication* (User, `authenticate`, `login`, sessions, hashing, CSRF) is allowed.
5. The user chose to write `README.md` and `requirements.txt` at the end of the project.
   `docs/DECISIONS.md` exists. `uv.lock` and `pyproject.toml` are committed.

## 3. How to work with this user

- They want **step-by-step guidance and explanation of what to learn**, plus (from Day 3 on)
  **complete production-ready code**. Best format that worked: build and run the code in the sandbox
  against a rebuilt copy of their project, then hand over a **zip** (drop-in paths) and a **single
  .md with every file**. Always run the full test suite before handing over.
- They paste test output and ask for review. Read tracebacks bottom-up and name the exact line.
  Typos from retyping code caused earlier failures, so tell them to extract the zip instead of retyping.
- Always finish a day with: tests green, browser checklist, what to tell Claude, next day.
- Keep a professional posture: server-side permissions, audit, transactions, tests before "done".
- Be honest about limits (can't open GitHub, can't run their machine). Say plainly when something
  from an earlier plan was wrong.

## 4. Spec essentials (from the guide PDF)

**Roles:** STAFF, HOD, PRINCIPAL (only one Principal). "Authorized administrator" = Django
superuser (decision). Administrator is not a staff member unless they also have a StaffProfile.

**Statuses (LeaveApplication):** WORKLOAD_PENDING, HOD_PENDING, PRINCIPAL_PENDING, APPROVED,
REJECTED, CANCELLED.
**Transitions:** WORKLOAD_PENDING→HOD_PENDING (workload satisfied or not required) or →REJECTED
(workload rejection); HOD_PENDING→PRINCIPAL_PENDING (HOD approves, actor ≠ applicant) or →REJECTED;
PRINCIPAL_PENDING→APPROVED (revalidate and deduct in a transaction) or →REJECTED; pre-approval
→CANCELLED (only under the no-action rule); APPROVED→day-level REVERSED (eligible future days only).
Principal's own application is auto-approved (decision D12).

**Core rules:**
- **LeaveDay is the single source of truth** (counts, paid/LWP, deduction, reversal, reports).
  LeaveApplication totals are snapshots only. One LeaveDay per date.
- Sundays and holidays are not counted (no sandwich rule). Saturday is working unless configured.
- Fractions: FULL 1.0, HALF_AM/HALF_PM 0.5. Use Decimal, never Float.
- Paid vs LWP: allocate chronologically; a day is paid only if its **full** fraction is covered, else
  the whole day is LWP. Insufficient balance never blocks an application.
- **No deduction before final approval.** At final approval lock the balance row
  (`select_for_update`), recompute allocation, deduct paid counted fractions **once**, never deduct LWP.
- Submitted applications are editable only while WORKLOAD_PENDING; deletion only if no action taken.
- Rejected and soft-deleted applications do not block overlap checks.
- Workload transfer: old workload ACCEPTED, leave APPROVED, `LeaveDay.date >= today`; old row becomes
  TRANSFERRED, new PENDING row links `transferred_from`; atomic; audit WORKLOAD_TRANSFERRED.
- Reversal: eligible future/unutilized day only; restore the paid fraction only, never LWP; mark
  LeaveDay REVERSED; retire workload without deleting history.
- Holiday edits after approval never silently change paid balance (HOLIDAY_ADJUSTED audit only).
- Notifications are sent **after commit** and never corrupt a committed decision.
- Audit trail is append-only; never hard-delete audit or workload lineage.
- Reports derive from LeaveDay and distinguish requested, pending, approved, paid, LWP, reversed;
  exclude reversed paid fractions from consumed paid leave; scope by role.

**Required UI pages:** Login, Dashboard, Apply Leave (day-by-day preview), My Leaves/Detail,
Workload Inbox, HOD Queue, Principal Queue (final balance effect preview), Calendar/Holidays,
Staff/Balances, Reports, Notifications.

**Audit actions (approved list):** LEAVE_CREATED, LEAVE_UPDATED, LEAVE_DELETED, LEAVE_DAY_CREATED,
LEAVE_DAY_UPDATED, WORKLOAD_ASSIGNED, WORKLOAD_ACCEPTED, WORKLOAD_REJECTED, WORKLOAD_TRANSFERRED,
HOD_APPROVED, HOD_REJECTED, PRINCIPAL_APPROVED, PRINCIPAL_REJECTED, PRINCIPAL_AUTO_APPROVED,
LEAVE_APPROVED, LEAVE_REJECTED, LEAVE_CANCELLED, LEAVE_PARTIALLY_REVERSED, HOLIDAY_ADDED,
HOLIDAY_ADJUSTED, HOLIDAY_DELETED, BALANCE_CREATED, BALANCE_DEDUCTED, BALANCE_RESTORED,
BALANCE_ADJUSTED, ACADEMIC_YEAR_ACTIVATED, STAFF_ROLE_CHANGED.

**Spec typos (confirmed harmless):** §17 numbering starts at 7; there are two "§18" headings.

## 5. Approved decisions (stored in `docs/DECISIONS.md` too)

| ID | Decision |
|---|---|
| D7 | Paid/LWP allocation chronological; day paid only if full fraction covered |
| D8 | One `day_part` per date (FULL/HALF_AM/HALF_PM); no AM/PM split across applications; per-date override in preview |
| D9 | Non-working days: Sunday only; Saturday configurable (`PolicyConfig.weekly_off_days`, Mon=0, Sun=6) |
| D10 | Cross-academic-year leave rejected; submit two applications |
| D11 | If `requires_workload` false go straight to HOD_PENDING; else every workload-required day needs ≥1 assignment, all active assignments ACCEPTED, any REJECTED rejects the leave |
| D12 | Principal's own leave auto-approved; bypasses workload and HOD; still runs overlap, day generation, balance deduction, audit |
| D13 | "No action taken" = status WORKLOAD_PENDING and every workload row still PENDING (governs edit, delete, cancel) |
| D14 | Reversal eligible if `LeaveDay.date > today` (configurable to include today); transfer keeps `>= today` |
| D15 | Notifications: in-app records + email after commit (console backend in dev, SMTP via env vars in prod) |
| D16 | SQLite now, PostgreSQL later; concurrency tests marked for PostgreSQL |
| D17 | Audit actions as listed above; before/after JSON snapshots for balance, status, holiday, reversal |
| D18 | Admin balance adjustment allowed for the administrator only, remarks mandatory, ledger entry + audit |
| G2 | HOD's own leave skips HOD stage and goes to PRINCIPAL_PENDING (`PolicyConfig.hod_own_leave_route`) |
| G3 | Department without an HOD: submission blocked with a clear error |
| G5 | Transfer initiator: the applicant's HOD, the Principal, or the administrator |
| G6 | Missing balance row = 0 available, all days LWP |
| G7 | Holiday added later: pending applications recalculated; approved ones flagged and audited only |

**Approved schema additions to the spec baseline:** `LeaveDay.staff` (denormalized applicant),
`LeaveDay.blocks_overlap` (partial unique index on `(staff, date)` where true),
`LeaveDay.day_part`, `paid_deducted`, `holiday` FK, `reversed_at/by/reason`;
`LeaveDay.status` = PENDING/APPROVED/REVERSED/**REJECTED/CANCELLED**; `LeaveWorkload.date`
(denormalized; index `(assigned_staff, date, status)`; partial unique `(leave_day, assigned_staff)` for
PENDING/ACCEPTED rows); new `BalanceTransaction` ledger (unique `(leave_day, type)` for
DEDUCT/RESTORE); new `Notification` (delivery status, dedupe_key); new `PolicyConfig` singleton;
Decimal(2,1) fractions and Decimal(5,1) balances.

## 6. Data model

**Built (Days 2 to 3, migrated, tested):**

| Model (app) | Fields | Constraints |
|---|---|---|
| AcademicYear (academics) | name, start_date, end_date, is_active, created_at | name unique; start<end CHECK; one active (partial unique) |
| LeaveType (academics) | name, code, description, is_active | name and code unique |
| Holiday (academics) | date, name, academic_year (PROTECT), is_deleted, deleted_at, deleted_by→User, created_by→User, created_at | unique (date, year) where not deleted |
| PolicyConfig (academics) | weekly_off_days "6", allow_cross_year_leave F, hod_own_leave_route SKIP_TO_PRINCIPAL, reversal_includes_today F, principal_bypass_stages T, admin_adjust_enabled T | single row (`pk=1`, `PolicyConfig.get()`) |
| Designation (accounts) | title, is_active | title unique |
| Department (accounts) | name, hod (1-1 to StaffProfile, SET_NULL), is_active | name unique |
| StaffProfile (accounts) | user (1-1, PROTECT, related_name `profile`), employee_id, department (PROTECT, related_name `staff`), designation (SET_NULL), role STAFF/HOD/PRINCIPAL, is_active, phone, joined_on, created_at | employee_id unique; one PRINCIPAL (partial unique) |

**Built on Day 5 (`leaves` app):** StaffLeaveBalance (unique triple; total ≥ 0; 0 ≤ used ≤ total; `remaining` property), LeaveApplication (start ≤ end; status choices; snapshot totals; soft-delete fields; indexes on applicant/status and status/submitted_at), LeaveDay (unique `(leave, date)`; partial unique `(staff, date)` where `blocks_overlap`; fraction in {0.5, 1.0}; counted ⇒ working ∧ ¬Sunday ∧ ¬holiday; LWP ⇒ `paid_deducted = 0`; 0 ≤ `paid_deducted` ≤ fraction; status PENDING/APPROVED/REVERSED/REJECTED/CANCELLED; `day_part`; `holiday` FK; reversal fields).
**Built on Day 7:** LeaveWorkload (`leaves/models.py`, migration 0002): `leave_day` (PROTECT, related_name `workloads`), `assigned_staff` (PROTECT, related_name `workloads`), `date` (denormalised), `status` PENDING/ACCEPTED/REJECTED/TRANSFERRED/**CANCELLED** (CANCELLED is an approved addition), `remarks` (the colleague's answer), `assigned_by`→User, `transferred_from` (self, unused until transfer), `created_at`, `decided_at`, soft delete (`is_deleted`, `deleted_at`). Partial unique `(leave_day, assigned_staff)` where status in PENDING/ACCEPTED and not deleted (`workload_one_active_per_person_day`); index `(assigned_staff, date, status)`.
**Still to build:** BalanceTransaction (ledger, Day 9), LeaveApprovalLog (append-only, Day 11), Notification (Day 11). Field lists are in the approved plan above and §9 of the PDF.

**Cross-model rules the database cannot express (services must enforce):** HOD's role must be HOD and
department must match; holiday date must fall inside its academic year; applicant cannot be own
workload assignee; no cross-year leave.

## 7. Code architecture and conventions

**Day 4 conventions:** services that can emit side notes return `(obj, notes)` and the view flashes each note as a warning (`update_staff`, `set_staff_active`). `core/lookup.parse_object(queryset, value, field, label)` turns a posted `<select>` id into an object, limited to the allowed queryset. Setup audit events are logged as `audit action=NAME ...` on logger `vsclms.setup` (to become LeaveApprovalLog rows on Day 11). Staff rules: username fixed after creation; password validated with Django's validators and never logged or echoed; creating staff = `User` + `StaffProfile` in one `atomic()`; role HOD sets `Department.hod` (`_sync_department_head`), demoting, moving or deactivating a head clears it with a warning; one head per department; one Principal; deactivating a profile also deactivates the login; an administrator cannot deactivate their own account; reactivating a head fails if the seat was taken; inactive department/designation stay selectable only for the person already using it. Academic years: start inactive, never overlap, `activate_academic_year` switches the old year off first inside one transaction; editing dates is blocked if non-deleted holidays would fall outside (later also if applications exist). Holidays: must lie inside their year; unique per date among non-deleted; soft delete records `deleted_by`/`deleted_at`; year cannot be changed on edit.

**Day 5 conventions:** `leaves/day_engine.py` is pure Python (`DayPlan` dataclass, `plan_days(start, end, *, holidays, off_days, day_parts)`, `allocate_leave(plans, available)` returns plans sorted by date and resets `is_lwp` each call, `summarize(plans)` returns `dates/counted/paid/lwp`). Sunday is always off even if the policy forgets it; policy may add weekly offs; `is_working_day` = not a weekly off; a holiday keeps its own flag (`is_working_day` stays True on a weekday holiday); `is_counted` = working and not holiday; half-day overrides apply only to counted days (others are stored FULL); allocation is chronological and a day is paid only if its whole fraction is covered, otherwise the whole day is LWP without touching the balance (a later half day can use a leftover half); None or negative balance = 0; max 366 dates; `ValueError` for bad ranges or day parts (services convert to `DomainError`). Balances: `leaves/services.py` (`create_balance`, `update_balance`); total in steps of 0.5, 0 to 366, quantised to one decimal; creating starts `used` at 0 and a duplicate gives a form error pointing to edit; `used` is NEVER changed by setup (only approval/reversal will); updating needs a remark, cannot go below `used`, rejects an unchanged total, and is refused when `PolicyConfig.admin_adjust_enabled` is false; audit lines `BALANCE_CREATED` / `BALANCE_ADJUSTED` on logger `vsclms.setup`. Policy: `academics/services.update_policy` (`weekly_off_days` stored as sorted comma text always containing 6, at least one working weekday must remain, route validated, flags read as `data.get(flag) == "on"`, `_getlist` works for QueryDict and dict; audit `POLICY_UPDATED`); policy applies to NEW applications only. Seed: `python manage.py seed_demo [--password ...]` refuses unless DEBUG, idempotent (`get_or_create`, totals never overwritten), reuses an existing academic year that overlaps 2026-06-01..2027-05-31, demo names `demo_*`, `DEMO-*`, 7 people (Principal, 2 HODs, 4 staff with CL balances 0, 0.5, 10, 10), skips the demo Principal if a real one exists, hashes the shared password. Template partial `checkbox.html` (params: name, label, value, checked, disabled, help).

**Day 6 decisions (defaults, approved by the user asking to generate):** (1) every date must fall inside the ACTIVE academic year; cross-year requests always refused (policy flag kept but unused, labelled "not available yet"); (2) Sundays, weekly offs and holidays inside the range still get a LeaveDay row and block overlap; a range with no countable day is refused; (3) server-rendered two-step flow, no JavaScript; (4) half days via a per-date dropdown on counted dates only; (5) "needs workload cover" box ticked by default; ticked starts at WORKLOAD_PENDING with nobody assigned yet; unticked skips to the review stage; (6) starting status: staff WORKLOAD_PENDING or HOD_PENDING; HOD per `hod_own_leave_route` (SKIP gives PRINCIPAL_PENDING, AS_HOD gives HOD_PENDING); Principal PRINCIPAL_PENDING with no workload (automatic approval to be added with the approval service on Day 9); (7) `balance_before` = remaining at submission (0 if no balance row), `balance_after` stays null until final approval; page totals come from LeaveDay rows; (8) detail page visible to the applicant, the head of the applicant's department, the Principal, the administrator (read-only); everyone else gets 404; soft-deleted applications 404 for all; (9) an administrator without a profile cannot apply (403); (10) pending applications each estimate against the full remaining balance, nothing is reserved.

**Day 6 conventions:** `leaves/applications.py`: `application_blocker(profile)` (no active year; no active Principal for non-Principals; a STAFF member's department needs an active head; the Principal cannot apply if `principal_bypass_stages` is off), `build_preview(*, user, data)` (writes nothing, returns `Preview` with rows, summary, warnings, `status_label`), `submit_application(*, user, data)` (re-runs the same preparation inside `atomic()` after `select_for_update` on the applicant's profile row, creates the application then `bulk_create`s the days, maps `IntegrityError` to a friendly `DomainError`; audit lines `LEAVE_CREATED`, `LEAVE_DAY_CREATED` on logger `vsclms.leave`). The applicant always comes from `request.user`, never from POST. Posted day parts are `part_<YYYY-MM-DD>`; blank means full day; unknown values give a `day_parts` error. Overlap clashes name up to three dates and the application number. `leaves/workflow.py`: `initial_status`, `stage_after_workload`, `next_step_text`. `leaves/access.py`: `can_view_application`. Views in `leaves/application_views.py` (`APPLICANT = role_required(STAFF, HOD, PRINCIPAL)`): `leave_apply` handles `step` = `preview` (default) / `submit` / `edit`; any DomainError re-renders step 1 with errors and kept values; the preview page carries the details forward in hidden fields (reason in a hidden textarea so newlines survive); `leave_mine` annotates counted/LWP with `Sum` over `days`; `leave_detail` uses `@login_required` and raises 404 when `can_view_application` is false. Templates: `leaves/apply_form.html`, `apply_preview.html`, `my_leaves.html`, `leave_detail.html`, `partials/leave_status.html`. Navbar shows "Apply for leave" and "My leaves" to anyone with a profile. Test base class: `leaves/testutils.py` (`LeaveTestCase`: active year 2026-27, CL and EL, Principal, Physics head, Asha with 10 CL; date constants `MON`..`SUN` = 9 to 15 Nov 2026).

**Built on Day 8:** `LeaveApprovalLog` (`leaves/models.py`, migration 0003): `leave` (PROTECT, related_name `approval_logs`), `action_by`→User (SET_NULL), `action` (TextChoices `Action` with all 27 approved actions), `remarks` (max 300), `created_at`, `is_deleted` (unused). Append-only: `save()` on an existing row, `delete()`, and the manager's `update`, `bulk_update`, `delete` all raise `RuntimeError`.

**Built on Day 9:** `BalanceTransaction` (`leaves/models.py`, migration 0004): `balance` (PROTECT, related_name `transactions`), `leave` and `leave_day` (PROTECT, nullable), `type` DEDUCT/RESTORE/ADJUST, `amount` (positive), `balance_before`/`balance_after` (days remaining), `remarks`, `created_by`, `created_at`. Constraints: unique `(leave_day, type)` for DEDUCT/RESTORE, amount > 0, DEDUCT/RESTORE need a day. Append-only through the shared abstract `AppendOnlyModel` (also used by `LeaveApprovalLog`).

**Built on Day 11 (migration 0005):** `LeaveApprovalLog` is the audit trail for everything: `leave` nullable, `target` (char 120), `before` and `after` (JSON, `DjangoJSONEncoder`), `action` choices now 35 (the approved 27 plus ACADEMIC_YEAR_CREATED, ACADEMIC_YEAR_UPDATED, HOLIDAY_UPDATED, POLICY_UPDATED, STAFF_CREATED, STAFF_UPDATED, STAFF_ACTIVE_CHANGED, STAFF_PASSWORD_RESET). `Notification` (`leaves/models.py`): `recipient` (User, PROTECT), `kind` (REVIEW_NEEDED, COVER_REQUESTED, COVER_ANSWERED, COVER_CLOSED, LEAVE_PROGRESS, LEAVE_APPROVED, LEAVE_REJECTED, LEAVE_CANCELLED, DAYS_REVERSED, HOLIDAY_ADJUSTED), `title`, `message`, `leave` (SET_NULL), `url` (a path on this site), `is_read/read_at`, `created_at`, `email_status` (PENDING/SENT/FAILED/SKIPPED), `email_sent_at`, `email_error`.

**Day 11 decisions (defaults, D43 to D49 in `docs/DECISIONS.md`):** (1) every state change records its audit row inside the same transaction through `core.audit.record(action, *, actor, leave, target, remarks, before, after)`; unknown action names raise `ValueError`; text is trimmed to 300/120 characters; the console line `audit action=...` is still printed by `record` and nothing else may print one (guard test); (2) one change can write several rows: for example a final approval writes PRINCIPAL_APPROVED, LEAVE_APPROVED and BALANCE_DEDUCTED; a rejection writes the decision row and LEAVE_REJECTED; (3) never put passwords or other secrets in before/after; (4) the administrator's balance adjustment also writes a BalanceTransaction ADJUST row; (5) notifications: `notifications.notify(recipients, kind, title, message, *, actor, leave, url)` writes in-app rows in the caller's transaction and schedules `deliver` with `transaction.on_commit(..., robust=True)`; recipients that are the actor, inactive, or duplicated are skipped; no email address gives SKIPPED; a send failure gives FAILED plus the error text and never raises; texts never contain balances; (6) event helpers in `leaves/notifications.py` (`review_needed`, `cover_requested`, `cover_answered`, `cover_closed`, `head_approved`, `leave_rejected`, `leave_approved`, `leave_cancelled_by_system`, `days_reversed`, `holiday_adjusted`) are called from the same services that write the audit rows; `workload.close_active_cover(requests, now, actor, reason)` is the one place that closes cover requests and tells each colleague (used by rejection, cancellation, reversal and holiday adjustment); (7) dashboard panels and the audit page are read-only.

**Day 11 conventions:** `core/audit.py` imports `leaves.models` inside the function (core must not depend on leaves at import time); the same lazy-import rule applies to `core/context_processors.py` (`unread_notifications`) and `accounts/views.py` (`dashboard_view` calls `leaves.dashboard.build`). `workload._advance_if_complete(leave, actor=None)` now takes the actor so the audit row and the review alert know who acted; `reject_leave(leave, now, keep=None, actor=None, reason=...)` writes LEAVE_REJECTED and closes cover. Views: `leaves/notification_views.py` (`notification_list` GET with `status=unread`, `notification_open` POST marks read and redirects only to a path on this site, `notification_read_all` POST), `leaves/audit_views.py` (`audit_list`, administrator only, filters `action` and `leave`), URLs `/notifications/`, `/notifications/<pk>/open/`, `/notifications/read-all/`, `/audit/`. Templates: `leaves/notifications.html`, `leaves/audit_list.html`, `accounts/dashboard.html` (panels), the leave page history is `partials/review_panel.html` ("History", shown to people who may see balance details). Settings: `DEFAULT_FROM_EMAIL`, `SITE_URL` (env `VSCLMS_SITE_URL`); email goes through the existing `MAILERS` console mailer. Tests: `NotifyTestCase` in `leaves/testutils.py` (`alerts(person, kind)`, `everyone_alerted()`), `ApprovalTestCase.logs(leave)` now returns decision rows only, `approved()` moved up to `ApprovalTestCase`; files `test_audit.py`, `test_notifications.py` (use `captureOnCommitCallbacks`), `test_notification_views.py`, `test_dashboard.py` (patch `leaves.dashboard.today`), `test_audit_views.py`.

**Day 10 decisions (defaults, D38 to D42 in `docs/DECISIONS.md`; no new table, no migration):** (1) only the Principal reverses days, reason required (max 300), also on their own leave; (2) eligible: counted days with status APPROVED of an APPROVED leave, date strictly after today, or today as well when `PolicyConfig.reversal_includes_today`; (3) several days in one request, all or none; (4) each day: status REVERSED, `blocks_overlap` False, `reversed_at/by`, `reverse_reason` set; a paid day (`paid_deducted > 0`) returns exactly that fraction: `balance.used` goes down, one RESTORE `BalanceTransaction` row (balance_before/after chain), `paid_deducted` stays as history; LWP returns nothing; (5) cover rows for those days (PENDING/ACCEPTED) become CANCELLED; (6) the leave stays APPROVED, its snapshot (`total_days_*`, `balance_after`) is untouched, log row LEAVE_PARTIALLY_REVERSED; (7) holiday added later: `adjust_for_holiday` runs inside `create_holiday` and (when the date changed) `update_holiday`, in the same transaction: pending leave days on that date become holiday rows (`is_holiday`, `holiday` FK, not counted, no cover, FULL/1.0, not LWP), cover closed, totals and `is_lwp` recomputed from today's balance, `advance_if_complete` may move the leave on, a leave with no counted day left is CANCELLED; approved days only get the `holiday` FK (flag), balance and ledger untouched; HOLIDAY_ADJUSTED log row for every affected leave; (8) deleting or moving a holiday does not undo earlier adjustments.

**Day 10 conventions:** `leaves/reversal.py`: `today()` (patch `leaves.reversal.today` in tests), `is_reversible_date(day, policy)`, `reversible_days(leave)`, `reverse_days(*, application, data, actor)` with `data["days"]` = list of LeaveDay ids and `data["remarks"]` = reason; returns `{days: [dates], restored: Decimal}`; lock order leave then balance then the day rows; errors are reported per field (`days`, `remarks`, `form`). `leaves/holiday_adjustment.py`: `adjust_for_holiday(holiday, actor)` returns `{recalculated, flagged, cancelled}`; `academics.services.create_holiday/update_holiday` attach it as `holiday.adjustment` and `describe_adjustment(summary)` builds the sentence the holiday screens flash; the `leaves` import inside `academics.services` is lazy on purpose (leaves depends on academics). `leaves/workload.py` exports `advance_if_complete` (alias of the private function). View `leave_reverse` (POST `/leaves/<pk>/reverse/`, re-renders the leave page with errors like the assign form); detail context `reversal` (None unless the viewer is an active Principal and the leave is APPROVED; otherwise `{"days": [...]}`) and `totals.reversed/restored`; the leave page flags approved days that have a `holiday` FK and shows `reverse_reason` only to people who may see balance details. Tests: `ReversalTestCase` in `leaves/testutils.py` (Asha's approved Monday to Friday leave, `TODAY` = Tuesday, helpers `approved`, `reverse`, `day`, `move_today`); files `test_reversal.py`, `test_reversal_views.py`, `test_holiday_adjustment.py` (adds holidays through `services.create_holiday` so the adjustment runs). Audit lines: LEAVE_PARTIALLY_REVERSED, BALANCE_RESTORED, HOLIDAY_ADJUSTED.

**Day 9 decisions (defaults, D33 to D37 in `docs/DECISIONS.md`):** (1) the Principal's approval at PRINCIPAL_PENDING is the final approval; (2) it recomputes paid/unpaid counted days from today's remaining balance in date order (a day is paid only if its whole fraction fits), deducts paid days once, writes one DEDUCT ledger row per paid day, sets `is_lwp`/`paid_deducted` on every day, days APPROVED (still `blocks_overlap`), `total_days_paid/lwp` and `balance_after` on the leave; no balance row means all unpaid and no row is created; (3) lock order is leave row then balance row; (4) the Principal's own leave runs the same final approval inside the submit transaction (`is_principal_auto_approved`, log PRINCIPAL_AUTO_APPROVED); the preview says "Approved automatically"; (5) cancel: applicant only, only when `cancellation.no_action_taken` (status WORKLOAD_PENDING and every undeleted cover request PENDING); status CANCELLED, days CANCELLED and free, open cover requests CANCELLED, log LEAVE_CANCELLED with optional reason, no balance effect; (6) **not built:** edit and delete of a submitted application (open question D37), day reversal and holiday adjustment (Day 10).

**Day 9 conventions:** `leaves/final_approval.py`: `finalize_approval(leave, *, actor, auto=False, remarks="")` assumes the caller is inside `atomic()` and already holds the leave lock; returns `{paid, lwp, balance_after}`. `approvals._approve` calls it at the Principal stage; `applications.submit_application` calls it with `auto=True` for the Principal. `leaves/cancellation.py`: `no_action_taken(leave)`, `cancel_leave(*, application, remarks, actor)` (returns the leave). View `leave_cancel` (POST `/leaves/<pk>/cancel/`, in `application_views.py`), detail context `can_cancel`; the leave page shows "Balance after approval" for APPROVED leaves to people who may see balance details. `applications.Preview` has `auto_approved` and `status_label` ("Approved automatically" for the Principal). The approval flash message states paid and unpaid days (`_days` formats 5.0 as 5). Tests: `test_balance_transaction.py`, `test_final_approval.py`, `test_principal_own_leave.py`, `test_cancellation.py`, `test_day9_views.py`; set up a competing balance with `ApprovalTestCase.give` and move `used` with an update. Audit lines: PRINCIPAL_APPROVED or PRINCIPAL_AUTO_APPROVED, LEAVE_APPROVED, BALANCE_DEDUCTED, LEAVE_CANCELLED.

**Day 8 decisions (defaults, D26 to D32 in `docs/DECISIONS.md`):** (1) head stage: the department head, never own leave; a head's own leave under route "Principal as HOD" is decided by the Principal; decided by the leave's status, not today's policy; (2) approve at head stage: remarks optional, status to PRINCIPAL_PENDING, log HOD_APPROVED; (3) reject at either stage: remarks required (max 300), `workload.reject_leave` (status REJECTED, `decided_at`, days REJECTED and not blocking, open cover CANCELLED), log HOD_REJECTED or PRINCIPAL_REJECTED; (4) the Principal cannot approve at PRINCIPAL_PENDING yet: `DomainError` "Final approval is not available yet" (Day 9 replaces this branch; do not approve without the BalanceTransaction deduction); (5) own leave: nobody ever sees or decides their own leave in a queue; the Principal's own leave waits at PRINCIPAL_PENDING until Day 9; (6) queues scope: HOD sees the department's leaves in HOD_PENDING/PRINCIPAL_PENDING/APPROVED/REJECTED (not WORKLOAD_PENDING or CANCELLED, not Principal applicants); Principal sees WAITING (PRINCIPAL_PENDING + a head's HOD_PENDING), or one status, or all; (7) a leave whose department has no active head waits until one is set.

**Day 8 conventions:** `leaves/approvals.py`: `decide_leave(*, application, decision, remarks, actor)` with decision `"approve"` or `"reject"`; the stage comes from the locked leave's status (HOD_PENDING or PRINCIPAL_PENDING, otherwise `DomainError`); `may_act_at_hod_stage`, `may_act_at_principal_stage`, `stage_for(profile, leave)` (returns `"HOD"`, `"PRINCIPAL"` or None), `hod_queue(profile, status)`, `principal_queue(profile, status)`, `final_effect(leave)` (dict: available, has_balance, counted, paid, lwp, after, differs). Identity is checked before status for each stage (PermissionDenied), then input (DomainError). `leaves/workload.py` now exports `lock_leave(leave_id)` (was private) and `reject_leave(leave, now, keep=None)`; the cover rejection uses it. Views in `leaves/approval_views.py`: `hod_queue` (HOD only), `principal_queue` (Principal only), `leave_decide` (HOD or Principal, POST; 404 if the person cannot see the leave; redirects to the leave page if `from=detail`, else to their own queue; never to an address from the browser). URLs: `/hod/`, `/principal/`, `/leaves/<pk>/decide/`. Templates: `leaves/hod_queue.html`, `leaves/principal_queue.html`, `partials/decision_form.html`, `partials/final_effect.html`, `partials/review_panel.html` (decision form + review history, included at the bottom of `leave_detail.html`); the base nav and dashboard show the role's own queue link. Detail context adds `decision_stage`, `can_approve_now`, `effect`, `approval_logs`, `sees_review` (= `sees_balance`). Tests: `ApprovalTestCase` in `leaves/testutils.py` (`pending_hod`, `pending_principal(person)`, `decide`, `logs`, `refreshed`; give a different applicant than Asha when a test already made her a leave on the default dates); files `test_approval_log.py`, `test_approvals_decide.py`, `test_approvals_queue.py`, `test_approval_views.py`. Audit lines: HOD_APPROVED, HOD_REJECTED, PRINCIPAL_REJECTED, LEAVE_REJECTED (also written as `LeaveApprovalLog` rows).

**Day 7 decisions (defaults, D19 to D25 in `docs/DECISIONS.md`):** (1) only the applicant arranges cover, only while WORKLOAD_PENDING and `requires_workload`; (2) any active staff member except the applicant may be asked (any role or department, login active); (3) several colleagues may share a date, one colleague may take several dates in one request, all-or-nothing; (4) a colleague on a live leave of their own on that date is refused when asked and again when accepting (they can reject instead); applying on a date you already cover only warns in the preview; (5) the applicant may withdraw a PENDING request (soft delete), which can complete the stage; (6) any rejection requires remarks (max 300), rejects the leave, sets its LeaveDays REJECTED with `blocks_overlap` False, and turns every other active request (even accepted) into CANCELLED; (7) completion: every counted day with `workload_required` has at least one active request and all active requests are ACCEPTED; then status becomes `stage_after_workload(applicant.role, policy)`; no counted days means never advance; (8) a covering colleague can open the leave read-only but never sees balances, paid/unpaid split or the Result column; access stays after they answer and ends on withdrawal or when the application is removed; (9) the Principal and the administrator without a profile have no assignee role beyond being an ordinary profile (a Principal can be asked; an administrator without a profile gets 403 on the inbox).

**Day 7 conventions:** `leaves/workload.py` is the service module: `assign_workload(*, application, data, actor)` (data keys `assignee`, `dates` list of ISO strings; returns the leave), `remove_workload(*, workload, actor)` (returns the leave), `decide_workload(*, workload, decision, remarks, actor)` with decision `"accept"` or `"reject"` (returns the leave, updated in place), plus `workload_complete`, `cover_summary`, `eligible_assignees`, `assignee_clash_dates`, `cover_clash_dates`, `active_workloads`, `person_name`. Every mutating service calls `require_role(actor, *ANY_ROLE)`, then locks the LeaveApplication row with `select_for_update` inside `atomic()`, then checks identity (PermissionDenied) before state (DomainError). `IntegrityError` is caught outside `atomic()`. `leaves/access.py` now has `can_see_balance_details` (applicant, department head, Principal, administrator), `is_cover_assignee`, and `can_view_application` (= people who may see balance details, or assignees). Views: `leaves/workload_views.py` (`workload_inbox` GET with `status` filter: absent = PENDING, empty = everything; `workload_decide` POST, 404 for anyone but the assignee; DomainError becomes a flashed error and a redirect to the inbox) and in `leaves/application_views.py` `workload_assign` (re-renders the detail page with errors and kept ticks), `workload_remove`, `_detail_context`, `_visible_application`. URLs: `/workload/`, `/workload/<pk>/decide/`, `/workload/<pk>/remove/`, `/leaves/<pk>/workload/assign/`. Templates: `leaves/workload_inbox.html`, `partials/workload_panel.html`; `leave_detail.html` hides the balance parts (balance at submission, the days-counted / paid / LWP card, the Result column) unless `sees_balance`. Tests: `leaves/testutils.py` adds `WorkloadTestCase` (Ben and Chitra in Physics, `apply`, `assign`, `rows` helpers); test files `test_workload_model.py`, `test_workload_assign.py`, `test_workload_decide.py`, `test_workload_views.py`. Audit lines on `vsclms.leave`: WORKLOAD_ASSIGNED, WORKLOAD_ACCEPTED, WORKLOAD_REJECTED, LEAVE_REJECTED, and LEAVE_UPDATED with `detail=workload_removed` or `detail=workload_complete`.

**Layers:** views are thin; **services** hold all business logic and writes; models hold structure and
constraints. Every state-changing service calls `require_administrator(actor)` (or `require_role`)
**again**, because hiding links is not security.

**Service pattern** (copy for every screen):
```
def create_x(*, data, actor):
    require_administrator(actor)
    cleaned = _clean(data)                      # validate({...}) collects all field errors
    try:
        with transaction.atomic():
            ensure_unique(Model, {...}, {...})  # case-insensitive, SQLite is case-sensitive
            obj = Model.objects.create(...)
    except IntegrityError:                      # caught OUTSIDE atomic (concurrent duplicate)
        raise DomainError({...}) from None
    logger.info("... by=%s", actor.pk)          # logger "vsclms.setup"
    return obj
```
**View pattern:** `@administrator_required` above `@require_http_methods([...])`. POST: call service;
`except DomainError as exc` → re-render with `{"errors": exc.errors, "values": request.POST}`;
success → `messages.success` + `redirect` (post/redirect/get). Edit view pre-fills `values` from the
object. Toggle views are POST-only and read the wanted state from `request.POST["active"]` ("1"/"0"),
never "flip".

**Shared code (core app):**
- `core/validation.py`: `DomainError(errors)` (`.errors`, `.message`), `validate()`, `required_text`,
  `optional_text`, `parse_date`, `parse_decimal`, `parse_choice`, `ensure_unique`, `CONFLICT_MESSAGE`.
  Message wording matters (tests assert it): "<Label> is required.", "<Label> must be at most N characters.",
  "<Label> must be a valid date.", "<Label> must be a number.", "Choose a valid <label>."
- `core/permissions.py`: `get_profile`, `is_administrator` (= active superuser), `require_administrator`,
  `require_role`, `administrator_required`, `role_required(*roles)` (not yet used by views).
- `core/context_processors.py`: `user_context` → `profile`, `is_administrator` in every template.
- `core/templatetags/form_tags.py`: `get_item` filter. `core/testutils.py`: `PASSWORD`, `make_admin`,
  `make_department`, `make_staff`, `login`.

**Templates:** `base.html` (Bootstrap 5.3.3 via CDN, admin nav, messages), `403.html`, `404.html`,
`partials/field.html` (text/textarea with errors and kept values), `partials/toggle_button.html`,
`partials/status_badge.html`. Forms use `novalidate` so server validation is what gets tested.
`partials/select.html` (options as `(value, text)` pairs), `partials/pagination.html` (needs `page_obj`, `qs_base`), `field.html` takes `type` (text/date/email/password; password is never echoed) and `autocomplete`. `checkbox.html` handles single and grouped checkboxes.

**Logging:** `vsclms.setup` (setup changes) and `vsclms.security` (failed logins) to console; silent
in tests. Settings also: `MESSAGE_TAGS` (error→danger), fast MD5 hasher **only when running tests**,
`TIME_ZONE="Asia/Kolkata"`, `LOGIN_URL="login"`.

**Login:** custom views (no Django forms); one generic error for every failure; inactive StaffProfile
refused; safe `?next=` only (`url_has_allowed_host_and_scheme`).

**Testing conventions:** Django `TestCase`, `self.client`, files named `test_*.py`; each constraint has
an `IntegrityError` test wrapped in `transaction.atomic()`; every screen has permission matrix tests
(anonymous→login redirect, non-admin→403, admin→200, toggle GET→405) and service-level
`PermissionDenied` tests; a mocked `ensure_unique` simulates the concurrent-duplicate race.

## 8. Repository layout (as of Day 3)

```
config/      settings.py, urls.py, test_rules.py
core/        management/commands/seed_demo.py, test_seed_demo.py, validation.py, lookup.py, permissions.py, context_processors.py, testutils.py, tests.py, test_lookup.py, templatetags/form_tags.py
accounts/    models.py, services.py, views.py, urls.py, tests.py (login), test_models.py, test_setup.py, test_login_extras.py, test_staff.py
academics/   models.py, services.py, views.py, urls.py, test_models.py, test_setup.py, test_years.py, test_holidays.py, test_policy.py
leaves/      models.py, day_engine.py, services.py (balances), applications.py, workflow.py, workload.py, approvals.py, final_approval.py, cancellation.py, reversal.py, holiday_adjustment.py, notifications.py, dashboard.py, access.py, views.py (balances), application_views.py, workload_views.py, approval_views.py, notification_views.py, audit_views.py, urls.py, testutils.py, test_day_engine.py, test_models.py, test_balances.py, test_workflow_access.py, test_preview.py, test_submit.py, test_apply_views.py, test_leave_pages.py, test_workload_model.py, test_workload_assign.py, test_workload_decide.py, test_workload_views.py, test_approval_log.py, test_approvals_decide.py, test_approvals_queue.py, test_approval_views.py, test_balance_transaction.py, test_final_approval.py, test_principal_own_leave.py, test_cancellation.py, test_day9_views.py, test_reversal.py, test_reversal_views.py, test_holiday_adjustment.py, test_audit.py, test_notifications.py, test_notification_views.py, test_dashboard.py, test_audit_views.py, migrations/ (0001, 0002_leaveworkload, 0003_leaveapprovallog, 0004_balancetransaction, 0005_audit_and_notifications)
notifications/ reports/   (empty app stubs so far)
templates/   base.html, 403.html, 404.html, partials/, accounts/, academics/
docs/        DECISIONS.md (+ PROJECT_CONTEXT.md, PROJECT_TRACKER.md)
```
URLs built: `/`, `/login/`, `/logout/`, `/setup/designations/...`, `/setup/departments/...`,
`/setup/leave-types/...`, `/setup/staff/...` (also `<pk>/password/`), `/setup/academic-years/...` (`<pk>/activate/`), `/setup/holidays/...` (`?year=<id>`, `<pk>/delete/`), `/setup/balances/` (`?year=`, `q`, `department`, `leave_type`; `new/`, `<pk>/edit/`), `/setup/policy/`, `/leaves/apply/` (POST `step`), `/leaves/mine/` (`status`, `year`), `/leaves/<id>/`, `/leaves/<id>/workload/assign/` (POST), `/hod/` and `/principal/` (`status`), `/leaves/<pk>/decide/` (POST), `/leaves/<pk>/cancel/` (POST), `/leaves/<pk>/reverse/` (POST, Principal), `/notifications/`, `/audit/` (administrator), `/workload/` (`status`), `/workload/<pk>/decide/` (POST), `/workload/<pk>/remove/` (POST). Pattern: list, `new/`, `<pk>/edit/`, `<pk>/toggle/` (POST only).

## 9. Status

- **Day 1 done:** project, apps, custom login/logout/dashboard, rule tests. **Day 2 done:** seven
  master models, constraints, migrations, 22 model tests. **Day 3 done:** shared helpers, permissions,
  Designation/Department/Leave type screens, login hardening, 96 new tests.
- **Day 4 done:** Academic Year, Holiday and Staff screens (112 new tests; mutation-checked).
- **Day 5 done:** day engine, leave models + constraints, balance screens, policy screen, `seed_demo` (112 new tests; mutation-checked). The user must run `python manage.py makemigrations leaves` then `migrate` and commit the migration.
- **Day 6 done:** Apply Leave (two steps), My leaves, leave detail, preview and submit services (123 new tests; mutation-checked). No migration needed.
- **Day 7 done:** workload model, assignment, withdrawal, inbox, accept/reject, completion rule, read-only access for covering colleagues, preview warning (113 new tests; mutation-checked). The user must run `python manage.py migrate` (migration 0002 is shipped) and commit it.
- **Day 8 done:** approval log, HOD and Principal queues and decisions, review history, balance estimate for the Principal (99 new tests; mutation-checked). The user must run `python manage.py migrate` (migration 0003 is shipped) and commit it.
- **Day 9 done:** ledger, final approval with recompute and deduction, Principal's Approve, Principal's own leave auto-approved, cancellation (77 new tests; mutation-checked). The user must run `python manage.py migrate` (migration 0004 is shipped) and commit it. Edit/delete need the user's answer on D37.
- **Day 10 done:** day reversal with ledger restore, holiday adjustment on add and move, screens and messages (85 new tests; mutation-checked). No migration. Edit/delete of a submitted application still waits for D37; transfer still cut.
- **Day 11 done:** audit trail as rows, notifications with email after commit, inbox, dashboard, audit page (130 new tests; mutation-checked). The user must run `python manage.py migrate` (migration 0005 is shipped) and commit it.
- **Tests:** 968 expected (838 after Day 10, 753 after Day 9, 677 after Day 8, 578 after Day 7, 465 after Day 6, 342 after Day 5). Day 3 and Day 4 manual checklists passed; Day 5 manual checklist pending.
- Demo setup data entered by the user as administrator (Day 3): departments Administration, Computer Science,
  Mathematics, Physics; designations Principal, Head of Department, Professor, Associate Professor,
  Assistant Professor, Lecturer, Office Clerk; leave types CL, EL, ML, DL. A temporary `temp_user`
  (no profile) may exist: delete it once real staff exist.
- See `PROJECT_TRACKER.md` for the schedule, checklists and the remaining plan.

**File checker:** `verify_files.py` (project root) compared 76 Day 3 to 6 files; it was not in the Day 7 upload and was not updated, so it knows nothing of Day 7 files. Extract the Day 7 zip rather than retyping, and run the test suite first whenever something fails unexpectedly.

## 10. Known gotchas

- A template filter argument such as `x.person.name|default:x.person.other` crashes when `x.person` is empty; use `{% if x.person %}`. The audit and history pages rely on this because an entry may have no person.
- A test that checks "which rows exist" must filter by action: one change now writes several audit rows.
- Emails are sent after commit: in a `TestCase` use `self.captureOnCommitCallbacks(execute=True)` to run them, and `mail.outbox` to read them.
- Do not add `EMAIL_BACKEND` to settings: Django 6.1 refuses it when `MAILERS` is defined (it is, in `config/settings.py`).
- Never write an `audit action=` log line by hand; call `core.audit.record` (a test fails otherwise).
- Reversal and holiday tests that depend on "today" must patch `leaves.reversal.today`; the sandbox clock is not 2026-11-0x, so real dates in the test data are mostly in the past.
- A day reversed after approval keeps `paid_deducted`; to count what is still consumed, filter out `status=REVERSED` (reports on Day 11 must do the same).
- A holiday adjustment that cancels an application writes only a HOLIDAY_ADJUSTED log row (not LEAVE_CANCELLED); Day 11 notifications must treat it as a cancellation.
- `academics/services.py` may use Windows line endings in your copy; edit it with a tool that keeps them.
- Approving recomputes paid/unpaid days from the balance at that moment, so a leave can end up with different paid/LWP figures from the preview and from `balance_before` (which keeps what the applicant saw). Never copy the preview figures into the books.
- Never call `finalize_approval` outside `transaction.atomic()` or without the leave lock; it expects both. Lock order: leave, then balance.
- Tests that approve as the Principal for Asha need her balance (Asha has 10 CL; Ben and Chitra have none, so they approve as all unpaid).
- After Day 9 the Principal's own leave is APPROVED on submit; tests that need a Principal leave at the final stage must force the status with an update.
- Cancel is applicant-only and strict (D13): a leave that needed no cover cannot be cancelled by the applicant.
- A leave shows its review history only to people who may see its balance details (`sees_review`); colleagues who only cover never see reviewers' remarks.
- Principal-as-HOD: a head's own leave goes HOD_PENDING then PRINCIPAL_PENDING, so the Principal decides twice on it (once at each stage); both are logged.
- Flash messages queue up in tests: when a test posts twice without following redirects, read the **last** message.
- The self-check in `may_act_at_hod_stage` is redundant with the role rules today; it is kept on purpose as a second layer.
- A workload row retired by a rejected leave is CANCELLED, not deleted; "active" always means status PENDING or ACCEPTED and not `is_deleted` (`workload.active_workloads()`). Use it for every clash or completion check.
- A `LeaveDay` row on a Sunday or holiday of a live leave still blocks overlap, so it also counts as a clash for a colleague being asked to cover.
- The Day 6 detail page showed balances to anyone who could open it; since Day 7 that is gated by `sees_balance` (from `can_see_balance_details`). Any new section that shows a staff member's leave balance or paid/LWP split must use it. Nothing in this project is a money amount; "paid" and "LWP" only label days against the leave balance.
- Test helper pitfall: service calls take the actor as a **User** (`profile.user`), while helper methods such as `accept(person, day)` take a profile.
- `department.staff` (related name) not `department.objects`; permission checks take the **actor**, not the record.
- SQLite does not honour `select_for_update` and compares text case-sensitively; keep code PostgreSQL-ready.
- `bulk_create` and `.update()` skip validation; validate in services.
- Template variables cannot start with an underscore; the general error key is `"form"`.
- A test assertion that can never fail is worse than none: after writing tests, break the rule on purpose and check a test fails (every day's tests were mutation-checked this way). SQLite ignores `select_for_update`, so locking is asserted by checking the call, and the real guarantee is the database constraint.
- Django's test runner forces `DEBUG=False`, so management-command tests that need it use `@override_settings(DEBUG=True)`.
- Never assert exact HTML whitespace in tests (use `assertRegex`); Windows line endings and editors change it.
- A migration for a changed model must be regenerated, not edited: run `makemigrations leaves`; Django makes 0001 or 0002 as needed.
- Uniqueness is only checked after field validation passes (a format error hides a duplicate error until fixed).
