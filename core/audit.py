"""One door for the audit trail (decision D17, spec section 13).

Every recorded event is a row in ``LeaveApprovalLog`` written inside the caller's
transaction, so the change and its record stand or fall together. The same event is
also printed to the console log, as it was before Day 11.

``core`` does not depend on ``leaves``, so the model is imported when it is needed.
"""
import json
import logging

from django.core.serializers.json import DjangoJSONEncoder

logger = logging.getLogger("vsclms.audit")
MAX_REMARKS = 300
MAX_TARGET = 120


def _plain(value):
    """Make dates and decimals into plain JSON now, so a bad value fails here and not at save time."""
    if value is None:
        return None
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def record(action, *, actor=None, leave=None, target="", remarks="", before=None, after=None):
    """Write one audit row and return it. Never pass passwords or other secrets in before/after."""
    from leaves.models import LeaveApprovalLog

    if action not in LeaveApprovalLog.Action.values:
        raise ValueError(f"Unknown audit action: {action!r}")
    row = LeaveApprovalLog.objects.create(
        leave=leave, action_by=actor, action=action, target=(target or "")[:MAX_TARGET],
        remarks=(remarks or "")[:MAX_REMARKS], before=_plain(before), after=_plain(after),
    )
    logger.info(
        "audit action=%s leave=%s target=%r by=%s",
        action, getattr(leave, "pk", None), target, getattr(actor, "pk", None),
    )
    return row
