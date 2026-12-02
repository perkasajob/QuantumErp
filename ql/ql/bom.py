from frappe.utils import flt


def set_operation_hour_rates(doc, method=None):
    rates_changed = False

    for row in doc.get("operations") or []:
        precision = row.precision("hour_rate")
        hour_rate = flt(
            flt(row.basic_cost) + flt(row.wage) * flt(row.worker),
            precision,
        )

        if row.hour_rate != hour_rate:
            row.hour_rate = hour_rate
            rates_changed = True

    if rates_changed:
        doc.calculate_cost()