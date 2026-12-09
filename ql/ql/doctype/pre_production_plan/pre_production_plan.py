# -*- coding: utf-8 -*-
# Copyright (c) 2022, Perkasa JoB and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
import json
import math
import statistics
from datetime import date, timedelta

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, getdate, nowdate

MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

CONFIDENCE_Z = {
	"84%": 0.9945,
	"90%": 1.2816,
	"95%": 1.6449,
	"99%": 2.3263,
}


def _prev_calendar_month(year, month):
	if month == 1:
		return year - 1, 12
	return year, month - 1


def _add_calendar_months(year, month, delta):
	total_months = (year * 12 + (month - 1)) + delta
	new_year = total_months // 12
	new_month = (total_months % 12) + 1
	return new_year, new_month


def _last_day_of_month(year, month):
	next_y, next_m = _add_calendar_months(year, month, 1)
	return date(next_y, next_m, 1) - timedelta(days=1)


def get_completed_month_window(target_date, as_of_date=None):
	"""Return (end_year, end_month, start_date_24m, end_date) for completed calendar months."""
	ref = min(getdate(target_date), getdate(as_of_date or nowdate()))
	last_day_ref_month = _last_day_of_month(ref.year, ref.month)
	if ref >= last_day_ref_month:
		end_year, end_month = ref.year, ref.month
	else:
		end_year, end_month = _prev_calendar_month(ref.year, ref.month)

	start_year, start_month = _add_calendar_months(end_year, end_month, -23)
	start_date = date(start_year, start_month, 1)
	end_date = _last_day_of_month(end_year, end_month)
	return end_year, end_month, start_date, end_date


def build_monthly_series(sales_rows, end_year, end_month, num_months=24):
	"""Build a chronological list of (year, month, qty) ending at (end_year, end_month)."""
	lookup = {}
	for row in sales_rows or []:
		yr = cint(row.get("yr"))
		mo = cint(row.get("mo"))
		qty = max(0.0, flt(row.get("total_qty")))
		lookup[(yr, mo)] = qty

	series = []
	for offset in range(-(num_months - 1), 1):
		yr, mo = _add_calendar_months(end_year, end_month, offset)
		series.append((yr, mo, lookup.get((yr, mo), 0.0)))
	return series


def winsorize_series(values, z_thresh=3.0):
	"""Cap extreme upper demand spikes using Median + MAD when non-zero history is dense."""
	vals = [max(0.0, flt(v)) for v in (values or [])]
	non_zero = [v for v in vals if v > 0]
	if len(non_zero) < 4:
		return vals

	med = statistics.median(vals)
	abs_devs = [abs(v - med) for v in vals]
	mad = statistics.median(abs_devs)
	if mad <= 0:
		return vals

	upper = med + z_thresh * 1.4826 * mad
	return [min(v, upper) for v in vals]


def forecast_croston_sba(series, alpha=0.2):
	"""Syntetos-Boylan Approximation for intermittent / slow-moving demand."""
	vals = [max(0.0, flt(v)) for v in (series or [])]
	non_zero_indices = [idx for idx, v in enumerate(vals) if v > 0]
	if not non_zero_indices:
		return 0.0
	if len(non_zero_indices) == 1:
		return sum(vals) / max(len(vals), 1)

	first_idx = non_zero_indices[0]
	z = vals[first_idx]
	# Average initial inter-arrival interval across observed demand events
	intervals = [
		non_zero_indices[i] - non_zero_indices[i - 1]
		for i in range(1, len(non_zero_indices))
	]
	p = sum(intervals) / float(len(intervals)) if intervals else 1.0
	p = max(1.0, p)

	q = 0
	for val in vals[first_idx + 1:]:
		q += 1
		if val > 0:
			z = alpha * val + (1.0 - alpha) * z
			p = alpha * q + (1.0 - alpha) * p
			q = 0

	return max(0.0, (1.0 - alpha / 2.0) * (z / max(p, 1.0)))


def _ewma_level_and_trend(vals, alpha=0.35, beta=0.15, phi=0.8):
	"""Damped Holt linear trend smoothing."""
	if not vals:
		return 0.0, 0.0
	if len(vals) == 1:
		return vals[0], 0.0

	level = vals[0]
	trend = vals[1] - vals[0]
	for val in vals[1:]:
		prev_level = level
		level = alpha * val + (1.0 - alpha) * (level + phi * trend)
		trend = beta * (level - prev_level) + (1.0 - beta) * (phi * trend)
	return max(0.0, level), trend


