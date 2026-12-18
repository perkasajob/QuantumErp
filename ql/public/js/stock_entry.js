frappe.ui.form.on('Stock Entry', {
	setup(frm) {
		$(frm.wrapper).on('grid-row-render.qlOccupancy', function (event, view) {
			if (view.grid === frm.fields_dict.items.grid && view.doc) {
				set_item_occupancy_access(frm, view.doc, view);
			}
		});
	},
	onload(frm){
		frm._qlWarehouseTypes = new Map();
		frm.set_indicator_formatter('item_code',
			function(doc) {
				if (!doc.s_warehouse) {
					return 'blue';
				} else { //fix due to conversion factor rounding, introduce tolerance 0.002
					return (doc.qty<=doc.actual_qty + 0.002) ? "green" : "orange"
				}
			})

		// Remove QI on SE Target Duplicate
		$("span[data-label=Duplicate]").parent().remove();
		frm.page.add_menu_item(__('Duplicate'), function() {
			var newdoc = frappe.model.copy_doc(frm.doc);
			newdoc.idx = null;
			newdoc.items.forEach(o => {
				o.quality_inspection = ""
			})
			newdoc.__run_link_triggers = false;
			if(onload) {
				onload(newdoc);
			}
			frappe.set_route('Form', newdoc.doctype, newdoc.name);
		});
	},
	occupancy_filter(frm) {
		bind_stock_entry_warehouse_filters(frm);
	},
	item_code_filter(frm) {
		bind_stock_entry_warehouse_filters(frm);
	},
	refresh(frm) {
		bind_stock_entry_warehouse_filters(frm);
		// ERPNext can set the source query asynchronously after loading Stock Settings.
		frappe.after_ajax(() => bind_stock_entry_warehouse_filters(frm));
		['set_pallet_occupancy_filter', 'get_pallets', 'pallet', 'pallet_occupancy_applied'].forEach(function (field) {
			if (frm.fields_dict[field]) frm.toggle_display(field, false);
		});
		set_auto_batch_insp_btn(frm)
		set_vol_calc(frm)
		frm.add_custom_button(__('Good Receipt'), () => {
			// frm.trigger("make_good_receipt");
			frappe.model.open_mapped_doc({
				method: "ql.ql.stock_entry.make_good_receipt",
				frm: frm,
				run_link_triggers: true
			});
		}, __('Create'));
	},
    validate(frm) {
		sum_volume(frm);
		if(frm.doc.stock_entry_type == "Material Consumption for Manufacture" )
			frm.set_value("to_warehouse", "")
		if(frm.doc.to_warehouse && frm.doc.to_warehouse.substr(0,16) == "Work-in-Progress"){
			frm.set_value("stock_entry_type", "Material Transfer for Manufacture")
			frm.set_value("purpose", "Material Transfer for Manufacture")
		}

		(async () => {
			await backdate_batch_no(frm)
		})();

		frm.set_value("check_fetched_item","")
    },
	onload_post_render(frm){
		if(frm.doc.pick_list && !frm.doc.work_order)
			frappe.db.get_doc("Pick List", frm.doc.pick_list).then(o =>{
				frm.set_value("batch_no", o.batch_no)
			})
		paint_wh_checked(frm)
	},
	work_order(frm){
		frappe.db.get_doc("Work Order", frm.doc.work_order).then(o =>{
			console.log(o)
		})
		// if(frm.doc.work_order){
		// 	this.frm.set_query("item_code", "items", function() {
		// 		return{
		// 			filters:{ 'is_sub_contracted_item': 1 }
		// 		}
		// 	});
		// }

	},
	pick_list(frm){
		frappe.db.get_doc("Pick List", frm.doc.pick_list).then(o =>{
			console.log(o)
		})
	},
	purpose(frm){
		if(frm.doc.purpose = "Manufacture")
			frm.set_value('inspection_required', 1)
		if(frm.doc.purpose = "Material Transfer for Manufacture")
			frm.set_value('inspection_required', 0)
		if(frm.doc.purpose = "Material Transfer")
			frm.set_value('inspection_required', 0)
	},
	check_fetched_item: function(doc, cdt, cdn) {
		let scan_check_fetched_field = doc.fields_dict["check_fetched_item"];
		var d = locals[cdt][cdn];
		if (d.check_fetched_item) {
			let idxFound = 0
			let item_code = ""
			// Search for batch_no
			d.items.forEach(o=>{
				if(o.batch_no === d.check_fetched_item) {
					idxFound = o.idx;
					item_code = o.item_code
					o.wh_checked  = 1
				}
			})
			if(!idxFound){
				// Search for item_code
				d.items.forEach(o=>{
					if(o.batch_no === d.check_fetched_item) {
						idxFound = o.idx;
						item_code = o.item_code
						o.wh_checked  = 1
					}
				})
			}
			cur_frm.refresh_fields("items")
			if(!idxFound) scan_check_fetched_field.set_new_description('<span style="color:red;">Item Not Found!</span>')
			else{
				scan_check_fetched_field.set_new_description("Items[" + idxFound + "]: "+ item_code);
				// $(`[data-idx=${idxFound}] > .data-row > .row-index`).css('background-color', '#bfff80');
				$(`[data-idx=${idxFound}] > .data-row > [data-fieldname=batch_no]`).css('background-color', '#bfff80');
			}

			// frappe.call({
			// 	method: "erpnext.selling.page.point_of_sale.point_of_sale.search_serial_or_batch_or_barcode_number",
			// 	args: { search_value: d.check_fetched_item },
			// 	callback: function(r) {
			// 		let idxFound = 0
			// 		if (!r.exe){
			// 			doc.doc.items.forEach(o=>{
			// 				if(o.item_code === r.message.item_code) {
			// 					idxFound = o.idx;
			// 					o.wh_checked  = 1
			// 					debugger
			// 				}
			// 			})
			// 			cur_frm.refresh_fields("items")
			// 			if(!idxFound) scan_check_fetched_field.set_new_description('<span style="color:red;">Item Not Found!</span>')
			// 			else{
			// 				scan_check_fetched_field.set_new_description("Items[" + idxFound + "]: "+ r.message.item_code);
			// 				$(`[data-idx=${idxFound}] > .data-row > .row-index`).css('background-color', '#bfff80');
			// 			}
			// 		}
			// 	}
			// });
		}
	},
})



