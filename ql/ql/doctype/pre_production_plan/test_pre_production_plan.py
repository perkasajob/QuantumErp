# -*- coding: utf-8 -*-
# Copyright (c) 2022, Perkasa JoB and Contributors
# See license.txt
from __future__ import unicode_literals

from datetime import date, datetime, timedelta
import os
import sys
import types
import unittest


def _ensure_frappe_shim():
	"""Allow running unit tests directly under standalone Python when frappe is not importable."""
	try:
		import frappe  # noqa: F401
		return False
	except ImportError:
		frappe_mod = types.ModuleType("frappe")
		frappe_mod._ = lambda s: s
		frappe_mod.whitelist = lambda *a, **kw: (lambda fn: fn)
		frappe_mod._dict = lambda d=None: types.SimpleNamespace(**(d or {}))
		frappe_mod.throw = lambda msg, *a, **kw: (_ for _ in ()).throw(RuntimeError(msg))
		frappe_mod.db = types.SimpleNamespace()
		frappe_mod.defaults = types.SimpleNamespace(get_user_default=lambda *a: None)

		model_mod = types.ModuleType("frappe.model")
		doc_mod = types.ModuleType("frappe.model.document")

		class _DummyDocument(object):
			def __init__(self, *args, **kwargs):
				for k, v in kwargs.items():
					setattr(self, k, v)

			def set(self, key, val):
				setattr(self, key, val)

			def append(self, key, val):
				lst = getattr(self, key, None)
				if lst is None:
					lst = []
					setattr(self, key, lst)
				lst.append(types.SimpleNamespace(**val) if isinstance(val, dict) else val)

		doc_mod.Document = _DummyDocument

		utils_mod = types.ModuleType("frappe.utils")
		utils_mod.flt = lambda v, precision=None: round(float(v or 0.0), precision) if precision is not None else float(v or 0.0)
		utils_mod.cint = lambda v: int(float(v or 0))

		def _getdate(val=None):
			if val is None:
				return date.today()
			if isinstance(val, datetime):
				return val.date()
			if isinstance(val, date):
				return val
			return datetime.strptime(str(val)[:10], "%Y-%m-%d").date()

		utils_mod.getdate = _getdate
		utils_mod.nowdate = lambda: date.today().strftime("%Y-%m-%d")
		utils_mod.add_days = lambda d, days: _getdate(d) + timedelta(days=int(days))

		sys.modules["frappe"] = frappe_mod
		sys.modules["frappe.model"] = model_mod
		sys.modules["frappe.model.document"] = doc_mod
		sys.modules["frappe.utils"] = utils_mod
		return True


_USING_SHIM = _ensure_frappe_shim()

if _USING_SHIM:
	_APP_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
	if _APP_ROOT not in sys.path:
		sys.path.insert(0, _APP_ROOT)

from ql.ql.doctype.pre_production_plan import pre_production_plan as ppp  # noqa: E402