def forecast_fast_moving(
	series_24m,
	target_month_num,
	end_month_num=None,
	steps_to_target=1,
	horizon_months=1.0,
	alpha=0.35,
	beta=0.15,
	phi=0.8,
):
	"""Seasonal damped adaptive forecast for Fast Moving items (falls back to blended AMS)."""
	vals = [max(0.0, flt(v)) for v in (series_24m or [])]
	if len(vals) < 12:
		vals = ([0.0] * (12 - len(vals))) + vals

	last_12 = winsorize_series(vals[-12:])
	ams12 = sum(last_12) / 12.0
	ams3 = sum(last_12[-3:]) / 3.0
	horizon_months = max(1.0, flt(horizon_months))
	steps_to_target = max(1, cint(steps_to_target))
	if not end_month_num:
		end_month_num = ((target_month_num - 2) % 12) + 1

	prior_12 = vals[:-12] if len(vals) >= 24 else []
	prior_avg = (sum(prior_12) / 12.0) if len(prior_12) == 12 else 0.0
	non_zero_prior = sum(1 for v in prior_12 if v > 0)

	if len(prior_12) == 12 and prior_avg > 0 and non_zero_prior >= 6:
		# Offset 0 of a 12-month window ending at end_month_num is (end_month_num % 12) + 1
		seasonal_by_mo = {}
		for offset in range(12):
			mo_num = ((end_month_num + offset) % 12) + 1
			prev_val = prior_12[offset]
			curr_val = last_12[offset]
			base_idx = (
				(0.5 * (prev_val / prior_avg) + 0.5 * (curr_val / max(ams12, 1e-6)))
				if ams12 > 0
				else (prev_val / prior_avg)
			)
			shrunk_idx = 0.7 * base_idx + 0.3 * 1.0
			seasonal_by_mo[mo_num] = min(2.0, max(0.5, shrunk_idx))

		deseasonalized = []
		for offset, val in enumerate(last_12):
			mo_num = ((end_month_num + offset) % 12) + 1
			si = seasonal_by_mo.get(mo_num, 1.0)
			deseasonalized.append(val / si)

		level, trend = _ewma_level_and_trend(deseasonalized, alpha=alpha, beta=beta, phi=phi)

		# Advance trend from last completed month to target month, then sum over horizon
		phi_acc = sum(phi ** k for k in range(1, steps_to_target))
		full_months = int(math.floor(horizon_months))
		frac_month = horizon_months - full_months
		step_forecasts = []
		total_steps = full_months + (1 if frac_month > 0 else 0)
		for h in range(total_steps):
			step_k = steps_to_target + h
			phi_acc += (phi ** step_k)
			mo_num = ((target_month_num - 1 + h) % 12) + 1
			si = seasonal_by_mo.get(mo_num, 1.0)
			f_h = max(0.0, (level + phi_acc * trend) * si)
			step_forecasts.append(f_h)

		first_month = step_forecasts[0] if step_forecasts else ams3
		total_horizon = sum(step_forecasts[:full_months])
		if frac_month > 0 and len(step_forecasts) > full_months:
			total_horizon += frac_month * step_forecasts[full_months]

		return first_month, total_horizon, "Seasonal Damped Holt"

	# Fallback when < 24 months dense history: adaptive EWMA blended with AMS3 and AMS12
	level, _ = _ewma_level_and_trend(last_12, alpha=alpha, beta=0.0, phi=0.0)
	base_monthly = max(0.0, 0.5 * level + 0.3 * ams3 + 0.2 * ams12)
	return base_monthly, base_monthly * horizon_months, "Adaptive EWMA + AMS Blend"


def compute_consensus_demand(stat_monthly, mkt_forecast, mkt_rofo, history_rows=None):
	"""
	Blend statistical forecast with Marketing Forecast/ROFO weighted by historical WAPE.
	history_rows: list of dicts with keys ('actual', 'mkt_forecast', 'stat_forecast').
	"""
	stat_val = max(0.0, flt(stat_monthly))
	mkt_val = max(0.0, flt(mkt_forecast) or flt(mkt_rofo))

	if mkt_val <= 0:
		return stat_val, 0.0, "Stat Only (No MKT Forecast)"

	valid_hist = [
		h for h in (history_rows or [])
		if flt(h.get("actual")) > 0 and flt(h.get("mkt_forecast")) > 0 and flt(h.get("stat_forecast")) > 0
	]

	if len(valid_hist) >= 2:
		tot_actual = sum(flt(h["actual"]) for h in valid_hist)
		err_mkt = sum(abs(flt(h["actual"]) - flt(h["mkt_forecast"])) for h in valid_hist) / tot_actual
		err_stat = sum(abs(flt(h["actual"]) - flt(h["stat_forecast"])) for h in valid_hist) / tot_actual
		if (err_mkt + err_stat) > 0:
			raw_w = err_stat / (err_mkt + err_stat)
		else:
			raw_w = 0.5
		w_mkt = min(0.75, max(0.25, raw_w))
	else:
		w_mkt = 0.5

	consensus = w_mkt * mkt_val + (1.0 - w_mkt) * stat_val
	return consensus, w_mkt, "Accuracy-Weighted Consensus (MKT {0}%)".format(int(round(w_mkt * 100)))


def compute_forecast_accuracy(actual_sales, reference_rofo):
	"""Return bounded forecast accuracy percentage [0, 100]."""
	actual = flt(actual_sales)
	rofo = flt(reference_rofo)
	if rofo <= 0:
		return 0.0
	if actual <= 0:
		return 0.0
	err_ratio = abs(actual - rofo) / max(actual, rofo)
	return max(0.0, min(100.0, (1.0 - err_ratio) * 100.0))


