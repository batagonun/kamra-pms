"""Room tasks by section: who cleans which room today, how much work a
section is, and what happens when a guest keeps the door shut.

- A new room task goes to the attendant working the room's section today,
  and an inspection to the supervisor of its group, when the property has
  "Assign tasks by section" on and that person has a login. Without an
  assignment the task stays in the pool as before.
- Stayover cleans can be made every morning for occupied rooms (off by
  default), leaving out departures and rooms with an open clean.
- Credits: a checkout room 1.0, a stayover 0.5, a touch-up or turndown 0.2,
  a suite type x1.5, a VIP +0.25 (Settings > Housekeeping). The board shows
  each section's credits against the attendant's quota.
- Rooms are worked in one order everywhere: arrivals and VIPs first, then
  departures, then the rest, by room number.
- DND: the attendant marks it on the room. After the cut-off (14:00) the
  section's supervisor is told to follow up with the guest; after 24 hours
  the managers get a safety alert.
- An overdue task also tells the section's supervisor, alongside the
  front desk ladder in kamra.housekeeping.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, getdate, now_datetime

from kamra.authz import require_perm
from kamra.floors import natural_key
from kamra.hk_layout import _assert_access

ROOM_TASKS = ("Checkout Clean", "Stayover Clean", "Deep Clean", "Inspection", "Turndown")
CREDIT_DEFAULTS = {"checkout": 1.0, "stayover": 0.5, "touchup": 0.2, "turndown": 0.2, "vip": 0.25}
TASK_KIND = {"Checkout Clean": "checkout", "Deep Clean": "checkout",
             "Stayover Clean": "stayover", "Turndown": "turndown"}
OPEN = ("Pending", "In Progress")


def _setting(property: str, key: str, default=None):
	from kamra.settings import get_setting
	try:
		return get_setting(property, key, default)
	except Exception:
		return default


def _on(property: str, key: str, default: int = 0) -> bool:
	v = _setting(property, key, default)
	return str(v).lower() in ("1", "true", "yes", "on")


def business_date(property: str) -> str:
	from kamra.hk_assignment import _business_date
	return _business_date(property)


# ---------------------------------------------------------------- credits

def credit_settings(property: str) -> dict:
	cfg = {k: float(_setting(property, f"hk_credit_{k}", v) or 0) for k, v in CREDIT_DEFAULTS.items()}
	types = str(_setting(property, "hk_credit_suite_types", "STE") or "")
	cfg["suite_types"] = {t.strip().upper() for t in types.replace(";", ",").split(",") if t.strip()}
	cfg["suite_factor"] = float(_setting(property, "hk_credit_suite_factor", 1.5) or 1)
	return cfg


def credit(kind: str | None, room_type_code: str | None, vip, cfg: dict) -> float:
	"""Credits for one room: the work kind, times the suite factor, plus VIP."""
	if not kind:
		return 0.0
	value = cfg.get(kind, 0.0)
	if (room_type_code or "").upper() in cfg["suite_types"]:
		value *= cfg["suite_factor"]
	if vip and value:
		value += cfg["vip"]
	return round(value, 2)


def room_kind(code: str, movement: list | set | str | None) -> str | None:
	"""What a room needs today, from its code and front-office movement."""
	moves = set(movement.split() if isinstance(movement, str) else (movement or []))
	if code == "OOO":
		return None
	if "DEP" in moves or code == "VD":
		return "checkout"
	if code in ("OC", "OD") or "SO" in moves:
		return "stayover"
	if code == "VC":
		return "touchup"
	return None


def rank(movement, vip, room_number) -> tuple:
	"""Arrivals and VIPs first, then departures, then the rest, by number."""
	moves = set(movement.split() if isinstance(movement, str) else (movement or []))
	first = 0 if ("ARR" in moves or vip) else 1 if "DEP" in moves else 2
	return (first, natural_key(room_number or ""))


def _type_codes(type_names) -> dict:
	names = list({t for t in type_names if t})
	if not names:
		return {}
	return dict(frappe.get_all("Room Type", filters={"name": ("in", names)},
	                           fields=["name", "room_type_code"], as_list=True))


def section_rooms(section: str, day, property: str) -> list[dict]:
	"""A section's rooms for a day, in working order, with code, movement,
	VIP, the work they need and its credits."""
	from kamra.hk_sheet import _movement, room_code
	rooms = frappe.get_all("HK Section Room", filters={"section": section}, pluck="room")
	if not rooms:
		return []
	info = frappe.get_all("Room", filters={"name": ("in", rooms)},
	                      fields=["name", "room_number", "room_type", "housekeeping_status",
	                              "occupancy_status"])
	codes = _type_codes(r.room_type for r in info)
	moves = _movement(property, rooms, day)
	cfg = credit_settings(property)
	out = []
	for r in info:
		m = moves.get(r.name, {})
		code = room_code(r.housekeeping_status, r.occupancy_status)
		kind = room_kind(code, m.get("movement"))
		mv = " ".join(sorted(set(m.get("movement", [])))) or None
		out.append({
			"room": r.name, "room_number": r.room_number, "room_type": codes.get(r.room_type) or r.room_type,
			"code": code, "housekeeping_status": r.housekeeping_status, "movement": mv,
			"vip": m.get("vip", 0), "pax": m.get("pax", 0), "kind": kind,
			"credits": credit(kind, codes.get(r.room_type), m.get("vip"), cfg),
		})
	out.sort(key=lambda x: rank(x["movement"], x["vip"], x["room_number"]))
	return out


def task_credits(property: str, task_type: str, room: str | None) -> float:
	kind = TASK_KIND.get(task_type)
	if not kind or not room:
		return 0.0
	cfg = credit_settings(property)
	room_type = frappe.db.get_value("Room", room, "room_type")
	code = _type_codes([room_type]).get(room_type)
	from kamra.hk_sheet import _movement
	vip = _movement(property, [room], business_date(property)).get(room, {}).get("vip")
	return credit(kind, code, vip, cfg)


def done_credits(rooms: list[str], day, user: str | None = None) -> float:
	"""Credits of the cleans finished in these rooms on the day (by `user`
	when given)."""
	if not rooms:
		return 0.0
	day = str(getdate(day))
	filters = {"room": ("in", rooms), "status": ("in", ("Done", "Verified")),
	           "completed_on": ("between", (f"{day} 00:00:00", f"{day} 23:59:59"))}
	if user:
		filters["assigned_to_user"] = user
	return round(sum(frappe.get_all("Housekeeping Task", filters=filters, pluck="credits") or [0]) or 0.0, 2)


def section_credits(property: str, section: str, day, staff: str | None = None) -> dict:
	"""Planned credits from the rooms' state today, done from the cleans."""
	rooms = section_rooms(section, day, property)
	return {"planned": round(sum(x["credits"] for x in rooms), 2),
	        "done": done_credits([x["room"] for x in rooms], day, _staff_user(staff)),
	        "quota": quota(staff)}