class TestPreProductionPlan(unittest.TestCase):
	def test_completed_month_window_mid_month_future_target(self):
		end_yr, end_mo, start_24m, end_completed = ppp.get_completed_month_window(
			target_date=date(2027, 1, 15),
			as_of_date=date(2026, 12, 3),
		)
		self.assertEqual((end_yr, end_mo), (2026, 11))
		self.assertEqual(start_24m, date(2024, 12, 1))
		self.assertEqual(end_completed, date(2026, 11, 30))

	def test_completed_month_window_january_rollover(self):
		end_yr, end_mo, start_24m, end_completed = ppp.get_completed_month_window(
			target_date=date(2026, 1, 10),
			as_of_date=date(2026, 1, 5),
		)
		self.assertEqual((end_yr, end_mo), (2025, 12))
		self.assertEqual(start_24m, date(2024, 1, 1))
		self.assertEqual(end_completed, date(2025, 12, 31))

	def test_build_monthly_series_chronological_and_zero_padded(self):
		rows = [
			{"yr": 2026, "mo": 9, "total_qty": 100},
			{"yr": 2026, "mo": 11, "total_qty": 300},
			{"yr": 2026, "mo": 8, "total_qty": -15},
		]
		series = ppp.build_monthly_series(rows, 2026, 11, num_months=4)
		self.assertEqual(
			series,
			[
				(2026, 8, 0.0),
				(2026, 9, 100.0),
				(2026, 10, 0.0),
				(2026, 11, 300.0),
			],
		)

	def test_winsorize_caps_single_tender_spike(self):
		vals = [100, 105, 98, 102, 101, 99, 103, 97, 100, 104, 1000, 101]
		capped = ppp.winsorize_series(vals)
		self.assertLess(capped[10], 200)
		self.assertEqual(capped[0], 100.0)

	def test_croston_sba_intermittent_demand(self):
		# Every 3 months ~90 units -> average monthly ~30
		series = [0, 0, 90, 0, 0, 90, 0, 0, 90, 0, 0, 90]
		pred = ppp.forecast_croston_sba(series, alpha=0.2)
		self.assertGreater(pred, 24.0)
		self.assertLess(pred, 32.0)

	def test_fast_moving_seasonal_forecast(self):
		# Strong peak in January (index 1 mod 12 when ending Nov -> offset 1 is Jan)
		prior_12 = [100, 300, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100]
		last_12 = [110, 330, 110, 110, 110, 110, 110, 110, 110, 110, 110, 110]
		jan_first, jan_2m, method = ppp.forecast_fast_moving(
			prior_12 + last_12,
			target_month_num=1,
			end_month_num=11,
			steps_to_target=2,
			horizon_months=2.0,
		)
		self.assertEqual(method, "Seasonal Damped Holt")
		# Jan peak should exceed Feb normal month, so 1st month > half of 2-month total
		self.assertGreater(jan_first, jan_2m - jan_first)
		self.assertGreater(jan_first, 180.0)

	def test_consensus_weights_better_historical_source(self):
		# MKT was consistently accurate, stat was far off -> MKT should get higher weight (up to 0.75)
		hist = [
			{"actual": 100, "mkt_forecast": 98, "stat_forecast": 160},
			{"actual": 120, "mkt_forecast": 122, "stat_forecast": 180},
			{"actual": 110, "mkt_forecast": 109, "stat_forecast": 170},
		]
		consensus, w_mkt, _ = ppp.compute_consensus_demand(160, 100, 100, history_rows=hist)
		self.assertGreater(w_mkt, 0.7)
		self.assertLess(consensus, 120)

	def test_safety_stock_ams3_lead_time_and_policy_floor(self):
		series = [100, 120, 90, 110, 130, 95, 105, 115, 125, 100, 110, 120]
		ams3 = sum(series[-3:]) / 3.0
		ss_1m = ppp.compute_safety_stock_ams3(series, ams3, confidence_level="95%", lead_time_days=30, ref_safety_stock_months=0.0)
		ss_2m = ppp.compute_safety_stock_ams3(series, ams3, confidence_level="95%", lead_time_days=60, ref_safety_stock_months=0.0)
		self.assertGreater(ss_2m["ss_ams3_qty"], ss_1m["ss_ams3_qty"])

		ss_floor = ppp.compute_safety_stock_ams3(series, ams3, confidence_level="84%", lead_time_days=30, ref_safety_stock_months=1.5)
		self.assertEqual(ss_floor["min_safety_stock_qty"], round(1.5 * ams3))

	def test_recommended_production_nets_pipeline_and_reservations(self):
		# Demand 500 + SS 150 = 650 gross
		# Supply: FG 100 + Dist 50 + WIP 40 + Open WO/PO/MR 60 - Reserved SO 20 = 230
		# Expected net = 420
		qty = ppp.compute_recommended_production(
			horizon_demand=500,
			min_safety_stock_qty=150,
			stock_fg=100,
			stock_dist=50,
			wip_qty=40,
			open_supply_qty=60,
			reserved_so_qty=20,
			include_dist_stock=True,
		)
		self.assertEqual(qty, 420.0)

		# Excluding distributor stock increases requirement by 50
		qty_no_dist = ppp.compute_recommended_production(
			horizon_demand=500,
			min_safety_stock_qty=150,
			stock_fg=100,
			stock_dist=50,
			wip_qty=40,
			open_supply_qty=60,
			reserved_so_qty=20,
			include_dist_stock=False,
		)
		self.assertEqual(qty_no_dist, 470.0)

	def test_mr_schedule_backward_and_urgent_flag(self):
		# Target 2026-12-30, FG LT 10d, QC 5d -> FG start 2026-12-15; RM LT 20d -> order_by 2026-11-25 (past today 2026-12-03 => urgent!)
		sched = ppp.compute_mr_schedule(
			target_date=date(2026, 12, 30),
			fg_lead_time_days=10,
			qc_lead_time_days=5,
			rm_lead_time_days=20,
			today_date=date(2026, 12, 3),
		)
		self.assertEqual(sched["fg_start_date"], date(2026, 12, 15))
		self.assertEqual(sched["order_by_date"], date(2026, 11, 25))
		self.assertEqual(sched["schedule_date"], date(2026, 12, 23))
		self.assertEqual(sched["is_urgent"], 1)

	def test_plan_material_requests_internal_and_subcontract_netting(self):
		if not _USING_SHIM:
			return

		# Mock DB & item/BOM lookups to test end-to-end MR explosion & netting
		orig_get_cached_doc = getattr(ppp.frappe, "get_cached_doc", None)
		orig_db = ppp.frappe.db
		orig_get_bom_rm = ppp._get_bom_rm_items
		orig_get_proj = ppp._get_rm_projected_qty

		try:
			items = {
				"FG-INT": types.SimpleNamespace(
					name="FG-INT", item_name="FG Internal", stock_uom="Pcs",
					lead_time_days=10, is_sub_contracted_item=0, default_bom="BOM-INT",
					min_order_qty=0, is_stock_item=1, purchase_uom=None, safety_stock=0, uoms=[],
				),
				"FG-SUB": types.SimpleNamespace(
					name="FG-SUB", item_name="FG Subcontract", stock_uom="Pcs",
					lead_time_days=15, is_sub_contracted_item=1, default_bom="BOM-SUB",
					min_order_qty=0, is_stock_item=1, purchase_uom=None, safety_stock=0, uoms=[],
				),
				"RM-API": types.SimpleNamespace(
					name="RM-API", item_name="Active API", stock_uom="Gram",
					lead_time_days=20, is_sub_contracted_item=0, default_bom=None,
					min_order_qty=500, is_stock_item=1, purchase_uom="Kg", safety_stock=200,
					uoms=[types.SimpleNamespace(uom="Kg", conversion_factor=1000.0)],
				),
			}

			def fake_get_value(doctype, filters, fieldname=None, as_dict=False):
				if doctype == "QL Settings":
					return 0.0
				if doctype == "Warehouse":
					return "FG Output - QL"
				if doctype == "BOM":
					return 100.0
				if doctype == "Item Default":
					return "Main Store - QL"
				if doctype == "UOM":
					return 1 if filters == "Kg" else 0
				return None

			ppp.frappe.get_cached_doc = lambda dt, name: items[name]
			ppp.frappe.db = types.SimpleNamespace(
				get_single_value=lambda dt, field: 10.0 if field == "scrap_allowance" else "QL",
				get_value=fake_get_value,
			)
			ppp._get_bom_rm_items = lambda bom_no: [types.SimpleNamespace(item_code="RM-API", stock_qty=1000.0)]
			ppp._get_rm_projected_qty = lambda item_code, company, wh: 500.0

			doc = ppp.PreProductionPlan(
				company="QL",
				target_date="2027-01-30",
				qc_lead_time_days=5,
				for_warehouse="Main Store - QL",
				planned_qty=[
					types.SimpleNamespace(
						item_code="FG-INT", source_type="Internal Manufacture", supplier=None,
						qty=100, bom_no="BOM-INT", lead_time_days=10, project="PROJ-01",
					),
					types.SimpleNamespace(
						item_code="FG-SUB", source_type="Subcontract", supplier="SUP-01",
						qty=200, bom_no="BOM-SUB", lead_time_days=15, project="PROJ-01",
					),
				],
			)
			rows = doc.plan_material_requests()
			self.assertEqual(len(rows), 3)
			self.assertEqual(rows[0]["material_request_type"], "Manufacture")
			self.assertEqual(rows[1]["material_request_type"], "Purchase")
			self.assertEqual(rows[1]["supplier"], "SUP-01")
			# RM-API: (100/100*1000 + 200/100*1000)*1.10 = 3300g + 200g SS - 500g avail = 3000g -> 3.0 Kg
			rm_row = rows[2]
			self.assertEqual(rm_row["item_code"], "RM-API")
			self.assertEqual(rm_row["uom"], "Kg")
			self.assertAlmostEqual(rm_row["qty"], 3.0, places=3)
			# Earliest FG start: FG-SUB has 15+5=20d before 2027-01-30 => 2027-01-10; RM LT 20d => order_by 2026-12-21
			self.assertEqual(str(rm_row["order_by_date"]), "2026-12-21")
		finally:
			if orig_get_cached_doc is not None:
				ppp.frappe.get_cached_doc = orig_get_cached_doc
			ppp.frappe.db = orig_db
			ppp._get_bom_rm_items = orig_get_bom_rm
			ppp._get_rm_projected_qty = orig_get_proj


if __name__ == "__main__":
	unittest.main()
