"""Housekeeping reports: productivity, coverage and deep cleaning.

- Productivity: per person over a date range, the rooms they cleaned and
  the credits earned against their quota, the area tasks they did with the
  standard minutes against the actual minutes, and their inspection pass
  rate. Rooms are measured in credits and areas in minutes, as they are
  planned.
- Coverage: per day, how many sections had someone on them, which did
  not, how many people were on duty, the day's changes to the plan, and
  how many sheets were printed and entered.
- Deep cleaning: every room with its last deep clean and the days since,
  overdue when past the property's cycle, and the deep-clean area tasks
  of the range.

A room's planned credits depend on its state in the morning, which a clean
changes. So the planned credits of a day's assignment are kept when its
sheet is printed, and the done credits when the sheet is entered and again
late in the evening (`snapshot_credits_all`). The reports read those kept
figures; for the business date they fall back to the live ones.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, getdate

from kamra.authz import require_perm
from kamra.floors import natural_key
from kamra.hk_layout import _assert_access

MAX_DAYS = 92
DEEP_CLEAN_DAYS = 90


def _range(property: str, from_date: str | None, to_date: str | None) -> tuple[str, str]:
	from kamra.hk_tasks import business_date
	to_d = getdate(to_date or business_date(property))
	from_d = getdate(from_date or add_days(to_d, -6))
	if from_d > to_d:
		frappe.throw(_("The start date is after the end date."))
	if date_diff(to_d, from_d) >= MAX_DAYS:
		frappe.throw(_("Pick at most {0} days.").format(MAX_DAYS))
	return str(from_d), str(to_d)


def _window(from_date: str, to_date: str) -> tuple:
	return ("between", (f"{from_date} 00:00:00", f"{to_date} 23:59:59"))


def _sections(property: str) -> dict:
	return {s.name: s for s in frappe.get_all(
		"HK Section", filters={"property": property},
		fields=["name", "section_code", "section_name", "section_type", "disabled", "sort_order"])}


# ---------------------------------------------------------------- kept credits

def keep_planned(daily_assignment: str) -> None:
	"""Keep the planned credits of a rooms assignment as they are now (the
	morning state, when its sheet is printed)."""
	from kamra.hk_tasks import section_credits
	da = frappe.db.get_value("HK Daily Assignment", daily_assignment,
	                         ["property", "section", "work_date", "staff"], as_dict=True)
	if not da or not da.section:
		return
	c = section_credits(da.property, da.section, da.work_date, da.staff)
	frappe.db.set_value("HK Daily Assignment", daily_assignment, "planned_credits", c["planned"],
	                    update_modified=False)


def keep_done(daily_assignment: str) -> None:
	"""Keep the done credits of a rooms assignment (cleans finished that day
	by the person on it)."""
	from kamra.hk_tasks import _staff_user, done_credits, section_rooms
	da = frappe.db.get_value("HK Daily Assignment", daily_assignment,
	                         ["property", "section", "work_date", "staff"], as_dict=True)
	if not da or not da.section:
		return
	rooms = [r["room"] for r in section_rooms(da.section, da.work_date, da.property)] \
		or frappe.get_all("HK Section Room", filters={"section": da.section}, pluck="room")
	done = done_credits(rooms, da.work_date, _staff_user(da.staff))
	frappe.db.set_value("HK Daily Assignment", daily_assignment, "done_credits", done, update_modified=False)


def snapshot_credits_all() -> None:
	"""Late each evening: keep the day's done credits on every rooms
	assignment of every property's business date."""
	from kamra.hk_tasks import business_date
	for prop in frappe.get_all("Property", pluck="name"):
		try:
			day = business_date(prop)
			rooms_sections = frappe.get_all("HK Section", filters={"property": prop, "section_type": "Rooms"},
			                                pluck="name")
			if not rooms_sections:
				continue
			for da in frappe.get_all("HK Daily Assignment",
			                         filters={"property": prop, "work_date": day,
			                                  "section": ("in", rooms_sections)},
			                         fields=["name", "planned_credits"]):
				if not da.planned_credits:
					keep_planned(da.name)
				keep_done(da.name)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job, one property at a time
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Housekeeping credits snapshot failed for {prop}")


# ---------------------------------------------------------------- productivity

