"""Data for the browser test of the teams screen (frontend/scripts/e2e/
teams.mjs, run by .github/workflows/phase3-ui.yml on a throwaway site after
the categories test): the required example (20 trainees, 30 nights, 500 a
person a night, Fridays and an official holiday exempt) and the people who
prepare and approve. Synthetic data only; never run on a hotel's site."""

from __future__ import annotations

import json

import frappe
from frappe.utils import add_days, today

PASSWORD = "Ui-Test-2027-only"
ADMIN, APPROVER = "ui.admin@test.local", "ui.approver@test.local"
HOTEL = "UI Hotel A"
CI, CO = "2027-04-01", "2027-05-01"


def _as(user, fn, *a, **kw):
	frappe.set_user(user)  # nosemgrep: frappe-setuser -- the step's own person, on a CI site
	try:
		return fn(*a, **kw)
	finally:
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- back to the seeding user


def seed():
	from kamra import teams
	from kamra.tests.audit_fixtures import ensure_user, make_property, make_room, make_room_type
	make_property(HOTEL)
	frappe.db.set_value("Entitlement Category", "TRN", "status", "Approved")
	for user, role in ((ADMIN, "Hotel Admin"), (APPROVER, "Hotel Admin")):
		ensure_user(user, [role])
		doc = frappe.get_doc("User", user)
		doc.new_password = PASSWORD
		doc.save(ignore_permissions=True)
	rt = make_room_type(HOTEL, "TRB", base_price=1200, base_occupancy=2, adults_capacity=2)
	for n in range(201, 216):
		make_room(HOTEL, rt, str(n))
	body = frappe.db.get_value("Corporate Account", {"company_name": "UI Training Academy"}) or frappe.get_doc(
		{"doctype": "Corporate Account", "company_name": "UI Training Academy", "credit_allowed": 1}
	).insert(ignore_permissions=True).name
	team = _as(ADMIN, teams.save_team, {"team_code": "UI-SIGNALS", "team_name": "UI Signals course",
	           "team_type": "Training team", "contract_party": body, "category": "TRN",
	           "affiliated_body": "UI Training Academy", "program": "UI basic signals course",
	           "leader_name": "UI Leader", "planned_members": 20})
	c = _as(ADMIN, teams.save_contract, {
		"property": HOTEL, "contract_party": body, "category": "TRN", "valid_from": "2026-12-01",
		"valid_to": "2027-12-31", "pricing_basis": "Per person per night", "exemption_scope": "Full package",
		"night_rule": "Night starting on the holiday", "decision_ref": "UI-CT-2027/1",
		"rates": [{"room_type": rt, "accommodation_rate": 500, "meal_rate": 0}]})
	_as(APPROVER, teams.approve_contract, c)
	for h in ({"kind": "Weekly", "weekdays": "Friday", "date_from": CI, "date_to": add_days(CO, -1),
	           "reason": "UI weekly day off"},
	          {"kind": "Official", "date_from": "2027-04-25", "date_to": "2027-04-25",
	           "reason": "Sinai Liberation Day"}):
		name = _as(ADMIN, teams.save_holiday, {"group_contract": c, "decision_ref": "UI-H-2027/1", **h})
		_as(APPROVER, teams.approve_holiday, name)
	stay = _as(ADMIN, teams.open_team_stay, team, HOTEL, c, CI, CO)
	rows = [{"full_name": f"UI Trainee {i:02d}", "id_type": "National ID", "id_number": f"2990202{i:07d}",
	         "employee_no": f"S{i:03d}"} for i in range(1, 21)]
	added = _as(ADMIN, teams.import_members, team, stay, rows)["added"]
	rooms = [frappe.db.get_value("Room", {"property": HOTEL, "room_number": str(201 + i // 2)}) for i in range(20)]
	for m, room in zip(added, rooms, strict=True):
		_as(ADMIN, teams.assign_room, m, room)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a throwaway CI site the browser reads
	print("seeded teams", stay, json.dumps(teams.contract_billing(stay)))


def verify():
	"""What the screen did, read back from the database."""
	from kamra import teams
	ui = frappe.get_doc("Team", "UI-MEDICS")
	stay = frappe.db.get_value("Group Booking", {"team": ui.name}, "name")
	c = frappe.get_doc("Group Contract", frappe.db.get_value("Group Booking", stay, "group_contract"))
	members = frappe.get_all("Team Member", filters={"group_booking": stay}, fields=["status", "room"])
	signals = frappe.db.get_value("Group Booking", {"team": "UI-SIGNALS"}, "name")
	b = teams.contract_billing(signals)
	out = {"team_by": ui.owner, "contract": (c.status, c.prepared_by, c.approved_by),
	       "holidays": frappe.get_all("Contract Holiday", filters={"group_contract": c.name},
	                                  fields=["kind", "status", "prepared_by", "approved_by"]),
	       "members": len(members), "roomed": sum(1 for m in members if m.room),
	       "in_house": sum(1 for m in members if m.status == "In House"),
	       "rooms": len({m.room for m in members if m.room}),
	       "example": (b["member_nights"], b["billed_member_nights"], b["exempt_member_nights"],
	                   b["reference_minor"] // 100, b["exempt_minor"] // 100, b["due_minor"] // 100,
	                   b["room_nights"], b["exempt_room_nights"])}
	print("VERIFY " + json.dumps(out, ensure_ascii=False, default=str))
	assert out["team_by"] == ADMIN, out
	assert out["contract"] == ("Approved", ADMIN, APPROVER), out
	assert [(h.kind, h.status, h.prepared_by, h.approved_by) for h in out["holidays"]] == \
		[("Weekly", "Approved", ADMIN, APPROVER)], out
	assert (out["members"], out["roomed"], out["in_house"], out["rooms"]) == (4, 4, 1, 2), out
	assert out["example"] == (600, 480, 120, 300000, 60000, 240000, 300, 60), out
	print("VERIFY OK")


def ui_dates() -> dict:
	"""The dates the browser types: a stay from today, inside a contract
	that started yesterday."""
	return {"from": add_days(today(), -1), "to": add_days(today(), 365), "in": today(),
	        "out": add_days(today(), 14)}
