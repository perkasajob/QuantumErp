import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from ql.ql.stock_entry import QLStockEntry, pallet_updates, posted_pallet_changes


def item(source=None, target=None, out="0%", added="0%", idx=1):
    return frappe._dict(idx=idx, s_warehouse=source, t_warehouse=target,
                        occupancy_out=out, occupancy_in=added)


class TestPalletOccupancy(unittest.TestCase):
    def setUp(self):
        self.w = {name: frappe._dict(name=name, warehouse_type="PALLET", occupancy="50%")
                  for name in ("A", "B", "C")}
        self.w["W"] = frappe._dict(name="W", warehouse_type="Stores", occupancy=None)

    def test_multiple_rows_reach_both_limits(self):
        rows = [item("A", "B", "25%", "25%", i) for i in (1, 2)]
        self.assertEqual(pallet_updates(rows, {}, self.w),
                         ({"A": -50, "B": 50}, {"A": "0", "B": "100%"}))

    def test_bounds_and_invalid_input(self):
        for rows in (
            [item("A", out="50%"), item("A", out="25%", idx=2)],
            [item(target="B", added="75%")],
            [item("W", out="25%")], [item(added="25%")], [item("A", out="10%")],
            [item("A", "A")], [item("A"), item(target="A", idx=2)],
        ):
            with self.assertRaises(frappe.ValidationError):
                pallet_updates(rows, {}, self.w)

    def test_non_pallet_and_blank(self):
        self.w["A"].occupancy = None
        self.assertEqual(pallet_updates([item("W", "A", "", "100%"), item("W", "W")],
                                        {}, self.w)[1], {"A": "100%"})

    def test_saved_item_warehouses_only(self):
        doc = frappe._dict(name="STE-1")
        doc["items"] = [item("A", "B", "25%", "25%"), item("A", "B", "25%", "50%", 2)]
        self.assertEqual(posted_pallet_changes(doc), {"A": -50, "B": 75})
        for row in (item("A", "B"), item(out="25%")):
            doc["items"] = [row]
            with self.assertRaises(frappe.ValidationError):
                posted_pallet_changes(doc)

    def test_type_decides_even_when_name_looks_like_a_pallet(self):
        self.w["A.01B.02.05"] = self.w["W"]
        rows = [item("A.01B.02.05", "B", "0%", "25%"), item("B", "A.01B.02.05")]
        with self.assertRaises(frappe.ValidationError):
            pallet_updates(rows, {}, self.w)
        self.assertEqual(pallet_updates([rows[0], item(target="A.01B.02.05")], {}, self.w)[1],
                         {"B": "75%"})

    def test_edit_and_reversal_preserve_other_movements(self):
        self.w["A"].occupancy = "75%"
        old = {"A": 25}
        self.assertEqual(pallet_updates([item(target="A", added="25%")], old, self.w)[1], {})
        self.assertEqual(pallet_updates([item(target="C", added="50%")], old, self.w)[1],
                         {"A": "50%", "C": "100%"})
        self.assertEqual(pallet_updates([], old, self.w)[1], {"A": "50%"})
        self.w["A"].occupancy = "0"
        with self.assertRaises(frappe.ValidationError):
            pallet_updates([], old, self.w)

    def test_save_submit_and_cancel(self):
        def write(doctype, name, field, value):
            self.w[name][field] = value

        entry = frappe._dict(docstatus=0, pallet_occupancy_applied=0)
        entry["items"] = [item("A", "B", "25%", "25%")]
        entry.db_set = lambda key, value, **kwargs: entry.update({key: value})
        db = SimpleNamespace(sql=lambda *args, **kwargs: list(self.w.values()), set_value=write)
        sync = QLStockEntry.sync_pallet_occupancy
        with patch.object(frappe, "db", db):
            sync(entry, None, entry)
            self.assertEqual(entry.pallet_occupancy_applied, 1)
            previous = frappe._dict(entry)
            sync(entry, previous, entry)
            entry.docstatus = 1
            sync(entry, previous, entry)
            self.assertEqual((self.w["A"].occupancy, self.w["B"].occupancy), ("25%", "75%"))
            entry.docstatus = 2
            sync(entry, previous, None)
            self.assertEqual(entry.pallet_occupancy_applied, 0)
            self.assertEqual((self.w["A"].occupancy, self.w["B"].occupancy), ("50%", "50%"))

    def test_remove_all_movements_and_delete_draft(self):
        previous = frappe._dict(pallet_occupancy_applied=1)
        previous["items"] = [item(target="A", added="25%")]
        entry = frappe._dict(docstatus=0, pallet_occupancy_applied=1)
        entry["items"] = [item("W")]
        entry.db_set = lambda key, value, **kwargs: entry.update({key: value})
        writes = []
        db = SimpleNamespace(sql=lambda *args, **kwargs: list(self.w.values()),
                             set_value=lambda *args: writes.append(args))
        with patch.object(frappe, "db", db):
            QLStockEntry.sync_pallet_occupancy(entry, previous, entry)
            self.assertEqual(entry.pallet_occupancy_applied, 0)
            QLStockEntry.sync_pallet_occupancy(entry, previous, None)
        self.assertEqual(writes, [("Warehouse", "A", "occupancy", "25%")] * 2)

    def test_no_partial_writes_when_second_pallet_overflows(self):
        entry = frappe._dict(docstatus=0)
        entry["items"] = [item("A", "B", "25%", "75%")]
        writes = []
        db = SimpleNamespace(sql=lambda *args, **kwargs: list(self.w.values()),
                             set_value=lambda *args: writes.append(args))
        with patch.object(frappe, "db", db), self.assertRaises(frappe.ValidationError):
            QLStockEntry.sync_pallet_occupancy(entry, None, entry)
        self.assertEqual(writes, [])