function set_auto_batch_insp_btn(frm){
    frm.add_custom_button(__('Auto'), function(){
		(async () => {
			await create_batch_inspection(frm)
			console.log('Finished created Batch & QI !!!! ')
		})();
	});
}


function set_vol_calc(frm){
    frm.add_custom_button(__('Vol'), async function(){
			counts = (await ql.get_carton_size())
			let str = ""
			var rests = 0
			volume_details = ""
			// counts = sizes
			frm.doc.items.forEach(i => {
				let nrof_dcarton = Math.ceil((i.volume_per_unit*i.qty)/counts[i.default_carton])
				let rest = (i.volume_per_unit*i.qty) % counts[i.default_carton]
				rests += rest
				str += '<tr><td>'+i.item_name  + '</td><td>'+ (i.volume_per_unit*i.qty) +'</td><td style="text-align:right">'+i.default_carton +'</td><td style="text-align:right">'+i.qty+'</td><td style="text-align:right">'+nrof_dcarton+'</td></tr>'
				volume_details += `${nrof_dcarton} Carton ${i.item_name}\n`
			});
			str = '<table class="table" id="prqty"><thead><tr><th>Item Name</th><th>Volume</th><th>Carton</th><th>Qty</th><th>Carton Qty</th></tr></thead><tbody>'+str+'</tbody></table>' + `<table class="table" id="calc"><thead><tr><th>Carton</th><th>Vol %</th><th>Qty</th></tr></thead><tbody id="tbodyCalc"></tbody></table><button class="btn btn-primary btn-sm primary-action" onclick="cur_frm.cscript.caculateBox(true, ${rests})" ><i class="visible-xs octicon octicon-lock"></i><span class="hidden-xs" data-label="Compute" >C<span class="alt-underline">o</span>mpute</span></button>`
			frappe.msgprint({
				"title": "Carton Calculator",
				"message": str,
				"indicator": "red"
			})
			setTimeout(function(){ frm.cscript.caculateBox(false, rests)}, 1000);
	});
}

var volume_details

var counts = {}