def compute_safety_stock_ams3(series_12m, ams3, confidence_level="84%", lead_time_days=0, ref_safety_stock_months=0.0):
	"""
	Calculate statistical safety stock for AMS3 (and AMS12) scaled by sqrt(lead_time_months),
	floored by PPP Item Group policy coverage (ref_safety_stock_months * ams3).
	"""
	vals = winsorize_series(series_12m or [])
	z_val = CONFIDENCE_Z.get(confidence_level, 0.9945)
	l_months = (flt(lead_time_days) / 30.0) if cint(lead_time_days) > 0 else 1.0
	sqrt_l = math.sqrt(l_months)

	std_12 = statistics.stdev(vals) if len(vals) > 1 else 0.0

	# Recent 6-month RMS deviation around AMS3, stabilized 50/50 with 12-month variance
	recent_6 = vals[-6:] if len(vals) >= 6 else vals
	if recent_6:
		mse_recent = sum((v - flt(ams3)) ** 2 for v in recent_6) / float(len(recent_6))
		sigma_ams3 = math.sqrt(0.5 * mse_recent + 0.5 * (std_12 ** 2))
	else:
		sigma_ams3 = std_12

	ss_ams3_qty = max(0.0, z_val * sigma_ams3 * sqrt_l)
	ss_ams12_qty = max(0.0, z_val * std_12 * sqrt_l)
	policy_floor_qty = max(0.0, flt(ref_safety_stock_months) * max(0.0, flt(ams3)))
	min_safety_stock_qty = max(ss_ams3_qty, policy_floor_qty)

	return {
		"std_12": std_12,
		"sigma_ams3": sigma_ams3,
		"ss_ams3_qty": ss_ams3_qty,
		"ss_ams12_qty": ss_ams12_qty,
		"policy_floor_qty": policy_floor_qty,
		"min_safety_stock_qty": round(min_safety_stock_qty),
	}


def compute_recommended_production(
	horizon_demand,
	min_safety_stock_qty,
	stock_fg,
	stock_dist,
	wip_qty,
	open_supply_qty=0.0,
	reserved_so_qty=0.0,
	include_dist_stock=True,
):
	"""Net demand over planning horizon + safety stock against inventory position and open supply."""
	available_fg = flt(stock_fg) + (flt(stock_dist) if include_dist_stock else 0.0)
	net_supply = available_fg + flt(wip_qty) + flt(open_supply_qty) - flt(reserved_so_qty)
	gross_req = max(0.0, flt(horizon_demand)) + max(0.0, flt(min_safety_stock_qty))
	return max(0.0, gross_req - net_supply)


def compute_mr_schedule(target_date, fg_lead_time_days=0, qc_lead_time_days=0, rm_lead_time_days=0, today_date=None):
	"""Backward-schedule RM required date and order-by date from PPP target_date."""
	t_date = getdate(target_date)
	today = getdate(today_date or nowdate())
	fg_start = add_days(t_date, -(cint(fg_lead_time_days) + cint(qc_lead_time_days)))
	order_by = add_days(fg_start, -cint(rm_lead_time_days))
	earliest_arrival = add_days(today, cint(rm_lead_time_days))
	schedule_date = fg_start if getdate(fg_start) >= getdate(earliest_arrival) else earliest_arrival
	is_urgent = 1 if getdate(order_by) < today else 0
	return {
		"fg_start_date": fg_start,
		"order_by_date": order_by,
		"schedule_date": schedule_date,
		"is_urgent": is_urgent,
	}


