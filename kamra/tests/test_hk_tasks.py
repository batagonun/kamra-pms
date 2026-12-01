"""Room tasks by section (kamra.hk_tasks): auto-assign, stayover cleans,
credits, working order, DND follow-up and the attendant's own section."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime, today

from kamra import hk_assignment, hk_layout, hk_sheet, hk_tasks
from kamra.tests.audit_fixtures import (
	PROP_A, AuditTestCase, ensure_user, make_property, make_room_type,
)


def _room(prop, rt, number, hk="Dirty", occ="Vacant"):
	name = frappe.get_doc({"doctype": "Room", "property": prop, "room_type": rt,
	                       "room_number": number, "floor": "6"}).insert(ignore_permissions=True).name
	frappe.db.set_value("Room", name, {"housekeeping_status": hk, "occupancy_status": occ})
	return name


class TestHkTasks(AuditTestCase):
	def setUp(self):
		super().setUp()
		make_property(PROP_A)
		self.rt = make_room_type(PROP_A, "HKT")
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose
		hk_layout.ensure_defaults(PROP_A)
		self.r1 = _room(PROP_A, self.rt, "T601", "Dirty", "Occupied")  # stayover
		self.r2 = _room(PROP_A, self.rt, "T602", "Dirty", "Occupied")  # departs today
		self.r3 = _room(PROP_A, self.rt, "T603", "Clean", "Vacant")    # arrival today
		self.grp = frappe.get_doc({"doctype": "HK Supervision Group", "property": PROP_A,
		                           "group_name": "T group"}).insert().name
		self.sec = frappe.get_doc({"doctype": "HK Section", "property": PROP_A, "section_code": "6-A",
		                           "section_type": "Rooms", "supervision_group": self.grp}).insert().name
		hk_layout.assign_rooms(self.sec, [self.r1, self.r2, self.r3])
		self.ra_user = ensure_user("hk.tasks.ra@example.com", ["Housekeeping"])
		self.fs_user = ensure_user("hk.tasks.fs@example.com", ["Housekeeping Supervisor"])
		self.ra = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Hoda",
		                          "grade": f"{PROP_A}-RA", "user": self.ra_user}).insert().name
		self.fs = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Mona",
		                          "grade": f"{PROP_A}-FS", "user": self.fs_user}).insert().name
		frappe.db.set_value("HK Supervision Group", self.grp, "supervisor", self.fs)
		self.day = today()
		self.da = frappe.get_doc({"doctype": "HK Daily Assignment", "property": PROP_A, "work_date": self.day,
		                          "section": self.sec, "staff": self.ra}).insert().name
		self.p_day = patch.object(hk_tasks, "business_date", return_value=self.day)
		self.p_day.start()
		self.p_moves = patch.object(hk_sheet, "_movement", self._moves)
		self.p_moves.start()

	def tearDown(self):
		self.p_moves.stop()
		self.p_day.stop()
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose
		super().tearDown()

	def _moves(self, prop, rooms, day):
		table = {self.r1: {"movement": ["SO"], "pax": 2, "vip": 0, "occupied": True},
		         self.r2: {"movement": ["DEP"], "pax": 1, "vip": 0, "occupied": True},
		         self.r3: {"movement": ["ARR"], "pax": 2, "vip": 1, "occupied": False}}
		return {r: table[r] for r in rooms if r in table}

	def _task(self, room, task_type="Checkout Clean", **kw):
		return frappe.get_doc({"doctype": "Housekeeping Task", "property": PROP_A, "room": room,
		                       "task_type": task_type, **kw}).insert(ignore_permissions=True)

	def test_credit_rules_and_working_order(self):
		cfg = hk_tasks.credit_settings(PROP_A)
		self.assertEqual(hk_tasks.credit("checkout", "DBL", 0, cfg), 1.0)
		self.assertEqual(hk_tasks.credit("stayover", "DBL", 0, cfg), 0.5)
		self.assertEqual(hk_tasks.credit("checkout", "STE", 0, cfg), 1.5)
		self.assertEqual(hk_tasks.credit("stayover", "STE", 1, cfg), 1.0)
		self.assertEqual(hk_tasks.credit(None, "STE", 1, cfg), 0.0)
		self.assertEqual(hk_tasks.room_kind("OD", ["DEP"]), "checkout")
		self.assertEqual(hk_tasks.room_kind("OD", ["SO"]), "stayover")
		self.assertEqual(hk_tasks.room_kind("VC", None), "touchup")
		self.assertIsNone(hk_tasks.room_kind("OOO", ["DEP"]))
		rooms = hk_tasks.section_rooms(self.sec, self.day, PROP_A)
		self.assertEqual([r["room_number"] for r in rooms], ["T603", "T602", "T601"])
		self.assertEqual([r["credits"] for r in rooms], [0.45, 1.0, 0.5])

	def test_sheet_prints_in_working_order(self):
		s = hk_sheet.issue_sheet(self.da)["name"]
		self.assertEqual([l.room_number for l in frappe.get_doc("HK Section Sheet", s).lines],
		                 ["T603", "T602", "T601"])

	def test_new_task_goes_to_section_attendant_and_inspection_to_supervisor(self):
		t = self._task(self.r2)
		self.assertEqual((t.assigned_to_user, t.assignment_status, t.credits), (self.ra_user, "Assigned", 1.0))
		i = self._task(self.r2, "Inspection")
		self.assertEqual(i.assigned_to_user, self.fs_user)
		# never overrides an owner already chosen
		o = self._task(self.r1, "Stayover Clean", assigned_to_user="Administrator")
		self.assertEqual(o.assigned_to_user, "Administrator")

	def test_no_assignment_or_setting_off_leaves_the_pool(self):
		with patch.object(hk_tasks, "_on", return_value=False):
			t = self._task(self.r2)
		self.assertFalse(t.assigned_to_user)
		self.assertEqual(t.credits, 1.0)
		frappe.db.set_value("HK Daily Assignment", self.da, "staff", None)
		self.assertFalse(self._task(self.r1, "Stayover Clean").assigned_to_user)

	def test_stayovers_skip_departures_and_open_cleans(self):
		other = _room(PROP_A, self.rt, "T609", "Dirty", "Occupied")
		self._task(other, "Deep Clean")
		out = hk_tasks._generate_stayovers(PROP_A, self.day)
		made = frappe.get_all("Housekeeping Task", filters={"name": ("in", out["tasks"])}, pluck="room")
		self.assertIn(self.r1, made)
		self.assertNotIn(self.r2, made)  # leaving today
		self.assertNotIn(other, made)    # already has an open clean
		self.assertEqual(hk_tasks._generate_stayovers(PROP_A, self.day)["tasks"], [])

	def test_dnd_follow_up_after_cutoff_then_safety_alert(self):
		out = hk_tasks.mark_dnd(PROP_A, self.r1)
		task = out["task"]
		self.assertTrue(frappe.db.get_value("Housekeeping Task", task, "dnd_since"))
		sent = []
		cutoff = get_datetime(f"{today()} 14:30:00")
		with patch.object(hk_tasks, "now_datetime", return_value=cutoff), \
				patch.object(hk_tasks, "_notify_staff", side_effect=lambda p, s, b: sent.append(s) or True):
			frappe.db.set_value("Housekeeping Task", task, "dnd_since", f"{today()} 09:00:00")
			hk_tasks.dnd_followup()
			self.assertEqual(sent.count(self.fs), 1)
			self.assertEqual(frappe.db.get_value("Housekeeping Task", task, "dnd_alert"), 1)
			hk_tasks.dnd_followup()  # once only
			self.assertEqual(sent.count(self.fs), 1)
		later = add_to_date(cutoff, hours=25)
		with patch.object(hk_tasks, "now_datetime", return_value=later), \
				patch("kamra.housekeeping._notify_role") as role:
			hk_tasks.dnd_followup()
		self.assertEqual(frappe.db.get_value("Housekeeping Task", task, "dnd_alert"), 2)
		self.assertTrue(role.called)
		hk_tasks.mark_dnd(PROP_A, self.r1, on=0)
		self.assertFalse(frappe.db.get_value("Housekeeping Task", task, "dnd_since"))

	def test_dnd_before_cutoff_waits(self):
		task = hk_tasks.mark_dnd(PROP_A, self.r1)["task"]
		with patch.object(hk_tasks, "now_datetime", return_value=get_datetime(f"{today()} 10:00:00")):
			hk_tasks.dnd_followup()
		self.assertEqual(frappe.db.get_value("Housekeeping Task", task, "dnd_alert"), 0)

	def test_board_shows_credits_against_quota(self):
		board = hk_assignment.get_daily_board(PROP_A, self.day)
		row = next(r for r in board["rows"] if r["section"] == self.sec)
		self.assertEqual((row["planned_credits"], row["quota"], row["over_quota"]), (1.95, 15.0, False))
		self.assertEqual((board["credits"]["planned"], board["credits"]["staff_needed"]), (1.95, 1))
		t = self._task(self.r2)
		frappe.get_doc("Housekeeping Task", t.name).update({"status": "Done"}).save(ignore_permissions=True)
		row = next(r for r in hk_assignment.get_daily_board(PROP_A, self.day)["rows"] if r["section"] == self.sec)
		self.assertEqual(row["done_credits"], 1.0)

	def test_attendant_sees_her_section(self):
		self._task(self.r2)
		frappe.set_user(self.ra_user)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		out = hk_tasks.my_section(PROP_A)
		self.assertEqual(out["staff"], self.ra)
		sec = out["sections"][0]
		self.assertEqual(sec["section_code"], "6-A")
		self.assertEqual([r["room_number"] for r in sec["rooms"]], ["T603", "T602", "T601"])
		self.assertEqual(sec["rooms"][1]["task_type"], "Checkout Clean")
		self.assertEqual(hk_tasks.mark_dnd(PROP_A, self.r1)["dnd"], 1)
		frappe.set_user(ensure_user("hk.tasks.none@example.com", ["Housekeeping"]))  # nosemgrep: frappe-setuser -- tests switch user on purpose
		self.assertEqual(hk_tasks.my_section(PROP_A)["sections"], [])

	def test_overdue_task_tells_section_supervisor(self):
		t = self._task(self.r2, due_by=add_to_date(now_datetime(), minutes=-5))
		sent = []
		with patch.object(hk_tasks, "_notify_staff", side_effect=lambda p, s, b: sent.append(s) or True), \
				patch("kamra.housekeeping._notify_role"):
			from kamra import housekeeping
			housekeeping.escalate_overdue_tasks()
		self.assertIn(self.fs, sent)
		self.assertEqual(frappe.db.get_value("Housekeeping Task", t.name, "escalation_level"), 1)
