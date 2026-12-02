"""Public areas and outlets: what is cleaned, how often, and the area sheet.

Each area has a cleaning schedule (HK Area Schedule): a list of tasks with
a frequency. Every shift, daily, weekly on a given day, or monthly on a
given date. Each morning the tasks due that day become HK Area Tasks for
the person on the area's section (the day's assignment), shift by shift.

The area sheet works like the rooms section sheet: printed in the morning
for one day's assignment of an areas section, returned in the evening and
entered here. Entering it closes the tasks (done, not done, skipped) with
the actual minutes, and an area marked "Maintenance needed" opens a
maintenance ticket. Reprinting makes a new version; only the latest one
can be entered.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import getdate, now_datetime

from kamra.authz import require_perm
from kamra.floors import natural_key
from kamra.hk_layout import _assert_access

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
RESULTS = ("Done", "Not done", "Skipped")
CONDITIONS = ("Good", "Needs attention", "Maintenance needed")
FREQ_ORDER = {"Every shift": 0, "Daily": 1, "Weekly": 2, "Monthly": 3, "Extra": 4}


def _business_date(property: str) -> str:
	from kamra.hk_tasks import business_date
	return business_date(property)


def is_due(frequency: str, weekday: str | None, day_of_month: int | None, day) -> bool:
	"""Whether a schedule line falls on a day."""
	day = getdate(day)
	if frequency in ("Every shift", "Daily"):
		return True
	if frequency == "Weekly":
		return weekday == WEEKDAYS[day.weekday()]
	if frequency == "Monthly":
		return int(day_of_month or 0) == day.day
	return False


def _shifts(property: str) -> list[str]:
	"""The property's working shifts, first of the day first."""
	rows = frappe.get_all("HK Shift", filters={"property": property, "disabled": 0},
	                      fields=["name", "sort_order", "start_time"])
	rows.sort(key=lambda s: (s.sort_order or 0, str(s.start_time or "")))
	return [s.name for s in rows]


def _assignments(property: str, day) -> dict:
	"""(section, shift) -> staff for a day's areas sections. A row with no
	shift answers every shift."""
	out = {}
	for r in frappe.get_all("HK Daily Assignment",
	                        filters={"property": property, "work_date": str(getdate(day)),
	                                 "section": ("is", "set")},
	                        fields=["section", "shift", "staff"]):
		out[(r.section, r.shift or None)] = r.staff
	return out


def _staff_for(assignments: dict, section: str | None, shift: str | None) -> str | None:
	if not section:
		return None
	return assignments.get((section, shift)) or assignments.get((section, None))


# ---------------------------------------------------------------- the day's tasks

@frappe.whitelist(methods=["POST"])
@require_perm("HK Area Task", "create")
def generate_area_tasks(property: str, work_date: str | None = None) -> dict:
	"""Make the area tasks due on a day from the areas' schedules. Safe to
	run again: a task already made for the day and shift is left as it is."""
	_assert_access(property)
	return _generate(property, work_date)


def _generate(property: str, work_date: str | None = None) -> dict:
	day = str(getdate(work_date or _business_date(property)))
	areas = {a.name: a for a in frappe.get_all(
		"HK Area", filters={"property": property, "disabled": 0},
		fields=["name", "area_name", "section"])}
	if not areas:
		return {"tasks": [], "skipped": 0, "work_date": day}
	schedules = frappe.get_all(
		"HK Area Schedule",
		filters={"property": property, "disabled": 0, "area": ("in", list(areas))},
		fields=["name", "area", "task_name", "frequency", "shift", "weekday", "day_of_month",
		        "standard_minutes", "deep_clean"])
	existing = {(t.schedule, t.shift or None) for t in frappe.get_all(
		"HK Area Task", filters={"property": property, "work_date": day, "schedule": ("is", "set")},
		fields=["schedule", "shift"])}
	shifts = _shifts(property)
	first = shifts[0] if shifts else None
	staff_on = _assignments(property, day)
	made, skipped = [], 0
	for s in schedules:
		if not is_due(s.frequency, s.weekday, s.day_of_month, day):
			continue
		area = areas[s.area]
		targets = (shifts or [None]) if s.frequency == "Every shift" else [s.shift or first]
		for shift in targets:
			if (s.name, shift) in existing:
				skipped += 1
				continue
			t = frappe.get_doc({
				"doctype": "HK Area Task", "property": property, "work_date": day, "shift": shift,
				"area": s.area, "area_name": area.area_name, "section": area.section,
				"schedule": s.name, "task_name": s.task_name, "frequency": s.frequency,
				"standard_minutes": s.standard_minutes or 0, "deep_clean": s.deep_clean or 0,
				"staff": _staff_for(staff_on, area.section, shift), "status": "Open",
			}).insert(ignore_permissions=True)
			made.append(t.name)
	return {"tasks": made, "skipped": skipped, "work_date": day}


