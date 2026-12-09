// Copyright (c) 2022, Perkasa JoB and contributors
// For license information, please see license.txt

frappe.ui.form.on('Pre Production Plan', {
	setup: function(frm) {
		frm.set_query('item_code', 'planned_qty', function() {
			if (!frm.doc.item_group) {
				frappe.msgprint(__('Please select Item Group first.'));
				return { filters: { name: '' } };
			}
			return {
				query: 'ql.ql.doctype.pre_production_plan.pre_production_plan.get_group_items',
				filters: {
					item_group: frm.doc.item_group
				}
			};
		});

		frm.set_query('bom_no', 'planned_qty', function(doc, cdt, cdn) {
			const row = locals[cdt][cdn];
			return {
				filters: {
					item: row.item_code || '',
					is_active: 1,
					docstatus: 1
				}
			};
		});
	},

	onload: function(frm) {
		if (!frm.doc.company) {
			frm.set_value('company', frappe.defaults.get_user_default('Company'));
		}
	},

	refresh: function(frm) {
		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(__('Get Data'), function() {
				frm.trigger('get_data');
			});
			frm.add_custom_button(__('Plan Material Requests'), function() {
				frm.trigger('plan_mr');
			});
		}

		if (frm.doc.docstatus === 1) {
			const has_pending_mr = (frm.doc.mr_items || []).some(r => flt(r.qty) > 0 && !r.material_request);
			if (has_pending_mr) {
				frm.add_custom_button(__('Create Material Requests'), function() {
					frappe.call({
						method: 'ql.ql.doctype.pre_production_plan.pre_production_plan.create_material_requests',
						args: {
							ppp_name: frm.doc.name,
							submit: 0
						},
						freeze: true,
						freeze_message: __('Creating Material Requests...'),
						callback: function(r) {
							if (!r.exc && r.message && r.message.length) {
								const links = r.message.map(name =>
									`<a href="#Form/Material Request/${encodeURIComponent(name)}">${frappe.utils.escape_html(name)}</a>`
								).join(', ');
								frappe.msgprint(__('Created Material Requests: {0}', [links]));
								frm.reload_doc();
							}
						}
					});
				}).addClass('btn-primary');
			}
		}
	},

	validate: function(frm) {
		const today = frappe.datetime.get_today();
		if (frm.doc.target_date && frm.doc.target_date < today) {
			frappe.msgprint(__('You cannot select a past date in Target Date'));
			frappe.validated = false;
		}
	},

	target_date: function(frm) {
		if (!frm.doc.target_date) return;
		const datestr = frappe.datetime.str_to_obj(frm.doc.target_date).getMonth();
		frm.set_value('month', ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][datestr]);
		frm.set_value('year', frm.doc.target_date.substr(2, 2));
		recalc_planned_rows(frm);
	},

	confidence_level: function(frm) {
		if (frm.doc.docstatus === 0 && frm.doc.item_group && frm.doc.target_date) {
			frm.trigger('get_data');
		}
	},

	include_dist_stock: function(frm) {
		if (frm.doc.docstatus === 0 && frm.doc.item_group && frm.doc.target_date) {
			frm.trigger('get_data');
		}
	},

	qc_lead_time_days: function(frm) {
		recalc_planned_rows(frm);
	},

	rofo: function(frm) {
		const actual = flt(frm.doc.total_sales);
		const ref_rofo = flt(frm.doc.prev_month_rofo) || flt(frm.doc.rofo);
		if (actual > 0 && ref_rofo > 0) {
			const err_ratio = Math.abs(actual - ref_rofo) / Math.max(actual, ref_rofo);
			frm.set_value('accuracy', flt(Math.max(0, (1 - err_ratio) * 100), 2));
		}
	},

	get_data: function(frm) {
		if (!frm.doc.target_date) {
			frappe.throw(__('Target Date cannot be empty'));
		}
		if (!frm.doc.item_group) {
			frappe.throw(__('Item Group cannot be empty'));
		}

		const cols = [
			'ams3', 'ams12', 'total_sales', 'forecast', 'rofo',
			'prev_month_forecast', 'prev_month_rofo', 'accuracy',
			'statistical_forecast', 'consensus_forecast', 'forecast_method',
			'recommend_prod_qty', 'work_in_progress', 'production_output',
			'open_supply_qty', 'reserved_so_qty', 'total_stock',
			'min_safety_stock_qty', 'safety_stock_ams3_qty',
			'safety_stock', 'safety_stock_ams3',
			'apl', 'ppg', 'dnr', 'tsj'
		];
		cols.forEach(c => frm.set_value(c, null));

		const month = frappe.datetime.str_to_obj(frm.doc.target_date).getMonth();
		frappe.call({
			method: 'ql.ql.doctype.pre_production_plan.pre_production_plan.get_data',
			args: {
				target_date: frm.doc.target_date,
				item_group: frm.doc.item_group,
				month: month,
				year: frm.doc.year,
				confidence_level: frm.doc.confidence_level || '84%',
				planning_horizon_months: frm.doc.planning_horizon_months || 1,
				qc_lead_time_days: frm.doc.qc_lead_time_days || 0,
				include_dist_stock: cint(frm.doc.include_dist_stock),
				effective_lead_time_days: frm.doc.effective_lead_time_days || 0
			},
			freeze: true,
			freeze_message: __('Calculating Forecast & Stock Pipeline...'),
			callback: function(r) {
				if (r.exc || !r.message) return;

				const regex = /D ([A-Z]{3}) - /gm;
				const d = r.message;

				frm.set_value('ams3', flt(d.ams3 && d.ams3.qty, 2));
				frm.set_value('ams12', flt(d.ams12 && d.ams12.qty, 2));
				frm.set_value('total_sales', flt(d.total_sales && d.total_sales.qty, 2));

				if (d.nextFcRofo && d.nextFcRofo.length) {
					frm.set_value('forecast', flt(d.nextFcRofo[0].forecast, 2));
					frm.set_value('rofo', flt(d.nextFcRofo[0].rofo, 2));
				}
				if (d.prevFcRofo && d.prevFcRofo.length) {
					frm.set_value('prev_month_forecast', flt(d.prevFcRofo[0].forecast, 2));
					frm.set_value('prev_month_rofo', flt(d.prevFcRofo[0].rofo, 2));
				}

				frm.set_value('statistical_forecast', flt(d.statistical_forecast, 2));
				frm.set_value('consensus_forecast', flt(d.consensus_forecast, 2));
				frm.set_value('forecast_method', d.forecast_method || '');
				frm.set_value('accuracy', flt(d.accuracy, 2));

				if (!frm.doc.effective_lead_time_days && d.effective_lead_time_days) {
					frm.set_value('effective_lead_time_days', cint(d.effective_lead_time_days));
				}

				frm.set_value('production_output', flt(d.stock_qty, 2));
				frm.set_value('work_in_progress', flt(d.wip_qty, 2));
				frm.set_value('open_supply_qty', flt(d.open_supply_qty, 2));
				frm.set_value('reserved_so_qty', flt(d.reserved_so_qty, 2));

				if (d.stock_dist) {
					d.stock_dist.forEach(o => {
						const groups = getFirstGroup(regex, o.warehouse);
						if (groups.length) {
							const wh_field = groups[0].toLowerCase();
							if (frm.fields_dict[wh_field]) {
								frm.set_value(wh_field, flt(o.qty, 2));
							}
						}
					});
				}

				frm.set_value('total_stock', flt(d.total_stock, 2));
				frm.set_value('min_safety_stock_qty', flt(d.min_safety_stock_qty, 0));
				frm.set_value('safety_stock_ams3_qty', flt(d.safety_stock_ams3_qty, 0));
				frm.set_value('safety_stock', flt(d.safety_stock, 2));
				frm.set_value('safety_stock_ams3', flt(d.safety_stock_ams3, 2));
				frm.set_value('recommend_prod_qty', flt(d.recommended_qty, 2));
			}
		});
	},

	plan_mr: function(frm) {
		if (!frm.doc.target_date) {
			frappe.throw(__('Target Date is required to plan Material Requests.'));
		}
		if (!frm.doc.planned_qty || !frm.doc.planned_qty.length) {
			frappe.throw(__('Please add Planned Qty rows first.'));
		}

		frappe.call({
			method: 'ql.ql.doctype.pre_production_plan.pre_production_plan.generate_mr_plan',
			args: {
				doc: frm.doc
			},
			freeze: true,
			freeze_message: __('Exploding BOMs & Scheduling Lead Times...'),
			callback: function(r) {
				if (r.exc || !r.message) return;
				frm.clear_table('mr_items');
				let urgent_count = 0;
				r.message.forEach(row => {
					const child = frm.add_child('mr_items', row);
					if (cint(child.is_urgent)) {
						urgent_count += 1;
					}
				});
				frm.refresh_field('mr_items');
				frm.dirty();

				if (urgent_count > 0) {
					frappe.msgprint({
						title: __('Lead Time Warning'),
						indicator: 'orange',
						message: __('{0} Material Request item(s) have Order-By Dates in the past and require expediting.', [urgent_count])
					});
				} else {
					frappe.show_alert({
						message: __('Planned {0} Material Request item(s).', [r.message.length]),
						indicator: 'green'
					});
				}
			}
		});
	}
});

