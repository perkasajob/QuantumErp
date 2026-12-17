import frappe
from frappe.utils import flt, now_datetime


def update_routing_basic_cost(doc, method=None):
    """Sync enabled Routing operations after Workstation calculates its hourly rate."""
    if not frappe.get_meta("BOM Operation").has_field("basic_cost"):
        return

    frappe.db.sql("""
        UPDATE `tabBOM Operation` op
        INNER JOIN `tabRouting` r ON r.name = op.parent
        SET op.basic_cost = %(rate)s,
            op.modified = %(now)s, op.modified_by = %(user)s,
            r.modified = %(now)s, r.modified_by = %(user)s
        WHERE op.parenttype = 'Routing'
          AND op.parentfield = 'operations'
          AND op.workstation = %(workstation)s
          AND r.disabled = 0
          AND (op.basic_cost IS NULL OR op.basic_cost <> %(rate)s)
    """, {
        "workstation": doc.name,
        "rate": flt(doc.hour_rate),
        "now": now_datetime(),
        "user": frappe.session.user,
    })
