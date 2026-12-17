import frappe
from erpnext.manufacturing.doctype.bom.bom import BOM
from frappe.utils import flt


def set_worker_standard_time(doc, method=None):
    for row in doc.get("operations") or []:
        row.worker_standard_time = flt(row.get("worker")) * flt(row.get("time_in_mins"))


def _operation_hour_rate(row):
    return flt(flt(row.basic_cost) + flt(row.wage) * flt(row.worker), 0)


def set_operation_hour_rates(doc, method=None):
    rates_changed = False

    for row in doc.get("operations") or []:
        hour_rate = _operation_hour_rate(row)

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

        set_worker_standard_time(self)

        # Match the v12 BOM form calculation, including zero rates and times.
        self.operating_cost = self.base_operating_cost = 0
        conversion = flt(self.conversion_rate)
        for row in self.operations:
            if {"basic_cost", "wage", "worker"}.issubset(fields):
                row.hour_rate = _operation_hour_rate(row)
            row.base_hour_rate = flt(row.hour_rate) * conversion
            row.operating_cost = flt(flt(row.hour_rate) * flt(row.time_in_mins) / 60.0, 2)
            row.base_operating_cost = flt(row.operating_cost * conversion, 2)
            self.operating_cost += row.operating_cost
            self.base_operating_cost += row.base_operating_cost