$.extend(cur_frm.cscript,{
	caculateBox : (isCartonRandom, goal)=>{
		let str = ""
		let boxes
		// let output = counts.reduce((prev, curr) => Math.abs(curr - goal) < Math.abs(prev - goal) ? curr : prev);
		if (isCartonRandom){
			boxes = cur_frm.cscript.findBoxRandom(goal)
		}else{
			boxes = cur_frm.cscript.findBox(goal)
		}
		const groupSimilar = arr => {
			return arr.reduce((acc, val) => {
			   const { data, map } = acc;
			   const ind = map.get(val.output);
			   if(map.has(val.output)){
				  data[ind][1] = val.occupation;
				  data[ind][2]++;
			   } else {
				  map.set(val.output, data.push([val.output, val.occupation, 1])-1);
			   }
			   return { data, map };
			}, {
			   data: [],
			   map: new Map()
			}).data;
		 };
		//  const groupSimilar = arr => {
		// 	return arr.reduce((acc, val) => {
		// 	   const { data, map } = acc;
		// 	   const ind = map.get(val);
		// 	   if(map.has(val)){
		// 		  data[ind][1]++;
		// 	   } else {
		// 		  map.set(val, data.push([val, 1])-1);
		// 	   }
		// 	   return { data, map };
		// 	}, {
		// 	   data: [],
		// 	   map: new Map()
		// 	}).data;
		//  };

		let header = "------- Mixed Content -------\n"
		volume_details = volume_details.replace(/------- Mixed Content -------\n(.*\n)+/gmi,'')
		volume_details += header
		groupSimilar(boxes).forEach((o, i)=>{
			str += '<tr><td>'+o[0]  + '</td><td>'+ o[1] +'</td><td>'+ o[2] +'</td></tr>'
			volume_details += `${o[2]} Carton ${o[0]}, Volume ${o[1]}%\n`
		})
		$('#tbodyCalc').html(str)
		cur_frm.set_value('volume_details', volume_details)
	},
	findBox : (goal)=>{

		let output = []
		let outkey = Object.keys(counts).reduce((prev, curr) => Math.abs(counts[curr] - goal) < Math.abs(counts[prev] - goal) ? curr : prev);

		let delta = goal - counts[outkey];
		if(delta > 0){
			output.push({'output': outkey, 'occupation':100})
			goal = delta;
			output = output.concat(cur_frm.cscript.findBox(goal))
		} else	{
			output.push({'output': outkey, 'occupation':Math.round(goal/counts[outkey]*100)})
		}
		return output
	},
	findBoxRandom : (goal)=>{
		let keys = Object.keys(counts)
		let idx = Math.floor(Math.random() * keys.length)
		let outkey = keys[idx]
		let output = []

		let delta = goal - counts[outkey];
		debugger
		if(delta > 0){
			output.push({'output': outkey, 'occupation':100})
			goal = delta;
			output = output.concat(cur_frm.cscript.findBoxRandom(goal))
		} else	{
			output.push({'output': outkey, 'occupation':Math.round(goal/counts[outkey]*100)})
		}
		return output
	}
})


async function create_batch_inspection(frm){
	let a = await ql.get_month_code()
	let qi_inspected_by_default = (await frappe.db.get_doc('QL Settings')).qi_inspected_by_default
	if(frm.doc.purpose == "Manufacture"){
		let o = frm.doc.items[frm.doc.items.length - 1]
		await create_batch_inspection_item(frm, o, a, qi_inspected_by_default)
		cur_frm.save();
	} else {
		frappe.confirm('This will create batches & QI all items, Are you sure you want to proceed ?',
		() => {
			(async () => {
			for(let i=0;i< frm.doc.items.length;i++){
				try{
					await create_batch_inspection_item(frm,frm.doc.items[i], a, qi_inspected_by_default)
				} catch(e) {console.log(e)}
			}
			cur_frm.save();
			})();
		}, () => {
		})

	}
}

