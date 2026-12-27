"""Data for the browser test of the categories screen (frontend/scripts/e2e/
categories.mjs, run by .github/workflows/phase3-ui.yml on a throwaway site):
two hotels and two people, and the check, in the database, of what the
screen did. Synthetic data only; never run on a hotel's site."""

from __future__ import annotations

import json

import frappe

PASSWORD = "Ui-Test-2027-only"
ADMIN, FINANCE = "ui.admin@test.local", "ui.finance@test.local"
HOTELS = ("UI Hotel A", "UI Hotel B")


def seed():
	from kamra.entitlement_categories import seed_categories
	from kamra.tests.audit_fixtures import ensure_user, make_property, make_room_type
	seed_categories()
	for hotel in HOTELS:
		make_property(hotel)
		make_room_type(hotel, "DBL", base_price=1000, base_occupancy=2)
		if not frappe.db.exists("Rate Plan", {"property": hotel, "code": "UI-BB"}):
			frappe.get_doc({"doctype": "Rate Plan", "property": hotel, "rate_plan_name": "UI BB",
			                "code": "UI-BB", "modifier_type": "Percent", "modifier_value": 0}
			               ).insert(ignore_permissions=True)
	for user, role in ((ADMIN, "Hotel Admin"), (FINANCE, "Finance")):
		ensure_user(user, [role])
		doc = frappe.get_doc("User", user)
		doc.new_password = PASSWORD
		doc.save(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a throwaway CI site the browser reads
	print("seeded", HOTELS)


def verify(code: str, removed: str):
	"""What the screen did, read back from the database."""
	from kamra.entitlement_categories import available
	doc = frappe.get_doc("Entitlement Category", code)
	log = frappe.get_all("Agent Action Log", filters={"reference_doctype": "Entitlement Category",
	                     "reference_name": code}, fields=["action_type", "actor", "property", "rationale"],
	                     order_by="creation asc")
	out = {
		"status": doc.status, "proposed_by": doc.proposed_by, "approved_by": doc.approved_by,
		"eligibility": doc.eligibility,
		"hotels": [(r.property, r.status, r.reason) for r in doc.properties],
		"log": [(r.action_type.replace("entitlement_category_", ""), r.actor, r.property) for r in log],
		"sells_at_a": available(code, HOTELS[0])[0], "sells_at_b": available(code, HOTELS[1])[0],
		"removed_is_gone": not frappe.db.exists("Entitlement Category", removed),
	}
	print("VERIFY " + json.dumps(out, ensure_ascii=False))
	assert out["status"] == "Approved", out
	assert (out["proposed_by"], out["approved_by"]) == (ADMIN, FINANCE), out
	assert out["hotels"] == [[HOTELS[0], "Disabled", "UI: not at this hotel"]] or \
		out["hotels"] == [(HOTELS[0], "Disabled", "UI: not at this hotel")], out
	assert [a for a, _, _ in out["log"]] == ["added", "approved", "hotel_disabled", "disabled", "enabled"], out
	assert [u for _, u, _ in out["log"]] == [ADMIN, FINANCE, ADMIN, ADMIN, ADMIN], out
	assert (out["sells_at_a"], out["sells_at_b"]) == (False, True), out
	assert out["removed_is_gone"], out
	print("VERIFY OK")
