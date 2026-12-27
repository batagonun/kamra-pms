"""KAMRA's daily close for WAFY (contract 0.4, payload of a wafy.exchange
message), built from a closed business date (phase 3, step 3-6).

Amounts are integer piasters. Each stay line groups the hotel's room nights
of that date by room type, category, plan and version, occupancy, meal plan,
kind (STAY, HU, COMP) and usage (STAY, DU), with the reference, agreed and
approved prices from each night's snapshot. A night priced before the policy
has no category: it is sent as UNMAPPED with an exception, never turned into
CIV or any other category, so WAFY shows it for mapping.

Read only. Nothing is sent from here: the caller signs and delivers."""

from __future__ import annotations

import json
from collections import defaultdict

import frappe

from kamra.entitlement_engine import MEAL_CODES, minor

CONTRACT_VERSION = "0.4"
UNMAPPED = "UNMAPPED"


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
		       r.market_segment, IFNULL(r.is_day_use, 0) AS is_day_use, r.company,
		       mp.code AS meal_code, rp.code AS plan_code, r.rate_plan,
		       nr.entitlement_category, nr.rate_plan_version, nr.price_status,
		       nr.components, nr.rate, nr.meal_amount,
		       v.version_no, v.decision_ref
		FROM `tabReservation Night Rate` nr
		JOIN `tabReservation` r ON r.name = nr.parent
		LEFT JOIN `tabRoom Type` rt ON rt.name = r.room_type
		LEFT JOIN `tabMeal Plan` mp ON mp.name = r.meal_plan
		LEFT JOIN `tabRate Plan` rp ON rp.name = r.rate_plan
		LEFT JOIN `tabRate Plan Version` v ON v.name = nr.rate_plan_version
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


def stay_lines(property: str, date: str) -> tuple[list, dict]:
	"""The stay lines and the exception counts they raise."""
	posted = _posted(property, date)
	groups: dict = {}
	exceptions: dict = defaultdict(int)
	for n in _nights(property, date):
		comp = json.loads(n.components) if n.components else None
		category = n.entitlement_category or UNMAPPED
		if category == UNMAPPED:
			exceptions["UNMAPPED_CATEGORY"] += 1
		ref = comp["reference"] if comp else None
		agreed = comp["agreed"] if comp else None
		disc = comp["discount"] if comp else {}

		def room_part(t):
			return t["accommodation"] + t["extra_bed"] + t["child"] + t["infant"] if t else None

		occupancy = int(n.adults or 0) + int(n.children or 0)
		key = (n.room_type_code or n.room_type, category, n.company if category in (
			"GRP", "TA", "SPT", "TRN") else None, n.plan_code or "", int(n.version_no or 0),
			occupancy, MEAL_CODES.get(n.meal_code, "RO"), _kind(n),
			"DU" if n.is_day_use else "STAY", n.price_status or "reference")
		line = groups.get(key)
		if line is None:
			line = groups[key] = {
				"room_type": key[0], "category": key[1], "account": key[2], "plan": key[3],
				"plan_version": key[4], "occupancy": occupancy, "rooms": 0,
				"adults": 0, "children": 0, "meal_plan": key[6], "kind": key[7],
				"reference_price": None if ref is None else 0,
				"agreed_price": None if agreed is None else 0,
				"approved_price": None if agreed is None else 0,
				"meal_reference": None if ref is None else 0,
				"meal_discount": None if ref is None else 0,
				"posted_amount": 0, "data_state": "actual", "usage": key[8],
				"price_status": key[9],
				"approval_ref": comp.get("decision_ref") if comp else None,
			}
		line["rooms"] += 1
		line["adults"] += int(n.adults or 0)
		line["children"] += int(n.children or 0)
		if ref is not None:
			line["reference_price"] += room_part(ref)
			line["meal_reference"] += ref["meals"]
			# the pricing core names a meal's discount "meal:<plan>"
			line["meal_discount"] += sum(int(v or 0) for k, v in disc.items()
			                             if k == "meals" or str(k).startswith("meal:"))
		if agreed is not None:
			line["agreed_price"] += room_part(agreed)
			line["approved_price"] += room_part(agreed)
		line["posted_amount"] += posted.pop(n.reservation, 0)  # once per stay
	return list(groups.values()), exceptions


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
		out.append({"room_type": rt.room_type_code or rt.name, "capacity": len(rooms),
		            "ooo": len(rooms & ooo), "oos": len(rooms & oos),
		            "vip_hold": len(rooms & held)})
	return out


def revenue(property: str, date: str, lines: list) -> dict:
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
	room_disc = sum((ln["reference_price"] or 0) - (ln["agreed_price"] or 0) for ln in lines)
	meal_disc = sum(ln["meal_discount"] or 0 for ln in lines)
	return {
		"room_net": minor(s["room_revenue"]), "du_net": minor(du or 0),
		"meals_net": minor(frappe.db.sql(
			"""SELECT COALESCE(SUM(fc.amount), 0) FROM `tabFolio Charge` fc
			JOIN `tabFolio` f ON f.name = fc.parent
			WHERE f.property = %(p)s AND fc.posting_date = %(d)s
			  AND fc.charge_type = 'Meal Plan'""", {"p": property, "d": date})[0][0] or 0),
		"extras_net": minor(s["fnb_revenue"] + s["other_revenue"]),
		"room_discounts": room_disc, "package_meal_discounts": meal_disc,
		"adjustments": minor(s["allowances"]), "refunds": minor(refunds or 0),
		"service": None,  # the hotels' service charge is inside the room rate here
		"tax": minor(tax or 0),
		"cash": minor(by_mode.get("Cash", 0) + by_mode.get("Foreign Cash", 0)),
		"card": minor(by_mode.get("Card", 0)),
		"credit": minor(by_mode.get("Company Credit", 0)),
		"outstanding": None,  # the city ledger aging is sent on its own
	}


def benefits(lines: list) -> tuple[list, int]:
	"""HU and COMP nights with their reference value; one without a decision
	number is counted as an exception and sent with an empty reference."""
	out, missing = [], 0
	for ln in lines:
		if ln["kind"] in ("HU", "COMP"):
			if not ln.get("approval_ref"):
				missing += ln["rooms"]
			out.append({"kind": ln["kind"], "room_type": ln["room_type"], "rooms": ln["rooms"],
			            "reference_value": ln["reference_price"],
			            "approval_ref": ln.get("approval_ref") or ""})
	return out, missing


def daily_close(property: str, date: str) -> dict:
	"""The payload for one closed business date."""
	lines, exc = stay_lines(property, date)
	given, missing = benefits(lines)
	if missing:
		exc["BENEFIT_WITHOUT_APPROVAL"] += missing
	return {
		"stay_lines": lines,
		"room_status": room_status(property, date),
		"revenue": revenue(property, date, lines),
		"benefits": given,
		"exceptions": [{"code": k, "count": v} for k, v in sorted(exc.items())],
	}
