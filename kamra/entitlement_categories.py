"""The guest categories: one list on the site that every part of KAMRA reads.

A category is added, edited, approved, disabled and re-enabled here (the
categories screen calls these), at one hotel or at all of them, and every
step is written to the audit log. No screen, booking, report, audit or
message keeps a list of codes of its own.

Where WAFY approves the prices (kamra.rate_versions.CENTRAL), WAFY approves
the categories too: a hotel proposes one, and it arrives approved with
WAFY's next catalogue (sync_categories); locally, a hotel only disables or
re-enables a category at its own hotel."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import now_datetime

from kamra.authz import require_perm
from kamra.entitlement_seed import CATEGORIES
from kamra.kamra.doctype.entitlement_category.entitlement_category import _audit, in_use, snapshot

DOCTYPE = "Entitlement Category"
_EDITABLE = ("category_name", "abbr", "kind", "pricing_rule", "derived_from", "default_discount_bp",
             "eligibility", "requires_proof", "allows_package_meal_discount",
             "allows_extras_discount", "sort_order", "notes")
# the contract's words (rate_catalog 0.4, categories) and KAMRA's
_KIND_OUT = {"Entitlement": "entitlement", "Contract": "contract", "Historic": "legacy"}
_RULE_OUT = {"Base": "base", "Independent": "base", "Derived": "derived",
             "Contract": "contract", "None": "none"}
_RULE_IN = {"base": "Base", "derived": "Derived", "contract": "Contract", "none": "None"}


def seed_categories() -> int:
	made = 0
	for i, (code, name, kind, rule, parent, bp, status) in enumerate(CATEGORIES, start=1):
		if frappe.db.exists(DOCTYPE, code):
			continue
		doc = frappe.get_doc({"doctype": DOCTYPE, "code": code, "category_name": name,
		                      "kind": kind, "pricing_rule": rule, "derived_from": parent,
		                      "default_discount_bp": bp, "status": status, "sort_order": i,
		                      "approved_on": now_datetime() if status == "Approved" else None,
		                      "allows_package_meal_discount": int(rule == "Derived" and bp > 0),
		                      "allows_extras_discount": int(rule == "Derived" and bp > 0)})
		doc.flags.seeding = True
		doc.insert(ignore_permissions=True)
		made += 1
	return made


# --- who decides ---------------------------------------------------------

def central() -> bool:
	"""WAFY approves the categories once any hotel has WAFY approve its prices:
	the list is one dictionary for the whole organisation."""
	from kamra.rate_versions import CENTRAL, authority
	return any(authority(p) == CENTRAL for p in frappe.get_all("Property", pluck="name"))


def available(code: str, property: str) -> tuple[bool, str]:
	"""Whether a new sale may use the category at this hotel, and why not.
	Three separate layers, each read on its own:
	1. the category itself (Approved in the list, centrally or locally);
	2. its list of hotels: rows with `listed` ticked name the only hotels it
	   is used at (no ticked row: every hotel);
	3. this hotel's own local status (Disabled stops it here alone).
	A hotel's local status never reads as a list of hotels, so disabling and
	enabling it again at one hotel touches no other hotel."""
	status = frappe.db.get_value(DOCTYPE, code, "status")
	if not status:
		return False, _("Category {0} is not in the category list.").format(code)
	if status != "Approved":
		return False, _("Category {0} is {1} in the category list: it is not sold.").format(
			code, _(status))
	rows = frappe.get_all("Entitlement Category Property", filters={"parent": code,
	                      "parenttype": DOCTYPE}, fields=["property", "status", "listed"])
	listed = {r.property for r in rows if r.listed}
	if listed and property not in listed:
		return False, _("Category {0} is not used at {1}.").format(code, property)
	here = next((r for r in rows if r.property == property), None)
	if here and here.status == "Disabled":
		return False, _("Category {0} is disabled at {1}.").format(code, property)
	return True, ""


@frappe.whitelist(methods=["POST"])
@require_perm(DOCTYPE, "manage_categories")
def set_hotel_list(code: str, properties) -> dict:
	"""The hotels the category is used at (empty: every hotel). A hotel's own
	local status (set_hotel_status) stays as it is."""
	properties = frappe.parse_json(properties) if isinstance(properties, str) else list(properties or [])
	for p in properties:
		if not frappe.db.exists("Property", p):
			frappe.throw(_("Hotel {0} not found.").format(p))
	from kamra.authz import assert_property_access
	doc = frappe.get_doc(DOCTYPE, code)
	before = frappe.get_doc(DOCTYPE, code)
	touched = set(properties) | {r.property for r in doc.properties if r.listed}
	for p in touched:  # a hotel added to or taken off the list is one the user may manage
		assert_property_access(p)
	for r in doc.properties:
		r.listed = int(r.property in properties)
	for p in properties:
		if not any(r.property == p for r in doc.properties):
			doc.append("properties", {"property": p, "status": "Active", "listed": 1})
	doc.flags.category_step = True
	doc.save(ignore_permissions=True)
	_audit("entitlement_category_hotels_listed", doc, before, reason=", ".join(properties) or _("every hotel"))
	return snapshot(doc)


def check_links(code: str, rate_plan: str | None = None, party: str | None = None) -> None:
	"""A category linked to some rate plans or contract parties takes no other."""
	if rate_plan:
		plans = frappe.get_all("Entitlement Category Plan", filters={"parent": code,
		                       "parenttype": DOCTYPE}, pluck="rate_plan")
		if plans and rate_plan not in plans:
			frappe.throw(_("Category {0} is linked to other rate plans, not to {1}.").format(code, rate_plan))
	if party:
		parties = frappe.get_all("Entitlement Category Party", filters={"parent": code,
		                         "parenttype": DOCTYPE}, pluck="contract_party")
		if parties and party not in parties:
			frappe.throw(_("Category {0} is linked to other contract parties, not to {1}.").format(code, party))


# --- the screen -----------------------------------------------------------

@frappe.whitelist()
@require_perm(DOCTYPE, "read")
def categories(property: str | None = None) -> dict:
	"""Every category, its links and whether it is in use, and whether it sells
	at `property`."""
	rows = []
	for name in frappe.get_all(DOCTYPE, order_by="sort_order asc, name asc", pluck="name"):
		doc = frappe.get_doc(DOCTYPE, name)
		row = snapshot(doc)
		row.update({"name": doc.name, "notes": doc.notes, "proposed_by": doc.proposed_by,
		            "approved_by": doc.approved_by, "status_reason": doc.status_reason,
		            "in_use": in_use(doc.name),
		            "properties": [{"property": r.property, "status": r.status, "listed": int(r.listed or 0), "reason": r.reason,
		                            "changed_by": r.changed_by, "changed_on": str(r.changed_on or "")}
		                           for r in doc.properties]})
		if property:
			row["sells_here"], row["why_not"] = available(doc.name, property)
		rows.append(row)
	return {"categories": rows, "central": central(),
	        "can_manage": bool(frappe.has_permission(DOCTYPE, "manage_categories")),
	        "can_approve": bool(frappe.has_permission(DOCTYPE, "approve_categories"))}


def _load(data) -> dict:
	return json.loads(data) if isinstance(data, str) else dict(data or {})


@frappe.whitelist(methods=["POST"])
@require_perm(DOCTYPE, "manage_categories")
def save_category(data) -> dict:
	"""Add a category (it starts proposed) or edit one. Its hotels change
	through set_hotel_status, its status through the steps below."""
	data = _load(data)
	code = (data.get("code") or "").strip().upper()
	exists = bool(code) and frappe.db.exists(DOCTYPE, code)
	if exists and data.get("new"):
		frappe.throw(_("Category {0} already exists.").format(code))
	doc = frappe.get_doc(DOCTYPE, code) if exists else frappe.get_doc({"doctype": DOCTYPE, "code": code})
	for f in _EDITABLE:
		if f in data:
			doc.set(f, data[f])
	if "rate_plans" in data:
		from kamra.authz import assert_property_access
		for plan in data["rate_plans"] or []:  # a plan belongs to a hotel the user may manage
			assert_property_access(frappe.db.get_value("Rate Plan", plan, "property"))
		doc.set("rate_plans", [{"rate_plan": p} for p in data["rate_plans"] or []])
	if "contract_parties" in data:
		doc.set("contract_parties", [{"contract_party": p} for p in data["contract_parties"] or []])
	if doc.is_new():
		doc.insert(ignore_permissions=True)
	else:
		doc.save(ignore_permissions=True)
	return snapshot(doc)


def _step(code: str, action: str, reason: str = "", property: str | None = None, **values):
	doc = frappe.get_doc(DOCTYPE, code)
	before = frappe.get_doc(DOCTYPE, code)
	for k, v in values.items():
		doc.set(k, v)
	doc.flags.category_step = True
	doc.save(ignore_permissions=True)
	_audit(action, doc, before, property=property, reason=reason)
	return snapshot(doc)


def _no_local_status(doc, what: str):
	if doc.source == "WAFY":
		frappe.throw(_("Category {0} comes from WAFY: it is {1} there. A hotel disables or "
		               "re-enables it at its own hotel.").format(doc.name, what))


@frappe.whitelist(methods=["POST"])
@require_perm(DOCTYPE, "approve_categories")
def approve_category(code: str) -> dict:
	doc = frappe.get_doc(DOCTYPE, code)
	if doc.status != "Proposed":
		frappe.throw(_("Only a proposed category is approved; {0} is {1}.").format(code, _(doc.status)))
	if central():
		frappe.throw(_("WAFY approves the categories: send {0} with the hotel's proposal, and it "
		               "arrives approved with WAFY's next catalogue.").format(code), frappe.PermissionError)
	if doc.proposed_by == frappe.session.user:
		frappe.throw(_("A second person approves a category: {0} proposed this one.").format(doc.proposed_by),
		             frappe.PermissionError)
	return _step(code, "entitlement_category_approved", _("approved"), status="Approved",
	             approved_by=frappe.session.user, approved_on=now_datetime(), status_reason=None)


@frappe.whitelist(methods=["POST"])
@require_perm(DOCTYPE, "manage_categories")
def disable_category(code: str, reason: str) -> dict:
	"""Stop new sales of the category at every hotel; what was sold keeps it."""
	doc = frappe.get_doc(DOCTYPE, code)
	_no_local_status(doc, _("disabled"))
	if not (reason or "").strip():
		frappe.throw(_("Say why the category is disabled."))
	if doc.status == "Disabled":
		frappe.throw(_("Category {0} is already disabled.").format(code))
	return _step(code, "entitlement_category_disabled", reason, status="Disabled", status_reason=reason)


@frappe.whitelist(methods=["POST"])
@require_perm(DOCTYPE, "manage_categories")
def enable_category(code: str, reason: str = "") -> dict:
	"""Sell a disabled category again. One never approved goes back to proposed."""
	doc = frappe.get_doc(DOCTYPE, code)
	_no_local_status(doc, _("enabled"))
	if doc.status != "Disabled":
		frappe.throw(_("Category {0} is not disabled.").format(code))
	status = "Approved" if doc.approved_on else "Proposed"
	return _step(code, "entitlement_category_enabled", reason or _("enabled again"), status=status,
	             status_reason=reason or None)


@frappe.whitelist(methods=["POST"])
@require_perm(DOCTYPE, "manage_categories")
def set_hotel_status(code: str, property: str, status: str, reason: str = "") -> dict:
	"""Use the category at this hotel (Active) or stop it here alone (Disabled)."""
	if status not in ("Active", "Disabled"):
		frappe.throw(_("A hotel's status is Active or Disabled."))
	if status == "Disabled" and not (reason or "").strip():
		frappe.throw(_("Say why the category is disabled at this hotel."))
	if not frappe.db.exists("Property", property):
		frappe.throw(_("Hotel {0} not found.").format(property))
	doc = frappe.get_doc(DOCTYPE, code)
	before = frappe.get_doc(DOCTYPE, code)
	row = next((r for r in doc.properties if r.property == property), None)
	if row is None:
		row = doc.append("properties", {"property": property})
	row.status, row.reason = status, reason or None
	row.changed_by, row.changed_on = frappe.session.user, now_datetime()
	doc.flags.category_step = True
	doc.save(ignore_permissions=True)
	action = "entitlement_category_hotel_" + ("disabled" if status == "Disabled" else "enabled")
	_audit(action, doc, before, property=property, reason=reason or status)
	return snapshot(doc)


@frappe.whitelist(methods=["POST"])
@require_perm(DOCTYPE, "manage_categories")
def delete_category(code: str) -> dict:
	"""Remove a category that was never used; one in use is disabled instead."""
	# force: the audit log rows stay; on_trash still refuses one in use
	frappe.delete_doc(DOCTYPE, code, ignore_permissions=True, force=True)
	return {"deleted": code}


@frappe.whitelist()
@require_perm(DOCTYPE, "read")
def category_history(code: str) -> list:
	"""What was done to the category, by whom and when, newest first."""
	rows = frappe.get_all("Agent Action Log",
	                      filters={"reference_doctype": DOCTYPE, "reference_name": code},
	                      fields=["action_type", "actor", "property", "rationale", "executed_at",
	                              "before_snapshot", "after_snapshot", "creation"],
	                      order_by="creation desc")
	for r in rows:
		r["executed_at"] = str(r.executed_at or r.creation)
		r.pop("creation", None)
	return rows


# --- WAFY ------------------------------------------------------------------

def as_contract(doc) -> dict:
	"""A category as the rate catalogue writes it (0.4, categories)."""
	bp = int(doc.default_discount_bp or 0)
	return {"code": doc.name, "name": doc.category_name,
	        "rule_kind": _RULE_OUT[doc.pricing_rule],
	        "rule_parent": doc.derived_from if doc.pricing_rule == "Derived" else None,
	        "rule_bp": -bp if doc.pricing_rule == "Derived" else None,
	        "active": doc.status == "Approved"}


@frappe.whitelist()
@require_perm(DOCTYPE, "read")
def proposals_for_wafy() -> list:
	"""The categories a hotel proposed and WAFY has not approved yet, in the
	catalogue's own shape, with what the contract has no field for yet."""
	out = []
	for name in frappe.get_all(DOCTYPE, filters={"status": "Proposed", "source": "Local"},
	                           order_by="creation asc", pluck="name"):
		doc = frappe.get_doc(DOCTYPE, name)
		row = as_contract(doc)
		row.update({"kind": _KIND_OUT.get(doc.kind), "abbr": doc.abbr,
		            "eligibility_text": doc.eligibility, "proposed_by": doc.proposed_by,
		            "proposed_on": str(doc.proposed_on or "")})
		out.append(row)
	return out


