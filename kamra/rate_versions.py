"""Rate plan versions: prepare, review, approve (contract 3.16, K13).

Three different people, each with their own permission (Role Permission
Manager decides who): Rate Plan Version prepare_versions, review_versions,
approve_versions. Approval freezes the version, checks that no other
approved version of the same scope overlaps it, and stores a SHA-256 of
what was approved. Retiring a base version retires the versions derived
from it in the same operation. Nothing here is sold until it is approved.
"""

from __future__ import annotations

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import now_datetime

from kamra.authz import require_perm

_CONTENT = ("property", "rate_plan", "category", "meal_plan_code", "usage", "valid_from",
            "valid_to", "base_version", "discount_bp", "discount_package_meals",
            "discount_extras", "decision_ref", "contract_party", "contract_from",
            "contract_to", "version_no")


def content_hash(doc) -> str:
	"""What was approved: the version's terms, its frozen prices (the price
	book's hash) and, for a derived version, its base version's own hash."""
	body = {f: str(doc.get(f) or "") for f in _CONTENT}
	body["price_book_hash"] = doc.get("price_book_hash") or ""
	if doc.get("base_version"):
		body["base_hash"] = frappe.db.get_value("Rate Plan Version", doc.base_version,
		                                        "content_hash") or ""
	text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
	return hashlib.sha256(text.encode()).hexdigest()


CENTRAL = "Central (WAFY)"


def authority(property: str) -> str:
	"""Who approves this hotel's prices (Settings, Pricing policy): the hotel
	itself, or WAFY centrally, with the hotel proposing and activating."""
	from kamra.settings import get_setting
	return get_setting(property, "price_authority") or "The hotel"


def freeze_prices(doc) -> None:
	"""The version's price book, from the hotel's price setup as it stands
	now (kamra.price_book): what the reviewer and the approver see."""
	from kamra.price_book import book_hash, build, canonical
	book = build(doc)
	if book is None:
		doc.price_book = doc.price_book_hash = None
		return
	if not book["rooms"] or not any(v["runs"] for v in book["rooms"].values()):
		frappe.throw(_("The hotel's price setup gives this version no price for any room type."))
	doc.price_book = canonical(book)
	doc.price_book_hash = book_hash(doc.price_book)


def _doc(name):
	from kamra.crs import assert_property_access
	doc = frappe.get_doc("Rate Plan Version", name)
	assert_property_access(doc.property)
	return doc


@frappe.whitelist(methods=["POST"])
@require_perm("Rate Plan Version", "prepare_versions", scope={"version": "Rate Plan Version"})
def submit_for_review(version: str) -> dict:
	doc = _doc(version)
	if doc.status != "Draft":
		frappe.throw(_("Only a draft is sent for review."))
	doc.prepared_by, doc.prepared_on = frappe.session.user, now_datetime()
	freeze_prices(doc)
	doc.flags.version_step = True
	doc.save(ignore_permissions=True)  # the endpoint's permission is the gate
	return {"version": doc.name, "status": doc.status, "prepared_by": doc.prepared_by}


