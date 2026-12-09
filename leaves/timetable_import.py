"""Weekly timetable from a CSV file (changes request 4A, decisions D65 and D69).

Columns: ``employee_id, weekday, start_time, end_time, subject, class_name`` (class_name may be empty).
The timetable repeats every week. Every row is checked first and shown in a table; only a file without a
problem can be applied, all rows in one transaction. A row whose person, weekday and start time already
exist changes that lecture; otherwise it adds one. With "replace" ticked, a person's other active lectures
that are not in the file are switched off (kept as history, because cover rows point at them).
"""
import csv
import io
import logging
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction

from accounts.models import StaffProfile
from core import audit
from core.permissions import require_administrator
from core.validation import CONFLICT_MESSAGE, DomainError

from . import timetable
from .models import Lecture

logger = logging.getLogger("vsclms.timetable")

COLUMNS = ("employee_id", "weekday", "start_time", "end_time", "subject", "class_name")
MAX_BYTES = 1024 * 1024
MAX_ROWS = 5000
DANGEROUS = ("=", "+", "-", "@")
DAY_LOOKUP = {name.lower(): number for number, name in timetable.WEEKDAY_NAMES.items()}
DAY_LOOKUP.update({name[:3].lower(): number for number, name in timetable.WEEKDAY_NAMES.items()})


@dataclass
class RowResult:
    number: int
    raw: dict
    errors: list = field(default_factory=list)
    action: str = ""            # create, update or unchanged ("" while there are errors)
    staff: object = None
    lecture: object = None      # the existing lecture this row changes, if any
    cleaned: dict = field(default_factory=dict)

    @property
    def ok(self):
        return not self.errors


def template_csv():
    return (
        "\ufeff" + ",".join(COLUMNS) + "\r\n"
        "E001,Monday,09:00,10:00,Physics,FY BSc\r\n"
        "E001,Monday,14:00,17:00,Physics Lab,SY BSc\r\n"
    )


