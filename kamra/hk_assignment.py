"""Housekeeping assignment: who works where, by plan and by day.

- An assignment plan (HK Assignment Plan) covers a week or a month. Each
  line puts one person on a section (or a supervisor on a supervision
  group) for a shift, on the days ticked, with a substitute for the days
  that person is off. Only an approved plan is used, and two approved
  plans of one property may not overlap.
- The daily assignment (HK Daily Assignment) is one row per section or
  group, date and shift. It is generated from the approved plan (the
  night before, or on demand) and the Executive Housekeeper changes it
  for the day with a reason. A daily change survives regeneration.

Nothing here changes tasks or room statuses: the section sheet and task
routing build on the daily assignment.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, getdate, now_datetime, today

from kamra.authz import require_perm
from kamra.floors import natural_key
from kamra.hk_layout import SUPERVISOR_MAX_LEVEL, _assert_access

# Python's weekday() (Monday = 0) to the plan line's day fields
DAY_FIELDS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
PERIOD_DAYS = {"Weekly": 7, "Monthly": 31}


def line_key(row) -> tuple:
	"""What a plan line or daily row covers: (section or group, shift)."""
	return (row.get("section") or "", row.get("supervision_group") or "", row.get("shift") or "")


def _label(row) -> str:
	return row.get("section") or row.get("supervision_group") or "?"


# ---------------------------------------------------------------- validation

def validate_plan(doc) -> None:
	"""HK Assignment Plan.validate."""
	if not doc.from_date or not doc.to_date:
		frappe.throw(_("Give the plan's first and last day."))
	span = date_diff(doc.to_date, doc.from_date) + 1
	if span < 1:
		frappe.throw(_("The plan ends before it starts."))
	limit = PERIOD_DAYS.get(doc.period_type or "Weekly", 31)
	if span > limit:
		frappe.throw(_("A {0} plan covers at most {1} days.").format(_(doc.period_type).lower(), limit))

	seen_keys, seen_staff = {}, {}
	for row in doc.lines or []:
		if bool(row.section) == bool(row.supervision_group):
			frappe.throw(_("Row {0}: choose a section or a supervision group, not both.").format(row.idx))
		for field, dt in (("section", "HK Section"), ("supervision_group", "HK Supervision Group"),
		                  ("staff", "HK Staff"), ("substitute", "HK Staff"), ("shift", "HK Shift")):
			value = row.get(field)
			if value and frappe.db.get_value(dt, value, "property") != doc.property:
				frappe.throw(_("Row {0}: {1} {2} belongs to another property.").format(row.idx, _(dt), value))
		if row.staff and row.substitute and row.staff == row.substitute:
			frappe.throw(_("Row {0}: the substitute must be someone else.").format(row.idx))
		if row.supervision_group:
			for who in (row.staff, row.substitute):
				if who and (_grade_level(who) or 99) > SUPERVISOR_MAX_LEVEL:
					frappe.throw(_("Row {0}: {1} does not hold a supervisor grade.").format(
						row.idx, frappe.db.get_value("HK Staff", who, "full_name")))
		key = line_key(row)
		if key in seen_keys:
			frappe.throw(_("Rows {0} and {1} cover the same {2} and shift.").format(
				seen_keys[key], row.idx, _label(row)))
		seen_keys[key] = row.idx
		if row.staff:
			skey = (row.staff, row.shift or "")
			if skey in seen_staff:
				frappe.throw(_("Rows {0} and {1} put the same person on the same shift.").format(
					seen_staff[skey], row.idx))
			seen_staff[skey] = row.idx

	if doc.status == "Approved":
		clash = frappe.db.sql(
			"""select name, plan_name from `tabHK Assignment Plan`
			where property=%s and status='Approved' and name!=%s
			and from_date<=%s and to_date>=%s limit 1""",
			(doc.property, doc.name or "", doc.to_date, doc.from_date), as_dict=True)
		if clash:
			frappe.throw(_("Approved plan {0} already covers some of these days.").format(clash[0].plan_name))


def validate_daily(doc) -> None:
	"""HK Daily Assignment.validate."""
	if bool(doc.section) == bool(doc.supervision_group):
		frappe.throw(_("Choose a section or a supervision group."))
	for field, dt in (("section", "HK Section"), ("supervision_group", "HK Supervision Group"),
	                  ("staff", "HK Staff"), ("shift", "HK Shift")):
		value = doc.get(field)
		if value and frappe.db.get_value(dt, value, "property") != doc.property:
			frappe.throw(_("{0} {1} belongs to another property.").format(_(dt), value))
	filters = {"property": doc.property, "work_date": doc.work_date, "shift": doc.shift or "",
	           "section": doc.section or "", "supervision_group": doc.supervision_group or "",
	           "name": ("!=", doc.name or "")}
	if frappe.db.get_value("HK Daily Assignment", _null_filters(filters)):
		frappe.throw(_("{0} already has an assignment for this day and shift.").format(_label(doc)))
	if doc.source == "Daily change" and not (doc.reason or "").strip():
		frappe.throw(_("Give a reason for the daily change."))


def _null_filters(f: dict) -> dict:
	"""An empty Link is NULL in the database: match it as 'is not set'."""
	return {k: (("is", "not set") if v == "" else v) for k, v in f.items()}


def _grade_level(staff: str) -> int | None:
	grade = frappe.db.get_value("HK Staff", staff, "grade")
	return frappe.db.get_value("HK Grade", grade, "level") if grade else None


# ---------------------------------------------------------------- availability

def _staff_rows(property: str) -> dict:
	rows = frappe.get_all("HK Staff", filters={"property": property},
	                      fields=["name", "full_name", "grade", "active", "day_off", "start_date",
	                              "end_date", "usual_shift", "user"])
	return {r.name: r for r in rows}


def available(staff, day) -> bool:
	"""Whether a staff row can work on `day`: active, employed then, not their day off."""
	if not staff or not staff.active:
		return False
	day = getdate(day)
	if staff.start_date and getdate(staff.start_date) > day:
		return False
	if staff.end_date and getdate(staff.end_date) < day:
		return False
	return staff.day_off != DAY_NAMES[day.weekday()]


def works_on(line, day) -> bool:
	"""Whether the line's own person is scheduled on `day` (the day is ticked)."""
	return bool(int(line.get(DAY_FIELDS[getdate(day).weekday()]) or 0))


