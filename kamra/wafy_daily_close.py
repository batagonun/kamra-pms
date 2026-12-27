"""KAMRA's daily close for WAFY (contract 0.4, payload of a wafy.exchange
message), built from a closed business date (phase 3, step 3-6, and the
review of 27 Dec 2026).

Amounts are integer piasters, before service and tax except posted_amount,
which WAFY compares with its expected posting, tax and package included
(WAFY 4B). Each stay line groups the hotel's room nights of that date by
room type, category, contract party, plan and version, occupancy, meal
plan, kind (STAY, HU, COMP), usage (STAY, DU), price status and unit
prices. As in the contract's own example, reference_price, agreed_price
and approved_price are for one room night of the line, and posted_amount
is the line's total.

reference_price is what the category is due (for RPO, PO less its 20%):
the policy discount is not a deviation. agreed_price is what the night was
sold at; a difference waits on an approved exception (approval_ref).

What the contract cannot carry yet is never forced into it: a night priced
before the policy has no version, and plan_version is 1 or more, so it is
not sent as a stay line with an invented or zero version; it is counted
under UNVERSIONED_NIGHT and its money stays in revenue. An HU or COMP night
without an approval number is not sent as a benefit (approval_ref must be
a real number): it is counted under HU_WITHOUT_APPROVAL or
COMP_WITHOUT_APPROVAL, and its stay line stays needs_approval. The
proposals for both are in the project's integration-contract folder.

Read only. Nothing is sent from here: the caller validates it against the
schema (kamra.wafy_exchange.validate_schema), signs and delivers."""

from __future__ import annotations

import json
from collections import defaultdict

import frappe

from kamra.entitlement_engine import MEAL_CODES, minor

CONTRACT_VERSION = "0.4"


def _kind(r) -> str:
	if r.market_segment == "House Use":
		return "HU"
	if r.market_segment == "Complimentary":
		return "COMP"
	return "STAY"


def _nights(property: str, date: str) -> list:
	return frappe.db.sql(
		"""
		SELECT r.name AS reservation, r.room_type, rt.room_type_code, r.adults, r.children,
		       r.market_segment, IFNULL(r.is_day_use, 0) AS is_day_use,
		       mp.code AS meal_code, rp.code AS plan_code, r.rate_plan,
		       nr.entitlement_category, nr.rate_plan_version, nr.price_status,
		       nr.components, nr.rate, nr.meal_amount, nr.reference_minor,
		       nr.agreed_minor, nr.approved_minor, nr.base_minor,
		       nr.policy_discount_minor, nr.exception_discount_minor, nr.billing_status,
		       v.version_no, v.decision_ref, v.contract_party, v.price_source, v.exception_reason,
		       ca.central_code AS party_code,
		       pex.decision_ref AS exception_ref
		FROM `tabReservation Night Rate` nr
		JOIN `tabReservation` r ON r.name = nr.parent
		LEFT JOIN `tabRoom Type` rt ON rt.name = r.room_type
		LEFT JOIN `tabMeal Plan` mp ON mp.name = r.meal_plan
		LEFT JOIN `tabRate Plan` rp ON rp.name = r.rate_plan
		LEFT JOIN `tabRate Plan Version` v ON v.name = nr.rate_plan_version
		LEFT JOIN `tabCorporate Account` ca ON ca.name = v.contract_party
		LEFT JOIN `tabPrice Exception` pex ON pex.name = r.price_exception
		  AND pex.status IN ('Approved', 'Used')
		WHERE r.property = %(p)s AND nr.stay_date = %(d)s
		  AND r.status IN ('Checked In', 'Checked Out')
		""", {"p": property, "d": date}, as_dict=True)


def _posted(property: str, date: str) -> dict:
	"""Room and package-meal charges posted on the date, per stay, with
	their tax (WAFY compares the expected and actual on the same basis)."""
	rows = frappe.db.sql(
		"""
		SELECT COALESCE(fc.reservation, f.reservation) AS reservation,
		       SUM(fc.amount + IFNULL(fc.gst_amount, 0)) AS total
		FROM `tabFolio Charge` fc JOIN `tabFolio` f ON f.name = fc.parent
		WHERE f.property = %(p)s AND fc.posting_date = %(d)s
		  AND fc.charge_type IN ('Room', 'Meal Plan') AND IFNULL(fc.void_reason, '') = ''
		GROUP BY COALESCE(fc.reservation, f.reservation)
		""", {"p": property, "d": date}, as_dict=True)
	return {r.reservation: minor(r.total or 0) for r in rows}


def _approval_ref(n) -> str | None:
	"""The documented approval a line carries: the price exception's decision
	number, or a version approved as a local exception. Three characters at
	least, as the contract asks; anything shorter is no number."""
	ref = (n.exception_ref or "").strip()
	if not ref and n.price_source == "Local exception":
		ref = (n.exception_reason or "").split(":")[0].strip()
	return ref if len(ref) >= 3 else None


