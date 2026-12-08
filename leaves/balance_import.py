"""Leave balances from a CSV file (changes request section 3, decisions D69 and D70).

Columns: ``employee_id, leave_type, total``. The academic year and one remark for the audit trail are
chosen on the upload form. Every row is checked first and shown in a table; only a file without a
problem can be applied, all rows in one transaction through ``create_balance`` and ``update_balance``,
so their rules apply unchanged (steps of 0.5, never below what is used, audit rows, ledger entry).
"""
import csv
import io
import logging
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction

from academics.models import LeaveType, PolicyConfig
from accounts.models import StaffProfile
from core.permissions import require_administrator
from core.validation import CONFLICT_MESSAGE, DomainError

from . import services
from .models import StaffLeaveBalance

logger = logging.getLogger("vsclms.setup")

COLUMNS = ("employee_id", "leave_type", "total")
MAX_BYTES = 1024 * 1024
MAX_ROWS = 2000
DANGEROUS = ("=", "+", "-", "@")
ADJUST_OFF = "Balance adjustments are switched off in the policy settings."


@dataclass
class RowResult:
    number: int
    raw: dict
    errors: list = field(default_factory=list)
    action: str = ""            # create, update or unchanged ("" while there are errors)
    staff: object = None
    leave_type: object = None
    balance: object = None
    new_total: object = None
    applied: bool = False

    @property
    def ok(self):
        return not self.errors

    @property
    def current_total(self):
        return self.balance.total if self.balance else None

    @property
    def used(self):
        return self.balance.used if self.balance else None


def template_csv():
    return "\ufeff" + ",".join(COLUMNS) + "\r\nE001,CL,12\r\n"


