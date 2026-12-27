"""Room status history: which rooms were out of order (or out of service)
on each closed business date.

A room's housekeeping status is a live field: once the date closes and the
room is fixed, nothing would say it was out of order that night, and the
closed night's inventory (available rooms, occupancy) would be computed on
the wrong number. The night audit writes the date's rooms here before it
rolls the date; the reports read it for closed dates."""

from __future__ import annotations

import frappe

# live housekeeping statuses that take a room out of the night's inventory
_NOT_SELLABLE = {"Out of Order": "Out of Order", "Out of Service": "Out of Service"}


def record_night(property: str, business_date: str, audit: str | None = None) -> int:
	"""Write the rooms that are not sellable now, for the date being closed.
	Safe to call twice: a room already written for the date is skipped."""
	rows = frappe.get_all(
		"Room", filters={"property": property},
		or_filters=[["housekeeping_status", "in", list(_NOT_SELLABLE)],
		            ["service_status", "in", list(_NOT_SELLABLE)]],
		fields=["name", "housekeeping_status", "service_status", "service_reason"])
	# rooms under a Maintenance block that night are out of order too, so
	# the closed night's history holds every room that left the inventory
	blocked = {b[0] for b in frappe.db.sql(
		"""
		SELECT DISTINCT room FROM `tabRoom Block`
		WHERE property = %(p)s AND block_status = 'Active' AND reason = 'Maintenance'
		  AND from_date <= %(d)s AND to_date > %(d)s
		""", {"p": property, "d": business_date})}
	seen = {r.name for r in rows}
	rows += [frappe._dict(name=b, housekeeping_status="Out of Order", service_status=None,
	                      service_reason="Maintenance block") for b in blocked - seen]
	made = 0
	for r in rows:
		# Out of Order wins over Out of Service (kamra.room_service)
		r.housekeeping_status = ("Out of Order" if "Out of Order" in
		                         (r.housekeeping_status, r.service_status) else "Out of Service")
		key = f"{r.name}:{business_date}"
		if frappe.db.exists("Room Night Status", key):
			continue
		frappe.get_doc({
			"doctype": "Room Night Status", "night_key": key, "property": property,
			"business_date": business_date, "room": r.name,
			"status": _NOT_SELLABLE[r.housekeeping_status],
			"reason": r.service_reason,
			"recorded_by": audit,
		}).insert(ignore_permissions=True)
		made += 1
	return made


def out_of_order_on(property: str, date: str) -> set[str]:
	"""Rooms out of order on a closed date: those the night audit recorded,
	plus those under an Active Maintenance block that night."""
	recorded = set(frappe.get_all(
		"Room Night Status",
		filters={"property": property, "business_date": date, "status": "Out of Order"},
		pluck="room"))
	blocked = {r[0] for r in frappe.db.sql(
		"""
		SELECT DISTINCT room FROM `tabRoom Block`
		WHERE property = %(p)s AND block_status = 'Active'
		  AND reason = 'Maintenance' AND from_date <= %(d)s AND to_date > %(d)s
		""", {"p": property, "d": date})}
	return recorded | blocked


def out_of_service_on(property: str, date: str) -> set[str]:
	"""Rooms out of service (kept in the inventory, not assigned) on a closed
	date, as the night audit recorded them."""
	return set(frappe.get_all(
		"Room Night Status",
		filters={"property": property, "business_date": date, "status": "Out of Service"},
		pluck="room"))