def stay_lines(property: str, date: str) -> tuple[list, dict, int]:
	"""The stay lines, the exception counts they raise, and the categories'
	own room discounts on the date (the policy layer, all lines together)."""
	posted = _posted(property, date)
	groups: dict = {}
	exceptions: dict = defaultdict(int)
	policy_room = 0
	for n in _nights(property, date):
		kind = _kind(n)
		if n.price_status == "contract":
			# a team's contract night (kamra.teams): contract 0.4 has no line for a
			# contract price or for a night not billed, so it is counted, never
			# dropped or sent under a made-up version; its money is in revenue.
			# The hotel daily for WAFY 04 carries it in full.
			exceptions["CNB_NIGHT" if n.billing_status == "CNB" else "CONTRACT_NIGHT"] += 1
			continue
		if not n.rate_plan_version or not n.version_no:
			# priced before the policy, or outside any version: no version to send
			exceptions["UNVERSIONED_NIGHT"] += 1
			continue
		comp = json.loads(n.components) if n.components else {}
		ref_parts = comp.get("reference") or {}
		policy = comp.get("policy_discount") or comp.get("discount") or {}
		status = n.price_status or "reference"
		approval = _approval_ref(n)
		if kind in ("HU", "COMP") and status != "approved_exception":
			status = "needs_approval"
		if status == "approved_exception" and not approval:
			status = "needs_approval"  # approved without a number the contract can carry
			exceptions["EXCEPTION_WITHOUT_NUMBER"] += 1
		if status in ("needs_approval",):
			exceptions["PRICE_NEEDS_APPROVAL"] += 1
		if n.price_source == "Local exception":
			exceptions["LOCAL_EXCEPTION_VERSION"] += 1
		# the package meals before the category's own discount: with
		# meal_discount it gives what the category is due (proposal P-5)
		meal_ref = int((comp.get("base") or ref_parts).get("meals") or 0)
		meal_disc = sum(int(v or 0) for k, v in policy.items()
		                if k == "meals" or str(k).startswith("meal:"))
		extra_disc = int(policy.get("extra_bed") or 0) + int(policy.get("child") or 0)
		policy_room += int(n.policy_discount_minor or 0) - meal_disc
		reference = int(n.reference_minor or 0)
		agreed = 0 if kind in ("HU", "COMP") else int(n.agreed_minor or 0)
		approved = int(n.approved_minor or 0) if status not in ("needs_approval", "rejected") else None
		occupancy = max(1, int(n.adults or 0) + int(n.children or 0))
		# the party as WAFY knows it (its contract_account code); a party with no
		# code yet is sent as KAMRA names it and counted, for mapping (P-9)
		account = (n.party_code or n.contract_party) if n.contract_party else None
		if n.contract_party and not n.party_code:
			exceptions["UNMAPPED_PARTY"] += 1
		key = (n.room_type_code or n.room_type, n.entitlement_category, account,
		       n.plan_code or n.rate_plan or "", int(n.version_no), occupancy,
		       MEAL_CODES.get(n.meal_code, "RO"), kind, "DU" if n.is_day_use else "STAY",
		       status, reference, agreed, approved, approval, meal_ref, meal_disc, extra_disc)
		line = groups.get(key)
		if line is None:
			line = groups[key] = {
				"room_type": key[0], "category": key[1], "account": account, "plan": key[3],
				"plan_version": key[4], "occupancy": occupancy, "rooms": 0,
				"adults": 0, "children": 0, "meal_plan": key[6], "kind": kind,
				"reference_price": reference, "agreed_price": agreed,
				"approved_price": approved, "price_status": status,
				"approval_ref": approval, "meal_reference": meal_ref,
				"meal_discount": meal_disc, "extra_discount": extra_disc,
				"posted_amount": 0, "data_state": "actual", "usage": key[8],
			}
		line["rooms"] += 1
		line["adults"] += int(n.adults or 0)
		line["children"] += int(n.children or 0)
		line["posted_amount"] += posted.pop(n.reservation, 0)  # once per stay
	return list(groups.values()), exceptions, policy_room


def room_status(property: str, date: str) -> list:
	from kamra.room_night_history import out_of_order_on, out_of_service_on
	ooo, oos = out_of_order_on(property, date), out_of_service_on(property, date)
	held = {b.room for b in frappe.get_all("Room Block", filters={
		"property": property, "block_status": "Active", "reason": "VIP Hold",
		"from_date": ("<=", date), "to_date": (">", date)}, fields=["room"])}
	out = []
	for rt in frappe.get_all("Room Type", filters={"property": property},
	                         fields=["name", "room_type_code"], order_by="room_type_code"):
		rooms = set(frappe.get_all("Room", filters={"room_type": rt.name}, pluck="name"))
		if not rooms:
			continue
		# each room once: out of order, then out of service, then a VIP hold
		out.append({"room_type": rt.room_type_code or rt.name, "capacity": len(rooms),
		            "ooo": len(rooms & ooo), "oos": len((rooms & oos) - ooo),
		            "vip_hold": len((rooms & held) - ooo - oos)})
	return out