def generate_area_tasks_all() -> None:
	"""Scheduler, morning: the day's area tasks where the property keeps it on."""
	from kamra.hk_tasks import _on
	for prop in frappe.get_all("Property", pluck="name"):
		if not _on(prop, "hk_generate_area_tasks", 1):
			continue
		try:
			_generate(prop)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job commits each property's work; reviewed as intentional
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Area tasks {prop}")


def refresh_staff(property: str, day, section: str) -> int:
	"""After a daily change on an areas section: open tasks follow the new person."""
	staff_on = _assignments(property, day)
	n = 0
	for t in frappe.get_all("HK Area Task",
	                        filters={"property": property, "work_date": str(getdate(day)),
	                                 "section": section, "status": "Open"},
	                        fields=["name", "shift", "staff"]):
		who = _staff_for(staff_on, section, t.shift)
		if who != t.staff:
			frappe.db.set_value("HK Area Task", t.name, "staff", who)
			n += 1
	return n


def section_minutes(property: str, section: str, day) -> dict:
	"""Planned and done standard minutes of an areas section's tasks for a day."""
	planned = done = 0
	for t in frappe.get_all("HK Area Task",
	                        filters={"property": property, "section": section,
	                                 "work_date": str(getdate(day))},
	                        fields=["standard_minutes", "status"]):
		if t.status == "Skipped":
			continue
		planned += t.standard_minutes or 0
		if t.status == "Done":
			done += t.standard_minutes or 0
	return {"planned": planned, "done": done}


# ---------------------------------------------------------------- the area sheet

def _sort_key(t) -> tuple:
	return (natural_key(t.area_name or ""), FREQ_ORDER.get(t.frequency, 9), t.task_name or "")


