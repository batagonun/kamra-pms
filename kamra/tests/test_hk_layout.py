"""Housekeeping layout (kamra.hk_layout): sections, areas, groups, staff,
grades and shifts, the floor-splitting helper and the role rules."""

from __future__ import annotations

import frappe

from kamra import hk_layout
from kamra.tests.audit_fixtures import (
	PROP_A, PROP_B, AuditTestCase, ensure_user, make_property, make_room_type,
)


def _room(prop, rt, number, floor):
	return frappe.get_doc({"doctype": "Room", "property": prop, "room_type": rt,
	                       "room_number": number, "floor": floor}).insert(ignore_permissions=True).name


def _section(prop, code, stype="Rooms", **kw):
	return frappe.get_doc({"doctype": "HK Section", "property": prop, "section_code": code,
	                       "section_type": stype, **kw}).insert(ignore_permissions=True).name


class TestHkLayout(AuditTestCase):
	def setUp(self):
		super().setUp()
		make_property(PROP_A)
		make_property(PROP_B)
		self.rt = make_room_type(PROP_A, "HKL")
		self.rtb = make_room_type(PROP_B, "HKL")
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose

	# ------------------------------------------------------------ defaults
	def test_defaults_are_created_once(self):
		made = hk_layout.ensure_defaults(PROP_A)
		self.assertEqual(made, {"grades": len(hk_layout.DEFAULT_GRADES),
		                        "shifts": len(hk_layout.DEFAULT_SHIFTS)})
		self.assertEqual(hk_layout.ensure_defaults(PROP_A), {"grades": 0, "shifts": 0})
		ra = frappe.get_doc("HK Grade", f"{PROP_A}-RA")
		self.assertEqual((ra.level, ra.credit_quota, ra.login_role), (5, 15, "Housekeeping"))
		self.assertEqual(frappe.db.get_value("HK Grade", f"{PROP_A}-TD", "room_quota"), 40)
		self.assertEqual(frappe.db.count("HK Grade", {"property": PROP_B}), 0)

	# ------------------------------------------------------------ sections
	def test_room_sits_in_one_section_only(self):
		r = _room(PROP_A, self.rt, "H101", "1")
		a = _section(PROP_A, "1-A")
		b = _section(PROP_A, "1-B")
		frappe.get_doc({"doctype": "HK Section Room", "property": PROP_A,
		                "section": a, "room": r}).insert()
		with self.assertRaises((frappe.DuplicateEntryError, frappe.UniqueValidationError,
		                        frappe.ValidationError)):
			frappe.get_doc({"doctype": "HK Section Room", "property": PROP_A,
			                "section": b, "room": r}).insert()
		# assign_rooms moves it instead
		self.assertEqual(hk_layout.assign_rooms(b, [r]), {"moved": 1})
		self.assertEqual(frappe.db.get_value("HK Section Room", r, "section"), b)

	def test_no_cross_property_links(self):
		rb = _room(PROP_B, self.rtb, "H101", "1")
		a = _section(PROP_A, "1-A")
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "HK Section Room", "property": PROP_A,
			                "section": a, "room": rb}).insert()
		floor_b = frappe.db.get_value("Floor", {"property": PROP_B, "floor_name": "1"})
		with self.assertRaises(frappe.ValidationError):
			_section(PROP_A, "X-1", floor=floor_b)

	def test_areas_section_takes_no_rooms(self):
		r = _room(PROP_A, self.rt, "H102", "1")
		areas = _section(PROP_A, "PA-1", "Areas")
		with self.assertRaises(frappe.ValidationError):
			hk_layout.assign_rooms(areas, [r])
		rooms = _section(PROP_A, "1-A")
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "HK Area", "property": PROP_A, "area_name": "Lobby",
			                "area_category": "Front of house", "section": rooms}).insert()
		frappe.get_doc({"doctype": "HK Area", "property": PROP_A, "area_name": "Lobby",
		                "area_category": "Front of house", "section": areas}).insert()

	def test_section_type_change_needs_empty_section(self):
		r = _room(PROP_A, self.rt, "H103", "1")
		s = _section(PROP_A, "1-A")
		hk_layout.assign_rooms(s, [r])
		doc = frappe.get_doc("HK Section", s)
		doc.section_type = "Areas"
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_deleting_a_section_frees_its_rooms(self):
		r = _room(PROP_A, self.rt, "H104", "1")
		s = _section(PROP_A, "1-A")
		hk_layout.assign_rooms(s, [r])
		frappe.delete_doc("HK Section", s)
		self.assertFalse(frappe.db.exists("HK Section Room", r))

	def test_create_floor_sections_splits_evenly(self):
		for n in range(301, 329):  # 28 rooms
			_room(PROP_A, self.rt, str(n), "3")
		out = hk_layout.create_floor_sections(PROP_A, "3", rooms_per_section=14)
		self.assertEqual([s["code"] for s in out["sections"]], ["3-A", "3-B"])
		self.assertEqual([s["rooms"] for s in out["sections"]], [14, 14])
		first = frappe.get_all("HK Section Room", filters={"section": out["sections"][0]["section"]},
		                       pluck="room")
		self.assertIn(f"{PROP_A}-301", first)
		self.assertIn(f"{PROP_A}-314", first)
		# all rooms taken: a second run has nothing to split
		with self.assertRaises(frappe.ValidationError):
			hk_layout.create_floor_sections(PROP_A, "3", rooms_per_section=14)
		# a new room on the floor gets its own section, with the next free code
		_room(PROP_A, self.rt, "329", "3")
		again = hk_layout.create_floor_sections(PROP_A, "3", rooms_per_section=14)
		self.assertEqual(again["sections"][0]["code"], "3-C")

	def test_layout_payload(self):
		hk_layout.ensure_defaults(PROP_A)
		r1 = _room(PROP_A, self.rt, "H201", "2")
		_room(PROP_A, self.rt, "H202", "2")
		s = _section(PROP_A, "2-A")
		hk_layout.assign_rooms(s, [r1])
		out = hk_layout.get_layout(PROP_A)
		self.assertEqual(out["counts"]["rooms"], 2)
		self.assertEqual(out["counts"]["unassigned"], 1)
		sec = next(x for x in out["sections"] if x["name"] == s)
		self.assertEqual([r["room_number"] for r in sec["rooms"]], ["H201"])
		self.assertEqual(sec["floors"], ["2"])
		self.assertEqual(out["unassigned_rooms"][0]["room_number"], "H202")

	# ------------------------------------------------------------ groups & staff
	def test_group_supervisor_needs_supervisor_grade(self):
		hk_layout.ensure_defaults(PROP_A)
		ra = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Soad",
		                     "grade": f"{PROP_A}-RA"}).insert()
		fs = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Mona",
		                     "grade": f"{PROP_A}-FS"}).insert()
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "HK Supervision Group", "property": PROP_A,
			                "group_name": "A", "supervisor": ra.name}).insert()
		g = frappe.get_doc({"doctype": "HK Supervision Group", "property": PROP_A,
		                    "group_name": "A", "supervisor": fs.name}).insert()
		# an areas section can't join a rooms group
		with self.assertRaises(frappe.ValidationError):
			_section(PROP_A, "PA-1", "Areas", supervision_group=g.name)

	def test_staff_without_login_and_unique_login(self):
		hk_layout.ensure_defaults(PROP_A)
		frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "No Login",
		                "grade": f"{PROP_A}-RA"}).insert()
		u = ensure_user("hk.layout.ra@example.com", ["Housekeeping"])
		frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "One",
		                "grade": f"{PROP_A}-RA", "user": u}).insert()
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Two",
			                "grade": f"{PROP_A}-RA", "user": u}).insert()
		left = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Left",
		                       "grade": f"{PROP_A}-RA", "start_date": "2020-01-01",
		                       "end_date": "2021-01-01"}).insert()
		self.assertEqual(left.active, 0)

	def test_grade_in_use_cannot_be_deleted(self):
		hk_layout.ensure_defaults(PROP_A)
		frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Soad",
		                "grade": f"{PROP_A}-RA"}).insert()
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("HK Grade", f"{PROP_A}-RA")

	# ------------------------------------------------------------ permissions
	def test_attendant_reads_layout_but_cannot_edit(self):
		u = ensure_user("hk.layout.attendant@example.com", ["Housekeeping"])
		frappe.set_user(u)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		hk_layout.get_layout(PROP_A)
		with self.assertRaises(frappe.PermissionError):
			hk_layout.ensure_defaults(PROP_A)
		with self.assertRaises(frappe.PermissionError):
			hk_layout.create_floor_sections(PROP_A, "1")

	def test_executive_housekeeper_builds_layout(self):
		u = ensure_user("hk.layout.ehk@example.com",
		                ["Executive Housekeeper", "Housekeeping Supervisor"])
		_room(PROP_A, self.rt, "H401", "4")
		frappe.set_user(u)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		self.assertTrue(hk_layout.ensure_defaults(PROP_A)["grades"])
		self.assertEqual(len(hk_layout.create_floor_sections(PROP_A, "4", 4)["sections"]), 1)

	def test_supervisor_reads_staff_but_cannot_edit(self):
		hk_layout.ensure_defaults(PROP_A)
		u = ensure_user("hk.layout.fs@example.com", ["Housekeeping Supervisor"])
		frappe.set_user(u)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		self.assertTrue(frappe.has_permission("HK Staff", "read"))
		self.assertFalse(frappe.has_permission("HK Staff", "write"))
		self.assertFalse(frappe.has_permission("HK Section", "create"))

	def test_executive_housekeeper_role_brings_supervisor(self):
		from kamra import staff
		self.assertIn("Executive Housekeeper", staff.role_names())
		email = "hk.layout.newehk@example.com"
		staff.save_staff(PROP_A, email, "New Head", ["Executive Housekeeper"], properties=[PROP_A])
		roles = set(frappe.get_roles(email))
		self.assertIn("Housekeeping Supervisor", roles)
		self.assertIn("Executive Housekeeper", roles)