def export_csv(overview):
    """Every active person against every active leave type with the current total (0 when none is set),
    ready to edit and upload again. Text cells that start like a formula get a leading apostrophe."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for block in overview["departments"]:
        for row in block["rows"]:
            for cell in row["cells"]:
                code = cell["leave_type"].code
                writer.writerow([_safe(row["staff"].employee_id), _safe(code), f"{cell['total']:.1f}".rstrip("0").rstrip(".")])
    return "\ufeff" + out.getvalue()


def _safe(text):
    text = str(text)
    return "'" + text if text.startswith(DANGEROUS) else text


def _unsafe(text):
    """Undo ``_safe`` so a downloaded file can be uploaded again."""
    return text[1:] if text.startswith("'") and text[1:2] in DANGEROUS else text


def parse_upload(content):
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
        header = [(h or "").strip().lower().replace(" ", "_") for h in next(reader)]
    except StopIteration:
        raise DomainError({"file": "The file is empty."}) from None
    if len(header) == 1 and (";" in header[0] or "\t" in header[0]):
        raise DomainError({"file": "Separate the columns with commas, not semicolons or tabs."})
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise DomainError({"file": "Missing column(s): " + ", ".join(missing) + ". Download the template to see the layout."})
    unknown = [h or "(blank)" for h in header if h not in COLUMNS]
    if unknown:
        raise DomainError({"file": "Unknown column(s): " + ", ".join(unknown) + ". Download the template to see the layout."})
    if len(set(header)) != len(header):
        raise DomainError({"file": "A column appears twice in the header line."})
    rows = []
    for number, cells in enumerate(reader, start=2):
        if not any(c.strip() for c in cells):
            continue
        row = {h: (cells[i].strip() if i < len(cells) else "") for i, h in enumerate(header)}
        row["employee_id"] = _unsafe(row["employee_id"])
        row["leave_type"] = _unsafe(row["leave_type"])
        row["_line"] = number
        row["_extra"] = len(cells) > len(header) and any(c.strip() for c in cells[len(header):])
        rows.append(row)
        if len(rows) > MAX_ROWS:
            raise DomainError({"file": f"The file has more than {MAX_ROWS} rows. Split it into smaller files."})
    if not rows:
        raise DomainError({"file": "The file has a header line but no rows."})
    return rows


def check_rows(rows, year):
    """Work out what each row would do. Writes nothing."""
    adjust_on = PolicyConfig.get().admin_adjust_enabled
    staff_by_id = {p.employee_id.lower(): p for p in StaffProfile.objects.select_related("user", "department").filter(is_active=True)}
    types = list(LeaveType.objects.filter(is_active=True))
    by_code = {t.code.lower(): t for t in types}
    by_name = {t.name.lower(): t for t in types}
    existing = {(b.staff_id, b.leave_type_id): b for b in StaffLeaveBalance.objects.filter(academic_year=year)}
    seen = {}
    results = []
    for row in rows:
        result = RowResult(number=row["_line"], raw={c: row.get(c, "") for c in COLUMNS})
        results.append(result)
        errors = result.errors
        if row.get("_extra"):
            errors.append("This row has more values than the header has columns.")
        person = staff_by_id.get(row["employee_id"].lower()) if row["employee_id"] else None
        if not row["employee_id"]:
            errors.append("Employee ID is required.")
        elif person is None:
            errors.append(f"No active staff member has the employee ID “{row['employee_id']}”.")
        leave_type = by_code.get(row["leave_type"].lower()) or by_name.get(row["leave_type"].lower())
        if not row["leave_type"]:
            errors.append("Leave type is required.")
        elif leave_type is None:
            errors.append(f"Unknown or inactive leave type “{row['leave_type']}”.")
        new_total = None
        try:
            new_total = services._total(row["total"])
        except DomainError as exc:
            errors.extend(exc.errors.values())
        result.staff, result.leave_type, result.new_total = person, leave_type, new_total
        if person is not None and leave_type is not None:
            key = (person.pk, leave_type.pk)
            if key in seen:
                errors.append(f"This person and leave type appear on row {seen[key]} as well.")
            else:
                seen[key] = result.number
            result.balance = existing.get(key)
            if new_total is not None and not errors:
                if result.balance is None:
                    result.action = "create"
                elif new_total == result.balance.total:
                    result.action = "unchanged"
                elif new_total < result.balance.used:
                    errors.append(f"Total can't be below the {result.balance.used.normalize():f} days already used.")
                elif not adjust_on:
                    errors.append(ADJUST_OFF)
                else:
                    result.action = "update"
        if errors:
            result.action = ""
        result.errors = list(dict.fromkeys(errors))
    return results


def summarize(results):
    counts = {"total": len(results), "bad": sum(1 for r in results if not r.ok)}
    for action in ("create", "update", "unchanged"):
        counts[action] = sum(1 for r in results if r.action == action)
    return counts


def apply(*, rows, year, remarks, actor):
    """Check again and apply every create/update in one transaction. Returns the results; raises DomainError
    (carrying ``results``) when anything is wrong, in which case nothing was written."""
    require_administrator(actor)
    results = check_rows(rows, year)
    summary = summarize(results)
    problem = None
    if summary["bad"]:
        problem = {"form": "The file has problems, nothing was applied."}
    elif summary["update"] and not (remarks or "").strip():
        problem = {"remarks": "Remarks are required when existing balances change."}
    if problem:
        error = DomainError(problem)
        error.results = results
        raise error
    try:
        with transaction.atomic():
            for result in results:
                if result.action == "create":
                    services.create_balance(data={
                        "staff": str(result.staff.pk), "leave_type": str(result.leave_type.pk),
                        "academic_year": str(year.pk), "total": str(result.new_total),
                    }, actor=actor)
                elif result.action == "update":
                    services.update_balance(balance=result.balance, data={"total": str(result.new_total), "remarks": remarks}, actor=actor)
                else:
                    continue
                result.applied = True
    except IntegrityError:
        raise DomainError({"form": CONFLICT_MESSAGE}) from None
    except DomainError as exc:
        raise DomainError({"form": f"Row {result.number} could not be saved, nothing was applied: {exc.message}"}) from None
    logger.info("balance import year=%s create=%s update=%s by=%s", year.pk, summary["create"], summary["update"], actor.pk)
    return results
