"""Department-wise balances (changes request section 3): every active staff member against every
active leave type for one academic year. A person with no balance row shows 0 (decision G6); nothing is
written to show it."""
from decimal import Decimal

from django.db.models import Q

from academics.models import LeaveType
from accounts.models import StaffProfile

from .models import StaffLeaveBalance

ZERO = Decimal("0")


def build(year, *, department_id=None, leave_type_id=None, q=""):
    """Returns ``{leave_types, departments, summary}``.

    Each department is ``{department, rows, totals}``; each row is ``{staff, cells}`` and each cell is
    ``{leave_type, balance, total, used, remaining, is_set}``. ``totals`` has one total/used/remaining
    per leave type, in the same order as ``leave_types``.
    """
    leave_types = list(LeaveType.objects.filter(is_active=True).order_by("name"))
    if leave_type_id:
        leave_types = [t for t in leave_types if t.pk == leave_type_id]
    staff = StaffProfile.objects.select_related("user", "department").filter(is_active=True)
    if department_id:
        staff = staff.filter(department_id=department_id)
    if q:
        staff = staff.filter(
            Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q)
            | Q(user__username__icontains=q) | Q(employee_id__icontains=q)
        )
    staff = list(staff.order_by("department__name", "user__first_name", "user__last_name", "user__username"))
    balances = {
        (b.staff_id, b.leave_type_id): b
        for b in StaffLeaveBalance.objects.filter(
            academic_year=year, staff__in=staff, leave_type__in=leave_types,
        )
    }
    departments, by_pk = [], {}
    for person in staff:
        block = by_pk.get(person.department_id)
        if block is None:
            block = {"department": person.department, "rows": [], "totals": [
                {"total": ZERO, "used": ZERO, "remaining": ZERO} for _ in leave_types
            ]}
            by_pk[person.department_id] = block
            departments.append(block)
        cells = []
        for index, leave_type in enumerate(leave_types):
            balance = balances.get((person.pk, leave_type.pk))
            total = balance.total if balance else ZERO
            used = balance.used if balance else ZERO
            remaining = balance.remaining if balance else ZERO
            cells.append({
                "leave_type": leave_type, "balance": balance, "total": total, "used": used,
                "remaining": remaining, "is_set": balance is not None,
            })
            block["totals"][index]["total"] += total
            block["totals"][index]["used"] += used
            block["totals"][index]["remaining"] += remaining
        block["rows"].append({"staff": person, "cells": cells})
    return {
        "leave_types": leave_types,
        "departments": departments,
        "summary": {
            "departments": len(departments),
            "staff": len(staff),
            "unset": sum(1 for d in departments for r in d["rows"] for c in r["cells"] if not c["is_set"]),
        },
    }
