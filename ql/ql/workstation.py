import frappe
from erpnext.manufacturing.doctype.workstation.workstation import Workstation
from frappe.utils import flt, now_datetime


class QLWorkstation(Workstation):
    def update_bom_operation(self):
        """Replace v12's unscoped write to the shared BOM Operation table."""
        meta = frappe.get_meta("BOM Operation")
        if not all(meta.has_field(field) for field in ("basic_cost", "wage", "worker")):
            return

        # Routing uses company currency. Match the whole-unit BOM rate formula.
        # Compare both rates so a save also repairs a previously overwritten rate.
        frappe.db.sql("""
            UPDATE `tabBOM Operation` op
            INNER JOIN `tabRouting` r ON r.name = op.parent
            SET op.basic_cost = %(rate)s,
                op.hour_rate = ROUND(%(rate)s + COALESCE(op.wage, 0) * COALESCE(op.worker, 0), 0),
                op.modified = %(now)s, op.modified_by = %(user)s,
                r.modified = %(now)s, r.modified_by = %(user)s
            WHERE op.parenttype = 'Routing'
              AND op.parentfield = 'operations'
              AND op.workstation = %(workstation)s
              AND r.disabled = 0
              AND (op.basic_cost IS NULL OR op.basic_cost <> %(rate)s
                   OR op.hour_rate IS NULL OR op.hour_rate <>
                      ROUND(%(rate)s + COALESCE(op.wage, 0) * COALESCE(op.worker, 0), 0))
        """, {
            "workstation": self.name,
            "rate": flt(self.hour_rate),
            "now": now_datetime(),
            "user": frappe.session.user,
        })
