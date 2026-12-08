"""Staff upload from a CSV file (changes request section 1, decisions D68 and D69).

Two steps, all or nothing: the file is read and **every row is checked** without writing anything, the
result is shown as a table, and only a file with no problem can be imported. The import runs each row
through ``create_staff``, so every rule of the Add Staff form (one Principal, one head per department,
password policy, unique username and employee ID) applies unchanged, all in one transaction.
"""
import csv
import io
import logging
from dataclasses import dataclass, field

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils.crypto import get_random_string

from core import audit
from core.permissions import require_administrator
from core.validation import CONFLICT_MESSAGE, DomainError

from . import passwords, services
from .models import Department, Designation, StaffProfile

User = get_user_model()
logger = logging.getLogger("vsclms.setup")
Role = StaffProfile.Role

MAX_BYTES = 1024 * 1024
MAX_ROWS = 500
REQUIRED = ("username", "first_name", "employee_id", "department")
COLUMNS = (
    "username", "first_name", "last_name", "email", "employee_id", "department",
    "designation", "role", "phone", "joined_on", "password",
)
EMAIL_TAKEN = "Another account already uses this email address."
EXAMPLE = {
    "username": "asha.k", "first_name": "Asha", "last_name": "Kulkarni", "email": "asha@example.edu",
    "employee_id": "E001", "department": "Physics", "designation": "Lecturer", "role": "STAFF",
    "phone": "", "joined_on": "2024-06-01", "password": "",
}


@dataclass
class RowResult:
    number: int                      # the line in the file (the header is line 1)
    raw: dict
    errors: list = field(default_factory=list)
    generated_password: bool = False

    @property
    def ok(self):
        return not self.errors

    @property
    def name(self):
        return f"{self.raw.get('first_name', '')} {self.raw.get('last_name', '')}".strip()


