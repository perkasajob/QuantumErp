# -*- coding: utf-8 -*-
# Copyright (c) 2020, Perkasa JoB and Contributors
# License: QL. See license.txt

from math import ceil

import frappe
from frappe.model.document import Document
from frappe import _
from frappe.utils import cint, flt, time_diff_in_hours, get_datetime, time_diff, get_link_to_form
from erpnext.manufacturing.doctype.job_card.job_card import JobCard


def round_time_logs(doc, method=None):
	# Run after ERPNext validates timestamps and before worker totals are calculated.
	total = 0
	for row in doc.get("time_logs") or []:
		if row.from_time and row.to_time:
			elapsed = get_datetime(row.to_time) - get_datetime(row.from_time)
			row.time_in_mins = ceil(elapsed.total_seconds() / 60)
		else:
			row.time_in_mins = 0
		total += row.time_in_mins
	doc.total_time_in_mins = total


class QLJobCard(JobCard):
	def before_save(self):
		operations = frappe.get_all(
			"BOM Operation",
			filters={
				"parent": self.bom_no,
				"parenttype": "BOM",
				"operation": self.operation,
				"workstation": self.workstation,
			},
			fields=["time_in_mins", "worker_standard_time"],
			limit_page_length=2,
		)

		if not operations:
			frappe.throw(
				"No row in BOM {0} matches operation {1} at workstation {2}.".format(
					self.bom_no, self.operation, self.workstation
				)
			)

		# if len(operations) > 1:
		# 	frappe.throw(
		# 		"Multiple rows in BOM {0} match operation {1} at workstation {2}. "
		# 		"Cannot determine which time standards to use.".format(
		# 			self.bom_no, self.operation, self.workstation
		# 		)
		# 	)

		operation = operations[0]
		self.standard_time = operation.time_in_mins
		self.standard_worker_time = operation.worker_standard_time

		self.total_worker_time = sum(
			flt(row.worker) * flt(row.time_in_mins)
			for row in self.get("time_logs") or []
		)

		self.time_overrun = cint(self.total_time_in_mins) - cint(self.standard_time)
		self.worker_time_overrun = (
			cint(self.total_worker_time) - cint(self.standard_worker_time)
		)
	
	def validate_job_card(self):
		if not self.time_logs:
			frappe.throw(_("Time logs are required for {0} {1}")
				.format(frappe.bold("Job Card"), get_link_to_form("Job Card", self.name)))

	def on_submit(self):
		self.validate_job_card()
		self.update_work_order()
		self.set_transferred_qty_ql()

	def get_overlap_for(self, args):
		existing = frappe.db.sql("""select jctl.idx as name from
			`tabJob Card Time Log` jctl where
			(
				(%(from_time)s > jctl.from_time and %(from_time)s < jctl.to_time) or
				(%(to_time)s > jctl.from_time and %(to_time)s < jctl.to_time) or
				(%(from_time)s <= jctl.from_time and %(to_time)s >= jctl.to_time))
			and jctl.idx!=%(idx)s and jctl.parent=%(parent)s""",
			{
				"from_time": args.from_time,
				"to_time": args.to_time,
				"idx": args.idx,
				"parent": args.parent or "No Name"
			}, as_dict=True)

		return existing[0] if existing else None

	def set_transferred_qty_ql(self, update_status=False):
		if not self.items:
			self.transferred_qty = self.for_quantity if self.docstatus == 1 else 0

		doc = frappe.get_doc('Work Order', self.get('work_order'))
		if doc.transfer_material_against == 'Work Order' or doc.skip_transfer:
			return

		if self.items:
			self.transferred_qty = frappe.db.get_value('Stock Entry', {
				'job_card': self.name,
				'work_order': self.work_order,
				'docstatus': 1
			}, 'sum(fg_completed_qty)') or 0

		self.db_set("transferred_qty", self.transferred_qty)

		qty = 0
		if self.work_order:
			doc = frappe.get_doc('Work Order', self.work_order)
			if doc.transfer_material_against == 'Job Card' and not doc.skip_transfer:
				completed = True
				for d in doc.operations:
					if d.status != 'Completed':
						completed = False
						break

				if completed:
					job_cards = frappe.get_all('Job Card', filters = {'work_order': self.work_order,
						'docstatus': ('!=', 2)}, fields = 'sum(transferred_qty) as qty', group_by='operation_id')

					if job_cards:
						qty = min([d.qty for d in job_cards])

			# if doc.material_transferred_for_manufacturing > 0:
			# 	doc.db_set('material_transferred_for_manufacturing', qty)

		self.set_status(update_status)


@frappe.whitelist()
def get_workstations(doctype, txt, searchfield, start, page_len, filters):
	work_order = (filters or {}).get("work_order")
	if not isinstance(work_order, str) or not work_order:
		frappe.msgprint(_("Please select a Work Order first."))
		return []

	frappe.get_doc("Work Order", work_order).check_permission("read")
	args = {
		"parent": work_order,
		"parenttype": "Work Order",
		"workstation": ("!=", ""),
	}
	if txt:
		args["workstation"] = ("like", "%{0}%".format(txt))

	return frappe.get_all(
		"Work Order Operation",
		filters=args,
		fields=["distinct workstation as workstation"],
		order_by="workstation asc",
		limit_start=start,
		limit_page_length=page_len,
		as_list=1,
	)