class PreProductionPlan(Document):
	def validate(self):
		if not self.company:
			self.company = frappe.defaults.get_user_default("Company") or frappe.db.get_single_value("Global Defaults", "default_company")

		max_lt = 0
		for item in self.planned_qty:
			if item.item_code and not item.bom_no:
				item.bom_no = frappe.db.get_value("BOM", {"item": item.item_code, "is_default": 1, "is_active": 1, "docstatus": 1}, "name")
			if item.item_code and not cint(item.lead_time_days):
				item.lead_time_days = cint(frappe.db.get_value("Item", item.item_code, "lead_time_days"))
			if item.bom_no and not flt(item.batch_size):
				item.batch_size = flt(frappe.db.get_value("BOM", item.bom_no, "quantity"))

			item.batch_qty = flt(item.qty) / flt(item.batch_size) if flt(item.batch_size) else 0.0
			if self.target_date:
				item.planned_start_date = add_days(
					self.target_date,
					-(cint(item.lead_time_days) + cint(self.qc_lead_time_days))
				)
			if cint(item.lead_time_days) > max_lt:
				max_lt = cint(item.lead_time_days)

		if max_lt > 0:
			self.effective_lead_time_days = max_lt

		self.total_planned_qty = sum(flt(item.qty) for item in self.planned_qty)
		self.total_batch_qty = sum(flt(item.batch_qty) for item in self.planned_qty)

	def before_submit(self):
		if self.planned_qty and not self.mr_items:
			self.plan_material_requests()

	@frappe.whitelist()
	def plan_material_requests(self):
		"""Explode BOMs for planned_qty rows, net RM projected qty + safety stock, and populate mr_items."""
		if not self.target_date:
			frappe.throw(_("Target Date is required to plan Material Requests."))
		if not self.planned_qty:
			frappe.throw(_("Please add at least one row in Planned Qty before planning Material Requests."))

		company = self.company or frappe.defaults.get_user_default("Company") or frappe.db.get_single_value("Global Defaults", "default_company")
		scrap_allowance = flt(frappe.db.get_single_value("QL Settings", "scrap_allowance"))
		scrap_factor = 1.0 + (scrap_allowance / 100.0)
		qc_days = cint(self.qc_lead_time_days)

		default_fg_wh = frappe.db.get_value("Warehouse", {"warehouse_type": "Production Output", "is_group": 0}, "name")
		rm_agg = {}
		planned_rows = []

		for row in self.planned_qty:
			if not row.item_code or flt(row.qty) <= 0:
				continue

			item_doc = frappe.get_cached_doc("Item", row.item_code)
			fg_lt = cint(row.lead_time_days) or cint(item_doc.lead_time_days)
			sched = compute_mr_schedule(self.target_date, fg_lt, qc_days, rm_lead_time_days=0)
			is_subcontract = (row.source_type == "Subcontract") or bool(row.supplier) or bool(cint(item_doc.is_sub_contracted_item))
			fg_wh = _get_item_default_warehouse(row.item_code, company) or default_fg_wh or self.for_warehouse

			planned_rows.append({
				"item_code": row.item_code,
				"item_name": item_doc.item_name,
				"material_request_type": "Purchase" if is_subcontract else "Manufacture",
				"source_item_code": row.item_code,
				"supplier": row.supplier if is_subcontract else None,
				"warehouse": fg_wh,
				"required_qty": flt(row.qty),
				"available_qty": 0.0,
				"safety_stock": 0.0,
				"qty": flt(row.qty),
				"uom": item_doc.stock_uom,
				"stock_uom": item_doc.stock_uom,
				"conversion_factor": 1.0,
				"min_order_qty": flt(item_doc.min_order_qty),
				"lead_time_days": fg_lt,
				"schedule_date": self.target_date,
				"order_by_date": sched["fg_start_date"],
				"is_urgent": 1 if getdate(sched["fg_start_date"]) < getdate(nowdate()) else 0,
				"project": row.project,
			})

			bom_no = row.bom_no or item_doc.default_bom
			if not bom_no:
				continue

			bom_qty = flt(frappe.db.get_value("BOM", bom_no, "quantity")) or 1.0
			bom_items = _get_bom_rm_items(bom_no)

			for bi in bom_items:
				rm_code = bi.item_code
				# stock_qty in BOM Item / BOM Explosion Item is per BOM quantity
				req_stock_qty = (flt(bi.stock_qty) / bom_qty) * flt(row.qty) * scrap_factor
				if req_stock_qty <= 0:
					continue

				if rm_code not in rm_agg:
					rm_agg[rm_code] = {
						"required_qty": 0.0,
						"needed_by": sched["fg_start_date"],
						"source_item_code": row.item_code,
						"project": row.project,
					}
				rm_agg[rm_code]["required_qty"] += req_stock_qty
				if getdate(sched["fg_start_date"]) < getdate(rm_agg[rm_code]["needed_by"]):
					rm_agg[rm_code]["needed_by"] = sched["fg_start_date"]
				if not rm_agg[rm_code]["project"] and row.project:
					rm_agg[rm_code]["project"] = row.project

		for rm_code, info in rm_agg.items():
			rm_doc = frappe.get_cached_doc("Item", rm_code)
			if not cint(rm_doc.is_stock_item):
				continue

			rm_wh = self.for_warehouse or _get_item_default_warehouse(rm_code, company)
			projected_avail = _get_rm_projected_qty(rm_code, company, rm_wh)
			rm_ss = flt(rm_doc.safety_stock)
			shortage_stock = max(0.0, (info["required_qty"] + rm_ss) - projected_avail)
			if shortage_stock <= 0:
				continue

			purchase_uom = rm_doc.purchase_uom or rm_doc.stock_uom
			conv_factor = 1.0
			if purchase_uom != rm_doc.stock_uom:
				conv_factor = _get_uom_conversion_factor(rm_doc, purchase_uom)

			mr_qty = shortage_stock / conv_factor
			min_order_stock = flt(rm_doc.min_order_qty)
			if min_order_stock > 0 and shortage_stock < min_order_stock:
				mr_qty = min_order_stock / conv_factor

			if cint(frappe.db.get_value("UOM", purchase_uom, "must_be_whole_number")):
				mr_qty = math.ceil(mr_qty)

			rm_lt = cint(rm_doc.lead_time_days)
			rm_needed_by = info["needed_by"]
			order_by = add_days(rm_needed_by, -rm_lt)
			earliest_arrival = add_days(nowdate(), rm_lt)
			sched_date = rm_needed_by if getdate(rm_needed_by) >= getdate(earliest_arrival) else earliest_arrival

			planned_rows.append({
				"item_code": rm_code,
				"item_name": rm_doc.item_name,
				"material_request_type": "Purchase",
				"source_item_code": info["source_item_code"],
				"warehouse": rm_wh,
				"required_qty": flt(info["required_qty"], 4),
				"available_qty": flt(projected_avail, 4),
				"safety_stock": rm_ss,
				"qty": flt(mr_qty, 4),
				"uom": purchase_uom,
				"stock_uom": rm_doc.stock_uom,
				"conversion_factor": conv_factor,
				"min_order_qty": min_order_stock,
				"lead_time_days": rm_lt,
				"schedule_date": sched_date,
				"order_by_date": order_by,
				"is_urgent": 1 if getdate(order_by) < getdate(nowdate()) else 0,
				"project": info["project"],
			})

		self.set("mr_items", [])
		for r in planned_rows:
			self.append("mr_items", r)

		return planned_rows