async function create_batch_inspection_item(frm, o, a, qi_inspected_by_default){
	if(frm.doc.batch_no){
		frappe.model.set_value(o.doctype, o.name, 'batch_no', frm.doc.batch_no)
	} else if(!o.batch_no) {
		// let batch_no = (await frappe.db.get_value('Work Order', frm.doc.work_order, 'batch_no')).message.batch_no
		let shelf_life = (await frappe.db.get_value('BOM', frm.doc.bom_no, 'shelf_life_in_days')).message.shelf_life_in_days
		if(!shelf_life){
			shelf_life = (await frappe.db.get_value('Item', frm.doc.item_code, 'shelf_life_in_days')).message.shelf_life_in_days
		}
		var exp_date = frappe.datetime.add_days(frappe.datetime.now_date(), shelf_life)
		let batch_pre = a[(new Date()).getMonth()] + moment().format('YYDD') //o.item_code+
		let batch_count = (await frappe.db.count('Batch', {filters:{'batch_id': ['like',batch_pre+'%']}}))
		let doc = (await frappe.db.insert({
			doctype: 'Batch',
			item: o.item_code,
			batch_id: batch_pre+genNum(batch_count+1, 3),
			expiry_date: exp_date
		}))
		o.batch_no = doc.name
		frappe.model.set_value(o.doctype, o.name, 'batch_no', doc.name)
	}

	if((!Object.keys(o).includes("quality_inspection") || !o.quality_inspection ) && frm.doc.inspection_required){
		let doc = (await frappe.db.insert({
			doctype: 'Quality Inspection',
			naming_series : 'SE-.batch_no.-.##',
			item_code: o.item_code,
			inspection_type: 'In Process',
			reference_type: 'Stock Entry',
			reference_name: frm.doc.name,
			inspected_by: qi_inspected_by_default,
			received_qty: o.qty,
			sample_size: 0,
			batch_no: o.batch_no
		}))
		o.quality_inspection = doc.name
		frappe.model.set_value(o.doctype, o.name, 'quality_inspection', doc.name)
		cur_frm.refresh_field("items")
		frappe.msgprint(`Quality Inspection ${doc.name} is Created`)
	}
}

function paint_wh_checked(frm){
	frm.doc.items.forEach(o=>{
		if(o.wh_checked) {
			// $(`[data-idx=${o.idx}] > .data-row > .row-index`).css('background-color', '#00ffaa');
			$(`[data-idx=${o.idx}] > .data-row > [data-fieldname=batch_no]`).css('background-color', '#00ffaa');
		}
	})
}

function sum_volume(frm){
	let vol = frm.doc.items.map((o)=>{ return o.qty * o.volume_per_unit * o.conversion_factor }).reduce((total,o)=>{return total + o})
	frm.set_value('total_net_volume', vol)
}

async function backdate_batch_no(frm){
	if(frm.doc.batch_no && frm.doc.set_posting_time){
		let a = await ql.get_month_code()
		let month = a.indexOf(frm.doc.batch_no.charAt(0))
		let batch_date = new Date("20"+frm.doc.batch_no.substr(1,2), month-1, frm.doc.batch_no.substr(3,2))
		// uncomment this
		// if(new Date(cur_frm.doc.posting_date) < batch_date){
		// 	frappe.validated = false
		// 	frappe.msgprint("Posting date cannot be earlier than batch date")
		// }
	}
}

function genNum(number, length)
{
    var str = '' + number%Math.pow(10,length);
    while (str.length < length) {
        str = '0' + str;
    }
    return str;
}

function bind_stock_entry_warehouse_filters(frm, rowName) {
	const grid = frm.fields_dict.items.grid;
	['s_warehouse', 't_warehouse'].forEach(function (fieldname) {
		const field = grid.get_field(fieldname);
		const original = field.get_query;
		if (!original || !original.qlWarehouseFilter) {
			const query = function (doc, cdt, cdn) {
				const minimum = fieldname === 't_warehouse' ? doc.occupancy_filter : null;
				const byItem = fieldname === 's_warehouse' && Number(doc.item_code_filter) === 1;
				if (!minimum && !byItem) {
					return typeof original === 'function' ? original.call(this, doc, cdt, cdn) : original;
				}

				const filters = {company: doc.company, source: fieldname === 's_warehouse' ? 1 : 0};
				if (minimum) filters.min_free_space = minimum;
				if (byItem) {
					const row = (locals[cdt] || {})[cdn];
					filters.item_code_filter = 1;
					filters.item_code = row && row.item_code;
					if (row && row.batch_no) filters.batch_no = row.batch_no;
				}
				return {query: 'ql.ql.stock_entry.pallet_warehouse_query', filters: filters};
			};
			query.qlWarehouseFilter = true;
			frm.set_query(fieldname, 'items', query);
		}

		// copies the query into active editors and caches by search text.
		(grid.grid_rows || []).forEach(function (row) {
			if (rowName && row.doc.name !== rowName) return;
			const column = (row.columns || {})[fieldname];
			const inline = (row.on_grid_fields_dict || {})[fieldname] || (column && column.field);
			const expanded = row.grid_form && row.grid_form.fields_dict[fieldname];
			[inline, expanded].forEach(function (control) {
				if (!control) return;
				control.get_query = field.get_query;
				if (control.$input) control.$input.cache = {};
			});
		});
	});
}