def sync_categories(rows: list, source: str = "WAFY") -> dict:
	"""Bring the catalogue's categories into the list: a new code is added
	approved (or disabled), a known one takes WAFY's name and status, and one
	whose pricing rule differs is a conflict, never overwritten."""
	out = {"added": [], "updated": [], "unchanged": [], "conflicts": []}
	for row in rows or []:
		code = row["code"]
		rule = _RULE_IN[row["rule_kind"]]
		bp = -int(row.get("rule_bp") or 0) if rule == "Derived" else 0
		status = "Approved" if row.get("active") else "Disabled"
		if not frappe.db.exists(DOCTYPE, code):
			kind = "Contract" if rule == "Contract" else ("Historic" if rule == "None" else "Entitlement")
			doc = frappe.get_doc({"doctype": DOCTYPE, "code": code, "category_name": row["name"],
			                      "kind": kind, "pricing_rule": rule,
			                      "derived_from": row.get("rule_parent"), "default_discount_bp": bp,
			                      "status": status, "source": source, "approved_on": now_datetime(),
			                      "allows_package_meal_discount": int(rule == "Derived" and bp > 0),
			                      "allows_extras_discount": int(rule == "Derived" and bp > 0),
			                      "sort_order": 100 + len(out["added"])})
			doc.flags.from_central = True
			doc.insert(ignore_permissions=True)
			out["added"].append(code)
			continue
		doc = frappe.get_doc(DOCTYPE, code)
		mine = as_contract(doc)
		if (mine["rule_kind"], mine["rule_parent"], mine["rule_bp"] or 0) != (
				row["rule_kind"], row.get("rule_parent"), row.get("rule_bp") or 0):
			out["conflicts"].append({"code": code,
			                         "kamra": {k: mine[k] for k in ("rule_kind", "rule_parent", "rule_bp")},
			                         "wafy": {k: row.get(k) for k in ("rule_kind", "rule_parent", "rule_bp")}})
			continue
		if doc.category_name == row["name"] and doc.status == status and doc.source == source:
			out["unchanged"].append(code)
			continue
		before = frappe.get_doc(DOCTYPE, code)
		doc.category_name, doc.status, doc.source = row["name"], status, source
		if status == "Approved" and not doc.approved_on:
			doc.approved_on = now_datetime()
		doc.flags.from_central = doc.flags.category_step = True
		doc.save(ignore_permissions=True)
		_audit("entitlement_category_synced", doc, before, reason=_("from WAFY's catalogue"))
		out["updated"].append(code)
	return out