@frappe.whitelist()
@require_perm("Housekeeping Task", "supervise")
def productivity(property: str, from_date: str | None = None, to_date: str | None = None) -> dict:
	"""Per person: days worked, rooms and credits against quota, area tasks
	and minutes, inspections."""
	_assert_access(property)
	from kamra.hk_tasks import business_date, quota, section_credits
	from_date, to_date = _range(property, from_date, to_date)
	today = str(getdate(business_date(property)))
	sections = _sections(property)
	staff = {s.name: s for s in frappe.get_all(
		"HK Staff", filters={"property": property},
		fields=["name", "full_name", "grade", "user", "credit_quota"])}
	grades = dict(frappe.get_all("HK Grade", filters={"property": property},
	                             fields=["name", "grade_name"], as_list=True))
	rows: dict[str, dict] = {}

	def row(s):
		st = staff.get(s)
		return rows.setdefault(s, {
			"staff": s, "full_name": st.full_name if st else s,
			"grade": grades.get(st.grade) if st else None,
			"days": set(), "room_days": 0, "planned_credits": 0.0, "quota_credits": 0.0,
			"rooms_cleaned": 0, "checkout": 0, "stayover": 0, "deep": 0, "done_credits": 0.0,
			"area_tasks": 0, "area_done": 0, "area_not_done": 0, "standard_minutes": 0, "actual_minutes": 0,
			"inspected": 0, "passed": 0,
		})

	for da in frappe.get_all("HK Daily Assignment",
	                         filters={"property": property, "work_date": ("between", (from_date, to_date)),
	                                  "staff": ("is", "set"), "section": ("is", "set")},
	                         fields=["name", "work_date", "section", "staff", "planned_credits"]):
		sec = sections.get(da.section)
		r = row(da.staff)
		r["days"].add(str(da.work_date))
		if sec and sec.section_type == "Rooms":
			planned = da.planned_credits
			if not planned and str(da.work_date) == today:
				planned = section_credits(property, da.section, da.work_date, da.staff)["planned"]
			r["room_days"] += 1
			r["planned_credits"] += planned or 0
			r["quota_credits"] += quota(da.staff) or 0

	by_user = {s.user: s.name for s in staff.values() if s.user}
	cleans = frappe.get_all(
		"Housekeeping Task",
		filters={"property": property, "status": ("in", ("Done", "Verified")),
		         "task_type": ("in", ("Checkout Clean", "Stayover Clean", "Deep Clean")),
		         "completed_on": _window(from_date, to_date), "assigned_to_user": ("in", list(by_user) or [""])},
		fields=["name", "task_type", "assigned_to_user", "credits"], limit_page_length=0)
	clean_by = {}
	for t in cleans:
		s = by_user[t.assigned_to_user]
		clean_by[t.name] = s
		r = row(s)
		r["rooms_cleaned"] += 1
		r["done_credits"] += t.credits or 0
		r[{"Checkout Clean": "checkout", "Stayover Clean": "stayover", "Deep Clean": "deep"}[t.task_type]] += 1
	for i in frappe.get_all("Housekeeping Task",
	                        filters={"property": property, "task_type": "Inspection",
	                                 "inspection_result": ("in", ("Passed", "Failed")),
	                                 "completed_on": _window(from_date, to_date)},
	                        fields=["clean_task", "inspection_result"], limit_page_length=0):
		s = clean_by.get(i.clean_task)
		if not s and i.clean_task:
			u = frappe.db.get_value("Housekeeping Task", i.clean_task, "assigned_to_user")
			s = by_user.get(u)
		if s:
			r = row(s)
			r["inspected"] += 1
			r["passed"] += i.inspection_result == "Passed"

	for t in frappe.get_all("HK Area Task",
	                        filters={"property": property, "work_date": ("between", (from_date, to_date)),
	                                 "staff": ("is", "set")},
	                        fields=["staff", "status", "standard_minutes", "actual_minutes"],
	                        limit_page_length=0):
		r = row(t.staff)
		if t.status == "Skipped":
			continue
		r["area_tasks"] += 1
		r["area_done"] += t.status == "Done"
		r["area_not_done"] += t.status == "Not done"
		if t.status == "Done":
			r["standard_minutes"] += t.standard_minutes or 0
			r["actual_minutes"] += t.actual_minutes or 0

	out = []
	totals = {k: 0 for k in ("rooms_cleaned", "done_credits", "planned_credits", "quota_credits",
	                         "area_tasks", "area_done", "standard_minutes", "actual_minutes",
	                         "inspected", "passed")}
	for r in rows.values():
		r["days"] = len(r["days"])
		for k in ("planned_credits", "quota_credits", "done_credits"):
			r[k] = round(r[k], 2)
		r["quota_pct"] = round(100 * r["done_credits"] / r["quota_credits"], 1) if r["quota_credits"] else None
		r["plan_pct"] = round(100 * r["done_credits"] / r["planned_credits"], 1) if r["planned_credits"] else None
		r["time_pct"] = round(100 * r["actual_minutes"] / r["standard_minutes"], 1) if r["standard_minutes"] else None
		r["pass_rate"] = round(100 * r["passed"] / r["inspected"], 1) if r["inspected"] else None
		for k in totals:
			totals[k] += r[k]
		out.append(r)
	out.sort(key=lambda r: (-(r["done_credits"] or 0), -(r["area_done"] or 0), r["full_name"] or ""))
	totals = {k: round(v, 2) for k, v in totals.items()}
	totals["quota_pct"] = round(100 * totals["done_credits"] / totals["quota_credits"], 1) \
		if totals["quota_credits"] else None
	totals["time_pct"] = round(100 * totals["actual_minutes"] / totals["standard_minutes"], 1) \
		if totals["standard_minutes"] else None
	totals["pass_rate"] = round(100 * totals["passed"] / totals["inspected"], 1) if totals["inspected"] else None
	return {"from_date": from_date, "to_date": to_date, "rows": out, "totals": totals}