function refresh_source_warehouse_filter(frm, cdt, cdn) {
	if (Number(frm.doc.item_code_filter)) bind_stock_entry_warehouse_filters(frm, cdn);
}

// Batch the distinct warehouse names requested during one grid render.
function occupancy_warehouse_type(frm, name) {
	const cache = frm._qlWarehouseTypes || (frm._qlWarehouseTypes = new Map());
	if (cache.has(name)) return cache.get(name);

	const result = new Promise(resolve => {
		if (!cache.pending) {
			cache.pending = new Map();
			Promise.resolve().then(() => {
				const pending = cache.pending;
				delete cache.pending;
				const names = Array.from(pending.keys());
				frappe.call({
					method: 'frappe.client.get_list',
					args: {
						doctype: 'Warehouse',
						fields: ['name', 'warehouse_type'],
						filters: [['name', 'in', names]],
						limit_page_length: names.length
					},
					callback(r) {
						const types = new Map((r.message || []).map(w => [w.name, w.warehouse_type]));
						for (const [key, done] of pending) {
							if (!types.has(key)) cache.delete(key);
							done(types.has(key) ? (types.get(key) || '').toUpperCase() === 'PALLET' : null);
						}
					},
					error() {
						for (const [key, done] of pending) {
							cache.delete(key);
							done(null);
						}
					}
				});
			});
		}
		cache.pending.set(name, resolve);
	});
	cache.set(name, result);
	return result;
}

function set_occupancy_editable(view, field, editable) {
	if (!view) return;
	// v12 creates inline controls lazily. Keep each row's field definition local.
	const column = (view.columns || {})[field];
	if (column && column.df) {
		column.df = Object.assign({}, column.df, {read_only: editable ? 0 : 1});
		if (column.field) column.field.df = column.df;
	}
	const expanded = view.grid_form && view.grid_form.fields_dict[field];
	if (expanded) expanded.df = Object.assign({}, expanded.df);
	view.toggle_editable(field, editable);
}

function set_item_occupancy_access(frm, row, view, changedLink) {
	if (!row || Number(frm.doc.docstatus) !== 0) return;
	const parent = frm.doc;
	const pairs = [['s_warehouse', 'occupancy_out'], ['t_warehouse', 'occupancy_in']];
	return Promise.all(pairs.map(async ([link, field]) => {
		if (changedLink && changedLink !== link) return;
		const name = row[link];
		set_occupancy_editable(view, field, false);
		const pallet = name ? await occupancy_warehouse_type(frm, name) : false;
		// Ignore late responses after switching documents, rows or warehouses.
		if (frm.doc !== parent || Number(parent.docstatus) !== 0 || row[link] !== name
			|| (view && view.doc !== row) || !locals[row.doctype] || locals[row.doctype][row.name] !== row) return;
		if (pallet) set_occupancy_editable(view, field, true);
		if (changedLink && pallet === false && parseFloat(row[field]) > 0) {
			return frappe.model.set_value(row.doctype, row.name, field, '0%');
		}
	}));
}

function refresh_item_occupancy_access(frm, cdt, cdn, changedLink) {
	const grid = frm.fields_dict.items.grid;
	const view = (grid.grid_rows_by_docname || {})[cdn];
	return set_item_occupancy_access(frm, locals[cdt][cdn], view, changedLink);
}

frappe.ui.form.on('Stock Entry Detail', {
	s_warehouse: (frm, cdt, cdn) => refresh_item_occupancy_access(frm, cdt, cdn, 's_warehouse'),
	t_warehouse: (frm, cdt, cdn) => refresh_item_occupancy_access(frm, cdt, cdn, 't_warehouse'),
	form_render: (frm, cdt, cdn) => refresh_item_occupancy_access(frm, cdt, cdn),
	item_code: refresh_source_warehouse_filter,
	batch_no: refresh_source_warehouse_filter
});
