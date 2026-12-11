# VSCLMS: College Leave Management System

A role-based Django web application for college staff leave. A leave goes from application,
through workload cover, head-of-department review and Principal approval, to a final balance
posting, with reports, notifications and a full audit trail.

* Roles: **STAFF**, **HOD** (head of department), **PRINCIPAL** (only one), plus the **administrator**
  (a Django superuser who sets everything up).
* Every requested date is its own `LeaveDay` record. Day counts, paid and unpaid (LWP) totals,
  deductions, reversals and reports are all worked out from those records.
* Paid balance is deducted only at final approval, exactly once. Leave without pay (LWP) is never deducted.
  Not having enough balance never blocks an application: the days simply become LWP.
* Past and future leave follow the same workflow. The Principal's own leave is approved automatically.


Stakeholder rules this project follows: **no Django Admin** and **no Django forms library** (plain HTML forms,
checked on the server). Django's built-in authentication, sessions and CSRF protection are used.

---

## 1. Requirements

* Python 3.12 or newer
* [`uv`](https://docs.astral.sh/uv/) for packages (`uv.lock` pins the exact versions, including Django 6.1)
* **ReportLab** (PDF reports). If your `pyproject.toml` and `uv.lock` do not list it yet, run
  `uv add reportlab` once. `requirements.txt` already includes it.
* SQLite (built in).
* A browser with internet access for the dashboards: charts use Chart.js and the layout uses Bootstrap, both
  loaded from a CDN. Without internet the charts are empty, but each one has a "Show the numbers" table.

## 2. Install and run

```powershell
uv sync                                  # install the pinned packages
uv run python manage.py migrate          # create the database (db.sqlite3)
uv run python manage.py createsuperuser  # the administrator account
uv run python manage.py runserver
```

Open <http://127.0.0.1:8000/> and sign in.

To get a pinned `requirements.txt` for another tool, run `uv export --no-hashes > requirements.txt`.

### Demo data (local testing only)

```powershell
uv run python manage.py seed_demo --password "<a password>"
```

* Works only when `DJANGO_DEBUG` is on, and refuses otherwise.
* Safe to run again: it never overwrites existing data or balances.
* Everything it creates is labelled as demo (usernames start with `demo_`, employee IDs with `DEMO-`).
  Never present it as real institutional data.

| Username | Role | Department | CL balance |
|---|---|---|---|
| `demo_principal` | Principal | Demo Administration | 12 |
| `demo_hod_cs` | HOD | Demo Computer Science | 12 |
| `demo_hod_maths` | HOD | Demo Mathematics | 12 |
| `demo_staff1` | Staff | Demo Computer Science | 0 |
| `demo_staff2` | Staff | Demo Computer Science | 0.5 |
| `demo_staff3` | Staff | Demo Mathematics | 10 |
| `demo_staff4` | Staff | Demo Mathematics | 10 |

All of them share the password you chose. The command also creates the 2026-27 academic year, holidays,
leave types (CL, EL) and balances. Delete demo accounts before real use.

## 3. Setting up real data

The administrator signs in and uses the **Setup** screens (there is no Django Admin). Suggested order:

1. **Academic years**: create the year and **activate** it (only one year is active; leave must fall inside it).
2. **Leave types** (for example CL, EL, ML, DL).
3. **Departments** and **Designations**.
4. **Staff**: create each person one by one with the form, **or upload a CSV file** (`Setup > Staff > Import`). Create the
   **Principal** and one **HOD per department**. A department needs an active head before its staff can apply.
5. **Balances**: `Setup > Balances` lists every department's staff with each leave type (a person with no balance
   shows 0). Set one balance with the form, or **upload a CSV file** of totals.
6. **Holidays**: add them per academic year with the form, or tick dates on the **calendar** (`Setup > Holidays > Calendar`).
7. **Timetable**: each teacher's weekly lectures (`Setup > Timetable`), by form or CSV. Needed for the lecture cover table.
8. **Policy**: weekly offs (Sunday is always off; Saturday counts as a working day unless you switch it off here),
   how a head's own leave is routed, whether reversal may include today, and so on.

### CSV imports

All three imports (staff, balances, timetable) work the same way: **upload, check, confirm**.

* The file is checked first and every row is shown in a table with its own errors (row number and reason).
  Nothing is saved until you confirm, and if any row has a problem **nothing** is applied.
