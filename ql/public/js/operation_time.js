;(function () {
    // Both forms load this script in the same Desk session.
    if (frappe.ql_operation_time_registered) return;
    frappe.ql_operation_time_registered = true;

    function calculate(frm, cdt, cdn) {
        const row = locals[cdt][cdn];
        const minutes = flt(row.worker) * flt(row.time_in_mins);
        if (row.worker_standard_time !== minutes) {
            return frappe.model.set_value(cdt, cdn, "worker_standard_time", minutes);
        }
    }

    frappe.ui.form.on("BOM Operation", {
        worker: calculate,
        time_in_mins: calculate,
        operations_add: calculate
    });

    ["BOM", "Routing"].forEach(function (doctype) {
        frappe.ui.form.on(doctype, {
            refresh(frm) {
                const grid = frm.fields_dict.operations.grid;
                if (grid.get_docfield("worker_standard_time")) {
                    grid.toggle_enable("worker_standard_time", false);
                }
            }
        });
    });
})();