def _get_item_default_warehouse(item_code, company):
	if not company:
		return None
	return frappe.db.get_value("Item Default", {"parent": item_code, "company": company}, "default_warehouse")


def _get_uom_conversion_factor(item_doc, uom):
	for d in getattr(item_doc, "uoms", None) or []:
		if d.uom == uom and flt(d.conversion_factor) > 0:
			return flt(d.conversion_factor)
	return 1.0


def _get_bom_rm_items(bom_no):
	items = frappe.db.sql("""
		SELECT item_code, SUM(stock_qty) AS stock_qty
		FROM `tabBOM Explosion Item`
		WHERE parent = %s AND docstatus < 2
		GROUP BY item_code
	""", (bom_no,), as_dict=True)
	if items:
		return items
	return frappe.db.sql("""
		SELECT item_code, SUM(stock_qty) AS stock_qty
		FROM `tabBOM Item`
		WHERE parent = %s AND docstatus < 2
		GROUP BY item_code
	""", (bom_no,), as_dict=True)


def _get_rm_projected_qty(item_code, company, warehouse=None):
	if warehouse:
		lft, rgt = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"]) or (None, None)
		if lft is not None and rgt is not None:
			res = frappe.db.sql("""
				SELECT IFNULL(SUM(b.projected_qty), 0)
				FROM `tabBin` b
				INNER JOIN `tabWarehouse` w ON w.name = b.warehouse
				WHERE b.item_code = %s AND w.company = %s AND w.lft >= %s AND w.rgt <= %s
			""", (item_code, company, lft, rgt))
			return flt(res[0][0]) if res else 0.0

	res = frappe.db.sql("""
		SELECT IFNULL(SUM(b.projected_qty), 0)
		FROM `tabBin` b
		INNER JOIN `tabWarehouse` w ON w.name = b.warehouse
		WHERE b.item_code = %s AND w.company = %s
	""", (item_code, company))
	return flt(res[0][0]) if res else 0.0


@frappe.whitelist()
def generate_mr_plan(doc):
	"""Generate MR plan from UI (works before Save/Submit)."""
	if isinstance(doc, str):
		doc = frappe.get_doc(json.loads(doc))
	elif isinstance(doc, dict):
		doc = frappe.get_doc(doc)
	return doc.plan_material_requests()


@frappe.whitelist()
def create_material_requests(ppp_name, submit=0):
	"""Create ERPNext v12 Material Requests grouped by material_request_type from PPP mr_items."""
	ppp = frappe.get_doc("Pre Production Plan", ppp_name)
	ppp.check_permission("write")

	if ppp.docstatus != 1:
		frappe.throw(_("Pre Production Plan must be submitted before creating Material Requests."))

	company = ppp.company or frappe.defaults.get_user_default("Company") or frappe.db.get_single_value("Global Defaults", "default_company")
	pending_rows = [d for d in ppp.mr_items if flt(d.qty) > 0 and not d.material_request]
	if not pending_rows:
		frappe.throw(_("No pending Material Request Plan rows found."))

	grouped = {}
	for row in pending_rows:
		if row.material_request_type == "Purchase":
			require_project = frappe.db.get_value("Item", row.item_code, "require_project")
			if require_project and not row.project:
				frappe.throw(_("Item {0} requires a Project on MR Plan row {1}.").format(row.item_code, row.idx))
		grouped.setdefault(row.material_request_type, []).append(row)

	created_mrs = []
	for mr_type, rows in grouped.items():
		mr = frappe.new_doc("Material Request")
		mr.material_request_type = mr_type
		mr.company = company
		mr.transaction_date = nowdate()
		mr.schedule_date = min(getdate(r.schedule_date) for r in rows)
		if mr.meta.has_field("department") and frappe.db.exists("Department", "PPIC"):
			mr.department = "PPIC"

		for r in rows:
			item_wh = r.warehouse or ppp.for_warehouse or _get_item_default_warehouse(r.item_code, company)
			if not item_wh:
				frappe.throw(_("Warehouse is required for Item {0} on MR Plan row {1}.").format(r.item_code, r.idx))
			mr_item = {
				"item_code": r.item_code,
				"qty": flt(r.qty),
				"uom": r.uom or r.stock_uom,
				"stock_uom": r.stock_uom or r.uom,
				"conversion_factor": flt(r.conversion_factor) or 1.0,
				"warehouse": item_wh,
				"schedule_date": r.schedule_date,
				"project": r.project,
			}
			if mr_type == "Manufacture" and frappe.get_meta("Material Request Item").has_field("bom_no"):
				mr_item["bom_no"] = frappe.db.get_value("Item", r.item_code, "default_bom")
			mr.append("items", mr_item)

		mr.insert()
		if cint(submit):
			mr.submit()
		created_mrs.append(mr.name)

		for r in rows:
			frappe.db.set_value("PPP Material Request Plan", r.name, "material_request", mr.name)

	return created_mrs


