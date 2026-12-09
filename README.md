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
* Built from the *VSCLMS Development Guide* (`docs/VSCLMS_Development_Guide.pdf`). Every choice the guide
  left open is written down in `docs/DECISIONS.md`.

Stakeholder rules this project follows: **no Django Admin** and **no Django forms library** (plain HTML forms,
checked on the server). Django's built-in authentication, sessions and CSRF protection are used.

---

## 1. Requirements

* Python 3.12 or newer
* [`uv`](https://docs.astral.sh/uv/) for packages (`uv.lock` pins the exact versions, including Django 6.1)
* SQLite (built in).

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
4. **Staff**: create each person (login and profile together). Create the **Principal** and one **HOD per
   department**. A department needs an active head before its staff can apply.
5. **Balances**: set each person's allowance per leave type and year.
6. **Holidays**: add them per academic year.
7. **Policy**: weekly offs (Sunday is always off; Saturday counts as a working day unless you switch it off here),
   how a head's own leave is routed, whether reversal may include today, and so on.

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
| Reports | Own summary | Own department | Whole institution | Whole institution |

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
| `/` | Dashboard: decisions waiting, balances, upcoming leave, cover asked of you, recent alerts |
| `/leaves/apply/` | Apply (form, then a day-by-day preview, then submit) |
| `/leaves/mine/` | My leaves and balances |
| `/leaves/<id>/` | One leave: days, paid/LWP split, cover, history, and the actions you may take |
| `/workload/` | Workload inbox: cover asked of you, accept or reject |
| `/hod/`, `/principal/` | Review queues (the Principal's shows the balance effect of approving) |
| `/reports/` | Reports (see below) |
| `/notifications/` | In-app alerts |
| `/audit/` | Audit trail (administrator only) |
| `/setup/...` | Years, holidays, departments, designations, leave types, staff, balances, policy |

### Timetable, cover table and transfers

* **Timetable** (administrator, Setup > Timetable): weekly lectures per person, Monday to Saturday, a lab is one lecture with a longer time. Add by form, import or download CSV (`employee_id, weekday, start_time, end_time, subject, class_name`). The demo seed adds a timetable for the demo staff.
* **Cover table**: after applying, the leave page lists every lecture on the leave dates (date, lecture time, colleague dropdown). Only free colleagues from your own department can be chosen. The leave goes to review only when every lecture has an accepted colleague. A person with no timetable keeps the whole-date cover.
* **Locking**: accepted cover can't be rejected or cancelled by the colleague or the applicant; cover on an approved leave is locked. Both rules are enforced in the services, not only on the screens.
* **Transfer requests**: the covering colleague asks (inbox > Request transfer) for today or a later lecture; the applicant's head, the Principal or the administrator decides (Transfer requests in the sidebar); the new colleague then accepts.

## 7. Reports

Five reports at `/reports/`, each with filters and a CSV download:

1. Staff leave summary (balance next to the day figures, with a "paid equals used" check)
2. Department usage and applications still waiting
3. Monthly leave (grouped by the date of each day)
4. Leave without pay by person and day
5. Workload distribution, including transfer history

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
  `config/settings.py` and make sure people have email addresses.

## 9. Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DJANGO_SECRET_KEY` | a development value | Must be set to a long random value outside development |
| `DJANGO_DEBUG` | `1` | Set to `0` outside development |
| `DJANGO_DEFAULT_FROM_EMAIL` | `VSCLMS <no-reply@localhost>` | Sender of emails |
| `VSCLMS_SITE_URL` | `http://127.0.0.1:8000` | Used for links inside emails |

`ALLOWED_HOSTS`, the database and `MAILERS` are set in `config/settings.py`. Time zone is `Asia/Kolkata`.

## 10. Tests

```powershell
uv run python manage.py test
uv run python manage.py test --parallel 4     # faster
```

The suite has **1241 tests** and takes well under a minute. It covers the rules, permissions for every role,
every status transition, the day engine, final approval and reversal (including retries), cover, edit, delete,
transfer, notifications, the audit trail and the reports (figures counted by hand). The repository also has a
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
reports/     the five reports and CSV export
templates/   all pages (Bootstrap 5)
docs/        guide, decisions (DECISIONS.md), diagrams, handoff notes
```

Business rules live in `services`-style modules (for example `leaves/final_approval.py`, `leaves/workload.py`,
`leaves/transfer.py`), not in views or templates, and every state change runs in a transaction.

## 14. More documentation

* `docs/DECISIONS.md`: every rule the guide left open and the choice made (D7 to D64, and the G items).
* `docs/VSCLMS_Development_Guide.pdf`: the original requirements.
