# -*- coding: utf-8 -*-
# Copyright (c) 2022, Perkasa JoB and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
import frappe
from frappe.model.document import Document
import statistics

class PreProductionPlan(Document):
	def validate(self):
		for item in self.planned_qty:
			item.batch_qty = item.qty / item.batch_size if item.batch_size else 0
		self.total_planned_qty = sum(item.qty for item in self.planned_qty)
		self.total_batch_qty = sum(item.batch_qty for item in self.planned_qty)

@frappe.whitelist()
def get_data(item_group=None, target_date=None, month=None, year=None):
	wh_fg_docs = frappe.db.get_list("Warehouse", {"warehouse_type": ["in", ["Production Output"]]}, ["name"])
	wh_fg = [d.name for d in wh_fg_docs]
	wip_docs = frappe.db.get_list("Warehouse", {"warehouse_type": "Production"}, ["name"])
	wip = [d.name for d in wip_docs]
	
	items_doc = frappe.get_doc("PPP Item Group", item_group)
	items_list = [i.item for i in items_doc.item]
	
	if not items_list:
		return {}

	month_arr = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

	try:
		m_int = int(month)
		prev_month = month_arr[m_int - 1]
		next_month = month_arr[m_int % 12]
	except Exception:
		prev_month = month_arr[0]
		next_month = month_arr[1]

	placeholders = ', '.join(['%s'] * len(items_list))
	query_args = tuple([target_date, target_date] + items_list)
	
	monthly_sales_query = f"""
		SELECT 
			YEAR(p.posting_date) AS yr,
			MONTH(p.posting_date) AS mo,
			SUM(i.qty) as total_qty
		FROM `tabSales Invoice` p
		INNER JOIN `tabSales Invoice Item` i ON p.name=i.parent
		WHERE p.docstatus=1 
		  AND p.posting_date BETWEEN DATE_SUB(%s, INTERVAL 12 MONTH) AND %s
		  AND i.item_code IN ({placeholders})
		GROUP BY yr, mo
	"""
	monthly_sales_data = frappe.db.sql(monthly_sales_query, query_args, as_dict=True)
	
	monthly_totals = [d.total_qty for d in monthly_sales_data]
	while len(monthly_totals) < 12:
		monthly_totals.append(0.0)
		
	std_val = statistics.stdev(monthly_totals) if len(monthly_totals) > 1 else 0.0

	ams12_qty = sum(monthly_totals) / 12
	ams12_result = frappe._dict({'qty': ams12_qty, 'std_val': std_val})

	ams3_query = f"""
		SELECT sum(i.qty) AS qty 
		FROM `tabSales Invoice` p 
		INNER JOIN `tabSales Invoice Item` i ON p.name=i.parent
		WHERE p.docstatus=1 
		  AND p.posting_date BETWEEN DATE_SUB(%s, INTERVAL 3 MONTH) AND %s 
		  AND i.item_code IN ({placeholders})
	"""
	ams3_raw = frappe.db.sql(ams3_query, query_args, as_dict=True)[0]
	ams3_qty = (ams3_raw.get('qty') or 0.0) / 3
	ams3_result = frappe._dict({'qty': ams3_qty})
	
	total_sales_query = f"""
		SELECT sum(i.qty) AS qty 
		FROM `tabSales Invoice` p 
		INNER JOIN `tabSales Invoice Item` i ON p.name=i.parent
		WHERE p.docstatus=1 
		  AND p.posting_date BETWEEN DATE_SUB(%s, INTERVAL 1 MONTH) AND %s 
		  AND i.item_code IN ({placeholders})
	"""
	total_sales_result = frappe.db.sql(total_sales_query, query_args, as_dict=True)[0]
	
	stock_result = frappe.db.sql(f"""
			SELECT sum(actual_qty) AS qty, warehouse FROM tabBin
			WHERE warehouse IN ({', '.join(['%s']*len(wh_fg))}) and item_code IN ({placeholders}) group by warehouse
		""", tuple(wh_fg + items_list), as_dict=True) if wh_fg else []

	wip_result = frappe.db.sql(f"""
			SELECT sum(actual_qty) AS qty, warehouse FROM tabBin
			WHERE warehouse IN ({', '.join(['%s']*len(wip))}) and item_code IN ({placeholders}) group by warehouse
		""", tuple(wip + items_list), as_dict=True) if wip else []

	stock_dist_result = frappe.db.sql(f"""
			SELECT sum(actual_qty) AS qty, warehouse FROM tabBin
			WHERE warehouse REGEXP '^D [A-Z]{{3}} - [A-Z]{{2}}' and item_code IN ({placeholders}) group by warehouse
		""", tuple(items_list), as_dict=True)

	prevFcRofo = frappe.db.sql("""SELECT forecast, rofo FROM `tabSales Forecast`
			WHERE month=%s and year=%s and item_group=%s LIMIT 1""",
				(prev_month, year, item_group), as_dict=True)
	nextFcRofo = frappe.db.sql("""SELECT forecast, rofo FROM `tabSales Forecast`
			WHERE month=%s and year=%s and item_group=%s LIMIT 1""",
				(next_month, year, item_group), as_dict=True)

	stock_qty = sum([(i.qty or 0) for i in stock_result])
	stock_dist_qty = sum([(i.qty or 0) for i in stock_dist_result])
	wip_qty = sum([(i.qty or 0) for i in wip_result])
	
	expected_demand = ams3_qty if ams3_qty > ams12_qty else ams12_qty
	forecast_qty = nextFcRofo[0].get('forecast') if nextFcRofo and nextFcRofo[0].get('forecast') else 0.0
	expected_demand = forecast_qty if forecast_qty > expected_demand else expected_demand
	
	recommended_qty = expected_demand - (stock_qty + wip_qty)
	if recommended_qty < 0:
		recommended_qty = 0

	res = {
		"ams3": ams3_result,
		"ams12": ams12_result,
		"total_sales": frappe._dict({'qty': total_sales_result.get('qty') or 0.0}),
		"stock": stock_result,
		"wip": wip_result,
		"stock_dist": stock_dist_result,
		"prevFcRofo": prevFcRofo,
		"nextFcRofo": nextFcRofo,
		"stock_qty": stock_qty,
		"stock_dist_qty": stock_dist_qty,
		"wip_qty": wip_qty,
		"recommended_qty": recommended_qty
	}

	return res