@frappe.whitelist()
def get_group_items(doctype, txt, searchfield, start, page_len, filters):
	"""Filter Planned Qty item_code Link to items inside the selected PPP Item Group."""
	item_group = (filters or {}).get("item_group")
	if not item_group:
		return []
	return frappe.db.sql("""
		SELECT pi.item, i.item_name
		FROM `tabPPP Item` pi
		INNER JOIN `tabItem` i ON i.name = pi.item
		WHERE pi.parent = %s
		  AND pi.parenttype = 'PPP Item Group'
		  AND (pi.item LIKE %s OR i.item_name LIKE %s)
		ORDER BY pi.idx ASC
		LIMIT %s, %s
	""", (item_group, "%{0}%".format(txt or ""), "%{0}%".format(txt or ""), cint(start), cint(page_len)))


@frappe.whitelist()
def get_ppp_item_details(item_code, item_group=None):
	"""Return supplier, source_type, default BOM, lead_time_days, and batch_size for a Planned Qty row."""
	if not item_code:
		return {}

	item_info = frappe.db.get_value(
		"Item",
		item_code,
		["default_bom", "lead_time_days", "is_sub_contracted_item"],
		as_dict=True,
	) or frappe._dict()

	supplier = None
	if item_group:
		supplier = frappe.db.get_value(
			"PPP Item",
			{"parent": item_group, "parenttype": "PPP Item Group", "item": item_code},
			"supplier",
		)

	bom_no = item_info.get("default_bom") or frappe.db.get_value(
		"BOM", {"item": item_code, "is_default": 1, "is_active": 1, "docstatus": 1}, "name"
	)
	batch_size = flt(frappe.db.get_value("BOM", bom_no, "quantity")) if bom_no else 0.0
	is_subcontract = bool(supplier) or bool(cint(item_info.get("is_sub_contracted_item")))

	return {
		"supplier": supplier,
		"source_type": "Subcontract" if is_subcontract else "Internal Manufacture",
		"bom_no": bom_no,
		"lead_time_days": cint(item_info.get("lead_time_days")),
		"batch_size": batch_size,
	}