def quota(staff: str | None) -> float:
	if not staff:
		return 0.0
	s = frappe.db.get_value("HK Staff", staff, ["credit_quota", "grade"], as_dict=True)
	if not s:
		return 0.0
	return float(s.credit_quota or frappe.db.get_value("HK Grade", s.grade, "credit_quota") or 15)


# ---------------------------------------------------------------- who works a room

def _staff_user(staff: str | None) -> str | None:
	return frappe.db.get_value("HK Staff", staff, "user") if staff else None


def section_of(room: str) -> str | None:
	return frappe.db.get_value("HK Section Room", {"room": room}, "section")


def _shift_now(property: str) -> str | None:
	"""The shift running now (07-15, 15-23, 23-07 by default)."""
	now = now_datetime().time()
	for s in frappe.get_all("HK Shift", filters={"property": property},
	                        fields=["name", "start_time", "end_time"]):
		if not (s.start_time and s.end_time):
			continue
		a = get_datetime(f"2000-01-01 {s.start_time}").time()
		b = get_datetime(f"2000-01-01 {s.end_time}").time()
		if (a <= now < b) if a < b else (now >= a or now < b):
			return s.name
	return None


def attendant_for(property: str, room: str, day=None) -> str | None:
	"""HK Staff working the room's section today, preferring the shift on now."""
	section = section_of(room)
	if not section:
		return None
	rows = frappe.get_all("HK Daily Assignment",
	                      filters={"property": property, "section": section,
	                               "work_date": str(getdate(day or business_date(property))),
	                               "staff": ("is", "set")},
	                      fields=["staff", "shift"])
	if not rows:
		return None
	now = _shift_now(property)
	for r in rows:
		if r.shift == now:
			return r.staff
	return rows[0].staff


def supervisor_for(property: str, room: str, day=None) -> str | None:
	"""The supervisor over the room's section: the group's daily row, else
	the group's standing supervisor."""
	section = section_of(room)
	group = frappe.db.get_value("HK Section", section, "supervision_group") if section else None
	if not group:
		return None
	staff = frappe.db.get_value("HK Daily Assignment",
	                            {"property": property, "supervision_group": group,
	                             "work_date": str(getdate(day or business_date(property))),
	                             "staff": ("is", "set")}, "staff")
	return staff or frappe.db.get_value("HK Supervision Group", group, "supervisor")


