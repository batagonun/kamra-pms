"""Housekeeping reports (kamra.hk_reports): productivity, coverage and deep
cleaning, and the credits kept on the day's assignment."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from kamra import hk_layout, hk_reports, hk_sheet, hk_tasks
from kamra.tests.audit_fixtures import (
	PROP_A, AuditTestCase, ensure_user, make_property, make_room_type,
)


def _room(prop, rt, number, hk="Dirty", occ="Vacant"):
	name = frappe.get_doc({"doctype": "Room", "property": prop, "room_type": rt,
	                       "room_number": number, "floor": "7"}).insert(ignore_permissions=True).name
	frappe.db.set_value("Room", name, {"housekeeping_status": hk, "occupancy_status": occ})
	return name


class TestHkReports(AuditTestCase):
	def setUp(self):
		super().setUp()
		make_property(PROP_A)
		self.rt = make_room_type(PROP_A, "HKR")
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose
		hk_layout.ensure_defaults(PROP_A)
		self.day = today()
		self.r1 = _room(PROP_A, self.rt, "R701", "Dirty", "Occupied")
		self.r2 = _room(PROP_A, self.rt, "R702", "Dirty", "Vacant")
		self.r3 = _room(PROP_A, self.rt, "R703", "Clean", "Vacant")
		self.sec = frappe.get_doc({"doctype": "HK Section", "property": PROP_A, "section_code": "7-R",
		                           "section_type": "Rooms"}).insert().name
		self.gap = frappe.get_doc({"doctype": "HK Section", "property": PROP_A, "section_code": "7-Z",
		                           "section_type": "Rooms"}).insert().name
		hk_layout.assign_rooms(self.sec, [self.r1, self.r2, self.r3])
		self.user = ensure_user("hk.reports.ra@example.com", ["Housekeeping"])
		self.ra = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Rania",
		                          "grade": f"{PROP_A}-RA", "user": self.user, "credit_quota": 10}).insert().name
		self.da = frappe.get_doc({"doctype": "HK Daily Assignment", "property": PROP_A, "work_date": self.day,
		                          "section": self.sec, "staff": self.ra}).insert().name
		self.p_day = patch.object(hk_tasks, "business_date", return_value=self.day)
		self.p_day.start()
		self.p_moves = patch.object(hk_sheet, "_movement", lambda p, rooms, d: {})
		self.p_moves.start()

	def tearDown(self):
		self.p_moves.stop()
		self.p_day.stop()
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose
		super().tearDown()

	def _clean(self, room, kind="Checkout Clean", credits=1.0, when=None):
		t = frappe.get_doc({"doctype": "Housekeeping Task", "property": PROP_A, "room": room,
		                    "task_type": kind, "status": "Pending"}).insert(ignore_permissions=True)
		frappe.db.set_value("Housekeeping Task", t.name, {
			"status": "Done", "assigned_to_user": self.user, "credits": credits,
			"completed_on": f"{when or self.day} 11:00:00"})
		return t.name

	def test_planned_credits_kept_at_print(self):
		hk_sheet.issue_sheet(self.da)
		planned = frappe.db.get_value("HK Daily Assignment", self.da, "planned_credits")
		self.assertGreater(planned, 0)
		# cleaning the rooms afterwards does not change the kept morning figure
		frappe.db.set_value("Room", [self.r1, self.r2], "housekeeping_status", "Clean")
		self._clean(self.r2, credits=2.5)
		hk_reports.keep_done(self.da)
		self.assertEqual(frappe.db.get_value("HK Daily Assignment", self.da, "planned_credits"), planned)
		self.assertEqual(frappe.db.get_value("HK Daily Assignment", self.da, "done_credits"), 2.5)

	def test_productivity(self):
		frappe.db.set_value("HK Daily Assignment", self.da, "planned_credits", 4)
		c = self._clean(self.r1, "Checkout Clean", 2)
		self._clean(self.r2, "Stayover Clean", 1)
		insp = frappe.get_doc({"doctype": "Housekeeping Task", "property": PROP_A, "room": self.r1,
		                       "task_type": "Inspection", "status": "Pending"}).insert(ignore_permissions=True)
		frappe.db.set_value("Housekeeping Task", insp.name, {"status": "Done", "clean_task": c,
		                                                     "inspection_result": "Passed",
		                                                     "completed_on": f"{self.day} 12:00:00"})
		out = hk_reports.productivity(PROP_A, self.day, self.day)
		r = next(x for x in out["rows"] if x["staff"] == self.ra)
		self.assertEqual((r["days"], r["rooms_cleaned"], r["checkout"], r["stayover"]), (1, 2, 1, 1))
		self.assertEqual((r["done_credits"], r["planned_credits"], r["quota_credits"]), (3, 4, 10))
		self.assertEqual((r["quota_pct"], r["plan_pct"], r["pass_rate"]), (30.0, 75.0, 100.0))

	def test_coverage_shows_uncovered_sections(self):
		out = hk_reports.coverage(PROP_A, self.day, self.day)
		d = out["days"][0]
		self.assertIn("7-Z", d["uncovered"])
		self.assertNotIn("7-R", d["uncovered"])
		self.assertEqual(d["staff"], 1)

	def test_deep_cleaning_overdue(self):
		self._clean(self.r1, "Deep Clean", 2, when=add_days(self.day, -10))
		self._clean(self.r2, "Deep Clean", 2, when=add_days(self.day, -200))
		out = hk_reports.deep_cleaning(PROP_A, add_days(self.day, -30), self.day)
		rows = {r["room"]: r for r in out["rooms"]}
		self.assertFalse(rows[self.r1]["overdue"])
		self.assertEqual(rows[self.r1]["days_since"], 10)
		self.assertEqual(rows[self.r1]["done_in_range"], 1)
		self.assertTrue(rows[self.r2]["overdue"])
		self.assertTrue(rows[self.r3]["overdue"])  # never deep cleaned
		self.assertIsNone(rows[self.r3]["last_deep_clean"])
		self.assertEqual(out["rooms"][0]["room"], self.r3)  # never cleaned first

	def test_range_limit(self):
		with self.assertRaises(frappe.ValidationError):
			hk_reports.coverage(PROP_A, add_days(self.day, -200), self.day)

	def test_attendant_cannot_read_reports(self):
		frappe.set_user(self.user)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		with self.assertRaises(frappe.PermissionError):
			hk_reports.productivity(PROP_A, self.day, self.day)