def pick(line, day, staff_rows: dict) -> str | None:
	"""Who covers a plan line on `day`: its person when scheduled and free,
	else the substitute when free, else nobody (a gap on the board)."""
	own = staff_rows.get(line.staff) if line.staff else None
	if own and works_on(line, day) and available(own, day):
		return line.staff
	sub = staff_rows.get(line.substitute) if line.substitute else None
	if sub and available(sub, day):
		return line.substitute
	return None


# ---------------------------------------------------------------- plans

@frappe.whitelist(methods=["POST"])
@require_perm("HK Assignment Plan", "write")
def save_plan(property: str, plan_name: str, from_date: str, to_date: str, lines,
              period_type: str = "Weekly", name: str | None = None, notes: str | None = None) -> dict:
	"""Create or replace a plan with its lines in one call."""
	_assert_access(property)
	lines = frappe.parse_json(lines) if isinstance(lines, str) else (lines or [])
	if name:
		doc = frappe.get_doc("HK Assignment Plan", name)
		if doc.property != property:
			frappe.throw(_("That plan belongs to another property."))
		if doc.status == "Ended":
			frappe.throw(_("An ended plan cannot be changed."))
	else:
		doc = frappe.new_doc("HK Assignment Plan")
		doc.property = property
	doc.update({"plan_name": plan_name, "period_type": period_type, "from_date": from_date,
	            "to_date": to_date, "notes": notes})
	doc.set("lines", [])
	keep = ("section", "supervision_group", "staff", "shift", "substitute") + DAY_FIELDS
	for row in lines:
		if not (row.get("section") or row.get("supervision_group")):
			continue
		if not (row.get("staff") or row.get("substitute")):
			continue  # an empty line is no line
		doc.append("lines", {k: row.get(k) for k in keep if k in row})
	doc.save()
	return {"name": doc.name, "status": doc.status, "lines": len(doc.lines)}


