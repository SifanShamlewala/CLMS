"""The words and layout of notification emails (changes request section 9).

Every email has a clear subject, the person's name, the leave (who, what, dates, current status), the lectures
involved when there are any, what to do next and a link. A plain-text and an HTML version are sent together.
Nothing here changes data; it only reads.
"""
from django.template.loader import render_to_string

from .models import LeaveWorkload, Notification

Kind = Notification.Kind
WStatus = LeaveWorkload.Status

# What the reader should do next, by kind of alert.
ACTIONS = {
    Kind.REVIEW_NEEDED: "Open the review queue, check the days and the cover, then approve or reject. A rejection needs remarks.",
    Kind.COVER_REQUESTED: (
        "Open your workload inbox and accept or reject each request. A rejection needs remarks and rejects the leave. "
        "Once you accept you cannot reject it, but you can ask for a transfer if you cannot do it."
    ),
    Kind.COVER_ANSWERED: "Nothing to do unless someone rejected: open the leave to see the answer.",
    Kind.COVER_CLOSED: "No action needed. The request was closed.",
    Kind.LEAVE_PROGRESS: "No action needed. You can follow the progress on the leave page.",
    Kind.LEAVE_APPROVED: "No action needed. Open the leave to see which days are paid and which are without pay.",
    Kind.LEAVE_REJECTED: "Open the leave to read the remarks. You can apply again with changes.",
    Kind.LEAVE_CANCELLED: "No action needed.",
    Kind.DAYS_REVERSED: "No action needed. Open the leave to see which days were reversed.",
    Kind.HOLIDAY_ADJUSTED: "No action needed. Open the leave to see how the days changed.",
    Kind.TRANSFER_REQUESTED: "Open the transfer requests page to see the request and, if it is yours to decide, approve or reject it.",
    Kind.TRANSFER_DECIDED: "No action needed, unless you are asked to accept the cover: then open your workload inbox.",
    Kind.LEAVE_SUBMITTED: "No action needed. You will be told when each step is done.",
    Kind.BALANCE_UPDATED: "No action needed. You can see your balances on your dashboard.",
    Kind.COVER_COMPLETED: "No action needed. All cover is accepted and the leave has moved on to review.",
    Kind.WORKLOAD_CONFLICT: "Please arrange another colleague (ask for a transfer) for the lectures listed below.",
}
LECTURE_KINDS = {
    Kind.COVER_REQUESTED, Kind.COVER_ANSWERED, Kind.COVER_CLOSED, Kind.TRANSFER_REQUESTED, Kind.TRANSFER_DECIDED,
    Kind.COVER_COMPLETED, Kind.WORKLOAD_CONFLICT, Kind.REVIEW_NEEDED,
}
MAX_LINES = 12


def name_of(profile):
    return profile.user.get_full_name() or profile.user.get_username()


def subject_for(row):
    """'[VSCLMS] A leave is waiting for your decision (leave #12)'."""
    suffix = f" (leave #{row.leave_id})" if row.leave_id else ""
    return f"[VSCLMS] {row.title}{suffix}"[:200]


def lecture_lines(row):
    """The cover duties the email is about: the reader's own if they have any on this leave, else all that are live."""
    if row.leave_id is None or row.kind not in LECTURE_KINDS:
        return []
    rows = LeaveWorkload.objects.filter(
        leave_day__leave_id=row.leave_id, is_deleted=False, status__in=(WStatus.PENDING, WStatus.ACCEPTED),
    ).select_related("assigned_staff__user").order_by("date", "start_time", "id")
    own = [r for r in rows if r.assigned_staff.user_id == row.recipient_id]
    shown = own or list(rows)
    lines = []
    for item in shown[:MAX_LINES]:
        when = f"{item.date:%a %d %b %Y}"
        if item.lecture_label:
            when += f", {item.start_time:%H:%M} to {item.end_time:%H:%M}, {item.lecture_label}"
        else:
            when += ", whole day"
        lines.append({"text": when, "who": name_of(item.assigned_staff), "status": item.get_status_display()})
    extra = max(len(shown) - MAX_LINES, 0)
    return lines + ([{"text": f"and {extra} more", "who": "", "status": ""}] if extra else [])


def leave_details(leave):
    if leave is None:
        return None
    applicant = leave.applicant
    counted = leave.total_days_counted
    return {
        "number": leave.pk,
        "type": leave.leave_type.name,
        "applicant": name_of(applicant),
        "department": applicant.department.name,
        "employee_id": applicant.employee_id,
        "dates": f"{leave.start_date:%a %d %b %Y} to {leave.end_date:%a %d %b %Y}",
        "days": f"{counted.normalize():f}" if counted is not None else "",
        "status": leave.get_status_display(),
    }


def build(row, link):
    """Returns ``(subject, text, html)`` for a notification row."""
    context = {
        "name": row.recipient.get_full_name() or row.recipient.get_username(),
        "message": row.message,
        "title": row.title,
        "leave": leave_details(row.leave) if row.leave_id else None,
        "lectures": lecture_lines(row),
        "action": ACTIONS.get(row.kind, ""),
        "link": link,
    }
    return (
        subject_for(row),
        render_to_string("email/notification.txt", context),
        render_to_string("email/notification.html", context),
    )