# ---------------------------------------------------------------- coverage

@frappe.whitelist()
@require_perm("Housekeeping Task", "supervise")
def coverage(property: str, from_date: str | None = None, to_date: str | None = None) -> dict:
	"""Per day: sections covered and not, people on duty, changes to the
	plan, sheets printed and entered, cleans and area tasks done."""
	_assert_access(property)
	from_date, to_date = _range(property, from_date, to_date)
	sections = {k: s for k, s in _sections(property).items() if not s.disabled}
	days: dict[str, dict] = {}
	d = getdate(from_date)
	while d <= getdate(to_date):
		days[str(d)] = {"work_date": str(d), "sections": len(sections), "covered": set(), "staff": set(),
		                "changes": 0, "printed": 0, "entered": 0, "cleans_done": 0,
		                "area_tasks": 0, "area_done": 0}
		d = add_days(d, 1)
	for da in frappe.get_all("HK Daily Assignment",
	                         filters={"property": property, "work_date": ("between", (from_date, to_date))},
	                         fields=["work_date", "section", "staff", "source", "sheet_status"],
	                         limit_page_length=0):
		x = days[str(da.work_date)]
		if da.staff:
			x["staff"].add(da.staff)
			if da.section in sections:
				x["covered"].add(da.section)
		x["changes"] += da.source == "Daily change"
		x["printed"] += da.sheet_status in ("Printed", "Received", "Entered")
		x["entered"] += da.sheet_status == "Entered"
	for t in frappe.get_all("Housekeeping Task",
	                        filters={"property": property, "status": ("in", ("Done", "Verified")),
	                                 "task_type": ("in", ("Checkout Clean", "Stayover Clean", "Deep Clean")),
	                                 "completed_on": _window(from_date, to_date)},
	                        fields=["completed_on"], limit_page_length=0):
		days[str(getdate(t.completed_on))]["cleans_done"] += 1
	for t in frappe.get_all("HK Area Task",
	                        filters={"property": property, "work_date": ("between", (from_date, to_date)),
	                                 "status": ("!=", "Skipped")},
	                        fields=["work_date", "status"], limit_page_length=0):
		x = days[str(t.work_date)]
		x["area_tasks"] += 1
		x["area_done"] += t.status == "Done"
	out = []
	for x in days.values():
		uncovered = [sections[s] for s in sections if s not in x["covered"]]
		uncovered.sort(key=lambda s: (s.sort_order or 0, natural_key(s.section_code or "")))
		x["uncovered"] = [s.section_code for s in uncovered]
		x["covered"] = len(x["covered"])
		x["staff"] = len(x["staff"])
		x["coverage_pct"] = round(100 * x["covered"] / x["sections"], 1) if x["sections"] else None
		out.append(x)
	n = len(out) or 1
	totals = {
		"days": len(out),
		"coverage_pct": round(sum(x["coverage_pct"] or 0 for x in out) / n, 1) if sections else None,
		"avg_staff": round(sum(x["staff"] for x in out) / n, 1),
		"changes": sum(x["changes"] for x in out),
		"days_with_gaps": sum(1 for x in out if x["uncovered"]),
		"cleans_done": sum(x["cleans_done"] for x in out),
		"area_done": sum(x["area_done"] for x in out),
		"area_tasks": sum(x["area_tasks"] for x in out),
	}
	return {"from_date": from_date, "to_date": to_date, "days": out, "totals": totals}