@frappe.whitelist()
def get_data(
	item_group=None,
	target_date=None,
	month=None,
	year=None,
	confidence_level="84%",
	planning_horizon_months=1.0,
	qc_lead_time_days=0,
	include_dist_stock=1,
	effective_lead_time_days=0,
):
	if not item_group or not target_date:
		return {}

	wh_fg_docs = frappe.db.get_list("Warehouse", {"warehouse_type": ["in", ["Production Output"]]}, ["name"])
	wh_fg = [d.name for d in wh_fg_docs]
	wip_docs = frappe.db.get_list("Warehouse", {"warehouse_type": "Production"}, ["name"])
	wip = [d.name for d in wip_docs]

	items_doc = frappe.get_doc("PPP Item Group", item_group)
	items_list = [i.item for i in items_doc.item]
	if not items_list:
		return {}

	placeholders = ", ".join(["%s"] * len(items_list))
	t_date = getdate(target_date)
	end_yr, end_mo, start_24m, end_completed = get_completed_month_window(t_date)

	# 1. Completed calendar months time series (24 months) using stock_qty
	monthly_sales_query = f"""
		SELECT
			YEAR(p.posting_date) AS yr,
			MONTH(p.posting_date) AS mo,
			SUM(IFNULL(i.stock_qty, i.qty)) AS total_qty
		FROM `tabSales Invoice` p
		INNER JOIN `tabSales Invoice Item` i ON p.name = i.parent
		WHERE p.docstatus = 1
		  AND IFNULL(p.is_opening, 'No') = 'No'
		  AND p.posting_date BETWEEN %s AND %s
		  AND i.item_code IN ({placeholders})
		GROUP BY yr, mo
	"""
	sales_rows = frappe.db.sql(
		monthly_sales_query,
		tuple([start_24m, end_completed] + items_list),
		as_dict=True,
	)

	series_24m_tuples = build_monthly_series(sales_rows, end_yr, end_mo, num_months=24)
	series_24m = [qty for _, _, qty in series_24m_tuples]
	series_12m = series_24m[-12:]
	series_3m = series_24m[-3:]

	ams12_qty = sum(series_12m) / 12.0
	ams3_qty = sum(series_3m) / 3.0
	last_completed_sales = series_24m[-1]

	# 2. Lead time (explicit override or max item lead time in group)
	item_lt_row = frappe.db.sql(f"""
		SELECT IFNULL(MAX(lead_time_days), 0) AS max_lt
		FROM `tabItem`
		WHERE name IN ({placeholders})
	""", tuple(items_list), as_dict=True)
	group_max_lt = cint(item_lt_row[0].get("max_lt")) if item_lt_row else 0
	eff_lt_days = cint(effective_lead_time_days) or group_max_lt
	total_lt_days = eff_lt_days + cint(qc_lead_time_days)

	# 3. Statistical forecast (Fast Moving vs Slow Moving)
	horizon_m = max(1.0, flt(planning_horizon_months)) + (total_lt_days / 30.0 if total_lt_days > 0 else 0.0)
	if items_doc.group_pareto == "Slow Moving":
		stat_monthly = forecast_croston_sba(series_24m)
		stat_horizon = stat_monthly * horizon_m
		stat_method = "Croston-SBA (Slow Moving)"
	else:
		steps_to_target = max(1, (t_date.year * 12 + t_date.month) - (end_yr * 12 + end_mo))
		stat_monthly, stat_horizon, stat_method = forecast_fast_moving(
			series_24m,
			target_month_num=t_date.month,
			end_month_num=end_mo,
			steps_to_target=steps_to_target,
			horizon_months=horizon_m,
		)

	# 4. Sales Forecast lookup (correct calendar prev month + target month with year rollover)
	prev_yr, prev_mo = _add_calendar_months(t_date.year, t_date.month, -1)
	prev_month_str = MONTH_ABBR[prev_mo - 1]
	prev_year_str = "{0:02d}".format(prev_yr % 100)
	target_month_str = MONTH_ABBR[t_date.month - 1]
	target_year_str = "{0:02d}".format(t_date.year % 100)

	prevFcRofo = frappe.db.sql("""
		SELECT forecast, rofo FROM `tabSales Forecast`
		WHERE month = %s AND year = %s AND item_group = %s AND docstatus < 2
		LIMIT 1
	""", (prev_month_str, prev_year_str, item_group), as_dict=True)

	nextFcRofo = frappe.db.sql("""
		SELECT forecast, rofo FROM `tabSales Forecast`
		WHERE month = %s AND year = %s AND item_group = %s AND docstatus < 2
		LIMIT 1
	""", (target_month_str, target_year_str, item_group), as_dict=True)

	# Build historical forecast vs actual pairs for accuracy-weighted consensus
	hist_rows = []
	for offset in range(1, 7):
		h_yr, h_mo = _add_calendar_months(end_yr, end_mo, -(offset - 1))
		h_month_str = MONTH_ABBR[h_mo - 1]
		h_year_str = "{0:02d}".format(h_yr % 100)
		sf = frappe.db.sql("""
			SELECT forecast, rofo FROM `tabSales Forecast`
			WHERE month = %s AND year = %s AND item_group = %s AND docstatus < 2
			LIMIT 1
		""", (h_month_str, h_year_str, item_group), as_dict=True)
		if not sf:
			continue
		mkt_f = flt(sf[0].get("forecast")) or flt(sf[0].get("rofo"))
		idx_in_24 = len(series_24m) - offset
		if idx_in_24 >= 3 and mkt_f > 0:
			stat_prev_3 = sum(series_24m[idx_in_24 - 3:idx_in_24]) / 3.0
			hist_rows.append({
				"actual": series_24m[idx_in_24],
				"mkt_forecast": mkt_f,
				"stat_forecast": stat_prev_3,
			})

	mkt_forecast = flt(nextFcRofo[0].get("forecast")) if nextFcRofo else 0.0
	mkt_rofo = flt(nextFcRofo[0].get("rofo")) if nextFcRofo else 0.0
	consensus_monthly, mkt_weight, consensus_label = compute_consensus_demand(
		stat_monthly, mkt_forecast, mkt_rofo, history_rows=hist_rows
	)
	scale_ratio = (stat_horizon / stat_monthly) if stat_monthly > 0 else horizon_m
	consensus_horizon = consensus_monthly * scale_ratio
	forecast_method = "{0} | {1}".format(stat_method, consensus_label)

	# 5. Safety stock for AMS3 & AMS12
	ref_ss_months = flt(items_doc.safety_stock_ams)
	ss_info = compute_safety_stock_ams3(
		series_12m,
		ams3_qty,
		confidence_level=confidence_level or "84%",
		lead_time_days=total_lt_days,
		ref_safety_stock_months=ref_ss_months,
	)

	# 6. Current Stock, Reserved SO, WIP, and Open Supply Pipeline (WO + Subcontract PO + MR)
	stock_result = frappe.db.sql(f"""
		SELECT SUM(actual_qty) AS qty, SUM(reserved_qty) AS reserved_qty, warehouse
		FROM `tabBin`
		WHERE warehouse IN ({', '.join(['%s'] * len(wh_fg))}) AND item_code IN ({placeholders})
		GROUP BY warehouse
	""", tuple(wh_fg + items_list), as_dict=True) if wh_fg else []

	wip_result = frappe.db.sql(f"""
		SELECT SUM(actual_qty) AS qty, warehouse
		FROM `tabBin`
		WHERE warehouse IN ({', '.join(['%s'] * len(wip))}) AND item_code IN ({placeholders})
		GROUP BY warehouse
	""", tuple(wip + items_list), as_dict=True) if wip else []

	stock_dist_result = frappe.db.sql(f"""
		SELECT SUM(actual_qty) AS qty, SUM(reserved_qty) AS reserved_qty, warehouse
		FROM `tabBin`
		WHERE warehouse REGEXP '^D [A-Z]{{3}} - [A-Z]{{2}}' AND item_code IN ({placeholders})
		GROUP BY warehouse
	""", tuple(items_list), as_dict=True)

	stock_qty = sum((flt(i.qty) for i in stock_result))
	stock_dist_qty = sum((flt(i.qty) for i in stock_dist_result))
	wip_qty = sum((flt(i.qty) for i in wip_result))
	reserved_so_qty = sum((flt(i.reserved_qty) for i in stock_result)) + sum((flt(i.reserved_qty) for i in stock_dist_result))

	open_wo_row = frappe.db.sql(f"""
		SELECT IFNULL(SUM(GREATEST(0, qty - produced_qty)), 0) AS qty
		FROM `tabWork Order`
		WHERE docstatus = 1
		  AND status NOT IN ('Completed', 'Stopped', 'Cancelled')
		  AND production_item IN ({placeholders})
	""", tuple(items_list), as_dict=True)
	open_wo_qty = flt(open_wo_row[0].get("qty")) if open_wo_row else 0.0

	open_sub_po_row = frappe.db.sql(f"""
		SELECT IFNULL(SUM(GREATEST(0, poi.qty - poi.received_qty) * IFNULL(poi.conversion_factor, 1)), 0) AS qty
		FROM `tabPurchase Order` po
		INNER JOIN `tabPurchase Order Item` poi ON poi.parent = po.name
		WHERE po.docstatus = 1
		  AND po.is_subcontracted = 'Yes'
		  AND po.status NOT IN ('Closed', 'Completed', 'Cancelled')
		  AND poi.item_code IN ({placeholders})
	""", tuple(items_list), as_dict=True)
	open_sub_po_qty = flt(open_sub_po_row[0].get("qty")) if open_sub_po_row else 0.0

	open_mr_row = frappe.db.sql(f"""
		SELECT IFNULL(SUM(GREATEST(0, mri.stock_qty - IFNULL(mri.ordered_qty, 0) * IFNULL(mri.conversion_factor, 1))), 0) AS qty
		FROM `tabMaterial Request` mr
		INNER JOIN `tabMaterial Request Item` mri ON mri.parent = mr.name
		WHERE mr.docstatus = 1
		  AND mr.status NOT IN ('Stopped', 'Cancelled', 'Ordered', 'Issued', 'Transferred', 'Received')
		  AND mr.material_request_type IN ('Manufacture', 'Purchase')
		  AND mri.item_code IN ({placeholders})
	""", tuple(items_list), as_dict=True)
	open_mr_qty = flt(open_mr_row[0].get("qty")) if open_mr_row else 0.0

	open_supply_qty = open_wo_qty + open_sub_po_qty + open_mr_qty

	use_dist = bool(cint(include_dist_stock))
	recommended_qty = compute_recommended_production(
		horizon_demand=consensus_horizon,
		min_safety_stock_qty=ss_info["min_safety_stock_qty"],
		stock_fg=stock_qty,
		stock_dist=stock_dist_qty,
		wip_qty=wip_qty,
		open_supply_qty=open_supply_qty,
		reserved_so_qty=reserved_so_qty,
		include_dist_stock=use_dist,
	)

	prev_rofo_val = flt(prevFcRofo[0].get("rofo")) if prevFcRofo else 0.0
	accuracy_pct = compute_forecast_accuracy(last_completed_sales, prev_rofo_val or mkt_rofo)
	total_stock = stock_qty + (stock_dist_qty if use_dist else 0.0)

	return {
		"ams3": frappe._dict({"qty": ams3_qty}),
		"ams12": frappe._dict({"qty": ams12_qty, "std_val": ss_info["std_12"]}),
		"total_sales": frappe._dict({"qty": last_completed_sales}),
		"stock": stock_result,
		"wip": wip_result,
		"stock_dist": stock_dist_result,
		"prevFcRofo": prevFcRofo,
		"nextFcRofo": nextFcRofo,
		"stock_qty": stock_qty,
		"stock_dist_qty": stock_dist_qty,
		"total_stock": total_stock,
		"wip_qty": wip_qty,
		"open_supply_qty": open_supply_qty,
		"reserved_so_qty": reserved_so_qty,
		"statistical_forecast": stat_monthly,
		"consensus_forecast": consensus_monthly,
		"forecast_method": forecast_method,
		"effective_lead_time_days": eff_lt_days,
		"safety_stock_ams3_qty": round(ss_info["ss_ams3_qty"]),
		"min_safety_stock_qty": ss_info["min_safety_stock_qty"],
		"safety_stock": round(total_stock / mkt_rofo, 2) if mkt_rofo > 0 else 0.0,
		"safety_stock_ams3": round(total_stock / ams3_qty, 2) if ams3_qty > 0 else 0.0,
		"accuracy": round(accuracy_pct, 2),
		"recommended_qty": round(recommended_qty, 2),
	}
