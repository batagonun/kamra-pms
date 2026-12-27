"""A room's technical status, apart from its cleanliness and its occupancy
(phase 3, step 3-4), as hotel practice keeps them (OPERA, USALI):

- In Service: sellable and assignable.
- Out of Order (OOO): taken out of the night's inventory for repair; the
  available rooms, occupancy and RevPAR exclude it. Housekeeping shows it
  as Out of Order too, so every older screen and check reads it as before.
- Out of Service (OOS): a short stop (a smell, a minor fault, a deep clean)
  that stays in the inventory: the room type can still be sold, but this
  room is not assigned or checked into until it is back in service.

Leaving Out of Order puts the room back as Dirty: it is cleaned and
inspected before a guest is checked in. Only a housekeeping supervisor
changes the service status, and every change is logged."""

from __future__ import annotations

import frappe
from frappe import _

from kamra.authz import require_perm

STATUSES = ("In Service", "Out of Order", "Out of Service")


def service_status(room: str) -> str:
	s, hk = frappe.db.get_value("Room", room, ["service_status", "housekeeping_status"]) or (None, None)
	if hk == "Out of Order":
		return "Out of Order"
	return s or "In Service"


def assignable(room: str) -> bool:
	return service_status(room) == "In Service"


def apply(room: str, status: str, reason: str | None = None, until: str | None = None) -> dict:
	"""Set the status without the permission gate (server code and the
	housekeeping status endpoint, which checks its own)."""
	if status not in STATUSES:
		frappe.throw(_("Invalid service status. Use one of {0}").format(", ".join(STATUSES)))
	r = frappe.db.get_value("Room", room, ["property", "housekeeping_status", "service_status"],
	                        as_dict=True)
	if not r:
		frappe.throw(_("Room {0} not found.").format(room), frappe.DoesNotExistError)
	if status != "In Service" and not (reason or "").strip():
		frappe.throw(_("Give the reason the room is {0}.").format(_(status)))
	before = service_status(room)
	values = {"service_status": status,
	          "service_reason": (reason or "").strip() if status != "In Service" else None,
	          "service_until": until if status != "In Service" else None}
	if status == "Out of Order":
		values["housekeeping_status"] = "Out of Order"
	elif r.housekeeping_status == "Out of Order":
		# back from repair: cleaned and inspected before anyone sleeps in it
		values["housekeeping_status"] = "Dirty"
	frappe.db.set_value("Room", room, values)
	from kamra.savings import log_action
	log_action("room_service_status", "Room", room, r.property,
	           rationale=f"{before} → {status}" + (f": {reason}" if reason else ""))
	from kamra.realtime import notify
	notify(frappe._dict(doctype="Room", name=room, property=r.property))
	if status == "Out of Order" and before != "Out of Order":
		from kamra.notifications import room_out_of_order
		room_out_of_order(r.property, room)
	return {"ok": True, "room": room, "service_status": status}


@frappe.whitelist(methods=["POST"])
@require_perm("Room", "update_rooms")
def set_service_status(room: str, status: str, reason: str | None = None,
                       until: str | None = None) -> dict:
	"""Take a room out of order or out of service, or put it back."""
	prop = frappe.db.get_value("Room", room, "property")
	if not prop:
		frappe.throw(_("Room {0} not found.").format(room), frappe.DoesNotExistError)
	from kamra.crs import assert_property_access
	assert_property_access(prop)
	frappe.has_permission("Room", "write", doc=room, throw=True)
	from kamra.api import _is_room_supervisor
	if not _is_room_supervisor():
		frappe.throw(_("Only a housekeeping supervisor can change a room's service status."),
		             frappe.PermissionError)
	return apply(room, status, reason, until)