@frappe.whitelist(methods=["POST"])
@require_perm("HK Assignment Plan", "write")
def approve_plan(plan: str) -> dict:
	doc = frappe.get_doc("HK Assignment Plan", plan)
	_assert_access(doc.property)
	if doc.status != "Draft":
		frappe.throw(_("Only a draft plan can be approved."))
	if not doc.lines:
		frappe.throw(_("The plan has no lines."))
	doc.status = "Approved"
	doc.approved_by = frappe.session.user
	doc.approved_on = now_datetime()
	doc.save()
	return {"name": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("HK Assignment Plan", "write")
def end_plan(plan: str) -> dict:
	"""Stop using an approved plan. Days already generated stay as they are."""
	doc = frappe.get_doc("HK Assignment Plan", plan)
	_assert_access(doc.property)
	doc.status = "Ended"
	doc.save()
	return {"name": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("HK Assignment Plan", "create")
def copy_plan(plan: str, from_date: str) -> dict:
	"""A new draft with the same lines, starting on `from_date`, as long as the original."""
	src = frappe.get_doc("HK Assignment Plan", plan)
	_assert_access(src.property)
	span = date_diff(src.to_date, src.from_date)
	doc = frappe.copy_doc(src)
	doc.update({"from_date": from_date, "to_date": add_days(from_date, span), "status": "Draft",
	            "approved_by": None, "approved_on": None,
	            "plan_name": _("{0} (copy)").format(src.plan_name)})
	doc.insert()
	return {"name": doc.name}


@frappe.whitelist()
@require_perm("HK Assignment Plan", "read")
def get_plan_editor(property: str, plan: str | None = None) -> dict:
	"""Everything the plan screen needs: the plans, one plan's lines laid
	over every section and group (empty rows for the ones it lacks),
	staff and shifts."""
	_assert_access(property)
	plans = frappe.get_all("HK Assignment Plan", filters={"property": property},
	                       fields=["name", "plan_name", "period_type", "from_date", "to_date", "status"],
	                       order_by="from_date desc", limit=60)
	sections = frappe.get_all("HK Section", filters={"property": property, "disabled": 0},
	                          fields=["name", "section_code", "section_name", "section_type",
	                                  "supervision_group", "default_shift", "sort_order"])
	sections.sort(key=lambda s: (s.section_type != "Rooms", s.sort_order or 0, natural_key(s.section_code)))
	groups = frappe.get_all("HK Supervision Group", filters={"property": property, "disabled": 0},
	                        fields=["name", "group_name", "group_type", "supervisor"],
	                        order_by="sort_order asc, group_name asc")
	staff = frappe.get_all("HK Staff", filters={"property": property, "active": 1},
	                       fields=["name", "full_name", "grade", "day_off", "usual_shift"],
	                       order_by="full_name asc")
	levels = dict(frappe.get_all("HK Grade", filters={"property": property},
	                             fields=["name", "level"], as_list=True))
	grade_names = dict(frappe.get_all("HK Grade", filters={"property": property},
	                                  fields=["name", "grade_name"], as_list=True))
	for s in staff:
		s["level"] = levels.get(s.grade)
		s["grade_name"] = grade_names.get(s.grade)
	shifts = frappe.get_all("HK Shift", filters={"property": property, "disabled": 0},
	                        fields=["name", "shift_name", "start_time", "end_time"],
	                        order_by="sort_order asc")
	doc = None
	if plan:
		d = frappe.get_doc("HK Assignment Plan", plan)
		if d.property != property:
			frappe.throw(_("That plan belongs to another property."))
		doc = d.as_dict()
	return {"plans": plans, "plan": doc, "sections": sections, "groups": groups,
	        "staff": staff, "shifts": shifts, "day_fields": DAY_FIELDS}


# ---------------------------------------------------------------- daily

def _existing(property: str, day: str) -> dict:
	rows = frappe.get_all("HK Daily Assignment", filters={"property": property, "work_date": day},
	                      fields=["name", "section", "supervision_group", "shift", "staff", "source",
	                              "plan", "planned_staff"])
	return {line_key(r): r for r in rows}


def generate_for(property: str, day) -> dict:
	"""Fill a day's assignment from the approved plan covering it. Rows the
	Executive Housekeeper changed for the day are kept; plan rows follow
	the plan."""
	day = str(getdate(day))
	out = {"created": 0, "updated": 0, "kept": 0, "gaps": 0, "plan": None}
	plan = frappe.db.get_value(
		"HK Assignment Plan",
		{"property": property, "status": "Approved", "from_date": ("<=", day), "to_date": (">=", day)},
		"name")
	if not plan:
		return out
	out["plan"] = plan
	doc = frappe.get_doc("HK Assignment Plan", plan)
	staff_rows = _staff_rows(property)
	have = _existing(property, day)
	for line in doc.lines:
		who = pick(line, day, staff_rows)
		if not who:
			out["gaps"] += 1
		row = have.get(line_key(line))
		if row and row.source == "Daily change":
			out["kept"] += 1
			continue
		values = {"staff": who, "plan": plan, "planned_staff": line.staff, "source": "Plan"}
		if row:
			if (row.staff, row.plan, row.planned_staff) != (who, plan, line.staff):
				frappe.db.set_value("HK Daily Assignment", row.name, values)
				out["updated"] += 1
			continue
		frappe.get_doc({"doctype": "HK Daily Assignment", "property": property, "work_date": day,
		                "shift": line.shift, "section": line.section,
		                "supervision_group": line.supervision_group, **values}).insert(ignore_permissions=True)
		out["created"] += 1
	return out


@frappe.whitelist(methods=["POST"])
@require_perm("HK Daily Assignment", "write")
def generate_daily(property: str, work_date: str | None = None) -> dict:
	_assert_access(property)
	return generate_for(property, work_date or _business_date(property))


@frappe.whitelist(methods=["POST"])
@require_perm("HK Daily Assignment", "write")
def set_assignment(property: str, work_date: str, staff: str | None = None, reason: str | None = None,
                   section: str | None = None, supervision_group: str | None = None,
                   shift: str | None = None) -> dict:
	"""Change who works a section (or group) on one day, with a reason.
	Someone already on another section in the same shift is taken off it
	(that section shows as a gap until it is filled)."""
	_assert_access(property)
	if not (reason or "").strip():
		frappe.throw(_("Give a reason for the daily change."))
	if staff:
		srow = frappe.db.get_value("HK Staff", staff, ["property", "active"], as_dict=True)
		if not srow or srow.property != property:
			frappe.throw(_("{0} {1} belongs to another property.").format(_("HK Staff"), staff))
		if not srow.active:
			frappe.throw(_("{0} is not active.").format(frappe.db.get_value("HK Staff", staff, "full_name")))
	key = {"property": property, "work_date": work_date, "shift": shift or "",
	       "section": section or "", "supervision_group": supervision_group or ""}
	name = frappe.db.get_value("HK Daily Assignment", _null_filters(key))
	freed = None
	if staff:
		other = frappe.db.get_value(
			"HK Daily Assignment",
			_null_filters({"property": property, "work_date": work_date, "shift": shift or "",
			               "staff": staff, "name": ("!=", name or "")}),
			["name", "section", "supervision_group"], as_dict=True)
		if other:
			od = frappe.get_doc("HK Daily Assignment", other.name)
			od.update({"staff": None, "source": "Daily change", "reason": reason,
			           "changed_by": frappe.session.user, "changed_on": now_datetime()})
			od.save()
			freed = (frappe.db.get_value("HK Section", other.section, "section_code") if other.section
			         else frappe.db.get_value("HK Supervision Group", other.supervision_group, "group_name"))
	doc = frappe.get_doc("HK Daily Assignment", name) if name else frappe.get_doc({
		"doctype": "HK Daily Assignment", "property": property, "work_date": work_date,
		"shift": shift, "section": section, "supervision_group": supervision_group,
		**_plan_line_for(property, work_date, section, supervision_group, shift)})
	doc.update({"staff": staff or None, "source": "Daily change", "reason": reason,
	            "changed_by": frappe.session.user, "changed_on": now_datetime()})
	doc.save()
	return {"name": doc.name, "freed": freed}


def _plan_line_for(property, day, section, group, shift) -> dict:
	"""The approved plan's line for a section or group on a day, as the
	plan and planned_staff of a daily row made by hand."""
	plan = frappe.db.get_value(
		"HK Assignment Plan",
		{"property": property, "status": "Approved", "from_date": ("<=", day), "to_date": (">=", day)},
		"name")
	if not plan:
		return {}
	staff = frappe.db.get_value("HK Plan Line", _null_filters({
		"parent": plan, "parenttype": "HK Assignment Plan", "section": section or "",
		"supervision_group": group or "", "shift": shift or ""}), "staff")
	return {"plan": plan, "planned_staff": staff}


@frappe.whitelist(methods=["POST"])
@require_perm("HK Daily Assignment", "write")
def reset_to_plan(name: str) -> dict:
	"""Undo a daily change: the row follows the plan again."""
	doc = frappe.get_doc("HK Daily Assignment", name)
	_assert_access(doc.property)
	doc.update({"source": "Plan", "reason": None, "changed_by": None, "changed_on": None})
	doc.save()
	generate_for(doc.property, doc.work_date)
	return {"name": doc.name, "staff": frappe.db.get_value("HK Daily Assignment", name, "staff")}


@frappe.whitelist()
@require_perm("HK Daily Assignment", "read")
def get_daily_board(property: str, work_date: str | None = None) -> dict:
	"""One day's assignment for the Executive Housekeeper: every section and
	group with who works it, where the day differs from the plan, the gaps,
	and the staff who are off or free."""
	_assert_access(property)
	day = str(getdate(work_date or _business_date(property)))
	staff_rows = _staff_rows(property)
	grade_names = dict(frappe.get_all("HK Grade", filters={"property": property},
	                                  fields=["name", "grade_name"], as_list=True))
	sections = {s.name: s for s in frappe.get_all(
		"HK Section", filters={"property": property},
		fields=["name", "section_code", "section_name", "section_type", "supervision_group",
		        "sort_order", "disabled"])}
	room_counts = dict(frappe.db.sql(
		"""select section, count(*) from `tabHK Section Room` where property=%s group by section""",
		property))
	area_counts = dict(frappe.db.sql(
		"""select section, count(*) from `tabHK Area` where property=%s and ifnull(section,'')!=''
		group by section""", property))
	groups = {g.name: g for g in frappe.get_all(
		"HK Supervision Group", filters={"property": property},
		fields=["name", "group_name", "group_type", "supervisor", "sort_order"])}
	shifts = frappe.get_all("HK Shift", filters={"property": property},
	                        fields=["name", "shift_name", "start_time", "end_time", "sort_order"],
	                        order_by="sort_order asc")

	def person(name):
		s = staff_rows.get(name) if name else None
		return {"name": s.name, "full_name": s.full_name, "grade_name": grade_names.get(s.grade)} if s else None

	sheets = {}
	for sh in frappe.get_all("HK Section Sheet", filters={"property": property, "work_date": day,
	                                                      "status": ("!=", "Superseded")},
	                         fields=["name", "daily_assignment", "version"]):
		sheets[sh.daily_assignment] = sh
	for sh in frappe.get_all("HK Area Sheet", filters={"property": property, "work_date": day,
	                                                   "status": ("!=", "Superseded")},
	                         fields=["name", "daily_assignment", "version"]):
		sheets[sh.daily_assignment] = sh
	rows = []
	on_duty = set()
	for r in frappe.get_all("HK Daily Assignment", filters={"property": property, "work_date": day},
	                        fields=["name", "section", "supervision_group", "shift", "staff", "source",
	                                "planned_staff", "reason", "changed_by", "changed_on", "plan",
	                                "planned_credits", "done_credits", "sheet_status"]):
		sec = sections.get(r.section)
		grp = groups.get(r.supervision_group or (sec.supervision_group if sec else None))
		if r.staff:
			on_duty.add(r.staff)
		rows.append({
			**r,
			"kind": "group" if r.supervision_group else "section",
			"section_code": sec.section_code if sec else None,
			"section_name": sec.section_name if sec else None,
			"section_type": sec.section_type if sec else None,
			"rooms": room_counts.get(r.section, 0),
			"areas": area_counts.get(r.section, 0),
			"group": grp.name if grp else None,
			"group_name": grp.group_name if grp else None,
			"sheet": sheets[r.name].name if r.name in sheets else None,
			"sheet_version": sheets[r.name].version if r.name in sheets else None,
			"person": person(r.staff),
			"planned_person": person(r.planned_staff),
			"sort": (0 if r.supervision_group else 1, (grp.sort_order or 0) if grp else 999,
			         (sec.sort_order or 0) if sec else 0, natural_key(sec.section_code if sec else "")),
		})
	rows.sort(key=lambda x: (x["shift"] or "", x["sort"]))
	from kamra.hk_tasks import section_credits
	total_credits = 0.0
	for x in rows:
		x.pop("sort")
		# workload: credits of the section's rooms today against the quota
		if x["kind"] == "section" and x["section_type"] == "Rooms":
			c = section_credits(property, x["section"], day, x["staff"])
			x["planned_credits"], x["done_credits"], x["quota"] = c["planned"], c["done"], c["quota"]
			x["over_quota"] = bool(c["quota"] and c["planned"] > c["quota"])
			total_credits += c["planned"]
		elif x["kind"] == "section" and x["section_type"] == "Areas":
			# areas: standard minutes of the day's area tasks (kamra.hk_areas)
			from kamra.hk_areas import section_minutes
			m = section_minutes(property, x["section"], day)
			x["planned_minutes"], x["done_minutes"] = m["planned"], m["done"]
	covered = {r["section"] for r in rows if r["section"]}
	uncovered = [{"name": s.name, "section_code": s.section_code, "section_name": s.section_name,
	              "section_type": s.section_type, "rooms": room_counts.get(s.name, 0)}
	             for s in sorted(sections.values(), key=lambda s: (s.sort_order or 0, natural_key(s.section_code)))
	             if not s.disabled and s.name not in covered]
	off, free = [], []
	for s in sorted(staff_rows.values(), key=lambda s: s.full_name or ""):
		if not s.active or s.name in on_duty:
			continue
		entry = {"name": s.name, "full_name": s.full_name, "grade_name": grade_names.get(s.grade),
		         "day_off": s.day_off}
		(free if available(s, day) else off).append(entry)
	plan = frappe.db.get_value(
		"HK Assignment Plan",
		{"property": property, "status": "Approved", "from_date": ("<=", day), "to_date": (">=", day)},
		["name", "plan_name"], as_dict=True)
	return {
		"property": property, "work_date": day, "weekday": DAY_NAMES[getdate(day).weekday()],
		"plan": plan, "rows": rows, "uncovered_sections": uncovered,
		"off": off, "free": free, "shifts": shifts,
		"credits": {"planned": round(total_credits, 2),
		            "default_quota": _default_quota(property),
		            "staff_needed": _staff_needed(total_credits, _default_quota(property)),
		            "over_quota": sum(1 for r in rows if r.get("over_quota"))},
		"counts": {"rows": len(rows), "gaps": sum(1 for r in rows if not r["staff"]),
		           "changes": sum(1 for r in rows if r["source"] == "Daily change"),
		           "on_duty": len(on_duty), "off": len(off), "free": len(free)},
	}


def _default_quota(property: str) -> float:
	"""The room attendant grade's quota (15 credits unless changed)."""
	q = frappe.db.get_value("HK Grade", {"property": property, "grade_code": "RA"}, "credit_quota") \
		or frappe.db.get_value("HK Grade", {"property": property, "works_in": "Rooms", "level": 5}, "credit_quota")
	return float(q or 15)


def _staff_needed(credits: float, quota: float) -> int:
	import math
	return int(math.ceil(credits / quota)) if quota and credits else 0


def _business_date(property: str) -> str:
	try:
		from kamra.business_date import get_business_date
		return str(get_business_date(property))
	except Exception:
		return today()


def generate_tomorrow_all() -> None:
	"""Scheduler, evening: tomorrow's assignment for every property with an
	approved plan covering it, so the board and the section sheets are
	ready in the morning."""
	for prop in frappe.get_all("HK Assignment Plan", filters={"status": "Approved"},
	                           pluck="property", distinct=True):
		day = add_days(_business_date(prop), 1)
		try:
			generate_for(prop, day)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job commits each property's work; reviewed as intentional
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Housekeeping assignment {prop} {day}")


# ---------------------------------------------------------------- record scope

_SEE_ALL = {"Administrator", "System Manager", "Hotel Admin", "Executive Housekeeper",
            "Housekeeping Supervisor", "Front Desk", "Night Auditor", "Kamra Agent"}


def _own_only(user: str) -> bool:
	"""An attendant (Housekeeping only) sees their own daily rows."""
	if user == "Administrator":
		return False
	roles = set(frappe.get_roles(user))
	return "Housekeeping" in roles and not roles & _SEE_ALL


def daily_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
	user = user or frappe.session.user
	if not _own_only(user):
		return ""
	return ("`tabHK Daily Assignment`.`staff` in (select name from `tabHK Staff` "
	        f"where `user` = {frappe.db.escape(user)})")


def daily_has_permission(doc, ptype: str | None = None, user: str | None = None,
                         debug: bool = False) -> bool:
	user = user or frappe.session.user
	if not _own_only(user):
		return True
	return bool(doc.get("staff")) and frappe.db.get_value("HK Staff", doc.staff, "user") == user