def revenue(property: str, date: str, lines: list, policy_room: int = 0) -> dict:
	from kamra.cashier import collections
	from kamra.reports import _day_stats
	total_rooms = frappe.db.count("Room", {"property": property}) or 0
	s = _day_stats(property, date, total_rooms)
	cash_in = collections(property, date, date)
	by_mode = {m["mode"]: m["total"] for m in cash_in["modes"]}
	du = frappe.db.sql(
		"""
		SELECT COALESCE(SUM(fc.amount), 0) FROM `tabFolio Charge` fc
		JOIN `tabFolio` f ON f.name = fc.parent
		JOIN `tabReservation` r ON r.name = COALESCE(fc.reservation, f.reservation)
		WHERE f.property = %(p)s AND fc.posting_date = %(d)s AND fc.charge_type = 'Room'
		  AND IFNULL(r.is_day_use, 0) = 1
		""", {"p": property, "d": date})[0][0]
	tax = frappe.db.sql(
		"""
		SELECT COALESCE(SUM(fc.gst_amount), 0) FROM `tabFolio Charge` fc
		JOIN `tabFolio` f ON f.name = fc.parent
		WHERE f.property = %(p)s AND fc.posting_date = %(d)s
		""", {"p": property, "d": date})[0][0]
	refunds = frappe.db.sql(
		"""
		SELECT COALESCE(SUM(ABS(fp.amount)), 0) FROM `tabFolio Payment` fp
		JOIN `tabFolio` f ON f.name = fp.parent
		WHERE f.property = %(p)s AND fp.payment_kind = 'Refund' AND DATE(fp.creation) = %(d)s
		""", {"p": property, "d": date})[0][0]
	# the categories' own discounts as approved (RPO 20%), for the rooms of
	# each line: an exception discount is not among them (proposal P-7)
	room_disc = policy_room
	meal_disc = sum((ln["meal_discount"] or 0) * ln["rooms"] for ln in lines)
	meals = minor(frappe.db.sql(
		"""SELECT COALESCE(SUM(fc.amount), 0) FROM `tabFolio Charge` fc
		JOIN `tabFolio` f ON f.name = fc.parent
		WHERE f.property = %(p)s AND fc.posting_date = %(d)s
		  AND fc.charge_type = 'Meal Plan'""", {"p": property, "d": date})[0][0] or 0)
	return {
		"room_net": minor(s["room_revenue"]), "du_net": minor(du or 0),
		"meals_net": meals,
		# outside the package: the package meals are in meals_net, once (review 2.5)
		"extras_net": minor(s["fnb_revenue"] + s["other_revenue"]) - meals,
		"room_discounts": room_disc, "package_meal_discounts": meal_disc,
		"adjustments": minor(s["allowances"]), "refunds": minor(refunds or 0),
		"service": None,  # the hotels' service charge is inside the room rate here
		"tax": minor(tax or 0),
		"cash": minor(by_mode.get("Cash", 0) + by_mode.get("Foreign Cash", 0)),
		"card": minor(by_mode.get("Card", 0)),
		"credit": minor(by_mode.get("Company Credit", 0)),
		"outstanding": None,  # the city ledger aging is sent on its own
	}


def benefits(lines: list) -> tuple[list, dict]:
	"""HU and COMP nights with their reference value, each under its approval
	number. One without a number is not sent as a benefit, since the
	contract needs a real number: it is counted as an exception instead."""
	out, missing = [], defaultdict(int)
	for ln in lines:
		if ln["kind"] in ("HU", "COMP"):
			if not ln.get("approval_ref"):
				missing[f"{ln['kind']}_WITHOUT_APPROVAL"] += ln["rooms"]
				continue
			out.append({"kind": ln["kind"], "room_type": ln["room_type"], "rooms": ln["rooms"],
			            "reference_value": ln["reference_price"] * ln["rooms"],
			            "approval_ref": ln["approval_ref"]})
	return out, missing


def daily_close(property: str, date: str) -> dict:
	"""The payload for one closed business date."""
	lines, exc, policy_room = stay_lines(property, date)
	given, missing = benefits(lines)
	for k, v in missing.items():
		exc[k] += v
	return {
		"stay_lines": lines,
		"room_status": room_status(property, date),
		"revenue": revenue(property, date, lines, policy_room),
		"benefits": given,
		"exceptions": [{"code": k, "count": v} for k, v in sorted(exc.items())],
	}
