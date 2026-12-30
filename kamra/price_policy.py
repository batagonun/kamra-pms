"""The pricing policy at the booking (phase 3 review, sections 1 and 2).

From the date a hotel's settings set (Pricing policy: New bookings follow
the policy from), every booking made on or after it is priced by an approved
price version, night by night (kamra.entitlement_engine). A night that is
not, or is sold at another price than its category is due, waits on an
approved Price Exception:

- a price typed by hand, an agreed rate, or a desk amount for the whole stay
- a rate plan with no approved version, or no rate plan
- a complimentary or house-use stay (its zero price needs a documented approval)

The desk, the group block, the company booking and the website are refused
without one. A booking that arrives from a channel is never refused, since
the guest has already booked: its nights stay marked as needing approval,
and the control reports and WAFY's daily close carry them as exceptions.

Bookings made before the date keep how they were priced, including when
they are changed later. The exception itself is asked for by one person
and approved by another (request / approve / reject below)."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime, nowdate

from kamra.authz import require_perm

FREE_SEGMENTS = ("Complimentary", "House Use")


class PolicyRefused(frappe.ValidationError):
	pass


def policy_from(property: str):
	from kamra.settings import get_setting
	value = get_setting(property, "entitlement_policy_from")
	return getdate(value) if value else None


def made_on(res):
	return getdate(nowdate()) if res.is_new() or not res.get("creation") else getdate(res.creation)


def under_policy(res) -> bool:
	start = policy_from(res.property) if res.property else None
	return bool(start) and made_on(res) >= start


def from_channel(res) -> bool:
	return (res.get("source") or "") == "OTA" or bool(res.get("channel"))


def _stay_rows(res) -> list:
	first, last = getdate(res.check_in_date), getdate(res.check_out_date)
	rows = []
	for r in res.get("night_rates") or []:
		night = getdate(r.stay_date)
		if first <= night < last or (first == last and night == first):
			rows.append(r)
	return rows


def _night_price_minor(res, r) -> int:
	from kamra.entitlement_engine import minor
	return minor(flt(r.rate) + flt(r.get("meal_amount")))


def guard(res) -> None:
	"""Called from Reservation.validate, after the booking is priced."""
	if not res.property or res.status == "Cancelled" or not under_policy(res):
		return
	# a team's room: its approved team contract is the price (kamra.teams)
	from kamra.teams import contract_priced
	if res.flags.get("team_priced") or contract_priced(res):
		return
	rows = _stay_rows(res)
	free = (res.get("market_segment") or "") in FREE_SEGMENTS
	needs = []
	for r in rows:
		if r.get("price_status") in ("approved_exception", "opening"):  # opening: sold before Go Live (kamra.opening)
			continue
		if free or not r.get("rate_plan_version") or r.get("price_status") == "needs_approval":
			needs.append(r)
	whole = not rows  # priced as a whole, with no nights to measure
	if not needs and not whole:
		return
	exc = _usable_exception(res)
	if whole:
		if exc or from_channel(res):
			res.flags.use_price_exception = exc.name if exc else None
			res.flags.price_needs_approval = not exc
			return
		frappe.throw(_("This booking is made under the pricing policy (from {0}) and is priced "
		               "as a whole, outside any approved version. Price it on the category's plan, "
		               "or attach an approved price exception.").format(policy_from(res.property)),
		             PolicyRefused, title=_("Needs a price exception"))
	for r in needs:
		if not r.get("rate_plan_version"):
			# priced outside any version: recorded as it was sold
			r.agreed_minor = 0 if free else _night_price_minor(res, r)
			r.reference_minor = r.reference_minor or 0
		if free:
			r.agreed_minor = 0
		if exc and exc.price_minor and not free and int(r.agreed_minor or 0) != int(exc.price_minor):
			frappe.throw(_("Night {0} is at {1} piasters; exception {2} approved {3}.")
			             .format(r.stay_date, r.agreed_minor, exc.name, exc.price_minor), PolicyRefused)
		if exc:
			r.price_status = "approved_exception"
			r.approved_minor = int(r.agreed_minor or 0)
		else:
			r.price_status = "needs_approval"
			r.approved_minor = 0
		if r.get("reference_minor"):
			r.exception_discount_minor = int(r.reference_minor or 0) - int(r.agreed_minor or 0)
	if exc:
		res.flags.use_price_exception = exc.name
		return
	if from_channel(res):
		res.flags.price_needs_approval = True
		return
	frappe.throw(
		_("This booking is made under the pricing policy (from {0}). Nights {1} are not at the "
		  "price their approved version sets for the category, or have no approved version. "
		  "Price it on the category's plan, or attach an approved price exception.")
		.format(policy_from(res.property), ", ".join(str(r.stay_date) for r in needs)),
		PolicyRefused, title=_("Needs a price exception"))


def _usable_exception(res):
	name = res.get("price_exception")
	if not name:
		return None
	exc = frappe.db.get_value(
		"Price Exception", name,
		["name", "property", "status", "reservation", "stay_from", "stay_to", "kind", "price_minor"],
		as_dict=True)
	if not exc:
		frappe.throw(_("Price exception {0} not found.").format(name), PolicyRefused)
	if exc.property != res.property:
		frappe.throw(_("Price exception {0} is another hotel's.").format(name), PolicyRefused)
	if exc.status not in ("Approved", "Used"):
		frappe.throw(_("Price exception {0} is {1}, not approved.").format(name, _(exc.status)),
		             PolicyRefused)
	if exc.reservation and not res.is_new() and exc.reservation != res.name:
		frappe.throw(_("Price exception {0} belongs to booking {1}.").format(name, exc.reservation),
		             PolicyRefused)
	if exc.reservation and res.is_new():
		frappe.throw(_("Price exception {0} was already used.").format(name), PolicyRefused)
	free = (res.get("market_segment") or "") in FREE_SEGMENTS
	if free != (exc.kind == "Complimentary or house use"):
		frappe.throw(_("Price exception {0} is for {1}.").format(name, _(exc.kind)), PolicyRefused)
	for r in _stay_rows(res):
		if not (getdate(exc.stay_from) <= getdate(r.stay_date) <= getdate(exc.stay_to)):
			frappe.throw(_("Price exception {0} does not cover {1}.").format(name, r.stay_date),
			             PolicyRefused)
	return exc


def mark_used(res) -> None:
	"""Reservation.on_update: the exception now belongs to this booking."""
	name = res.flags.get("use_price_exception")
	if not name:
		return
	exc = frappe.get_doc("Price Exception", name)
	if exc.reservation != res.name or exc.status != "Used":
		exc.reservation, exc.status = res.name, "Used"
		exc.flags.exception_step = True
		exc.save(ignore_permissions=True)


def _exc(name):
	from kamra.crs import assert_property_access
	doc = frappe.get_doc("Price Exception", name)
	assert_property_access(doc.property)
	return doc


@frappe.whitelist(methods=["POST"])
@require_perm("Price Exception", "request_price_exceptions")
def request_exception(property: str, stay_from: str, stay_to: str, reason: str,
                      decision_ref: str, kind: str = "Stay price", reservation: str | None = None,
                      category: str | None = None, rate_plan: str | None = None,
                      price_minor: int = 0) -> dict:
	from kamra.crs import assert_property_access
	assert_property_access(property)
	doc = frappe.get_doc({"doctype": "Price Exception", "property": property, "kind": kind,
	                      "stay_from": stay_from, "stay_to": stay_to, "reason": reason,
	                      "decision_ref": decision_ref, "reservation": reservation,
	                      "category": category, "rate_plan": rate_plan,
	                      "price_minor": int(price_minor or 0)})
	doc.insert(ignore_permissions=True)  # the endpoint's permission is the gate
	return {"exception": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("Price Exception", "approve_price_exceptions")
def approve_exception(exception: str) -> dict:
	doc = _exc(exception)
	if doc.status != "Requested":
		frappe.throw(_("Only a requested exception is approved."))
	if frappe.session.user == doc.requested_by:
		frappe.throw(_("An exception is approved by someone other than who asked for it."),
		             frappe.PermissionError)
	doc.status, doc.approved_by, doc.approved_on = "Approved", frappe.session.user, now_datetime()
	doc.flags.exception_step = True
	doc.save(ignore_permissions=True)  # the endpoint's permission is the gate
	from kamra.savings import log_action
	log_action("price_exception_approved", "Price Exception", doc.name, property=doc.property,
	           rationale=f"{doc.decision_ref}: {doc.reason}")
	return {"exception": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("Price Exception", "approve_price_exceptions")
def reject_exception(exception: str, reason: str) -> dict:
	doc = _exc(exception)
	if doc.status != "Requested":
		frappe.throw(_("Only a requested exception is rejected."))
	if not (reason or "").strip():
		frappe.throw(_("Say why it is rejected."))
	doc.status, doc.approved_by, doc.approved_on = "Rejected", frappe.session.user, now_datetime()
	doc.rejected_reason = reason.strip()
	doc.flags.exception_step = True
	doc.save(ignore_permissions=True)  # the endpoint's permission is the gate
	return {"exception": doc.name, "status": doc.status}