@frappe.whitelist(methods=["POST"])
@require_perm("Rate Plan Version", "review_versions", scope={"version": "Rate Plan Version"})
def review(version: str) -> dict:
	doc = _doc(version)
	if doc.status != "Draft" or not doc.prepared_by:
		frappe.throw(_("Only a draft sent for review can be reviewed."))
	if frappe.session.user == doc.prepared_by:
		frappe.throw(_("The person who prepared a version cannot review it."), frappe.PermissionError)
	doc.reviewed_by, doc.reviewed_on, doc.status = frappe.session.user, now_datetime(), "Reviewed"
	doc.flags.version_step = True
	doc.save(ignore_permissions=True)  # the endpoint's permission is the gate
	return {"version": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("Rate Plan Version", "review_versions", scope={"version": "Rate Plan Version"})
def send_back(version: str, reason: str) -> dict:
	doc = _doc(version)
	if doc.status not in ("Reviewed", "Proposed"):
		frappe.throw(_("Only a reviewed or proposed version is sent back."))
	if not (reason or "").strip():
		frappe.throw(_("Say why it goes back."))
	doc.status, doc.reviewed_by, doc.reviewed_on, doc.prepared_by = "Draft", None, None, None
	doc.price_book = doc.price_book_hash = None  # frozen again when it is sent again
	doc.notes = ((doc.notes or "") + f"\nSent back: {reason.strip()}").strip()
	doc.flags.sent_back = True
	doc.flags.version_step = True
	doc.save(ignore_permissions=True)  # the endpoint's permission is the gate
	return {"version": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("Rate Plan Version", "approve_versions", scope={"version": "Rate Plan Version"})
def approve(version: str) -> dict:
	doc = _doc(version)
	if doc.status != "Reviewed":
		frappe.throw(_("Only a reviewed version is approved."))
	if authority(doc.property) == CENTRAL:
		frappe.throw(_("This hotel's prices are approved centrally in WAFY. Send the version to WAFY "
		               "as a proposal, or approve it as a documented local exception."),
		             frappe.PermissionError, title=_("Approved in WAFY"))
	_approve(doc)
	return {"version": doc.name, "status": doc.status, "content_hash": doc.content_hash}


def _third_person(doc) -> str:
	user = frappe.session.user
	if user in (doc.prepared_by, doc.reviewed_by):
		frappe.throw(_("A version is approved by a third person: not who prepared or reviewed it."),
		             frappe.PermissionError)
	return user


def _approve(doc, source: str | None = None) -> None:
	user = _third_person(doc) if source != "WAFY" else frappe.session.user
	# the scope's approved versions are locked while this one is checked, so
	# two approvals at once cannot both pass the overlap check
	clash = overlapping(doc, for_update=True)
	if clash:
		frappe.throw(_("Approved version {0} already covers these dates for this plan.").format(clash))
	if not doc.base_version and not doc.price_book:
		frappe.throw(_("The version has no frozen prices: send it for review again."))
	doc.status, doc.approved_by, doc.approved_on = "Approved", user, now_datetime()
	if source:
		doc.price_source = source
	doc.content_hash = content_hash(doc)
	doc.flags.version_step = True
	doc.save(ignore_permissions=True)  # the endpoint's permission is the gate


@frappe.whitelist(methods=["POST"])
@require_perm("Rate Plan Version", "approve_versions", scope={"version": "Rate Plan Version"})
def propose(version: str) -> dict:
	"""A reviewed version goes to WAFY as the hotel's proposal (central
	authority). It sells nothing until WAFY publishes it and it is received
	and activated here."""
	doc = _doc(version)
	if doc.status != "Reviewed":
		frappe.throw(_("Only a reviewed version is proposed."))
	if authority(doc.property) != CENTRAL:
		frappe.throw(_("This hotel approves its own prices: approve the version instead."))
	_third_person(doc)
	doc.status = "Proposed"
	doc.notes = ((doc.notes or "") + f"\nProposed to WAFY by {frappe.session.user}").strip()
	doc.flags.version_step = True
	doc.save(ignore_permissions=True)  # the endpoint's permission is the gate
	return {"version": doc.name, "status": doc.status, "proposal": proposal(doc)}


def proposal(doc) -> dict:
	"""The version as KAMRA proposes it to WAFY: its terms and its frozen
	prices with their hash, for WAFY's own review and publication."""
	return {"property": doc.property, "rate_plan": doc.rate_plan, "category": doc.category,
	        "meal_plan": doc.meal_plan_code, "usage": doc.usage, "version": doc.version_no,
	        "valid_from": str(doc.valid_from), "valid_to": str(doc.valid_to) if doc.valid_to else None,
	        "base_version": doc.base_version, "discount_bp": int(doc.discount_bp or 0),
	        "discount_package_meals": bool(doc.discount_package_meals),
	        "discount_extras": bool(doc.discount_extras), "decision_ref": doc.decision_ref,
	        "contract_party": doc.contract_party, "prepared_by": doc.prepared_by,
	        "reviewed_by": doc.reviewed_by, "price_book_hash": doc.price_book_hash}


@frappe.whitelist(methods=["POST"])
@require_perm("Price Exception", "approve_price_exceptions", scope={"version": "Rate Plan Version"})
def approve_as_exception(version: str, decision_ref: str, reason: str) -> dict:
	"""Approve a reviewed (or proposed) version locally where WAFY sets the
	prices: an exception, with its decision number and reason, by a third
	person who holds the exception permission. It is marked as such on every
	night it prices and in the daily close to WAFY."""
	doc = _doc(version)
	if doc.status not in ("Reviewed", "Proposed"):
		frappe.throw(_("Only a reviewed or proposed version is approved as an exception."))
	if not (decision_ref or "").strip() or not (reason or "").strip():
		frappe.throw(_("A local exception needs its decision number and its reason."))
	doc.decision_ref = doc.decision_ref or decision_ref.strip()
	doc.exception_reason = f"{decision_ref.strip()}: {reason.strip()}"
	_approve(doc, "Local exception" if authority(doc.property) == CENTRAL else None)
	return {"version": doc.name, "status": doc.status, "price_source": doc.price_source}


@frappe.whitelist(methods=["POST"])
@require_perm("Rate Plan Version", "approve_versions", scope={"version": "Rate Plan Version"})
def retire(version: str, valid_to: str | None = None, reason: str = "") -> dict:
	"""Retire an approved version, or shorten it to valid_to. The versions
	derived from it follow in the same operation."""
	if not (reason or "").strip():
		frappe.throw(_("Say why the version is retired or shortened."))
	doc = _doc(version)
	done = []
	for d in [doc, *_derived(doc.name)]:
		if d.status != "Approved":
			continue
		if valid_to:
			if not d.valid_to or str(valid_to) < str(d.valid_to):
				d.valid_to = valid_to
		else:
			d.status = "Retired"
		d.retired_by = frappe.session.user
		d.notes = ((d.notes or "") + f"\n{'Shortened' if valid_to else 'Retired'}: {reason.strip()}").strip()
		d.flags.version_step = True
		d.save(ignore_permissions=True)  # the endpoint's permission is the gate
		done.append(d.name)
	return {"versions": done}


def _derived(name: str) -> list:
	out, todo = [], [name]
	while todo:
		for child in frappe.get_all("Rate Plan Version", filters={"base_version": todo.pop()},
		                            pluck="name"):
			out.append(frappe.get_doc("Rate Plan Version", child))
			todo.append(child)
	return out


def overlapping(doc, for_update: bool = False) -> str | None:
	"""An approved version of the same scope (the rate plan, meal plan, usage
	and contract party) whose dates meet this one's: the engine picks a
	night's version by that scope (kamra.entitlement_engine)."""
	rows = frappe.db.sql(
		"""
		SELECT name FROM `tabRate Plan Version`
		WHERE property = %(p)s AND rate_plan = %(rp)s AND meal_plan_code = %(m)s
		  AND `usage` = %(u)s AND IFNULL(contract_party, '') = %(cp)s
		  AND status = 'Approved' AND name != %(n)s
		  AND valid_from <= IFNULL(%(to)s, '9999-12-31')
		  AND IFNULL(valid_to, '9999-12-31') >= %(fr)s
		""" + (" FOR UPDATE" if for_update else ""),
		{"p": doc.property, "rp": doc.rate_plan, "m": doc.meal_plan_code, "u": doc.usage,
		 "cp": doc.contract_party or "", "n": doc.name, "fr": doc.valid_from,
		 "to": doc.valid_to})
	return rows[0][0] if rows else None


def coverage_gaps(property: str, days: int = 60, today: str | None = None) -> list[dict]:
	"""Governed plans (kamra.entitlement_engine) with nights in the next `days`
	that no approved version covers, per meal plan and usage: a night there
	cannot be sold. The first uncovered night of each scope is reported, and
	the version that ends before it, if any, so the next one is prepared and
	approved in time (phase 3, step 3-5)."""
	from frappe.utils import add_days, getdate, nowdate
	start = getdate(today or nowdate())
	end = getdate(add_days(start, days - 1))
	rows = frappe.get_all(
		"Rate Plan Version",
		filters={"property": property, "status": ("in", ["Approved", "Retired"])},
		fields=["name", "rate_plan", "meal_plan_code", "usage", "status",
		        "valid_from", "valid_to"])
	scopes: dict = {}
	for r in rows:
		scopes.setdefault((r.rate_plan, r.meal_plan_code, r.usage), []).append(r)
	gaps = []
	for (plan, meal, usage), vs in sorted(scopes.items()):
		live = [v for v in vs if v.status == "Approved"]
		day = start
		while day <= end:
			if not any(getdate(v.valid_from) <= day and (not v.valid_to or day <= getdate(v.valid_to))
			           for v in live):
				ending = max((v for v in vs if v.valid_to and getdate(v.valid_to) < day),
				             key=lambda v: getdate(v.valid_to), default=None)
				gaps.append({"rate_plan": plan, "meal_plan_code": meal, "usage": usage,
				             "first_uncovered_night": str(day),
				             "ended_version": ending.name if ending else None,
				             "ended_on": str(ending.valid_to) if ending else None})
				break
			day = getdate(add_days(day, 1))
	return gaps


@frappe.whitelist()
@require_perm("Rate Plan Version", "prepare_versions")
def plans_needing_a_version(property: str, days: int = 60) -> list[dict]:
	"""For the rate screen and the morning alerts: the governed plans whose
	approved prices run out within `days`."""
	from kamra.crs import assert_property_access
	assert_property_access(property)
	return coverage_gaps(property, int(days or 60))


def category_mix(property: str, from_date: str, to_date: str) -> list[dict]:
	"""Room nights and their prices by entitlement category, from each night's
	snapshot (phase 3): nights, reference, agreed and discount in piasters,
	for stays not cancelled. For the control reports and WAFY's daily close;
	nights priced before the policy have no category and are left out."""
	return frappe.db.sql(
		"""
		SELECT nr.entitlement_category AS category, nr.price_scope AS scope,
		       COUNT(*) AS nights,
		       SUM(nr.reference_minor) AS reference_minor,
		       SUM(nr.agreed_minor) AS agreed_minor,
		       SUM(nr.discount_minor) AS discount_minor
		FROM `tabReservation Night Rate` nr
		JOIN `tabReservation` r ON r.name = nr.parent
		WHERE r.property = %(p)s AND r.status NOT IN ('Cancelled', 'No Show')
		  AND nr.stay_date BETWEEN %(f)s AND %(t)s
		  AND IFNULL(nr.entitlement_category, '') != ''
		GROUP BY nr.entitlement_category, nr.price_scope
		ORDER BY nr.entitlement_category, nr.price_scope
		""", {"p": property, "f": from_date, "t": to_date}, as_dict=True)
