"""Housekeeping layout: the property's map for the housekeeping department.

The Executive Housekeeper builds it once in Settings:

- floors (the existing Floor master, optionally grouped by HK Building)
- sections: a day's work for one person. A rooms section holds rooms
  (HK Section Room, one row per room, so a room sits in one section only);
  an areas section holds HK Areas (lobby, restrooms, outlets, venues, ...)
- supervision groups: sections under one supervisor
- staff (HK Staff) with grades (HK Grade) and shifts (HK Shift). Staff need
  not have a login; the printed section sheet covers them.

Nothing here changes how tasks or room statuses behave. Daily assignment
builds on top of this map.
"""

from __future__ import annotations

import re
import string

import frappe
from frappe import _

from kamra.authz import require_perm
from kamra.floors import floors_for, natural_key

# grades at this level or above (lower number) may lead a supervision group
SUPERVISOR_MAX_LEVEL = 3

# (code, name, level, works in, Kamra role, credits, rooms)
DEFAULT_GRADES = (
	("EHK", "Executive Housekeeper", 1, "Management", "Executive Housekeeper", 0, 0),
	("AEHK", "Assistant Executive Housekeeper", 2, "Management", "Executive Housekeeper", 0, 0),
	("FS", "Floor Supervisor", 3, "Rooms", "Housekeeping Supervisor", 0, 0),
	("PAS", "Public Area Supervisor", 3, "Areas", "Housekeeping Supervisor", 0, 0),
	("NS", "Evening/Night Supervisor", 3, "Rooms and areas", "Housekeeping Supervisor", 0, 0),
	("LR", "Linen and Uniform Room", 4, "Areas", "Housekeeping", 0, 0),
	("RA", "Room Attendant", 5, "Rooms", "Housekeeping", 15, 0),
	("HM", "Houseman", 5, "Rooms and areas", "Housekeeping", 0, 0),
	("PA", "Public Area Attendant", 5, "Areas", "Housekeeping", 0, 0),
	("TD", "Turndown Attendant", 5, "Rooms", "Housekeeping", 0, 40),
)

DEFAULT_SHIFTS = (
	("Morning", "07:00:00", "15:00:00", 10),
	("Evening", "15:00:00", "23:00:00", 20),
	("Night", "23:00:00", "07:00:00", 30),
)

AREA_CATEGORIES = ("Front of house", "Public restrooms", "F&B outlet", "Banquet and meetings",
                   "Recreation", "Back of house", "Exterior", "Housekeeping stores")


def same_property(doc, *links):
	"""Every (field, doctype) link on doc must point at a record of doc's
	property. Used by the layout doctypes' validate."""
	for field, dt in links:
		value = doc.get(field)
		if not value:
			continue
		prop = frappe.db.get_value(dt, value, "property")
		if prop is None:
			frappe.throw(_("{0} {1} does not exist.").format(_(dt), value))
		if prop != doc.property:
			frappe.throw(_("{0} {1} belongs to another property.").format(_(dt), value))


def _assert_access(property: str):
	from kamra.authz import assert_property_access
	if not property or not frappe.db.exists("Property", property):
		frappe.throw(_("Choose a property."))
	assert_property_access(property)


# ---------------------------------------------------------------- defaults

@frappe.whitelist(methods=["POST"])
@require_perm("HK Grade", "create")
def ensure_defaults(property: str) -> dict:
	"""Create the standard grades and shifts a property doesn't have yet.
	Safe to run again; an existing code or shift name is left as it is."""
	_assert_access(property)
	made = {"grades": 0, "shifts": 0}
	for code, name, level, works, role, credits, rooms in DEFAULT_GRADES:
		if frappe.db.exists("HK Grade", {"property": property, "grade_code": code}):
			continue
		frappe.get_doc({"doctype": "HK Grade", "property": property, "grade_code": code,
		                "grade_name": _(name), "level": level, "works_in": works,
		                "login_role": role, "credit_quota": credits,
		                "room_quota": rooms}).insert()
		made["grades"] += 1
	for name, start, end, order in DEFAULT_SHIFTS:
		# keyed on the start time: the name is in the user's language
		if frappe.db.exists("HK Shift", {"property": property, "start_time": start}):
			continue
		frappe.get_doc({"doctype": "HK Shift", "property": property, "shift_name": _(name),
		                "start_time": start, "end_time": end, "sort_order": order}).insert()
		made["shifts"] += 1
	return made


