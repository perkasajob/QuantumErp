// Copyright (c) 2020, Perkasa JoB and Contributors
// License: QL. See license.txt

frappe.ui.form.on('Job Card', {
	setup(frm) {
		frm.set_query('workstation', function() {
			return {
				query: 'ql.ql.job_card.get_workstations',
				filters: {work_order: frm.doc.work_order || ''}
			};
		});
	},

	refresh(frm) {
		frm.set_df_property("total_time_in_mins", "precision", "0");
		const grid = frm.fields_dict.time_logs.grid;
		grid.get_docfield("time_in_mins").precision = "0";
		grid.refresh();
		frm.add_custom_button(__('convert'), function(){
			uom_convert(frm);
		});		
	}
})

function uom_convert(frm){
	frappe.prompt([{
		fieldname: 'density',
		label: __('Density'),
		fieldtype: 'Float',
		'default': 1
	},
	{
		fieldname: 'qty_per_box',
		label: __('Qty per Box'),
		fieldtype: 'Int',
		'default': 1
	}],
	(data) => {
		frm.doc.time_logs.forEach(o => {
			o.completed_qty = o.completed_qty / (data.density||1)/ (data.qty_per_box||1)
		});
		frm.refresh()
		frm.scroll_to_field("time_logs");
	},
	__('Convert Weight to pcs'),
	__('Convert')
	);

}

function ql_update_job_minutes(frm) {
	let total = 0;
	(frm.doc.time_logs || []).forEach(row => {
		const ms = row.from_time && row.to_time
			? moment(row.to_time).diff(moment(row.from_time)) : 0;
		row.time_in_mins = ms > 0 ? Math.ceil(ms / 60000) : 0;
		total += row.time_in_mins;
	});
	frm.refresh_field("time_logs");
	return frm.set_value("total_time_in_mins", total);
}

frappe.ui.form.on("Job Card Time Log", {
	from_time: ql_update_job_minutes,
	to_time: ql_update_job_minutes,
	time_logs_remove: ql_update_job_minutes
});
