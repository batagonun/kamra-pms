"""Housekeeping assignment (kamra.hk_assignment): plans, generating the day
from the approved plan, daily changes, the board and who sees what."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, getdate

from kamra import hk_assignment, hk_layout
from kamra.tests.audit_fixtures import (
	PROP_A, PROP_B, AuditTestCase, ensure_user, make_property, make_room_type,
)

# a Monday, so weekday arithmetic in the tests is plain
MON = "2030-01-07"


def _staff(prop, name, grade="RA", **kw):
	return frappe.get_doc({"doctype": "HK Staff", "property": prop, "full_name": name,
	                       "grade": f"{prop}-{grade}", **kw}).insert(ignore_permissions=True).name


def _section(prop, code, stype="Rooms", **kw):
	return frappe.get_doc({"doctype": "HK Section", "property": prop, "section_code": code,
	                       "section_type": stype, **kw}).insert(ignore_permissions=True).name


class TestHkAssignment(AuditTestCase):
	def setUp(self):
		super().setUp()
		make_property(PROP_A)
		make_property(PROP_B)
		make_room_type(PROP_A, "HKA")
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose
		hk_layout.ensure_defaults(PROP_A)
		self.shift = frappe.db.get_value("HK Shift", {"property": PROP_A, "start_time": "07:00:00"})
		self.s1 = _section(PROP_A, "1-A")
		self.s2 = _section(PROP_A, "1-B")
		self.soad = _staff(PROP_A, "Soad", day_off="Friday")
		self.nadia = _staff(PROP_A, "Nadia")
		self.reham = _staff(PROP_A, "Reham")
		self.mona = _staff(PROP_A, "Mona", "FS")
		self.group = frappe.get_doc({"doctype": "HK Supervision Group", "property": PROP_A,
		                             "group_name": "Floor 1", "supervisor": self.mona}).insert().name

	def _plan(self, lines, frm=MON, to=None, approve=True, name="Week 2"):
		out = hk_assignment.save_plan(PROP_A, name, frm, to or add_days(frm, 6), lines)
		if approve:
			hk_assignment.approve_plan(out["name"])
		return out["name"]

	def _line(self, section=None, staff=None, sub=None, **days):
		return {"section": section, "staff": staff, "substitute": sub, "shift": self.shift, **days}

	# ------------------------------------------------------------ plans
	def test_plan_rules(self):
		with self.assertRaises(frappe.ValidationError):  # weekly plan of 10 days
			hk_assignment.save_plan(PROP_A, "Too long", MON, add_days(MON, 9), [self._line(self.s1, self.soad)])
		with self.assertRaises(frappe.ValidationError):  # same section and shift twice
			hk_assignment.save_plan(PROP_A, "Dup", MON, add_days(MON, 6),
			                        [self._line(self.s1, self.soad), self._line(self.s1, self.nadia)])
		with self.assertRaises(frappe.ValidationError):  # one person on two sections, same shift
			hk_assignment.save_plan(PROP_A, "Twice", MON, add_days(MON, 6),
			                        [self._line(self.s1, self.soad), self._line(self.s2, self.soad)])
		with self.assertRaises(frappe.ValidationError):  # an attendant can't supervise a group
			hk_assignment.save_plan(PROP_A, "Sup", MON, add_days(MON, 6),
			                        [{"supervision_group": self.group, "staff": self.nadia, "shift": self.shift}])
		# empty lines are dropped, not saved
		out = hk_assignment.save_plan(PROP_A, "Ok", MON, add_days(MON, 6),
		                              [self._line(self.s1, self.soad), self._line(self.s2)])
		self.assertEqual(out["lines"], 1)

	def test_approved_plans_do_not_overlap(self):
		self._plan([self._line(self.s1, self.soad)])
		draft = self._plan([self._line(self.s1, self.nadia)], frm=add_days(MON, 3), approve=False, name="B")
		with self.assertRaises(frappe.ValidationError):
			hk_assignment.approve_plan(draft)
		with self.assertRaises(frappe.ValidationError):  # approved plans are ended, not deleted
			frappe.delete_doc("HK Assignment Plan", frappe.db.get_value(
				"HK Assignment Plan", {"plan_name": "Week 2"}))

	def test_copy_plan_for_next_week(self):
		p = self._plan([self._line(self.s1, self.soad, self.reham)])
		c = hk_assignment.copy_plan(p, add_days(MON, 7))["name"]
		doc = frappe.get_doc("HK Assignment Plan", c)
		self.assertEqual((doc.status, str(doc.from_date), str(doc.to_date)),
		                 ("Draft", add_days(MON, 7), add_days(MON, 13)))
		self.assertEqual(doc.lines[0].substitute, self.reham)

	# ------------------------------------------------------------ generation
	def test_generate_uses_plan_day_off_and_substitute(self):
		self._plan([self._line(self.s1, self.soad, self.reham),
		            self._line(self.s2, self.nadia, wed=0)])
		out = hk_assignment.generate_daily(PROP_A, MON)
		self.assertEqual((out["created"], out["gaps"]), (2, 0))
		who = lambda day, sec: frappe.db.get_value(  # noqa: E731
			"HK Daily Assignment", {"property": PROP_A, "work_date": day, "section": sec}, "staff")
		self.assertEqual(who(MON, self.s1), self.soad)
		# Friday is Soad's weekly day off: the substitute covers
		fri = add_days(MON, 4)
		hk_assignment.generate_daily(PROP_A, fri)
		self.assertEqual(who(fri, self.s1), self.reham)
		# Wednesday is unticked for Nadia and there is no substitute: a gap
		wed = add_days(MON, 2)
		self.assertEqual(hk_assignment.generate_daily(PROP_A, wed)["gaps"], 1)
		self.assertIsNone(who(wed, self.s2))
		# running again changes nothing
		again = hk_assignment.generate_daily(PROP_A, MON)
		self.assertEqual((again["created"], again["updated"]), (0, 0))
		# no approved plan, nothing generated
		self.assertIsNone(hk_assignment.generate_daily(PROP_A, add_days(MON, 30))["plan"])

	def test_left_staff_are_not_scheduled(self):
		frappe.db.set_value("HK Staff", self.soad, "end_date", add_days(MON, 1))
		self._plan([self._line(self.s1, self.soad, self.reham)])
		hk_assignment.generate_daily(PROP_A, add_days(MON, 3))
		self.assertEqual(frappe.db.get_value("HK Daily Assignment",
		                                     {"work_date": add_days(MON, 3), "section": self.s1}, "staff"),
		                 self.reham)

	def test_daily_change_survives_regeneration_and_moves_people(self):
		self._plan([self._line(self.s1, self.soad), self._line(self.s2, self.nadia)])
		hk_assignment.generate_daily(PROP_A, MON)
		with self.assertRaises(frappe.ValidationError):  # a reason is required
			hk_assignment.set_assignment(PROP_A, MON, self.reham, "", section=self.s1, shift=self.shift)
		hk_assignment.set_assignment(PROP_A, MON, self.reham, "Soad on sick leave",
		                             section=self.s1, shift=self.shift)
		row = frappe.get_doc("HK Daily Assignment", {"work_date": MON, "section": self.s1})
		self.assertEqual((row.staff, row.source, row.planned_staff), (self.reham, "Daily change", self.soad))
		hk_assignment.generate_daily(PROP_A, MON)
		self.assertEqual(frappe.db.get_value("HK Daily Assignment", row.name, "staff"), self.reham)
		# moving Nadia onto 1-A takes her off 1-B, which becomes a gap
		out = hk_assignment.set_assignment(PROP_A, MON, self.nadia, "Busy floor",
		                                   section=self.s1, shift=self.shift)
		self.assertEqual(out["freed"], "1-B")
		self.assertIsNone(frappe.db.get_value("HK Daily Assignment", {"work_date": MON, "section": self.s2}, "staff"))
		# reset to plan puts Soad back on 1-A
		hk_assignment.reset_to_plan(row.name)
		self.assertEqual(frappe.db.get_value("HK Daily Assignment", row.name, "staff"), self.soad)

	def test_change_before_generation_keeps_the_plan_in_view(self):
		self._plan([self._line(self.s1, self.soad)])
		hk_assignment.set_assignment(PROP_A, MON, self.reham, "Training", section=self.s1, shift=self.shift)
		row = frappe.get_doc("HK Daily Assignment", {"work_date": MON, "section": self.s1})
		self.assertEqual((row.staff, row.planned_staff), (self.reham, self.soad))
		self.assertEqual(hk_assignment.generate_daily(PROP_A, MON)["kept"], 1)

	def test_daily_row_is_unique_per_section_day_and_shift(self):
		frappe.get_doc({"doctype": "HK Daily Assignment", "property": PROP_A, "work_date": MON,
		                "shift": self.shift, "section": self.s1, "staff": self.soad}).insert()
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "HK Daily Assignment", "property": PROP_A, "work_date": MON,
			                "shift": self.shift, "section": self.s1, "staff": self.nadia}).insert()

	def test_board(self):
		self._plan([self._line(self.s1, self.soad),
		            {"supervision_group": self.group, "staff": self.mona, "shift": self.shift}])
		hk_assignment.generate_daily(PROP_A, MON)
		b = hk_assignment.get_daily_board(PROP_A, MON)
		self.assertEqual(b["weekday"], "Monday")
		self.assertEqual(b["counts"]["rows"], 2)
		self.assertEqual(b["rows"][0]["kind"], "group")  # supervisors first
		self.assertEqual([s["section_code"] for s in b["uncovered_sections"]], ["1-B"])
		self.assertEqual({s["full_name"] for s in b["free"]}, {"Nadia", "Reham"})
		# Friday: Soad is off and shows as such
		fri = add_days(MON, 4)
		self.assertIn("Soad", {s["full_name"] for s in hk_assignment.get_daily_board(PROP_A, fri)["off"]})

	# ------------------------------------------------------------ permissions
	def test_attendant_sees_own_rows_only(self):
		u = ensure_user("hk.assign.ra@example.com", ["Housekeeping"])
		frappe.db.set_value("HK Staff", self.soad, "user", u)
		self._plan([self._line(self.s1, self.soad), self._line(self.s2, self.nadia)])
		hk_assignment.generate_daily(PROP_A, MON)
		frappe.set_user(u)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		rows = frappe.get_list("HK Daily Assignment", filters={"work_date": MON}, pluck="staff")
		self.assertEqual(rows, [self.soad])
		other = frappe.db.get_value("HK Daily Assignment", {"work_date": MON, "section": self.s2})
		self.assertFalse(frappe.has_permission("HK Daily Assignment", "read", doc=other))
		with self.assertRaises(frappe.PermissionError):
			hk_assignment.generate_daily(PROP_A, MON)
		with self.assertRaises(frappe.PermissionError):
			hk_assignment.save_plan(PROP_A, "x", MON, add_days(MON, 6), [])

	def test_supervisor_reads_board_but_cannot_change(self):
		self._plan([self._line(self.s1, self.soad)])
		hk_assignment.generate_daily(PROP_A, MON)
		u = ensure_user("hk.assign.fs@example.com", ["Housekeeping Supervisor"])
		frappe.set_user(u)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		self.assertEqual(hk_assignment.get_daily_board(PROP_A, MON)["counts"]["rows"], 1)
		with self.assertRaises(frappe.PermissionError):
			hk_assignment.set_assignment(PROP_A, MON, self.nadia, "x", section=self.s1, shift=self.shift)

	def test_cross_property_staff_refused(self):
		hk_layout.ensure_defaults(PROP_B)
		other = _staff(PROP_B, "Elsewhere")
		with self.assertRaises(frappe.ValidationError):
			hk_assignment.save_plan(PROP_A, "x", MON, add_days(MON, 6), [self._line(self.s1, other)])

	def test_scheduler_generates_tomorrow(self):
		from unittest.mock import patch
		self._plan([self._line(self.s1, self.soad)])
		with patch.object(hk_assignment, "_business_date", return_value=add_days(MON, -1)):
			hk_assignment.generate_tomorrow_all()
		self.assertTrue(frappe.db.exists("HK Daily Assignment", {"work_date": MON, "section": self.s1}))
		self.assertEqual(getdate(MON).weekday(), 0)