frappe.ui.form.on('Planned Qty Details', {
	item_code: function(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.item_code) return;

		frappe.call({
			method: 'ql.ql.doctype.pre_production_plan.pre_production_plan.get_ppp_item_details',
			args: {
				item_code: row.item_code,
				item_group: frm.doc.item_group || ''
			},
			callback: function(r) {
				if (r.exc || !r.message) return;
				const info = r.message;
				frappe.model.set_value(cdt, cdn, 'supplier', info.supplier || '');
				frappe.model.set_value(cdt, cdn, 'source_type', info.source_type || 'Internal Manufacture');
				frappe.model.set_value(cdt, cdn, 'bom_no', info.bom_no || '');
				frappe.model.set_value(cdt, cdn, 'lead_time_days', cint(info.lead_time_days));
				if (!flt(row.batch_size) && flt(info.batch_size) > 0) {
					frappe.model.set_value(cdt, cdn, 'batch_size', flt(info.batch_size));
				}
				recalc_planned_rows(frm);
			}
		});
	},

	qty: function(frm) {
		recalc_planned_rows(frm);
	},

	batch_size: function(frm) {
		recalc_planned_rows(frm);
	},

	lead_time_days: function(frm) {
		recalc_planned_rows(frm);
	},

	planned_qty_remove: function(frm) {
		recalc_planned_rows(frm);
	}
});

function recalc_planned_rows(frm) {
	let total_qty = 0;
	let total_batch = 0;
	let max_lt = 0;
	const qc_days = cint(frm.doc.qc_lead_time_days);

	(frm.doc.planned_qty || []).forEach(row => {
		const batch_size = flt(row.batch_size);
		row.batch_qty = batch_size > 0 ? flt(row.qty) / batch_size : 0;
		if (frm.doc.target_date) {
			const offset = -(cint(row.lead_time_days) + qc_days);
			row.planned_start_date = frappe.datetime.add_days(frm.doc.target_date, offset);
		}
		total_qty += flt(row.qty);
		total_batch += flt(row.batch_qty);
		if (cint(row.lead_time_days) > max_lt) {
			max_lt = cint(row.lead_time_days);
		}
	});

	frm.refresh_field('planned_qty');
	frm.set_value('total_planned_qty', flt(total_qty, 2));
	frm.set_value('total_batch_qty', flt(total_batch, 2));
	if (max_lt > 0) {
		frm.set_value('effective_lead_time_days', max_lt);
	}
}

function getFirstGroup(regexp, str) {
	const array = [...str.matchAll(regexp)];
	return array.map(m => m[1]);
}