# ---------------------------------------------------------------- the map

def _section_sort(s):
	return (s.sort_order or 0, natural_key(s.section_code))


@frappe.whitelist()
@require_perm("HK Section", "read")
def get_layout(property: str) -> dict:
	"""The whole housekeeping map of a property, for the layout and daily
	boards: floors with their rooms sections, areas sections, groups,
	the rooms no section holds yet, and counts."""
	_assert_access(property)
	floors = floors_for(property)
	floor_names = {f["name"] for f in floors}

	rooms = frappe.get_all(
		"Room", filters={"property": property},
		fields=["name", "room_number", "room_type", "floor", "housekeeping_status",
		        "occupancy_status"])
	rooms.sort(key=lambda r: natural_key(r.room_number))
	membership = dict(frappe.get_all("HK Section Room", filters={"property": property},
	                                 fields=["room", "section"], as_list=True))

	groups = frappe.get_all(
		"HK Supervision Group", filters={"property": property},
		fields=["name", "group_name", "group_type", "supervisor", "sort_order", "disabled"],
		order_by="sort_order asc, group_name asc")
	staff_names = dict(frappe.get_all("HK Staff", filters={"property": property},
	                                  fields=["name", "full_name"], as_list=True))
	for g in groups:
		g["supervisor_name"] = staff_names.get(g.supervisor)

	sections = frappe.get_all(
		"HK Section", filters={"property": property},
		fields=["name", "section_code", "section_name", "section_type", "building", "floor",
		        "supervision_group", "default_shift", "sort_order", "disabled"])
	sections.sort(key=_section_sort)
	by_name = {s.name: s for s in sections}
	floor_of = dict(frappe.get_all("Floor", filters={"property": property},
	                               fields=["name", "floor_name"], as_list=True))
	for s in sections:
		s["floor_name"] = floor_of.get(s.floor)
		s["rooms"] = []
		s["areas"] = []

	unassigned = []
	for r in rooms:
		sec = by_name.get(membership.get(r.name))
		row = {"name": r.name, "room_number": r.room_number, "room_type": r.room_type,
		       "floor": r.floor, "housekeeping_status": r.housekeeping_status,
		       "occupancy_status": r.occupancy_status}
		if sec:
			sec["rooms"].append(row)
		else:
			unassigned.append(row)

	areas = frappe.get_all(
		"HK Area", filters={"property": property},
		fields=["name", "area_name", "area_category", "floor", "section", "area_sqm",
		        "linked_doctype", "linked_name", "standard_minutes", "disabled", "sort_order"],
		order_by="sort_order asc, area_name asc")
	for a in areas:
		a["floor_name"] = floor_of.get(a.floor)
		if a.section in by_name:
			by_name[a.section]["areas"].append(a)

	for s in sections:
		s["floors"] = sorted({r["floor"] for r in s["rooms"] if r["floor"]},
		                     key=lambda f: natural_key(f))

	# rooms with a floor name the Floor master lacks still show, under that name
	extra = sorted({r.floor for r in rooms if r.floor and r.floor not in floor_names},
	               key=natural_key)
	return {
		"property": property,
		"floors": floors + [{"name": f, "sort_order": 99999} for f in extra],
		"buildings": frappe.get_all("HK Building", filters={"property": property},
		                            fields=["name", "building_name", "sort_order", "disabled"],
		                            order_by="sort_order asc, building_name asc"),
		"sections": sections,
		"groups": groups,
		"areas": areas,
		"unassigned_rooms": unassigned,
		"counts": {
			"rooms": len(rooms), "unassigned": len(unassigned),
			"sections": len(sections), "areas": len(areas), "groups": len(groups),
			"staff": frappe.db.count("HK Staff", {"property": property, "active": 1}),
			"grades": frappe.db.count("HK Grade", {"property": property}),
			"shifts": frappe.db.count("HK Shift", {"property": property}),
		},
	}