def auto_assign(doc) -> None:
	"""Before a room task is saved: its credits and, when the property
	assigns by section, its owner. Never overrides an owner already set."""
	if doc.task_type not in ROOM_TASKS or not doc.room or not doc.property:
		return
	try:
		if not doc.get("credits"):
			doc.credits = task_credits(doc.property, doc.task_type, doc.room)
		if doc.assigned_to_user or not _on(doc.property, "hk_auto_assign_section", 1):
			return
		staff = (supervisor_for if doc.task_type == "Inspection" else attendant_for)(doc.property, doc.room)
		user = _staff_user(staff)
		if user and frappe.db.get_value("User", user, "enabled"):
			doc.assigned_to_user = user
			doc.assignment_status = "Assigned"
	except Exception:
		# assignment is a convenience: the task is still made, in the pool
		frappe.log_error(title=f"Housekeeping auto-assign {doc.room}")


# ---------------------------------------------------------------- stayovers

@frappe.whitelist(methods=["POST"])
@require_perm("Housekeeping Task", "supervise")
def generate_stayovers(property: str, work_date: str | None = None) -> dict:
	"""One stayover clean per occupied room that is not leaving today and
	has no open clean. Assigned by section like any other task."""
	_assert_access(property)
	return _generate_stayovers(property, work_date)


def _generate_stayovers(property: str, work_date: str | None = None) -> dict:
	from kamra.hk_sheet import _movement
	day = str(getdate(work_date or business_date(property)))
	rooms = frappe.get_all("Room", filters={"property": property, "occupancy_status": "Occupied",
	                                        "housekeeping_status": ("!=", "Out of Order")},
	                       fields=["name", "room_number"])
	moves = _movement(property, [r.name for r in rooms], day)
	busy = set(frappe.get_all("Housekeeping Task",
	                          filters={"property": property, "status": ("in", OPEN),
	                                   "task_type": ("in", ("Checkout Clean", "Stayover Clean", "Deep Clean"))},
	                          pluck="room"))
	made, skipped = [], 0
	for r in sorted(rooms, key=lambda r: natural_key(r.room_number or "")):
		mv = set(moves.get(r.name, {}).get("movement", []))
		if r.name in busy or "DEP" in mv or "DU" in mv:
			skipped += 1
			continue
		t = frappe.get_doc({"doctype": "Housekeeping Task", "property": property, "room": r.name,
		                    "task_type": "Stayover Clean", "priority": "Medium", "status": "Pending",
		                    "due_by": f"{day} 16:00:00"}).insert(ignore_permissions=True)
		made.append(t.name)
	return {"tasks": made, "skipped": skipped, "work_date": day}


def generate_stayovers_all() -> None:
	"""Scheduler, morning: stayover cleans where the property turned it on."""
	for prop in frappe.get_all("Property", pluck="name"):
		if not _on(prop, "hk_generate_stayover", 0):
			continue
		try:
			_generate_stayovers(prop)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job commits each property's work; reviewed as intentional
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Stayover cleans {prop}")


# ---------------------------------------------------------------- DND

def _open_task(room: str):
	return frappe.db.get_value(
		"Housekeeping Task",
		{"room": room, "status": ("in", OPEN), "task_type": ("in", ("Stayover Clean", "Checkout Clean",
		                                                              "Deep Clean", "Turndown"))},
		["name", "dnd_since"], as_dict=True, order_by="creation asc")


@frappe.whitelist(methods=["POST"])
@require_perm("Housekeeping Task", "do_housekeeping")
def mark_dnd(property: str, room: str, on: int = 1) -> dict:
	"""The attendant found Do Not Disturb on the door (or it came off).
	It sits on the room's open clean; with none, a stayover clean is made."""
	_assert_access(property)
	if frappe.db.get_value("Room", room, "property") != property:
		frappe.throw(_("This room belongs to another property."))
	task = _open_task(room)
	if int(on):
		if not task:
			name = frappe.get_doc({"doctype": "Housekeeping Task", "property": property, "room": room,
			                       "task_type": "Stayover Clean", "priority": "Medium",
			                       "status": "Pending"}).insert(ignore_permissions=True).name
		else:
			name = task.name
		if not (task and task.dnd_since):
			frappe.db.set_value("Housekeeping Task", name, {"dnd_since": now_datetime(), "dnd_alert": 0})
	elif task:
		name = task.name
		frappe.db.set_value("Housekeeping Task", name, {"dnd_since": None, "dnd_alert": 0})
	else:
		return {"task": None, "dnd": 0}
	from kamra.savings import log_action
	log_action("hk_dnd_on" if int(on) else "hk_dnd_off", "Housekeeping Task", name, property,
	           rationale=f"DND {'on' if int(on) else 'off'}: room "
	                     f"{frappe.db.get_value('Room', room, 'room_number')}")
	return {"task": name, "dnd": int(on)}


