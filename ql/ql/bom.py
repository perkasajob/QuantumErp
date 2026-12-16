import frappe
from erpnext.manufacturing.doctype.bom.bom import BOM
from frappe.utils import flt


def set_operation_hour_rates(doc, method=None):
    rates_changed = False

    for row in doc.get("operations") or []:        
        hour_rate = flt(flt(row.basic_cost) + flt(row.wage) * flt(row.worker), 0)

        if row.hour_rate != hour_rate:
            row.hour_rate = hour_rate
            rates_changed = True

    if rates_changed:
        doc.calculate_cost()


class QLBOM(BOM):
    def get_routing(self):
        super().get_routing()
        if not self.routing or not self.operations:
            return

        meta = frappe.get_meta("BOM Operation")
        fields = [
            df.fieldname for df in meta.get_custom_fields()
            if not df.get("no_copy")
            and df.fieldtype not in frappe.model.no_value_fields
            and df.fieldtype != "Password"
        ]
        if not fields:
            return

        # Match the ordering and filters used by ERPNext v12.
        rows = frappe.get_all(
            "BOM Operation",
            filters={"parenttype": "Routing", "parent": self.routing},
            fields=["idx"] + fields,
            order_by="idx",
        )
        if len(rows) != len(self.operations):
            frappe.throw("Routing operations changed. Please reload the routing.")

        for source, target in zip(rows, self.operations):
            for field in fields:
                target.set(field, source.get(field))