@frappe.whitelist(methods=["POST"])
@require_perm("HK Area Sheet", "create")
def issue_area_sheet(daily_assignment: str, key_issued: int = 0) -> dict:
	"""Print (or reprint) the area sheet of a day's assignment: every area
	task of the section for that day and shift. A reprint is a new version;
	earlier ones are superseded."""
	da = frappe.get_doc("HK Daily Assignment", daily_assignment)
	_assert_access(da.property)
	if not da.section:
		frappe.throw(_("An area sheet is printed for a section, not a supervision group."))
	if frappe.db.get_value("HK Section", da.section, "section_type") != "Areas":
		frappe.throw(_("Area sheets are for areas sections. Rooms sections get the section sheet."))
	_generate(da.property, da.work_date)  # the day's tasks, if the morning job has not run
	filters = {"property": da.property, "section": da.section, "work_date": da.work_date}
	tasks = frappe.get_all("HK Area Task", filters=filters,
	                       fields=["name", "area", "area_name", "task_name", "frequency",
	                               "standard_minutes", "deep_clean", "shift"])
	if da.shift:  # this shift's tasks and those with no shift
		tasks = [t for t in tasks if t.shift in (da.shift, None, "")]
	if not tasks:
		frappe.throw(_("Section {0} has no area tasks for this day. Add the cleaning schedule of its areas first.").format(
			frappe.db.get_value("HK Section", da.section, "section_code")))
	tasks.sort(key=_sort_key)
	previous = frappe.get_all("HK Area Sheet", filters={"daily_assignment": da.name},
	                          fields=["name", "version", "status"], order_by="version desc")
	if previous and previous[0].status == "Entered":
		frappe.throw(_("This sheet was already entered for the day."))
	for p in previous:
		if p.status != "Superseded":
			frappe.db.set_value("HK Area Sheet", p.name, "status", "Superseded")
	doc = frappe.get_doc({
		"doctype": "HK Area Sheet", "property": da.property, "daily_assignment": da.name,
		"work_date": da.work_date, "section": da.section, "shift": da.shift, "staff": da.staff,
		"version": (previous[0].version + 1) if previous else 1, "status": "Printed",
		"printed_by": frappe.session.user, "printed_on": now_datetime(),
		"key_issued": int(key_issued or 0),
		"lines": [{"area_task": t.name, "area": t.area, "area_name": t.area_name, "task_name": t.task_name,
		           "frequency": t.frequency, "standard_minutes": t.standard_minutes or 0,
		           "deep_clean": t.deep_clean or 0} for t in tasks],
	}).insert(ignore_permissions=True)
	for t in tasks:
		frappe.db.set_value("HK Area Task", t.name, {"area_sheet": doc.name, "staff": da.staff})
	frappe.db.set_value("HK Daily Assignment", da.name, "sheet_status", "Printed")
	return {"name": doc.name, "version": doc.version}


@frappe.whitelist()
@require_perm("HK Area Sheet", "read")
def get_area_sheet(sheet: str) -> dict:
	"""An area sheet for printing and for evening entry."""
	doc = frappe.get_doc("HK Area Sheet", sheet)
	_assert_access(doc.property)
	doc.check_permission("read")
	sec = frappe.db.get_value("HK Section", doc.section,
	                          ["section_code", "section_name", "supervision_group"], as_dict=True) or {}
	group = frappe.db.get_value("HK Supervision Group", sec.get("supervision_group"),
	                            ["group_name", "supervisor"], as_dict=True) if sec.get("supervision_group") else None
	staff = frappe.db.get_value("HK Staff", doc.staff, ["full_name", "employee_code"], as_dict=True) if doc.staff else None
	latest = frappe.db.get_value("HK Area Sheet", {"daily_assignment": doc.daily_assignment},
	                             "name", order_by="version desc")
	instructions = dict(frappe.get_all(
		"HK Area Task", filters={"name": ("in", [l.area_task for l in doc.lines] or [""])},
		fields=["name", "schedule"], as_list=True))
	notes = dict(frappe.get_all("HK Area Schedule",
	                            filters={"name": ("in", [s for s in instructions.values() if s] or [""])},
	                            fields=["name", "instructions"], as_list=True))
	from kamra.eta import qr_svg_data_uri
	out = doc.as_dict()
	for l in out["lines"]:
		l["instructions"] = notes.get(instructions.get(l["area_task"])) or None
	return {
		**out,
		"property_name": frappe.db.get_value("Property", doc.property, "property_name") or doc.property,
		"section_code": sec.get("section_code"), "section_name": sec.get("section_name"),
		"group_name": group.group_name if group else None,
		"supervisor_name": frappe.db.get_value("HK Staff", group.supervisor, "full_name") if group and group.supervisor else None,
		"staff_name": staff.full_name if staff else None,
		"employee_code": staff.employee_code if staff else None,
		"shift_name": frappe.db.get_value("HK Shift", doc.shift, "shift_name") if doc.shift else None,
		"is_latest": latest == doc.name,
		"planned_minutes": sum(l.standard_minutes or 0 for l in doc.lines),
		"qr": qr_svg_data_uri(f"{frappe.utils.get_url()}/kamra/hk-area-sheet/{doc.name}"),
	}