def _notify_staff(property: str, staff: str | None, body: str) -> bool:
	"""WhatsApp one HK Staff member on their login's mobile (or their own
	phone). False when there is no number to send to."""
	if not staff:
		return False
	s = frappe.db.get_value("HK Staff", staff, ["user", "phone"], as_dict=True) or {}
	phone = (frappe.db.get_value("User", s.get("user"), "mobile_no") if s.get("user") else None) or s.get("phone")
	if not phone:
		return False
	try:
		from kamra.agents_channels import send_outbound
		send_outbound(property, "WhatsApp", phone, body)
	except Exception:
		return False
	return True


def dnd_followup() -> None:
	"""Scheduler, every 15 min: after the cut-off tell the supervisor of
	each room still on DND; after 24 hours alert the managers."""
	from kamra.housekeeping import _notify_role
	from kamra.notifications import record
	now = now_datetime()
	for t in frappe.get_all("Housekeeping Task",
	                        filters={"status": ("in", OPEN), "dnd_since": ("is", "set"), "dnd_alert": ("<", 2)},
	                        fields=["name", "property", "room", "dnd_since", "dnd_alert"]):
		since = get_datetime(t.dnd_since)
		num = frappe.db.get_value("Room", t.room, "room_number") or t.room
		if since <= add_to_date(now, hours=-24):
			body = (f"Safety check: room {num} has been on Do Not Disturb for more than 24 hours "
			        f"(since {since:%d %b %H:%M}). Please check on the guest.")
			for role in ("Executive Housekeeper", "Hotel Admin"):
				_notify_role(t.property, role, body)
			record(t.property, "housekeeping", body, doctype="Housekeeping Task", name=t.name,
			       route="/hk-daily")
			frappe.db.set_value("Housekeeping Task", t.name, "dnd_alert", 2, update_modified=False)
			continue
		if t.dnd_alert >= 1:
			continue
		cutoff = str(_setting(t.property, "hk_dnd_cutoff", "14:00") or "14:00")
		if now < get_datetime(f"{now.date()} {cutoff}"):
			continue
		body = (f"Room {num} is still on Do Not Disturb after {cutoff[:5]}. "
		        f"Please follow up with the guest about service.")
		if not _notify_staff(t.property, supervisor_for(t.property, t.room), body):
			_notify_role(t.property, "Housekeeping Supervisor", body)
		record(t.property, "housekeeping", body, doctype="Housekeeping Task", name=t.name, route="/hk-daily")
		frappe.db.set_value("Housekeeping Task", t.name, "dnd_alert", 1, update_modified=False)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job commits each property's work; reviewed as intentional


def notify_supervisor_overdue(task, body: str) -> None:
	"""Called from the escalation ladder: the section's supervisor hears
	about an overdue room too (the front desk ladder stays as it is)."""
	if not _on(task.property, "hk_escalate_supervisor", 1) or not task.room:
		return
	_notify_staff(task.property, supervisor_for(task.property, task.room), body)


# ---------------------------------------------------------------- my section

@frappe.whitelist()
@require_perm("Housekeeping Task", "read")
def my_section(property: str) -> dict:
	"""For the phone app: the sections the signed-in attendant works today,
	rooms in working order with their task, DND and credits."""
	_assert_access(property)
	user = frappe.session.user
	staff = frappe.db.get_value("HK Staff", {"property": property, "user": user, "active": 1}, "name")
	day = business_date(property)
	if not staff:
		return {"work_date": day, "staff": None, "sections": []}
	sections = []
	for r in frappe.get_all("HK Daily Assignment",
	                        filters={"property": property, "work_date": day, "staff": staff,
	                                 "section": ("is", "set")},
	                        fields=["name", "section", "shift"]):
		sec = frappe.db.get_value("HK Section", r.section, ["section_code", "section_name", "section_type"],
		                          as_dict=True)
		rooms = section_rooms(r.section, day, property)
		names = [x["room"] for x in rooms]
		tasks, done = {}, 0.0
		if names:
			for t in frappe.get_all("Housekeeping Task",
			                        filters={"room": ("in", names), "status": ("in", OPEN)},
			                        fields=["name", "room", "task_type", "status", "dnd_since"],
			                        order_by="creation asc"):
				tasks.setdefault(t.room, t)
		for x in rooms:
			t = tasks.get(x["room"])
			x["task"] = t.name if t else None
			x["task_type"] = t.task_type if t else None
			x["task_status"] = t.status if t else None
			x["dnd"] = 1 if (t and t.dnd_since) else 0
		done = done_credits(names, day)
		sections.append({
			"daily_assignment": r.name, "section": r.section, "shift": r.shift,
			"section_code": sec.section_code if sec else None,
			"section_name": sec.section_name if sec else None,
			"rooms": rooms, "planned_credits": round(sum(x["credits"] for x in rooms), 2),
			"done_credits": round(done, 2), "quota": quota(staff),
		})
	return {"work_date": day, "staff": staff,
	        "staff_name": frappe.db.get_value("HK Staff", staff, "full_name"), "sections": sections}
