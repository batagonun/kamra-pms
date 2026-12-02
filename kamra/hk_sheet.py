"""The section sheet: the paper an attendant works from.

Printed in the morning for one day's assignment (a section, a person, a
shift) with every room's status as the front office and housekeeping see
it then. The attendant marks what she finds through the day and hands it
back in the evening; the supervisor enters it here:

- the housekeeping status of each room changes through the usual
  set_housekeeping_status, with its role rules and log
- occupancy is never written: what the attendant found is compared with
  the front office, and a difference opens a room status case (Skip,
  Sleeper, Sleep-out) when room status cases are on

Reprinting makes a new version; only the latest one can be entered.
The Housekeeper's Report puts all of a day's sheets side by side with the
front office.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import getdate, now_datetime

from kamra.authz import require_perm
from kamra.floors import natural_key
from kamra.hk_layout import _assert_access

OBSERVED = ("Occupied", "Occupied, bed not used", "Vacant")
EVENING = ("Clean", "Dirty", "Inspected", "Out of Order")


def room_code(hk_status: str | None, occupancy: str | None) -> str:
	"""VC / VD / OC / OD / OOO, the codes every housekeeper reads."""
	if hk_status == "Out of Order":
		return "OOO"
	return ("O" if occupancy == "Occupied" else "V") + ("D" if hk_status == "Dirty" else "C")


def discrepancy(fo_occupied: bool, observed: str | None) -> str | None:
	"""What the attendant found against what the front office says.
	Skip: the front office has a guest in, the room is empty and left.
	Sleep-out: a guest is in, the luggage is there, the bed was not used.
	Sleeper: the front office shows the room vacant, someone is in it."""
	if not observed:
		return None
	if fo_occupied and observed == "Vacant":
		return "Skip"
	if fo_occupied and observed == "Occupied, bed not used":
		return "Sleep-out"
	if not fo_occupied and observed in ("Occupied", "Occupied, bed not used"):
		return "Sleeper"
	return None


def _movement(property: str, rooms: list[str], day) -> dict:
	"""Room -> (movement, pax, vip, front-office occupied) for a day."""
	day = getdate(day)
	out: dict[str, dict] = {}
	if not rooms:
		return out
	res = frappe.get_all(
		"Reservation",
		filters={"property": property, "room": ("in", rooms),
		         "status": ("in", ["Checked In", "Confirmed"])},
		fields=["room", "status", "check_in_date", "check_out_date", "adults", "children",
		        "is_day_use", "guest"])
	vips = set()
	guests = {r.guest for r in res if r.guest}
	if guests:
		vips = set(frappe.get_all("Guest", filters={"name": ("in", list(guests)), "vip": 1}, pluck="name"))
	for r in res:
		cur = out.setdefault(r.room, {"movement": [], "pax": 0, "vip": 0, "occupied": False})
		pax = int(r.adults or 0) + int(r.children or 0)
		if r.status == "Checked In":
			cur["occupied"] = True
			cur["pax"] = max(cur["pax"], pax)
			if r.is_day_use:
				cur["movement"].append("DU")
			elif r.check_out_date and getdate(r.check_out_date) <= day:
				cur["movement"].append("DEP")
			else:
				cur["movement"].append("SO")
		elif r.check_in_date and getdate(r.check_in_date) == day:
			cur["movement"].append("ARR")
		if r.guest in vips:
			cur["vip"] = 1
	return out


# ---------------------------------------------------------------- printing

@frappe.whitelist(methods=["POST"])
@require_perm("HK Section Sheet", "create")
def issue_sheet(daily_assignment: str, key_issued: int = 0) -> dict:
	"""Print (or reprint) the sheet of a day's assignment. A reprint is a
	new version with the rooms as they are now; earlier ones are superseded."""
	da = frappe.get_doc("HK Daily Assignment", daily_assignment)
	_assert_access(da.property)
	if not da.section:
		frappe.throw(_("A section sheet is printed for a section, not a supervision group."))
	if frappe.db.get_value("HK Section", da.section, "section_type") != "Rooms":
		frappe.throw(_("Section sheets are for rooms sections. Areas sections get the area sheet."))
	rooms = frappe.get_all("HK Section Room", filters={"section": da.section}, pluck="room")
	if not rooms:
		frappe.throw(_("Section {0} has no rooms.").format(
			frappe.db.get_value("HK Section", da.section, "section_code")))
	info = {r.name: r for r in frappe.get_all(
		"Room", filters={"name": ("in", rooms)},
		fields=["name", "room_number", "room_type", "housekeeping_status", "occupancy_status"])}
	codes = dict(frappe.get_all("Room Type", filters={"name": ("in", list({r.room_type for r in info.values()}))},
	                            fields=["name", "room_type_code"], as_list=True))
	moves = _movement(da.property, rooms, da.work_date)
	lines = []
	from kamra.hk_tasks import rank
	order = sorted(rooms, key=lambda r: rank(moves.get(r, {}).get("movement"), moves.get(r, {}).get("vip"),
	                                         info[r].room_number))
	for room in order:  # arrivals and VIPs first, then departures (kamra.hk_tasks.rank)
		r, m = info[room], moves.get(room, {})
		lines.append({
			"room": room, "room_number": r.room_number, "room_type": codes.get(r.room_type) or r.room_type,
			"morning_code": room_code(r.housekeeping_status, r.occupancy_status),
			"fo_occupancy": "Occupied" if m.get("occupied") else "Vacant",
			"movement": " ".join(sorted(set(m.get("movement", [])))) or None,
			"pax": m.get("pax", 0), "vip": m.get("vip", 0),
		})
	previous = frappe.get_all("HK Section Sheet", filters={"daily_assignment": da.name},
	                          fields=["name", "version", "status"], order_by="version desc")
	if previous and previous[0].status == "Entered":
		frappe.throw(_("This sheet was already entered for the day."))
	for p in previous:
		if p.status != "Superseded":
			frappe.db.set_value("HK Section Sheet", p.name, "status", "Superseded")
	doc = frappe.get_doc({
		"doctype": "HK Section Sheet", "property": da.property, "daily_assignment": da.name,
		"work_date": da.work_date, "section": da.section, "shift": da.shift, "staff": da.staff,
		"version": (previous[0].version + 1) if previous else 1, "status": "Printed",
		"printed_by": frappe.session.user, "printed_on": now_datetime(),
		"key_issued": int(key_issued or 0), "lines": lines,
	}).insert(ignore_permissions=True)
	frappe.db.set_value("HK Daily Assignment", da.name, "sheet_status", "Printed")
	from kamra.hk_reports import keep_planned
	keep_planned(da.name)  # the morning workload, before cleans change the rooms
	return {"name": doc.name, "version": doc.version}


@frappe.whitelist(methods=["POST"])
@require_perm("HK Section Sheet", "create")
def issue_all(property: str, work_date: str) -> dict:
	"""Print every section of a day that has no sheet yet: the section sheet
	for rooms sections, the area sheet (kamra.hk_areas) for areas sections."""
	from kamra.hk_areas import issue_area_sheet
	_assert_access(property)
	types = dict(frappe.get_all("HK Section", filters={"property": property},
	                            fields=["name", "section_type"], as_list=True))
	made, areas, skipped = [], [], 0
	for da in frappe.get_all("HK Daily Assignment",
	                         filters={"property": property, "work_date": work_date,
	                                  "section": ("is", "set"), "sheet_status": "Not printed"},
	                         fields=["name", "section"]):
		try:
			if types.get(da.section) == "Areas":
				areas.append(issue_area_sheet(da.name)["name"])
			else:
				made.append(issue_sheet(da.name)["name"])
		except frappe.ValidationError:
			frappe.clear_last_message()
			skipped += 1
	return {"sheets": made, "area_sheets": areas, "skipped": skipped}


@frappe.whitelist()
@require_perm("HK Section Sheet", "read")
def get_sheet(sheet: str) -> dict:
	"""A sheet for printing and for evening entry."""
	doc = frappe.get_doc("HK Section Sheet", sheet)
	_assert_access(doc.property)
	doc.check_permission("read")
	sec = frappe.db.get_value("HK Section", doc.section,
	                          ["section_code", "section_name", "supervision_group"], as_dict=True) or {}
	group = frappe.db.get_value("HK Supervision Group", sec.get("supervision_group"),
	                            ["group_name", "supervisor"], as_dict=True) if sec.get("supervision_group") else None
	staff = frappe.db.get_value("HK Staff", doc.staff, ["full_name", "employee_code"], as_dict=True) if doc.staff else None
	latest = frappe.db.get_value("HK Section Sheet", {"daily_assignment": doc.daily_assignment},
	                             "name", order_by="version desc")
	from kamra.eta import qr_svg_data_uri
	return {
		**doc.as_dict(),
		"property_name": frappe.db.get_value("Property", doc.property, "property_name") or doc.property,
		"section_code": sec.get("section_code"), "section_name": sec.get("section_name"),
		"group_name": group.group_name if group else None,
		"supervisor_name": frappe.db.get_value("HK Staff", group.supervisor, "full_name") if group and group.supervisor else None,
		"staff_name": staff.full_name if staff else None,
		"employee_code": staff.employee_code if staff else None,
		"shift_name": frappe.db.get_value("HK Shift", doc.shift, "shift_name") if doc.shift else None,
		"is_latest": latest == doc.name,
		"qr": qr_svg_data_uri(f"{frappe.utils.get_url()}/kamra/hk-sheet/{doc.name}"),
	}


@frappe.whitelist()
@require_perm("HK Section Sheet", "read")
def sheets_for_day(property: str, work_date: str, only_printed: int = 0) -> list[dict]:
	"""Every current sheet of a day, for printing them in one go."""
	_assert_access(property)
	filters = {"property": property, "work_date": work_date, "status": ("!=", "Superseded")}
	if int(only_printed or 0):
		filters["status"] = "Printed"
	names = frappe.get_list("HK Section Sheet", filters=filters, pluck="name")
	out = [get_sheet(n) for n in names]
	out.sort(key=lambda s: natural_key(s.get("section_code") or ""))
	return out


@frappe.whitelist(methods=["POST"])
@require_perm("HK Section Sheet", "write")
def receive_sheet(sheet: str, key_returned: int = 0) -> dict:
	"""The paper is back at the housekeeping office."""
	doc = frappe.get_doc("HK Section Sheet", sheet)
	_assert_access(doc.property)
	if doc.status != "Printed":
		frappe.throw(_("Only a printed sheet can be received."))
	doc.update({"status": "Received", "received_by": frappe.session.user,
	            "received_on": now_datetime(), "key_returned": int(key_returned or 0)})
	doc.save(ignore_permissions=True)
	frappe.db.set_value("HK Daily Assignment", doc.daily_assignment, "sheet_status", "Received")
	return {"name": doc.name, "status": doc.status}


# ---------------------------------------------------------------- evening entry

@frappe.whitelist(methods=["POST"])
@require_perm("HK Section Sheet", "write")
def enter_sheet(sheet: str, lines, key_returned: int | None = None, remarks: str | None = None) -> dict:
	"""Enter the returned sheet: room statuses change, discrepancies open
	cases. `lines`: [{room, observed_occupancy, evening_status, dnd,
	service_refused, notes}]. Occupancy is never written."""
	from kamra.api import set_housekeeping_status
	doc = frappe.get_doc("HK Section Sheet", sheet)
	_assert_access(doc.property)
	if doc.status == "Superseded":
		frappe.throw(_("A newer version of this sheet was printed. Enter that one."))
	if doc.status == "Entered":
		frappe.throw(_("This sheet was already entered."))
	given = {r.get("room"): r for r in (frappe.parse_json(lines) if isinstance(lines, str) else lines or [])}
	occupied_now = _movement(doc.property, [l.room for l in doc.lines], doc.work_date)
	changed, cases, found = 0, [], []
	for line in doc.lines:
		g = given.get(line.room) or {}
		obs = g.get("observed_occupancy") or None
		eve = g.get("evening_status") or None
		if obs and obs not in OBSERVED:
			frappe.throw(_("Room {0}: unknown finding {1}.").format(line.room_number, obs))
		if eve and eve not in EVENING:
			frappe.throw(_("Room {0}: unknown status {1}.").format(line.room_number, eve))
		line.observed_occupancy = obs
		line.evening_status = eve
		line.dnd = int(g.get("dnd") or 0)
		line.service_refused = int(g.get("service_refused") or 0)
		line.notes = (g.get("notes") or "").strip()[:500] or None
		fo_occupied = occupied_now.get(line.room, {}).get("occupied", False)
		line.discrepancy = discrepancy(fo_occupied, obs)
		if eve and eve != frappe.db.get_value("Room", line.room, "housekeeping_status"):
			set_housekeeping_status(line.room, eve)
			changed += 1
		if line.discrepancy:
			found.append(line.room_number)
			case = _open_case(doc, line, fo_occupied)
			if case:
				cases.append(case)
	doc.update({"status": "Entered", "entered_by": frappe.session.user, "entered_on": now_datetime()})
	if key_returned is not None:
		doc.key_returned = int(key_returned or 0)
	if remarks is not None:
		doc.remarks = remarks
	doc.save(ignore_permissions=True)
	frappe.db.set_value("HK Daily Assignment", doc.daily_assignment, "sheet_status", "Entered")
	from kamra.hk_reports import keep_done
	keep_done(doc.daily_assignment)
	from kamra.savings import log_action
	log_action("hk_sheet_entered", "HK Section Sheet", doc.name, doc.property,
	           rationale=f"{changed} room statuses changed; discrepancies: {', '.join(found) or 'none'}")
	return {"name": doc.name, "statuses_changed": changed, "discrepancies": found, "cases": cases}


def _open_case(sheet, line, fo_occupied: bool) -> str | None:
	"""A room status case for a sheet discrepancy, when cases are on and the
	room has none open yet."""
	from kamra.housekeeping import _feature_on
	if not _feature_on(sheet.property, "hk_discrepancy_cases"):
		return None
	if frappe.db.exists("Room Discrepancy", {"room": line.room, "status": "Open"}):
		return None
	issue = {
		"Skip": "Section sheet: front office shows a guest in, the room was found empty",
		"Sleep-out": "Section sheet: guest in, the bed was not used overnight",
		"Sleeper": "Section sheet: front office shows the room vacant, someone is using it",
	}[line.discrepancy]
	res = frappe.db.get_value("Reservation", {"room": line.room, "status": "Checked In"}, "name")
	doc = frappe.get_doc({
		"doctype": "Room Discrepancy", "property": sheet.property, "room": line.room,
		"issue": issue, "code": line.discrepancy, "source": "Section sheet", "section_sheet": sheet.name,
		"front_office": "Occupied" if fo_occupied else "Vacant",
		"housekeeping": f"{line.observed_occupancy}, {line.evening_status or '-'}",
		"reservation": res, "status": "Open", "case_owner": frappe.session.user,
		"opened_by": frappe.session.user, "opened_on": now_datetime(),
		"note": line.notes,
	})
	doc.flags.kamra_case = True
	doc.insert(ignore_permissions=True)
	return doc.name


# ---------------------------------------------------------------- the day's report

@frappe.whitelist()
@require_perm("HK Section Sheet", "read")
def housekeeper_report(property: str, work_date: str) -> dict:
	"""The Housekeeper's Report: every room of the day's entered sheets
	against the front office, the discrepancies first, with the totals the
	night audit and the front office compare."""
	_assert_access(property)
	sheets = frappe.get_all("HK Section Sheet",
	                        filters={"property": property, "work_date": work_date,
	                                 "status": ("!=", "Superseded")},
	                        fields=["name", "section", "staff", "status", "version"])
	codes = dict(frappe.get_all("HK Section", filters={"property": property},
	                            fields=["name", "section_code"], as_list=True))
	staff = dict(frappe.get_all("HK Staff", filters={"property": property},
	                            fields=["name", "full_name"], as_list=True))
	rows = []
	totals = {k: 0 for k in ("VC", "VD", "OC", "OD", "OOO", "DND", "refused", "Skip", "Sleeper", "Sleep-out")}
	for s in sheets:
		for l in frappe.get_all("HK Sheet Line", filters={"parent": s.name, "parenttype": "HK Section Sheet"},
		                        fields=["room", "room_number", "morning_code", "fo_occupancy", "movement",
		                                "observed_occupancy", "evening_status", "dnd", "service_refused",
		                                "discrepancy", "notes"]):
			rows.append({**l, "section_code": codes.get(s.section), "staff_name": staff.get(s.staff),
			             "sheet": s.name, "sheet_status": s.status})
			if s.status != "Entered":
				continue
			occ = "Occupied" if l.observed_occupancy in ("Occupied", "Occupied, bed not used") else (
				"Vacant" if l.observed_occupancy == "Vacant" else l.fo_occupancy)
			code = room_code(l.evening_status, occ) if l.evening_status else None
			if code:
				totals[code] += 1
			totals["DND"] += int(l.dnd or 0)
			totals["refused"] += int(l.service_refused or 0)
			if l.discrepancy:
				totals[l.discrepancy] += 1
	rows.sort(key=lambda r: (not r["discrepancy"], natural_key(r["room_number"] or "")))
	return {
		"property": property, "work_date": work_date, "rows": rows, "totals": totals,
		"sheets": [{**s, "section_code": codes.get(s.section), "staff_name": staff.get(s.staff)} for s in sheets],
		"pending": [codes.get(s.section) for s in sheets if s.status != "Entered"],
	}


# ---------------------------------------------------------------- record scope

def sheet_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
	"""An attendant (Housekeeping only) lists only her own sheets."""
	from kamra.hk_assignment import _own_only
	user = user or frappe.session.user
	if not _own_only(user):
		return ""
	return ("`tabHK Section Sheet`.`staff` in (select name from `tabHK Staff` "
	        f"where `user` = {frappe.db.escape(user)})")


def sheet_has_permission(doc, ptype: str | None = None, user: str | None = None,
                         debug: bool = False) -> bool:
	from kamra.hk_assignment import _own_only
	user = user or frappe.session.user
	if not _own_only(user):
		return True
	return bool(doc.get("staff")) and frappe.db.get_value("HK Staff", doc.staff, "user") == user
