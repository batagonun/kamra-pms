"""Public areas (kamra.hk_areas): cleaning schedules, the day's area tasks,
the area sheet printed and entered, and the attendant's own scope."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, getdate, today

from kamra import hk_areas, hk_layout, hk_sheet
from kamra.tests.audit_fixtures import PROP_A, AuditTestCase, ensure_user, make_property


class TestHkAreas(AuditTestCase):
	def setUp(self):
		super().setUp()
		make_property(PROP_A)
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose
		hk_layout.ensure_defaults(PROP_A)
		self.day = today()
		self.sec = frappe.get_doc({"doctype": "HK Section", "property": PROP_A, "section_code": "PA-T",
		                           "section_type": "Areas"}).insert().name
		self.lobby = self._area("T Lobby")
		self.wc = self._area("T Restrooms", "Public restrooms")
		self.shifts = hk_areas._shifts(PROP_A)
		self.ra_user = ensure_user("hk.areas.pa@example.com", ["Housekeeping"])
		self.pa = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Samir",
		                          "grade": f"{PROP_A}-RA", "user": self.ra_user}).insert().name
		self.da = frappe.get_doc({"doctype": "HK Daily Assignment", "property": PROP_A, "work_date": self.day,
		                          "section": self.sec, "shift": self.shifts[0], "staff": self.pa}).insert().name
		weekday = hk_areas.WEEKDAYS[getdate(self.day).weekday()]
		other_day = hk_areas.WEEKDAYS[(getdate(self.day).weekday() + 1) % 7]
		self._sched(self.lobby, "Vacuum and dust", "Daily", standard_minutes=30)
		self._sched(self.lobby, "Polish the marble", "Weekly", weekday=weekday, standard_minutes=60, deep_clean=1)
		self._sched(self.lobby, "Wash the windows", "Weekly", weekday=other_day, standard_minutes=45)
		self._sched(self.wc, "Check and refill", "Every shift", standard_minutes=15)
		self._sched(self.wc, "Descale", "Monthly", day_of_month=min(getdate(self.day).day, 28),
		            standard_minutes=40)

	def _area(self, name, cat="Front of house"):
		return frappe.get_doc({"doctype": "HK Area", "property": PROP_A, "area_name": name,
		                       "area_category": cat, "section": self.sec}).insert().name

	def _sched(self, area, task, freq, **kw):
		return frappe.get_doc({"doctype": "HK Area Schedule", "property": PROP_A, "area": area,
		                       "task_name": task, "frequency": freq, **kw}).insert().name

	def test_is_due(self):
		d = getdate("2026-12-01")  # a Tuesday
		self.assertTrue(hk_areas.is_due("Daily", None, None, d))
		self.assertTrue(hk_areas.is_due("Weekly", "Tuesday", None, d))
		self.assertFalse(hk_areas.is_due("Weekly", "Monday", None, d))
		self.assertTrue(hk_areas.is_due("Monthly", None, 1, d))
		self.assertFalse(hk_areas.is_due("Monthly", None, 2, d))

	def test_schedule_rules(self):
		with self.assertRaises(frappe.ValidationError):
			self._sched(self.lobby, "No day", "Weekly")
		with self.assertRaises(frappe.ValidationError):
			self._sched(self.lobby, "Bad date", "Monthly", day_of_month=31)

	def test_generate_day_tasks_once(self):
		out = hk_areas._generate(PROP_A, self.day)
		tasks = frappe.get_all("HK Area Task", filters={"name": ("in", out["tasks"])},
		                       fields=["task_name", "shift", "staff", "standard_minutes"])
		names = [t.task_name for t in tasks]
		self.assertIn("Vacuum and dust", names)
		self.assertIn("Polish the marble", names)       # today's weekday
		self.assertNotIn("Wash the windows", names)     # another weekday
		self.assertEqual(names.count("Check and refill"), len(self.shifts))  # one per shift
		first = [t for t in tasks if t.shift == self.shifts[0]]
		self.assertTrue(all(t.staff == self.pa for t in first))  # the person on the section
		self.assertEqual(hk_areas._generate(PROP_A, self.day)["tasks"], [])  # once only
		self.assertFalse(hk_areas._generate(PROP_A, add_days(self.day, 1))["skipped"])

	def test_area_sheet_print_enter_and_ticket(self):
		s = hk_areas.issue_area_sheet(self.da, key_issued=1)["name"]
		sheet = hk_areas.get_area_sheet(s)
		self.assertEqual(sheet["section_code"], "PA-T")
		lines = sheet["lines"]
		# this shift's tasks only, by area then frequency
		self.assertEqual([l["area_name"] for l in lines][0], "T Lobby")
		self.assertEqual(sum(1 for l in lines if l["task_name"] == "Check and refill"), 1)
		self.assertEqual(frappe.db.get_value("HK Daily Assignment", self.da, "sheet_status"), "Printed")
		# rooms sheets refuse an areas section, area sheets refuse a rooms one
		with self.assertRaises(frappe.ValidationError):
			hk_sheet.issue_sheet(self.da)
		# a reprint supersedes the first
		s2 = hk_areas.issue_area_sheet(self.da)["name"]
		self.assertEqual(frappe.db.get_value("HK Area Sheet", s, "status"), "Superseded")
		with self.assertRaises(frappe.ValidationError):
			hk_areas.enter_area_sheet(s, [])
		lines = hk_areas.get_area_sheet(s2)["lines"]
		vac = next(l for l in lines if l["task_name"] == "Vacuum and dust")
		pol = next(l for l in lines if l["task_name"] == "Polish the marble")
		out = hk_areas.enter_area_sheet(s2, [
			{"area_task": vac["area_task"], "result": "Done", "actual_minutes": 35, "condition": "Good"},
			{"area_task": pol["area_task"], "result": "Not done", "condition": "Maintenance needed",
			 "notes": "Broken tile by the door"},
		])
		self.assertEqual((out["done"], out["not_done"], out["minutes"]), (1, 1, 35))
		self.assertEqual(len(out["tickets"]), 1)
		self.assertEqual(frappe.db.get_value("Service Ticket", out["tickets"][0], "category"), "Maintenance")
		self.assertEqual(frappe.db.get_value("HK Area Task", vac["area_task"], ["status", "actual_minutes"]), ("Done", 35))
		self.assertEqual(frappe.db.get_value("HK Area Task", pol["area_task"], "service_ticket"), out["tickets"][0])
		self.assertEqual(frappe.db.get_value("HK Daily Assignment", self.da, "sheet_status"), "Entered")
		with self.assertRaises(frappe.ValidationError):
			hk_areas.enter_area_sheet(s2, [])
		board = hk_areas.area_board(PROP_A, self.day)
		self.assertEqual(board["totals"]["done"], 1)
		self.assertEqual(board["totals"]["actual_minutes"], 35)

	def test_change_of_person_moves_open_tasks(self):
		hk_areas._generate(PROP_A, self.day)
		other = frappe.get_doc({"doctype": "HK Staff", "property": PROP_A, "full_name": "Adel",
		                        "grade": f"{PROP_A}-RA"}).insert().name
		doc = frappe.get_doc("HK Daily Assignment", self.da)
		doc.update({"staff": other, "source": "Daily change", "reason": "sick leave"})
		doc.save()
		staff = set(frappe.get_all("HK Area Task", filters={"work_date": self.day, "section": self.sec,
		                                                    "shift": self.shifts[0]}, pluck="staff"))
		self.assertEqual(staff, {other})

	def test_issue_all_prints_area_sheets(self):
		out = hk_sheet.issue_all(PROP_A, self.day)
		self.assertEqual(len(out["area_sheets"]), 1)

	def test_attendant_sees_own_area_sheet_only(self):
		s = hk_areas.issue_area_sheet(self.da)["name"]
		frappe.set_user(self.ra_user)  # nosemgrep: frappe-setuser -- tests switch user on purpose
		self.assertEqual(hk_areas.get_area_sheet(s)["name"], s)
		self.assertIn(s, frappe.get_list("HK Area Sheet", pluck="name"))
		frappe.set_user(ensure_user("hk.areas.none@example.com", ["Housekeeping"]))  # nosemgrep: frappe-setuser -- tests switch user on purpose
		self.assertNotIn(s, frappe.get_list("HK Area Sheet", pluck="name"))
		with self.assertRaises(frappe.PermissionError):
			hk_areas.get_area_sheet(s)

	def tearDown(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- tests switch user on purpose
		super().tearDown()
