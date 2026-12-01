"""The section sheet (kamra.hk_sheet): printing, versions, evening entry,
discrepancies, the Housekeeper's Report and who sees which sheet."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, today

from kamra import hk_layout, hk_sheet
from kamra.tests.audit_fixtures import (
	PROP_A, AuditTestCase, ensure_user, make_property, make_room_type,
)


def _room(prop, rt, number, hk="Dirty", occ="Vacant"):
	name = frappe.get_doc({"doctype": "Room", "property": prop, "room_type": rt,
	                       "room_number": number, "floor": "5"}).insert(ignore_permissions=True).name
	frappe.db.set_value("Room", name, {"housekeeping_status": hk, "occupancy_status": occ})
	return name


class TestHkSheet(AuditTestCase):
	def setUp(self):
		super().setUp()
		make_property(PROP_A)
		self.rt = make_room_type(PROP_A, "HKS")
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose
		hk_layout.ensure_defaults(PROP_A)
		self.r1 = _room(PROP_A, self.rt, "S501", "Dirty", "Occupied")
		self.r2 = _room(PROP_A, self.rt, "S502", "Clean", "Vacant")
		self.r3 = _room(PROP_A, self.rt, "S503", "Out of Order", "Vacant")
		self.sec = frappe.get_doc({"doctype": "HK Section", "property": PROP_A, "section_code": "5-A",
		                           "section_type": "Rooms"}).insert().name
		hk_layout.assign_rooms(self.sec, [self.r1, self.r2, self.r3])
		self.staff = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Soad",
		                             "grade": f"{PROP_A}-RA"}).insert().name
		self.day = today()
		self.da = frappe.get_doc({"doctype": "HK Daily Assignment", "property": PROP_A,
		                          "work_date": self.day, "section": self.sec,
		                          "staff": self.staff}).insert().name
		self.in_house = set()

	def _check_in(self, room):
		"""Pretend a guest is in `room` (the sheet asks Reservation)."""
		self.in_house.add(room)

	def _movement(self):
		real = hk_sheet._movement

		def fake(prop, rooms, day):
			out = real(prop, rooms, day)
			for r in rooms:
				if r in self.in_house:
					out[r] = {"movement": ["SO"], "pax": 2, "vip": 0, "occupied": True}
			return out
		return fake

	def test_codes_and_discrepancies(self):
		self.assertEqual(hk_sheet.room_code("Dirty", "Occupied"), "OD")
		self.assertEqual(hk_sheet.room_code("Out of Order", "Occupied"), "OOO")
		self.assertEqual(hk_sheet.room_code("Inspected", "Vacant"), "VC")
		self.assertEqual(hk_sheet.discrepancy(True, "Vacant"), "Skip")
		self.assertEqual(hk_sheet.discrepancy(True, "Occupied, bed not used"), "Sleep-out")
		self.assertEqual(hk_sheet.discrepancy(False, "Occupied"), "Sleeper")
		self.assertIsNone(hk_sheet.discrepancy(True, "Occupied"))
		self.assertIsNone(hk_sheet.discrepancy(False, None))

	def test_print_snapshots_rooms_and_versions(self):
		from unittest.mock import patch
		self._check_in(self.r1)
		with patch.object(hk_sheet, "_movement", self._movement()):
			s1 = hk_sheet.issue_sheet(self.da, key_issued=1)
		doc = frappe.get_doc("HK Section Sheet", s1["name"])
		self.assertEqual([l.room_number for l in doc.lines], ["S501", "S502", "S503"])
		self.assertEqual([l.morning_code for l in doc.lines], ["OD", "VC", "OOO"])
		self.assertEqual((doc.lines[0].fo_occupancy, doc.lines[0].movement), ("Occupied", "SO"))
		self.assertEqual((doc.version, doc.key_issued), (1, 1))
		self.assertEqual(frappe.db.get_value("HK Daily Assignment", self.da, "sheet_status"), "Printed")
		s2 = hk_sheet.issue_sheet(self.da)
		self.assertEqual(s2["version"], 2)
		self.assertEqual(frappe.db.get_value("HK Section Sheet", s1["name"], "status"), "Superseded")
		with self.assertRaises(frappe.ValidationError):
			hk_sheet.enter_sheet(s1["name"], [])
		payload = hk_sheet.get_sheet(s2["name"])
		self.assertTrue(payload["is_latest"])
		self.assertTrue(payload["qr"].startswith("data:image/svg+xml"))
		self.assertEqual(payload["staff_name"], "Soad")

	def test_group_or_empty_section_cannot_print(self):
		empty = frappe.get_doc({"doctype": "HK Section", "property": PROP_A, "section_code": "5-Z",
		                        "section_type": "Rooms"}).insert().name
		da = frappe.get_doc({"doctype": "HK Daily Assignment", "property": PROP_A, "work_date": self.day,
		                     "section": empty}).insert().name
		with self.assertRaises(frappe.ValidationError):
			hk_sheet.issue_sheet(da)

	def test_evening_entry_changes_status_never_occupancy_and_opens_cases(self):
		from unittest.mock import patch
		from kamra import housekeeping
		self._check_in(self.r1)
		with patch.object(hk_sheet, "_movement", self._movement()), \
				patch.object(housekeeping, "_feature_on", return_value=True):
			s = hk_sheet.issue_sheet(self.da)["name"]
			hk_sheet.receive_sheet(s, key_returned=1)
			out = hk_sheet.enter_sheet(s, [
				{"room": self.r1, "observed_occupancy": "Vacant", "evening_status": "Clean"},
				{"room": self.r2, "observed_occupancy": "Occupied", "evening_status": "Dirty", "dnd": 1},
				{"room": self.r3},
			])
		self.assertEqual(out["statuses_changed"], 2)
		self.assertEqual(sorted(out["discrepancies"]), ["S501", "S502"])
		self.assertEqual(frappe.db.get_value("Room", self.r1, "housekeeping_status"), "Clean")
		self.assertEqual(frappe.db.get_value("Room", self.r2, "housekeeping_status"), "Dirty")
		# occupancy is the front office's, never the sheet's
		self.assertEqual(frappe.db.get_value("Room", self.r1, "occupancy_status"), "Occupied")
		self.assertEqual(frappe.db.get_value("Room", self.r2, "occupancy_status"), "Vacant")
		cases = {c.room: c for c in frappe.get_all(
			"Room Discrepancy", filters={"section_sheet": s}, fields=["room", "code", "source", "status"])}
		self.assertEqual(cases[self.r1].code, "Skip")
		self.assertEqual(cases[self.r2].code, "Sleeper")
		self.assertEqual(cases[self.r2].source, "Section sheet")
		doc = frappe.get_doc("HK Section Sheet", s)
		self.assertEqual((doc.status, doc.key_returned), ("Entered", 1))
		self.assertEqual(frappe.db.get_value("HK Daily Assignment", self.da, "sheet_status"), "Entered")
		with self.assertRaises(frappe.ValidationError):
			hk_sheet.enter_sheet(s, [])
		with self.assertRaises(frappe.ValidationError):  # entered: no reprint for the day
			hk_sheet.issue_sheet(self.da)
		rep = hk_sheet.housekeeper_report(PROP_A, self.day)
		self.assertEqual(rep["rows"][0]["discrepancy"] is not None, True)
		self.assertEqual((rep["totals"]["Skip"], rep["totals"]["Sleeper"], rep["totals"]["DND"]), (1, 1, 1))
		self.assertEqual(rep["pending"], [])

	def test_bad_values_refused(self):
		s = hk_sheet.issue_sheet(self.da)["name"]
		with self.assertRaises(frappe.ValidationError):
			hk_sheet.enter_sheet(s, [{"room": self.r1, "evening_status": "Sparkling"}])

	def test_cases_off_still_records_discrepancy(self):
		from unittest.mock import patch
		from kamra import housekeeping
		s = hk_sheet.issue_sheet(self.da)["name"]
		with patch.object(housekeeping, "_feature_on", return_value=False):
			out = hk_sheet.enter_sheet(s, [{"room": self.r2, "observed_occupancy": "Occupied"}])
		self.assertEqual((out["discrepancies"], out["cases"]), (["S502"], []))
		self.assertEqual(frappe.get_doc("HK Section Sheet", s).lines[1].discrepancy, "Sleeper")

	def test_issue_all_prints_what_is_missing(self):
		out = hk_sheet.issue_all(PROP_A, self.day)
		self.assertEqual(len(out["sheets"]), 1)
		self.assertEqual(hk_sheet.issue_all(PROP_A, self.day)["sheets"], [])

	def test_attendant_sees_only_her_sheet_and_cannot_enter(self):
		s = hk_sheet.issue_sheet(self.da)["name"]
		other_staff = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Nadia",
		                              "grade": f"{PROP_A}-RA"}).insert().name
		frappe.db.set_value("HK Daily Assignment", self.da, "staff", other_staff)
		frappe.db.set_value("HK Section Sheet", s, "staff", other_staff)
		u = ensure_user("hk.sheet.ra@example.com", ["Housekeeping"])
		frappe.db.set_value("HK Staff", self.staff, "user", u)
		frappe.set_user(u)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		self.assertEqual(frappe.get_list("HK Section Sheet", pluck="name"), [])
		with self.assertRaises(frappe.PermissionError):
			hk_sheet.get_sheet(s)
		with self.assertRaises(frappe.PermissionError):
			hk_sheet.enter_sheet(s, [])

	def test_supervisor_prints_and_enters(self):
		u = ensure_user("hk.sheet.fs@example.com", ["Housekeeping Supervisor"])
		frappe.set_user(u)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		s = hk_sheet.issue_sheet(self.da)["name"]
		out = hk_sheet.enter_sheet(s, [{"room": self.r3, "evening_status": "Clean"}])
		self.assertEqual(out["statuses_changed"], 1)
		self.assertEqual(add_days(self.day, 0), self.day)