def export_csv():
    """Every active lecture, ready to edit and upload again."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    rows = Lecture.objects.filter(is_active=True).select_related("staff").order_by(
        "staff__employee_id", "weekday", "start_time"
    )
    for l in rows:
        writer.writerow([
            _safe(l.staff.employee_id), timetable.WEEKDAY_NAMES[l.weekday], f"{l.start_time:%H:%M}",
            f"{l.end_time:%H:%M}", _safe(l.subject), _safe(l.class_name),
        ])
    return "\ufeff" + out.getvalue()


def _safe(text):
    """A cell that starts like a spreadsheet formula gets a leading apostrophe when downloaded."""
    text = str(text)
    return "'" + text if text.startswith(DANGEROUS) else text


def _unsafe(text):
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
        row = {h: _unsafe(cells[i].strip()) if i < len(cells) else "" for i, h in enumerate(header)}
        row["_line"] = number
        row["_extra"] = len(cells) > len(header) and any(c.strip() for c in cells[len(header):])
        rows.append(row)
        if len(rows) > MAX_ROWS:
            raise DomainError({"file": f"The file has more than {MAX_ROWS} rows. Split it into smaller files."})
    if not rows:
        raise DomainError({"file": "The file has a header line but no rows."})
    return rows


def check_rows(rows, replace=False):
    """Work out what each row would do, then check the finished timetable of every person for overlaps.
    Writes nothing."""
    staff_by_id = {
        p.employee_id.lower(): p
        for p in StaffProfile.objects.select_related("user", "department").filter(is_active=True, user__is_active=True)
    }
    existing = {}
    for lecture in Lecture.objects.filter(is_active=True):
        existing[(lecture.staff_id, lecture.weekday, lecture.start_time)] = lecture
    results, seen = [], {}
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
        result.staff = person
        weekday = DAY_LOOKUP.get(row["weekday"].lower())
        if weekday is None:
            errors.append("Weekday must be Monday to Saturday (for example Monday or Mon).")
        cleaned = {"weekday": weekday}
        for name, label in (("start_time", "Start time"), ("end_time", "End time")):
            try:
                cleaned[name] = timetable.parse_time(row[name], name, label)
            except DomainError as exc:
                errors.extend(exc.errors.values())
        if not row["subject"]:
            errors.append("Subject is required.")
        elif len(row["subject"]) > timetable.MAX_SUBJECT:
            errors.append(f"Subject must be at most {timetable.MAX_SUBJECT} characters long.")
        if len(row["class_name"]) > timetable.MAX_CLASS:
            errors.append(f"Class must be at most {timetable.MAX_CLASS} characters long.")
        cleaned.update(subject=row["subject"], class_name=row["class_name"])
        if cleaned.get("start_time") and cleaned.get("end_time") and cleaned["start_time"] >= cleaned["end_time"]:
            errors.append("The end time must be after the start time.")
        result.cleaned = cleaned
        if person is not None and weekday is not None and cleaned.get("start_time"):
            key = (person.pk, weekday, cleaned["start_time"])
            if key in seen:
                errors.append(f"This person has another lecture starting at that time on row {seen[key]}.")
            else:
                seen[key] = result.number
            result.lecture = existing.get(key)
        result.errors = list(dict.fromkeys(errors))
    _check_overlaps(results, existing, replace)
    for result in results:
        if result.ok:
            lecture = result.lecture
            same = lecture is not None and (
                lecture.end_time == result.cleaned["end_time"] and lecture.subject == result.cleaned["subject"]
                and lecture.class_name == result.cleaned["class_name"]
            )
            result.action = "unchanged" if same else ("update" if lecture else "create")
        else:
            result.action = ""
    return results


def _check_overlaps(results, existing, replace):
    """No person may teach two things at once once the file is applied."""
    in_file = {r.staff.pk for r in results if r.staff is not None}
    per_person = {}  # (staff id, weekday) -> [(start, end, label, row number or None)]
    for (staff_id, weekday, start), lecture in existing.items():
        if replace and staff_id in in_file:
            continue  # switched off by this file, so it can't clash
        per_person.setdefault((staff_id, weekday), []).append(
            (lecture.start_time, lecture.end_time, lecture.subject, None, lecture.pk)
        )
    for r in results:
        if r.staff is None or r.cleaned.get("weekday") is None:
            continue
        c = r.cleaned
        if not (c.get("start_time") and c.get("end_time")) or c["start_time"] >= c["end_time"]:
            continue
        bucket = per_person.setdefault((r.staff.pk, c["weekday"]), [])
        # A row that changes an existing lecture replaces it in the timetable.
        if r.lecture is not None:
            bucket[:] = [b for b in bucket if b[4] != r.lecture.pk]
        for start, end, subject, number, _ in bucket:
            if timetable.overlaps(c["start_time"], c["end_time"], start, end):
                where = f"row {number}" if number else "the current timetable"
                r.errors.append(f"This overlaps {subject} ({start:%H:%M} to {end:%H:%M}) in {where}.")
                break
        else:
            bucket.append((c["start_time"], c["end_time"], c["subject"], r.number, None))
        r.errors = list(dict.fromkeys(r.errors))


def summarize(results):
    counts = {"total": len(results), "bad": sum(1 for r in results if not r.ok)}
    for action in ("create", "update", "unchanged"):
        counts[action] = sum(1 for r in results if r.action == action)
    return counts


def apply(*, rows, replace, actor):
    """Check again and apply every row in one transaction. Returns the results; raises DomainError
    (carrying ``results``) when anything is wrong, in which case nothing was written."""
    require_administrator(actor)
    results = check_rows(rows, replace)
    summary = summarize(results)
    if summary["bad"]:
        error = DomainError({"form": "The file has problems, nothing was applied."})
        error.results = results
        raise error
    switched_off = 0
    try:
        with transaction.atomic():
            keep = set()
            for r in results:
                if r.action == "create":
                    keep.add(timetable.write_lecture(None, r.staff, r.cleaned, actor).pk)
                elif r.action == "update":
                    timetable.write_lecture(r.lecture, r.staff, r.cleaned, actor)
                    keep.add(r.lecture.pk)
                elif r.lecture is not None:
                    keep.add(r.lecture.pk)
            if replace:
                stale = Lecture.objects.filter(
                    is_active=True, staff_id__in={r.staff.pk for r in results}
                ).exclude(pk__in=keep)
                switched_off = stale.count()
                stale.update(is_active=False)
            audit.record(
                "TIMETABLE_IMPORTED", actor=actor, target="Timetable CSV",
                after={**summary, "replace": replace, "switched_off": switched_off},
            )
    except IntegrityError:
        error = DomainError({"form": CONFLICT_MESSAGE})
        error.results = results
        raise error from None
    return results