@frappe.whitelist()
@require_perm("HK Area Sheet", "read")
def area_sheets_for_day(property: str, work_date: str) -> list[dict]:
	"""Every current area sheet of a day, for printing them in one go."""
	_assert_access(property)
	names = frappe.get_list("HK Area Sheet",
	                        filters={"property": property, "work_date": work_date,
	                                 "status": ("!=", "Superseded")}, pluck="name")
	out = [get_area_sheet(n) for n in names]
	out.sort(key=lambda s: natural_key(s.get("section_code") or ""))
	return out


@frappe.whitelist(methods=["POST"])
@require_perm("HK Area Sheet", "write")
def receive_area_sheet(sheet: str, key_returned: int = 0) -> dict:
	"""The paper is back at the housekeeping office."""
	doc = frappe.get_doc("HK Area Sheet", sheet)
	_assert_access(doc.property)
	if doc.status != "Printed":
		frappe.throw(_("Only a printed sheet can be received."))
	doc.update({"status": "Received", "received_by": frappe.session.user,
	            "received_on": now_datetime(), "key_returned": int(key_returned or 0)})
	doc.save(ignore_permissions=True)
	frappe.db.set_value("HK Daily Assignment", doc.daily_assignment, "sheet_status", "Received")
	return {"name": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("HK Area Sheet", "write")
def enter_area_sheet(sheet: str, lines, key_returned: int | None = None, remarks: str | None = None) -> dict:
	"""Enter the returned area sheet. `lines`: [{area_task, result,
	actual_minutes, condition, notes}]. Each task takes its result; a line
	left empty stays open. "Maintenance needed" opens a maintenance ticket."""
	doc = frappe.get_doc("HK Area Sheet", sheet)
	_assert_access(doc.property)
	if doc.status == "Superseded":
		frappe.throw(_("A newer version of this sheet was printed. Enter that one."))
	if doc.status == "Entered":
		frappe.throw(_("This sheet was already entered."))
	given = {r.get("area_task"): r for r in (frappe.parse_json(lines) if isinstance(lines, str) else lines or [])}
	counts = {"Done": 0, "Not done": 0, "Skipped": 0, "open": 0}
	tickets, minutes = [], 0
	for line in doc.lines:
		g = given.get(line.area_task) or {}
		res = g.get("result") or None
		cond = g.get("condition") or None
		if res and res not in RESULTS:
			frappe.throw(_("{0}: unknown result {1}.").format(line.area_name, res))
		if cond and cond not in CONDITIONS:
			frappe.throw(_("{0}: unknown condition {1}.").format(line.area_name, cond))
		mins = int(g.get("actual_minutes") or 0)
		if mins < 0:
			frappe.throw(_("Minutes can't be negative."))
		line.result, line.condition, line.actual_minutes = res, cond, mins
		line.notes = (g.get("notes") or "").strip()[:500] or None
		counts[res or "open"] += 1
		minutes += mins
		task = {"status": res or "Open", "actual_minutes": mins, "condition": cond, "notes": line.notes,
		        "done_by": frappe.session.user, "done_on": now_datetime(), "area_sheet": doc.name}
		if cond == "Maintenance needed" and not frappe.db.get_value("HK Area Task", line.area_task, "service_ticket"):
			ticket = _maintenance_ticket(doc, line)
			if ticket:
				task["service_ticket"] = ticket
				tickets.append(ticket)
		frappe.db.set_value("HK Area Task", line.area_task, task)
	doc.update({"status": "Entered", "entered_by": frappe.session.user, "entered_on": now_datetime()})
	if key_returned is not None:
		doc.key_returned = int(key_returned or 0)
	if remarks is not None:
		doc.remarks = remarks
	doc.save(ignore_permissions=True)
	frappe.db.set_value("HK Daily Assignment", doc.daily_assignment, "sheet_status", "Entered")
	from kamra.savings import log_action
	log_action("hk_area_sheet_entered", "HK Area Sheet", doc.name, doc.property,
	           rationale=f"done {counts['Done']}, not done {counts['Not done']}, skipped {counts['Skipped']}, "
	                     f"{minutes} min; tickets: {', '.join(tickets) or 'none'}")
	return {"name": doc.name, "done": counts["Done"], "not_done": counts["Not done"],
	        "skipped": counts["Skipped"], "open": counts["open"], "minutes": minutes, "tickets": tickets}


def _maintenance_ticket(sheet, line) -> str | None:
	"""A maintenance ticket for an area found needing repair."""
	try:
		doc = frappe.get_doc({
			"doctype": "Service Ticket", "property": sheet.property, "category": "Maintenance",
			"priority": "Medium", "status": "Open", "source": "Manual",
			"subject": _("Area {0}: maintenance needed").format(line.area_name)[:140],
			"description": "\n".join(x for x in (
				_("Found on area sheet {0} ({1}).").format(sheet.name, line.task_name), line.notes) if x),
		}).insert(ignore_permissions=True)
		return doc.name
	except Exception:
		frappe.log_error(title=f"Area maintenance ticket {sheet.name}")
		return None


# ---------------------------------------------------------------- the day's board

@frappe.whitelist()
@require_perm("HK Area Task", "read")
def area_board(property: str, work_date: str | None = None) -> dict:
	"""Every area task of a day, by area, with what is done."""
	_assert_access(property)
	day = str(getdate(work_date or _business_date(property)))
	tasks = frappe.get_list("HK Area Task", filters={"property": property, "work_date": day},
	                        fields=["name", "area", "area_name", "section", "shift", "task_name", "frequency",
	                                "standard_minutes", "deep_clean", "staff", "status", "actual_minutes",
	                                "condition", "service_ticket", "area_sheet"])
	staff = dict(frappe.get_all("HK Staff", filters={"property": property},
	                            fields=["name", "full_name"], as_list=True))
	codes = dict(frappe.get_all("HK Section", filters={"property": property},
	                            fields=["name", "section_code"], as_list=True))
	shifts = dict(frappe.get_all("HK Shift", filters={"property": property},
	                             fields=["name", "shift_name"], as_list=True))
	tasks.sort(key=_sort_key)
	areas: dict[str, dict] = {}
	totals = {"tasks": 0, "done": 0, "not_done": 0, "open": 0, "planned_minutes": 0, "actual_minutes": 0}
	for t in tasks:
		t["staff_name"] = staff.get(t.staff)
		t["shift_name"] = shifts.get(t.shift)
		a = areas.setdefault(t.area, {"area": t.area, "area_name": t.area_name,
		                              "section_code": codes.get(t.section), "tasks": []})
		a["tasks"].append(t)
		totals["tasks"] += 1
		totals["done"] += t.status == "Done"
		totals["not_done"] += t.status == "Not done"
		totals["open"] += t.status == "Open"
		if t.status != "Skipped":
			totals["planned_minutes"] += t.standard_minutes or 0
		totals["actual_minutes"] += t.actual_minutes or 0
	return {"work_date": day, "areas": sorted(areas.values(), key=lambda a: natural_key(a["area_name"] or "")),
	        "totals": totals}


# ---------------------------------------------------------------- record scope

def sheet_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
	"""An attendant (Housekeeping only) lists only her own area sheets and tasks."""
	from kamra.hk_assignment import _own_only
	user = user or frappe.session.user
	if not _own_only(user):
		return ""
	table = "HK Area Task" if doctype == "HK Area Task" else "HK Area Sheet"
	return (f"`tab{table}`.`staff` in (select name from `tabHK Staff` "
	        f"where `user` = {frappe.db.escape(user)})")


def task_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
	return sheet_query_conditions(user, "HK Area Task")


def sheet_has_permission(doc, ptype: str | None = None, user: str | None = None,
                         debug: bool = False) -> bool:
	from kamra.hk_assignment import _own_only
	user = user or frappe.session.user
	if not _own_only(user):
		return True
	return bool(doc.get("staff")) and frappe.db.get_value("HK Staff", doc.staff, "user") == user