* Files must be UTF-8 CSV (in Excel: *Save as CSV UTF-8*), comma separated, at most 1 MB. A template can be
  downloaded on each import page; balances and the timetable can also be downloaded as CSV and uploaded again.
* The rules of the single-person forms still apply to every row (one Principal, one head per department,
  a balance can't go below what was used, no overlapping lectures, and so on), and every change is audited.
* Staff: a blank password creates a random temporary one and emails a reset link, so the person needs an email address.

## 4. Who can do what

| Action | Staff | HOD | Principal | Administrator |
|---|---|---|---|---|
| Apply for leave, edit, delete, cancel their own | Yes | Yes | Yes | Only with a staff profile |
| Ask colleagues to cover | Own leave | Own leave | n/a (no cover needed) | No |
| Accept or reject cover asked of them | Yes | Yes | Yes | Only as an assignee |
| Approve or reject at the head stage | No | Own department, never own leave | Only a head's own leave | No |
| Final approval or rejection | No | No | Yes | No |
| Reverse approved days | No | No | Yes | No |
| Hand approved cover over to another colleague | No | Own department, not own leave | Yes | Yes |
| Setup, balances, holidays, policy | No | No | No | Yes |
| Audit page | No | No | No | Yes |
| Request a transfer of cover they accepted | Yes | Yes | Yes | No |
| Decide a transfer request | No | Own department, never own leave | Yes, except own leave | Yes |
| Reports | Own leave, balance, holidays | Own department | Whole institution | Whole institution |
| Dashboard analytics | Own figures | Own department | Whole institution | Whole institution |
| Email history | No | No | No | Yes |
| Change own password | Yes | Yes | Yes | Yes |

All of this is enforced on the server in every view and service. Hiding a link is never the protection.

## 5. How a leave moves

```
Applicant submits
      |
WORKLOAD_PENDING  --any cover rejected-->  REJECTED
      |  (every counted date has cover and all accepted, or no cover needed)
HOD_PENDING       --head rejects------->   REJECTED
      |
PRINCIPAL_PENDING --Principal rejects-->   REJECTED
      |  (final approval: balance rechecked and deducted in one transaction)
APPROVED  --Principal reverses future days--> those days REVERSED (paid part restored)
```

* The Principal's own leave is approved automatically when submitted.
* A head's own leave skips the head stage (default) and goes to the Principal.
* **Edit**: the applicant only, only while WORKLOAD_PENDING. Changing the days closes the cover requests.
* **Delete**: the applicant only, only while nobody has acted (no colleague has answered). The leave
  disappears and its dates are free again.
* **Cancel**: under the same no-action rule. The leave stays on the list as cancelled.
* **Hand over cover**: after approval, the applicant's head, the Principal or the administrator can move
  accepted cover for today or later to another colleague. The new colleague accepts or rejects from their inbox.
  The old request is kept as history.
* **A holiday added later**: waiting applications are recalculated. Approved days are only flagged and the
  balance is never changed automatically.

### Counting rules

* Sundays (and any weekly off set in Policy) and holidays are **not counted** (no sandwich rule).
* A day is **paid** only if its whole fraction fits the balance, allocated in date order. Otherwise the whole day
  is LWP. Full day = 1.0, half day = 0.5.
* The figures kept on an application are snapshots. The `LeaveDay` records are the truth.
* Leave across two academic years is not allowed: submit two applications.

## 6. Main screens

| Address | What it is |
|---|---|
| `/` | Dashboard: decisions waiting, balances, upcoming leave, cover asked of you, recent alerts, then **analytics** (KPI cards, charts, tables, filters) for your role |
| `/leaves/apply/` | Apply (form, then a day-by-day preview, then submit) |
| `/leaves/mine/` | My leaves and balances |
| `/leaves/<id>/` | One leave: days, paid/LWP split, cover, history, and the actions you may take |
| `/workload/` | Workload inbox: cover asked of you, accept or reject |
| `/hod/`, `/principal/` | Review queues (the Principal's shows the balance effect of approving) |
| `/transfers/` | Transfer requests waiting for a decision (heads, Principal, administrator) |
| `/reports/` | Reports, grouped by category, each as a page, CSV and PDF (see below) |
| `/notifications/` | In-app alerts |
| `/notifications/emails/` | Email history: sent, failed, skipped, with filters and "send again" (administrator only) |
| `/account/password/` | Change your password (also in the sidebar footer) |
| `/forgot-password/` | Reset a forgotten password by email (link on the login page) |
| `/audit/` | Audit trail (administrator only) |
| `/setup/...` | Years, holidays, departments, designations, leave types, staff, balances, policy |

### Timetable, cover table and transfers

* **Timetable** (administrator, Setup > Timetable): weekly lectures per person, Monday to Saturday, a lab is one lecture with a longer time. Add by form, import or download CSV (`employee_id, weekday, start_time, end_time, subject, class_name`). The demo seed adds a timetable for the demo staff.
* **Cover table**: after applying, the leave page lists every lecture on the leave dates (date, lecture time, colleague dropdown). Only free colleagues from your own department can be chosen. The leave goes to review only when every lecture has an accepted colleague. A person with no timetable keeps the whole-date cover.
* **Locking**: accepted cover can't be rejected or cancelled by the colleague or the applicant; cover on an approved leave is locked. Both rules are enforced in the services, not only on the screens.
* **Transfer requests**: the covering colleague asks (inbox > Request transfer) for today or a later lecture; the applicant's head, the Principal or the administrator decides (Transfer requests in the sidebar); the new colleague then accepts.

### Passwords

* **Change password** (sidebar footer): current password, new password twice, strength checked, you stay signed in.
* **Forgot password** (login page): enter the registered email. The reply is always the same, so nobody can find
  out which addresses exist. A reset link goes to an active account with that email; it works **once** and for
  **one hour**. In development the link is printed in the console. Two accounts sharing an email get no link
  (email addresses must be unique when staff are created or edited).

### Dashboards (analytics)

The dashboard (`/`) keeps its panels (decisions, balances, upcoming leave, cover asked of you, alerts) and adds
an **Analytics** section below them with KPI cards, charts, tables and filters (academic year, leave type,
department, from and to month). Every figure comes from the same code as the reports, so a dashboard and its
report always agree, and a person only sees what their role may read.

* **Administrator**: staff and staff by department, applications and approved/pending/rejected, monthly and yearly
  statistics, department-wise analysis, staff-wise utilisation, available balances, workload distribution, cover
  waiting for an answer, transfer requests, holiday overview.
* **Principal**: the same institution view with the approval queue, department statistics, leave trend,
  workload by department, **workload conflicts and open arrangements**, staff who apply most often, monthly and yearly summaries.
* **Head of department**: the Principal's view limited to the department (workload by person instead of by department).
* **Staff**: my applications, available and used balance, status split, upcoming holidays, my cover duties and their
  status, my transfer requests, my upcoming coverage schedule.

A *workload conflict* is: a colleague covering on a day they are on leave; a colleague covering two overlapping
things on one date; or a leave starting within a week that still has lectures without an accepted colleague.

## 7. Reports

Thirty reports at `/reports/`, in nine categories. Every report has filters (academic year, department, staff
member, leave type, leave status or cover status, date range, where they make sense), a **CSV** download (for Excel)
and a **PDF** download. Both follow the filters you chose, and a wrong filter value is refused, never ignored.

| Category | Reports |
|---|---|
| Staff | Staff list; department-wise staff list; staff details |
| Leave | Staff leave summary; monthly leave; leave without pay; all, approved, rejected and pending applications |
| Leave balance | Staff-wise balance; department-wise balance; leave utilisation |
| Department | Department usage; department-wise leave summary; department-wise staff statistics |
| Workload | Workload distribution; staff-wise workload; department-wise workload |
| Coverage | Lecture coverage details; colleague-wise coverage; pending coverage |
| Transfer | Workload transfer history; pending transfer requests |
| Holiday | Holiday list; monthly holiday calendar |
| Analytical | Monthly trends; yearly trends; leave pattern analysis; workload analysis |

Staff members can open only the reports about their own leave and balance and the holidays; heads see their
department; the Principal and the administrator see everything. AI/ML reports are not part of this system.

**PDF files** are landscape A4 with the institute name and address, the report title, the filters used, the date
range, the date it was made and by whom, a table whose header repeats on every page, and "Page x of y".
Set the name and address with the environment variables `VSCLMS_INSTITUTE_NAME` and `VSCLMS_INSTITUTE_ADDRESS`.
If DejaVu Sans or Arial is installed on the server it is used for the text, so accented names print correctly.

*Workload analysis* marks a person **heavy** when their weekly hours (timetable plus accepted cover) are more than
25 % above the average, and **light** when more than 25 % below. It is a plain count of hours to help planning,
not a prediction, and nothing in the system approves or rejects leave automatically.

Every day figure is added up from `LeaveDay` records and each column has one meaning:
**requested = pending + approved + reversed + rejected/cancelled**, and **approved = paid + without pay**.
Reversed paid days are not counted as used. CSV files are UTF-8 with a byte order mark (Excel reads them
correctly), and text that a spreadsheet could run as a formula is neutralised.

## 8. Notifications and audit

* Every important change writes an audit row **in the same transaction** as the change (append-only; never
  edited or deleted). Passwords are never recorded.
* In-app alerts are written in the same transaction. Emails are sent **after the transaction commits**; a failed
  email is recorded on the alert and never undoes a decision.
* In development emails go to the console. To send real mail, set a real mailer in `MAILERS` in
  `config/settings.py` (for example Django's SMTP backend with host, port, user and password taken from
  environment variables) and make sure people have email addresses.
* Emails are sent for: leave submitted, approved or rejected (also to the Principal and administrators), cover
  asked, accepted or rejected, cover complete, transfer requested, approved or rejected, balance changed, and
  cover conflicts. Each has a clear subject, the person, the dates, the lecture details, the current status and
  what to do next, as text and simple HTML.
* **Email history** (administrator, `/notifications/emails/`): every email with recipient, subject, kind, status
  (sent, failed, skipped), time and error text, filters, and **Send again** for one failed email or for all of them.

## 9. Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DJANGO_SECRET_KEY` | a development value | Must be set to a long random value outside development |
| `DJANGO_DEBUG` | `1` | Set to `0` outside development |
| `DJANGO_DEFAULT_FROM_EMAIL` | `VSCLMS <no-reply@localhost>` | Sender of emails |
| `VSCLMS_SITE_URL` | `http://127.0.0.1:8000` | Used for links inside emails |
| `VSCLMS_INSTITUTE_NAME` | `College Leave Management System` | Printed at the top of every PDF report |
| `VSCLMS_INSTITUTE_ADDRESS` | (empty) | Printed under the name on PDF reports |

`ALLOWED_HOSTS`, the database and `MAILERS` are set in `config/settings.py`. Time zone is `Asia/Kolkata`.

## 10. Tests

```powershell
uv run python manage.py test
uv run python manage.py test --parallel 4     # faster
```

The suite has **1903 tests** and takes about a minute. It covers the rules, permissions for every role,
every status transition, the day engine, final approval and reversal (including retries), cover, edit, delete,
transfer, the timetable and the lecture cover table, transfer requests and the cover lock, the CSV imports,
passwords, notifications and the email history, the audit trail, the thirty reports and their PDF files (figures
counted by hand), and the dashboards, including one test that takes a single leave through every stage and
checks that reports and dashboards follow each change. The repository also has a
test that fails if the Django Admin or Django forms library is ever imported.


## 12. Before using it for real

* Set `DJANGO_DEBUG=0` and a strong `DJANGO_SECRET_KEY`, and fill in `ALLOWED_HOSTS`.
* Serve it over HTTPS and turn on secure cookies.
* Configure a real mail sender if emails are wanted.
* Move to PostgreSQL (section 11) and back the database up regularly.
* Delete all demo accounts and any test users.

## 13. Project layout

```
config/      settings, URLs, rule test (no Admin, no Django forms)
core/        shared validation, permissions, audit writer, helpers, seed_demo command
accounts/    users, staff profiles, departments, designations, login, dashboard
academics/   academic years, holidays, leave types, policy
leaves/      leave models, day engine, apply, workload, approvals, final approval, cancel,
             edit and delete, reversal, transfer, holiday adjustment, notifications, dashboard
reports/     the thirty reports (services.py, more.py), CSV and PDF export, scope rules, dashboard analytics
templates/   all pages (Bootstrap 5)
docs/        guide, decisions (DECISIONS.md), diagrams, handoff notes
```

Business rules live in `services`-style modules (for example `leaves/final_approval.py`, `leaves/workload.py`,
`leaves/transfer.py`), not in views or templates, and every state change runs in a transaction.

## 14. More documentation

* `docs/DECISIONS.md`: every rule the guide left open and the choice made (D7 to D100, and the G items).