# ---------------------------------------------------------------- building it

def _next_codes(property: str, floor_name: str, n: int) -> list[str]:
	"""n free section codes for a floor: 3-A, 3-B, ... (then 3-AA ...)."""
	taken = set(frappe.get_all("HK Section", filters={"property": property}, pluck="section_code"))
	letters = list(string.ascii_uppercase)
	pool = letters + [a + b for a in letters for b in letters]
	base = re.sub(r"\s+", "", floor_name) or "S"
	out = []
	for suffix in pool:
		code = f"{base}-{suffix}"
		if code not in taken:
			out.append(code)
			if len(out) == n:
				break
	return out


@frappe.whitelist(methods=["POST"])
@require_perm("HK Section", "create")
def create_floor_sections(property: str, floor: str, rooms_per_section: int = 14,
                          supervision_group: str | None = None) -> dict:
	"""Split the rooms of a floor that no section holds yet into sections of
	about `rooms_per_section` rooms, in room-number order. `floor` is the
	floor name as it appears on the rooms."""
	_assert_access(property)
	size = int(rooms_per_section or 0)
	if not 4 <= size <= 40:
		frappe.throw(_("A section holds 4 to 40 rooms."))
	held = set(frappe.get_all("HK Section Room", filters={"property": property}, pluck="room"))
	free = [r for r in frappe.get_all("Room", filters={"property": property, "floor": floor},
	                                  fields=["name", "room_number"])
	        if r.name not in held]
	if not free:
		frappe.throw(_("Every room on floor {0} is already in a section.").format(floor))
	free.sort(key=lambda r: natural_key(r.room_number))
	count = max(1, round(len(free) / size))
	chunks = [free[i * len(free) // count:(i + 1) * len(free) // count] for i in range(count)]
	floor_doc = frappe.db.get_value("Floor", {"property": property, "floor_name": floor}, "name")
	made = []
	for code, chunk in zip(_next_codes(property, floor, count), chunks):
		sec = frappe.get_doc({
			"doctype": "HK Section", "property": property, "section_code": code,
			"section_type": "Rooms", "floor": floor_doc,
			"supervision_group": supervision_group or None,
			"section_name": f"{chunk[0].room_number}–{chunk[-1].room_number}",
		}).insert()
		for r in chunk:
			frappe.get_doc({"doctype": "HK Section Room", "property": property,
			                "section": sec.name, "room": r.name}).insert()
		made.append({"section": sec.name, "code": code, "rooms": len(chunk)})
	return {"sections": made}


@frappe.whitelist(methods=["POST"])
@require_perm("HK Section Room", "create")
def assign_rooms(section: str, rooms) -> dict:
	"""Put rooms in a section, taking them out of any other section."""
	rooms = frappe.parse_json(rooms) if isinstance(rooms, str) else (rooms or [])
	sec = frappe.get_doc("HK Section", section)
	_assert_access(sec.property)
	if sec.section_type != "Rooms":
		frappe.throw(_("Section {0} is for areas, not rooms.").format(sec.section_code))
	moved = 0
	for room in rooms:
		current = frappe.db.get_value("HK Section Room", room, "section")
		if current == sec.name:
			continue
		if current:
			frappe.delete_doc("HK Section Room", room)
		frappe.get_doc({"doctype": "HK Section Room", "property": sec.property,
		                "section": sec.name, "room": room}).insert()
		moved += 1
	return {"moved": moved}


@frappe.whitelist(methods=["POST"])
@require_perm("HK Section Room", "delete")
def unassign_rooms(rooms) -> dict:
	"""Take rooms out of their section."""
	rooms = frappe.parse_json(rooms) if isinstance(rooms, str) else (rooms or [])
	removed = 0
	for room in rooms:
		if not frappe.db.exists("HK Section Room", room):
			continue
		_assert_access(frappe.db.get_value("HK Section Room", room, "property"))
		frappe.delete_doc("HK Section Room", room)
		removed += 1
	return {"removed": removed}