# ---------------------------------------------------------------- deep cleaning

@frappe.whitelist()
@require_perm("Housekeeping Task", "supervise")
def deep_cleaning(property: str, from_date: str | None = None, to_date: str | None = None) -> dict:
	"""Every room's last deep clean and the days since (overdue past the
	cycle), and the deep-clean area tasks of the range."""
	_assert_access(property)
	from kamra.hk_tasks import _setting
	from_date, to_date = _range(property, from_date, to_date)
	every = int(_setting(property, "hk_deep_clean_days", DEEP_CLEAN_DAYS) or DEEP_CLEAN_DAYS)
	rooms = frappe.get_all("Room", filters={"property": property},
	                       fields=["name", "room_number", "room_type"], limit_page_length=0)
	codes = dict(frappe.get_all("Room Type", filters={"name": ("in", list({r.room_type for r in rooms}) or [""])},
	                            fields=["name", "room_type_code"], as_list=True))
	last = {}
	in_range = {}
	for t in frappe.get_all("Housekeeping Task",
	                        filters={"property": property, "task_type": "Deep Clean",
	                                 "status": ("in", ("Done", "Verified")),
	                                 "completed_on": ("<=", f"{to_date} 23:59:59")},
	                        fields=["room", "completed_on"], order_by="completed_on asc", limit_page_length=0):
		last[t.room] = str(getdate(t.completed_on))
		if str(getdate(t.completed_on)) >= from_date:
			in_range[t.room] = in_range.get(t.room, 0) + 1
	section_of = dict(frappe.get_all("HK Section Room", filters={"property": property},
	                                 fields=["room", "section"], as_list=True))
	sections = _sections(property)
	out = []
	for r in rooms:
		since = date_diff(to_date, last[r.name]) if r.name in last else None
		out.append({
			"room": r.name, "room_number": r.room_number, "room_type": codes.get(r.room_type) or r.room_type,
			"section_code": sections[section_of[r.name]].section_code
			if section_of.get(r.name) in sections else None,
			"last_deep_clean": last.get(r.name), "days_since": since,
			"done_in_range": in_range.get(r.name, 0),
			"overdue": since is None or since > every,
			"due_in": (every - since) if since is not None else None,
		})
	out.sort(key=lambda x: (not x["overdue"], -(x["days_since"] if x["days_since"] is not None else 10 ** 6),
	                        natural_key(x["room_number"] or "")))
	areas = frappe.get_all("HK Area Task",
	                       filters={"property": property, "deep_clean": 1,
	                                "work_date": ("between", (from_date, to_date))},
	                       fields=["work_date", "area_name", "task_name", "status", "standard_minutes",
	                               "actual_minutes", "condition"],
	                       order_by="work_date asc", limit_page_length=0)
	return {
		"from_date": from_date, "to_date": to_date, "cycle_days": every, "rooms": out, "area_tasks": areas,
		"totals": {
			"rooms": len(out), "overdue": sum(1 for x in out if x["overdue"]),
			"never": sum(1 for x in out if x["last_deep_clean"] is None),
			"done_in_range": sum(in_range.values()),
			"area_tasks": len(areas), "area_done": sum(1 for a in areas if a.status == "Done"),
			"area_not_done": sum(1 for a in areas if a.status == "Not done"),
		},
	}