# ----------------------------------------------------------------------- reading
def template_csv():
    """A header line and one example row, for the administrator to start from."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    writer.writerow([EXAMPLE[c] for c in COLUMNS])
    return "\ufeff" + out.getvalue()


def _header(name):
    return (name or "").strip().lower().replace(" ", "_")


def parse_upload(content):
    """Turn the uploaded bytes into a list of rows (dicts of text). File-level problems raise DomainError."""
    if not content:
        raise DomainError({"file": "The file is empty."})
    if len(content) > MAX_BYTES:
        raise DomainError({"file": "The file is larger than 1 MB."})
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise DomainError({"file": "The file must be a UTF-8 CSV file (in Excel: Save as CSV UTF-8)."}) from None
    reader = csv.reader(io.StringIO(text))
    try:
        header_line = next(reader)
    except StopIteration:
        raise DomainError({"file": "The file is empty."}) from None
    headers = [_header(h) for h in header_line]
    if len(headers) == 1 and (";" in headers[0] or "\t" in headers[0]):
        raise DomainError({"file": "Separate the columns with commas, not semicolons or tabs."})
    missing = [c for c in REQUIRED if c not in headers]
    if missing:
        raise DomainError({"file": "Missing column(s): " + ", ".join(missing) + ". Download the template to see the layout."})
    unknown = [h or "(blank)" for h in headers if h not in COLUMNS]
    if unknown:
        raise DomainError({"file": "Unknown column(s): " + ", ".join(unknown) + ". Download the template to see the layout."})
    if len(set(headers)) != len(headers):
        raise DomainError({"file": "A column appears twice in the header line."})
    rows = []
    for index, cells in enumerate(reader, start=2):
        if not any(c.strip() for c in cells):
            continue  # blank line
        row = {h: "" for h in COLUMNS}
        row.update({h: (cells[i].strip() if i < len(cells) else "") for i, h in enumerate(headers)})
        row["_extra"] = len(cells) > len(headers) and any(c.strip() for c in cells[len(headers):])
        row["_line"] = index
        rows.append(row)
        if len(rows) > MAX_ROWS:
            raise DomainError({"file": f"The file has more than {MAX_ROWS} rows. Split it into smaller files."})
    if not rows:
        raise DomainError({"file": "The file has a header line but no staff rows."})
    return rows


# ---------------------------------------------------------------------- checking
def _lookup(model, field_name, value, label, errors, key):
    if not value:
        return None
    found = model.objects.filter(**{f"{field_name}__iexact": value}).first()
    if found is None:
        errors.append(f"Unknown {label} “{value}”.")
    return found


def _form_data(row, department, designation, password):
    return {
        "username": row["username"], "first_name": row["first_name"], "last_name": row["last_name"],
        "email": row["email"], "password": password, "password2": password,
        "employee_id": row["employee_id"], "department": str(department.pk) if department else "",
        "designation": str(designation.pk) if designation else "",
        "role": row["role"] or Role.STAFF, "phone": row["phone"], "joined_on": row["joined_on"],
    }


def check_rows(rows):
    """Check every row the way Add Staff would, plus the clashes inside the file. Writes nothing."""
    results = []
    seen = {"username": {}, "employee_id": {}, "email": {}}
    heads, principals = {}, []
    for row in rows:
        result = RowResult(number=row["_line"], raw={c: row.get(c, "") for c in COLUMNS})
        results.append(result)
        errors = result.errors
        if row.get("_extra"):
            errors.append("This row has more values than the header has columns.")
        department = _lookup(Department, "name", row["department"], "department", errors, "department")
        designation = _lookup(Designation, "title", row["designation"], "designation", errors, "designation")
        role = (row["role"] or Role.STAFF).upper()
        result.raw["role"] = role
        if role not in Role.values:
            errors.append(f"Role must be one of {', '.join(Role.values)}.")
        generated = not row["password"]
        result.generated_password = generated
        if generated and not row["email"]:
            errors.append("Email is required when no password is given (the person gets a link to choose one).")
        password = row["password"] or get_random_string(20)
        data = _form_data(row, department, designation, password)
        data["role"] = role
        cleaned = None
        try:
            cleaned, _pw = services._clean_new_staff(data)
        except DomainError as exc:
            errors.extend(exc.errors.values())
        if cleaned:
            try:
                services._ensure_staff_unique(cleaned)
            except DomainError as exc:
                errors.extend(exc.errors.values())
            if cleaned["email"] and User.objects.filter(email__iexact=cleaned["email"]).exists():
                errors.append(EMAIL_TAKEN)
            try:
                services._check_role_rules(cleaned["role"], cleaned["department"])
            except DomainError as exc:
                errors.extend(exc.errors.values())
        # clashes between rows of the same file (case-insensitive, like the database check)
        for key, value, message in (
            ("username", row["username"], "This username appears on row {n} as well."),
            ("employee_id", row["employee_id"], "This employee ID appears on row {n} as well."),
            ("email", row["email"], "This email address appears on row {n} as well."),
        ):
            if not value:
                continue
            earlier = seen[key].get(value.lower())
            if earlier is not None:
                errors.append(message.format(n=earlier))
            else:
                seen[key][value.lower()] = result.number
        if role == Role.PRINCIPAL:
            if principals:
                errors.append(f"Only one Principal is allowed; row {principals[0]} is already one.")
            principals.append(result.number)
        if role == Role.HOD and department is not None:
            if department.pk in heads:
                errors.append(f"Row {heads[department.pk]} is already the head of {department.name}.")
            else:
                heads[department.pk] = result.number
        result.errors = list(dict.fromkeys(errors))  # drop repeats, keep the order
    return results


def summarize(results):
    bad = [r for r in results if not r.ok]
    return {"total": len(results), "bad": len(bad), "good": len(results) - len(bad)}


# --------------------------------------------------------------------- importing
def import_rows(*, rows, actor, filename=""):
    """Check again, then create every person in one transaction. Returns ``{created, welcomed}``.

    Raises DomainError (with ``results``) if anything is wrong, in which case nobody is created.
    """
    require_administrator(actor)
    results = check_rows(rows)
    if any(not r.ok for r in results):
        error = DomainError({"form": "The file has problems, nobody was imported."})
        error.results = results
        raise error
    created = []
    try:
        with transaction.atomic():
            for row, result in zip(rows, results):
                password = row["password"] or get_random_string(20)
                data = _form_data(
                    row,
                    Department.objects.get(name__iexact=row["department"]),
                    Designation.objects.filter(title__iexact=row["designation"]).first() if row["designation"] else None,
                    password,
                )
                data["role"] = result.raw["role"]
                created.append((services.create_staff(data=data, actor=actor), result.generated_password))
            audit.record(
                "STAFF_IMPORTED", actor=actor, target=f"CSV import: {len(created)} staff",
                remarks=(filename or "")[:100], after={"count": len(created)},
            )
    except IntegrityError:
        raise DomainError({"form": CONFLICT_MESSAGE}) from None
    except DomainError as exc:  # a rule broke between the check and the write: nothing was kept
        raise DomainError({"form": "Row could not be saved, nobody was imported: " + exc.message}) from None
    welcomed = 0
    for profile, generated in created:
        if generated:
            transaction.on_commit(lambda u=profile.user: passwords.send_welcome(u), robust=True)
            welcomed += 1
    logger.info("staff import count=%s by=%s", len(created), actor.pk)
    return {"created": len(created), "welcomed": welcomed}
