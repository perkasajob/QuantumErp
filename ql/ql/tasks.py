from __future__ import unicode_literals
from frappe import _
import frappe, math
from frappe.utils.background_jobs import enqueue
from frappe.utils import nowdate, date_diff, add_months, today, getdate, add_days, flt, get_last_day
from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification,\
    get_title, get_title_html
from datetime import datetime

def daily():
    quality_inspection_scheduler()

@frappe.whitelist()
def quality_inspection_scheduler(today=nowdate()):
    month_map = {'Monthly': 30, 'Quarterly': 3*30, 'Half-yearly': 6*30, 'Yearly': 12*30, '2 Yearly': 2*12*30 }

    qis = frappe.db.sql("""
        SELECT qi.name as qi_name, qi.retest_period, qi.modified as last_inspection_date, qi.batch_no, b.expiry_date,
            SUM(sle.actual_qty) as current_qty
        FROM
            `tabBatch` b
        INNER JOIN
            `tabQuality Inspection` qi ON b.name = qi.batch_no
        INNER JOIN
            `tabStock Ledger Entry` sle ON b.name = sle.batch_no
        WHERE
            b.expiry_date >= CURDATE()
            AND qi.docstatus = 1
            AND qi.status = 'Accepted'
            AND qi.retest = 0
            AND qi.retest_period IS NOT NULL
            AND qi.retest_period != ''
        GROUP BY
            b.name, qi.name
        HAVING
            SUM(sle.actual_qty) > 0""", as_dict=True)

    target_expiry_check = getdate(add_months(today(), 3))

    for qi in qis:
        should_retest = False
        days_offset = 0

        # --- Logic A: Retest based on Expiry Date (3 months before expiry) ---
        if qi.retest_period == "Expiry Date":
            # Compare dates strictly
            if getdate(qi.expiry_date) == target_expiry_check:
                should_retest = True

        # --- Logic B: Retest based on Time Period (Monthly, Yearly, etc) ---
        # Uncomment below if you want to enable the logic you had commented out
        # else:
        #     month_map = {'Monthly': 30, 'Quarterly': 90, 'Half-yearly': 180, 'Yearly': 360, '2 Yearly': 720}
        #     period_days = month_map.get(qi.retest_period, 0)
                #     days_offset = math.floor(month_map[qi.retest_period] * 0.25)
        #     if (datediff.days + days_offset) % month_map[qi.retest_period] == 0 :
        #         # logic to check if (today - last_inspection) >= period_days
        #         pass

        if should_retest:
            ql_settings = frappe.get_doc('QL Settings')
            create_retest_inspection(qi, ql_settings.qi_inspected_by_default, days_offset)

def create_retest_inspection(qi_data, inspector, offset_days=0):
    try:
        # Load the original document
        original_doc = frappe.get_doc('Quality Inspection', qi_data.qi_name)

        # Calculate Retest Count
        # Using count implies we want to know how many QIs exist for this batch
        count = frappe.db.count('Quality Inspection', filters={'batch_no': original_doc.batch_no})

        # Create Copy
        new_qi_doc = frappe.copy_doc(original_doc)

        # Safety check for VAT/Sampling calculation to avoid DivisionByZero
        vat_qty_divisor = new_qi_doc.vat_qty if new_qi_doc.vat_qty and new_qi_doc.vat_qty > 0 else 1
        calculated_vat = math.ceil(qi_data.current_qty / vat_qty_divisor)

        # Update Fields
        new_qi_doc.update({
            "completion_status": "Not Started",
            "status": "Rejected", # Assuming you want it rejected until approved
            "docstatus": 0, # Ensure it is a draft
            "retest": count,
            "report_date": add_days(today(), offset_days),
            "inspected_by": inspector,
            "vat": calculated_vat,
            "received_qty": qi_data.current_qty,
            "retest_period": "" # Clear this so the new doc doesn't trigger a loop
        })

        new_qi_doc.insert()

        new_qi_doc.add_comment('Comment', text=f"{original_doc.name} Scheduled Retest #{count}")

        frappe.db.commit()

    except frappe.DuplicateEntryError:
        # Already exists, just pass
        frappe.db.rollback()
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(f"Failed to create retest for {qi_data.qi_name}", str(e))



def expire_dx_adv(today=nowdate()):
    for i in range(2):
        adv_idx = str(i)
        # advs = frappe.get_list('Adv Item', filters=[['parentfield','=','adv'+ adv_idx],['date','<=',today], ['type','in',['AC','AT']]], fields=['*'])
        advs = frappe.get_list('Adv Item', filters=[['parentfield','=','adv'+ adv_idx], ['date','<=',today]], fields=['*'])

        for adv in advs:
            # idx = frappe.db.count('SP', {'parent': adv.parent, 'parentfield': 'loan' + suffix })
            # adv = frappe.get_doc("Adv Item", adv.name)
            dx = frappe.get_doc(adv.parenttype, adv.parent)
            dx.append('mkt'+adv.line ,{'date':adv.date,'number': adv.number, 'dppu': adv.dppu, 'type':adv.type, 'line': adv.line, 'note': adv.note, 'territory': adv.territory})
            dx.validate()
            dx.save()
            dppu = frappe.get_doc('DPPU', adv.dppu)
            mkt = frappe.get_doc({'doctype': 'Mkt','date':adv.date,'number': adv.number, 'dppu': adv.dppu, 'line': adv.line, 'note': adv.note, 'territory': adv.territory, 'dx': dx.name, 'dm': dppu.dm_user, 'sm': dppu.sm_user, 'mr': dppu.mr_user}).insert(ignore_permissions=True)
            mkt.submit()
            Event_doc, message = make_to_do(adv.parent, adv.owner, adv.dppu)
            #frappe.delete_doc("SP", adv.name)
            notification_doc = {
                'type': 'To Do',
                'document_type': "",
                'document_name': Event_doc.name,
                'subject': message,
                'from_user': "Administrator",
                'email_content': '<div>{}</div>'.format(message)
            }

            enqueue_create_notification(adv.owner, notification_doc)

    frappe.db.commit()

    return {"status" : "success"}

def make_to_do(dx, user, dppu):
    message = "Dx {} Installment from DPPU {} is overdue".format(dx, dppu)
    Event_doc=frappe.new_doc("ToDo")
    Event_doc.status="Open"
    Event_doc.priority="Medium"
    Event_doc.allocated_to=user
    Event_doc.date=nowdate()
    Event_doc.description=(message)
    Event_doc.flags.ignore_mandatory = True
    Event_doc.save()
    return Event_doc, message