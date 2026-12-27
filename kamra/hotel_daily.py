"""The hotel daily sent to the central office (WAFY 04, spec revision 04.2,
agreed between the WAFY and KAMRA sides on 27 Dec 2026, not yet approved by
management): «اليومية الفندقية المرسلة للإدارة المركزية».

One fixed snapshot per closed business date is taken when the night audit
closes it. Every output (the XLSX WAFY imports, the PDF and PNG pages for
WhatsApp and fax, the print preview) is drawn from that snapshot alone and
never from the hotel's state today, so a reissue is identical. A change
after the close is a new revision, prepared by one person and approved by
another; the original stays as it was.

The fields follow the spec's stable identifiers (section.field[.type][.cat]
[.state]) with WAFY's codes. No guest or trainee name, ID number or room
number is in it. A count KAMRA knows is written, zero included; what it
does not know (the service inside a room price with no service line) is left
empty, with its basis.

Sending is by hand in phase 1: nothing here sends anything."""

from __future__ import annotations

import base64
import os
import hashlib
import html
import io
import json
import shutil
import subprocess
import tempfile
import unicodedata
from collections import defaultdict
from datetime import timezone

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, getdate, now_datetime

from kamra.authz import require_perm
from kamra.crs import assert_property_access
from kamra.entitlement_engine import minor

VERSION, SPEC_REV = "04", "04.2"
IN_HASH = ("ID.VERSION", "ID.SPEC_REV", "ID.HOTEL", "ID.BUSINESS_DATE", "ID.DAILY_NO", "ID.REVISION",
           "ID.CATALOG_REV", "ID.CLOSED_AT")
APPROVERS = {"Hotel Admin", "System Manager"}
ROLE_ORDER = ("Hotel Admin", "Night Auditor", "Front Office Manager", "Revenue Manager", "Finance",
              "Front Desk", "System Manager")
MEALS = {"BB": "B", "HB": "BD", "FB": "BLD", "AP": "BLD", "RO": ""}


# ------------------------------------------------------------ the fingerprint


def canonical(value, kind: str):
	"""A value as text for the fingerprint (spec 9.2): integers and piasters
	in decimals, dates and UTC times as written, text NFC and trimmed, the
	unknown null."""
	if value is None or value == "":
		return None
	if kind in ("int", "minor"):
		return str(int(value))
	if kind == "text":
		return unicodedata.normalize("NFC", str(value)).strip()
	return str(value)


def fingerprint(values: dict, *, figures_only: bool = False) -> str:
	"""SHA-256 of the canonical JSON (spec 9.3): the map's fields and the
	identity fields marked for it, keys by code point, values as strings."""
	body = {k: canonical(v, t) for k, (v, t) in values.items()
	        if (k in IN_HASH or not k.startswith("ID.")) and not (figures_only and t == "text")}
	text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


def split_inclusive(gross_minor: int, service_pct: float, tax_pct: float, tax_on_service: bool = True) -> dict:
	"""WAFY 04.2's rule for a hotel that gives one inclusive figure (the
	manual template): the net, then the service on it, then the tax on the
	net (and on the service when the hotel taxes it), each to the piaster,
	half away from zero, the rounding left in the tax."""
	from decimal import ROUND_HALF_UP, Decimal
	s, t = Decimal(str(service_pct)) / 100, Decimal(str(tax_pct)) / 100
	factor = (1 + s) * (1 + t) if tax_on_service else (1 + s + t)
	q = lambda d: int(d.quantize(Decimal(1), rounding=ROUND_HALF_UP))
	net = q(Decimal(gross_minor) / factor)
	service = q(net * s)
	tax = gross_minor - net - service
	return {"net": net, "service": service, "tax": tax}


# ------------------------------------------------------------ what the night was


def _utc(dt) -> str | None:
	if not dt:
		return None
	d = get_datetime(dt)
	from frappe.utils import get_system_timezone
	from zoneinfo import ZoneInfo
	if d.tzinfo is None:
		d = d.replace(tzinfo=ZoneInfo(get_system_timezone()))
	return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _role(user: str) -> str:
	roles = set(frappe.get_roles(user))
	return next((r for r in ROLE_ORDER if r in roles), "User")


def _type_codes(property: str) -> dict:
	"""Each room type of the hotel with the code WAFY knows it by; one with no
	WAFY code yet goes under its own code and is reported as unmapped."""
	out = {}
	for rt in frappe.get_all("Room Type", filters={"property": property},
	                         fields=["name", "room_type_code", "central_code", "room_type_name"],
	                         order_by="room_type_code asc"):
		out[rt.name] = frappe._dict(code=(rt.central_code or rt.room_type_code or rt.name).strip(),
		                            local=rt.room_type_code or rt.name, mapped=bool(rt.central_code),
		                            label=rt.room_type_name or rt.room_type_code)
	return out


def _stays(property: str, date: str) -> list:
	"""The overnight stays of the night with their night row: room, type,
	category, kind (HU, COMP, CNB or sold), adults and children."""
	return frappe.db.sql(
		"""
		SELECT r.name, r.room, r.room_type, r.adults, IFNULL(r.children, 0) AS children,
		       r.market_segment, r.group_booking, nr.entitlement_category, nr.billing_status,
		       nr.members, nr.exempt_minor, nr.policy_discount_minor, nr.exception_discount_minor,
		       nr.components, nr.price_status
		FROM `tabReservation` r
		LEFT JOIN `tabReservation Night Rate` nr ON nr.parent = r.name AND nr.parenttype = 'Reservation'
		  AND nr.stay_date = %(d)s
		WHERE r.property = %(p)s AND r.status IN ('Checked In', 'Checked Out')
		  AND IFNULL(r.is_day_use, 0) = 0 AND r.check_in_date <= %(d)s AND r.check_out_date > %(d)s
		""", {"p": property, "d": date}, as_dict=True)


def _day_uses(property: str, date: str) -> list:
	return frappe.db.sql(
		"""SELECT r.room_type, r.adults, IFNULL(r.children, 0) AS children FROM `tabReservation` r
		WHERE r.property = %(p)s AND r.status IN ('Checked In', 'Checked Out') AND IFNULL(r.is_day_use, 0) = 1
		  AND r.check_in_date = %(d)s""", {"p": property, "d": date}, as_dict=True)


def _kind(s) -> str | None:
	if s.billing_status == "CNB":
		return "CNB"
	if s.market_segment == "House Use":
		return "HU"
	if s.market_segment == "Complimentary":
		return "COMP"
	return None


def _charges(property: str, date: str) -> dict:
	"""The day's posted lines by kind, in piasters: what the bill says."""
	rows = frappe.db.sql(
		"""
		SELECT fc.charge_type, IFNULL(r.is_day_use, 0) AS du, IFNULL(fc.description, '') AS description,
		       SUM(fc.amount) AS amount, SUM(IFNULL(fc.gst_amount, 0)) AS tax
		FROM `tabFolio Charge` fc JOIN `tabFolio` f ON f.name = fc.parent
		LEFT JOIN `tabReservation` r ON r.name = COALESCE(NULLIF(fc.reservation, ''), f.reservation)
		WHERE f.property = %(p)s AND fc.posting_date = %(d)s AND IFNULL(fc.void_reason, '') = ''
		  AND fc.charge_type NOT IN ('Opening Balance')
		GROUP BY fc.charge_type, IFNULL(r.is_day_use, 0), IFNULL(fc.description, '')
		""", {"p": property, "d": date}, as_dict=True)
	return rows


def build(property: str, date: str, daily_no: int, revision: int, closed_at) -> dict:
	"""The night's values, each (value, kind), in the spec's identifiers."""
	from kamra.room_night_history import out_of_order_on, out_of_service_on
	from kamra.settings import get_setting
	date = str(getdate(date))
	v: dict = {}

	def put(key, value, kind):
		v[key] = (value, kind)

	types = _type_codes(property)
	unmapped = []
	put("ID.FORMAT", "WAFY", "code")
	put("ID.VERSION", VERSION, "code")
	put("ID.SPEC_REV", SPEC_REV, "code")
	hotel = (get_setting(property, "central_property_code") or "").strip()
	put("ID.HOTEL", hotel or None, "code")
	if not hotel:
		unmapped.append(("HOTEL", property, "no WAFY hotel code"))
	put("ID.HOTEL_NAME", frappe.db.get_value("Property", property, "property_name"), "text")
	put("ID.BUSINESS_DATE", date, "date")
	put("ID.REPORT_DATE", str(add_days(date, 1)), "date")
	put("ID.DAILY_NO", daily_no, "int")
	# the number runs on and never restarts; the year is shown beside it
	# (Batagonun, 27 Dec 2026). Derived, outside the fingerprint.
	put("ID.DAILY_CODE", f"{getdate(date).year}/{int(daily_no):06d}", "code")
	put("ID.REVISION", revision, "int")
	rev = frappe.defaults.get_global_default(f"kamra_catalog_rev:{property}")
	put("ID.CATALOG_REV", rev or None, "int")
	put("ID.CLOSED_AT", _utc(closed_at), "time")
	put("ID.SOURCE", "kamra", "code")

	# ---- rooms, each counted once (spec 6.7): OOO, occupied, OOS, HU block, VIP
	rooms = frappe.get_all("Room", filters={"property": property}, fields=["name", "room_type",
	                                                                       "service_reason", "service_until"])
	ooo = set(out_of_order_on(property, date))
	oos = set(out_of_service_on(property, date))
	stays = _stays(property, date)
	occupied = {s.room for s in stays if s.room}
	blocks = defaultdict(set)
	block_rows = frappe.db.sql(
		"""SELECT reason, room, from_date, to_date, IFNULL(note, '') AS note FROM `tabRoom Block`
		WHERE property = %(p)s AND block_status = 'Active' AND from_date <= %(d)s AND to_date > %(d)s""",
		{"p": property, "d": date}, as_dict=True)
	for b in block_rows:
		blocks[b.reason].add(b.room)
	oos = oos - ooo - occupied
	hub = blocks["House Use"] - ooo - occupied - oos
	vip = blocks["VIP Hold"] - ooo - occupied - oos - hub
	by_type = defaultdict(list)
	for r in rooms:
		by_type[r.room_type].append(r)
	room_type_of = {r.name: r.room_type for r in rooms}
	occ_rooms_by_type = defaultdict(set)
	for s in stays:
		occ_rooms_by_type[s.room_type].add(s.room or s.name)
	du = defaultdict(lambda: [0, 0, 0])
	for d in _day_uses(property, date):
		du[d.room_type][0] += 1
		du[d.room_type][1] += cint(d.adults)
		du[d.room_type][2] += cint(d.children)
	for rt, t in types.items():
		names = {r.name for r in by_type.get(rt, [])}
		if not names and not occ_rooms_by_type.get(rt):
			continue
		if not t.mapped:
			unmapped.append(("ROOM_TYPE", t.local, "no WAFY room type code"))
		c = t.code
		phy, o = len(names), len(names & ooo)
		occ = len(occ_rooms_by_type.get(rt, set()))
		put(f"RM.PHY.{c}", phy, "int")
		put(f"RM.OOO.{c}", o, "int")
		put(f"RM.CAP.{c}", phy - o, "int")
		put(f"RM.OCC.{c}", occ, "int")
		put(f"RM.OOS.{c}", len(names & oos), "int")
		put(f"RM.HUB.{c}", len(names & hub), "int")
		put(f"RM.VIP.{c}", len(names & vip), "int")
		put(f"RM.VAC.{c}", max(phy - o - occ - len(names & oos) - len(names & hub) - len(names & vip), 0), "int")
		put(f"RM.DU.{c}", du[rt][0], "int")
		put(f"RM.DU_A.{c}", du[rt][1], "int")
		put(f"RM.DU_C.{c}", du[rt][2], "int")

	# ---- rooms and persons per category, «of which» HU, COMP, CNB (spec 8.3)
	cat = defaultdict(lambda: [0, 0, 0])
	use = defaultdict(lambda: [0, 0, 0])
	seen_room = set()
	for s in stays:
		code = types[s.room_type].code if s.room_type in types else s.room_type
		cc = s.entitlement_category or "NOCAT"
		adults = cint(s.members) if s.price_status == "contract" and s.members else cint(s.adults)
		children = 0 if s.price_status == "contract" else cint(s.children)
		key = (code, cc)
		room_key = s.room or s.name
		if room_key not in seen_room:  # a room is one room, whatever its bookings
			cat[key][0] += 1
			seen_room.add(room_key)
		cat[key][1] += adults
		cat[key][2] += children
		k = _kind(s)
		if k:
			use[(code, cc, k)][0] += 1
			use[(code, cc, k)][1] += adults
			use[(code, cc, k)][2] += children
	for (c, cc), (r, a, ch) in sorted(cat.items()):
		put(f"CAT.R.{c}.{cc}", r, "int")
		put(f"CAT.A.{c}.{cc}", a, "int")
		put(f"CAT.C.{c}.{cc}", ch, "int")
	for (c, cc, k), (r, a, ch) in sorted(use.items()):
		put(f"USE.R.{c}.{cc}.{k}", r, "int")
		put(f"USE.A.{c}.{cc}.{k}", a, "int")
		put(f"USE.C.{c}.{cc}.{k}", ch, "int")

	# ---- contract stays, no names (spec 8.4)
	_contracts(property, date, stays, put, unmapped)

	# ---- revenue as the bill carries it (spec 8.5)
	_revenue(property, date, stays, put)

	# ---- exceptions and notes (spec 8.6)
	n_by_type = defaultdict(int)
	reasons = defaultdict(lambda: [0, None, None])
	maint = {b.room: b for b in block_rows if b.reason == "Maintenance"}
	for r in rooms:
		if r.name not in ooo:
			continue
		b = maint.get(r.name)
		why = (b.note if b else r.service_reason) or None
		since = str(b.from_date) if b else None
		until = str(add_days(b.to_date, 0)) if b else (str(r.service_until) if r.service_until else None)
		reasons[(r.room_type, why, since, until)][0] += 1
	for (rt, why, since, until), (count, _a, _b) in sorted(reasons.items(), key=lambda x: str(x[0])):
		c = types[rt].code if rt in types else rt
		n_by_type[c] += 1
		n = n_by_type[c]
		put(f"EX.OOO.{c}.{n}.ROOMS", count, "int")
		put(f"EX.OOO.{c}.{n}.REASON", why, "text")
		put(f"EX.OOO.{c}.{n}.SINCE", since, "date")
		put(f"EX.OOO.{c}.{n}.UNTIL", until, "date")
	for i, (kind, local, why) in enumerate(unmapped, start=1):
		put(f"EX.UNMAPPED.{i}.KIND", kind, "code")
		put(f"EX.UNMAPPED.{i}.LOCAL", local, "code")
		put(f"EX.UNMAPPED.{i}.REASON", why, "text")
	put("EX.NOTE", None, "text")
	return v


def _contracts(property, date, stays, put, unmapped) -> None:
	from kamra import teams
	gbs = frappe.get_all("Group Booking", filters={"property": property, "group_contract": ("is", "set"),
	                                              "status": ("!=", "Cancelled"), "check_in_date": ("<=", date),
	                                              "check_out_date": (">", date)},
	                     fields=["name", "company", "group_contract", "team", "planned_members", "check_in_date"])
	per = defaultdict(lambda: defaultdict(int))
	info = {}
	for gb in gbs:
		acct = frappe.db.get_value("Corporate Account", gb.company, "central_code") if gb.company else None
		if not acct:
			unmapped.append(("ACCOUNT", gb.company or gb.name, "no WAFY account code"))
			acct = gb.company or gb.name
		c = frappe.get_doc("Group Contract", gb.group_contract)
		info[acct] = (c.category, c.name, c)
		exempt = teams.exempt_nights(c, gb.team, date, add_days(date, 1))
		full = c.exemption_scope == "Full package"
		ms = teams._members(gb.name)
		counted = [m for m in ms if teams._counts(m, date)]
		present = [m for m in counted if m.arrived_at and getdate(m.arrived_at) <= getdate(date)]
		p = per[acct]
		p["CONTRACTED"] += cint(gb.planned_members)
		p["EXPECTED"] += sum(1 for m in ms if m.status == "Expected" and getdate(m.departure_date) > getdate(date))
		p["PRESENT"] += len(present)
		p["N_ACTUAL"] += len(present)
		ex = date in exempt
		p["N_EXEMPT"] += len(counted) if ex else 0
		p["N_BILLED"] += 0 if ex else len(counted)
		p["ROOMS"] += len({s.room for s in stays if s.group_booking == gb.name and s.room})
		cum = [n for m in ms for n in teams._nights(m.arrival_date, min(getdate(m.departure_date),
		                                                                getdate(add_days(date, 1))))
		       if teams._counts(m, n)]
		all_ex = teams.exempt_nights(c, gb.team, gb.check_in_date, add_days(date, 1))
		p["CUM_ACTUAL"] += sum(1 for m in ms if m.arrived_at for n in teams._nights(
			max(getdate(m.arrival_date), getdate(m.arrived_at)), min(getdate(m.departure_date),
			                                                           getdate(add_days(date, 1)))) if teams._counts(m, n))
		p["CUM_EXEMPT"] += sum(1 for n in cum if n in all_ex)
		p["CUM_BILLED"] += sum(1 for n in cum if n not in all_ex)
		plan = teams._meal_plan(c, property)
		code = (frappe.db.get_value("Meal Plan", plan, "code") or "") if plan else ""
		meals = MEALS.get(code.upper(), "X" if code else "")
		for meal in meals:
			p[f"MEALS_{'EXEMPT' if ex and full else 'BILLED'}.{meal}"] += len(counted)
	for acct in sorted(per):
		category, contract, _c = info[acct]
		put(f"CT.CAT.{acct}", category, "code")
		put(f"CT.CONTRACT.{acct}", contract, "code")
		for k in ("ROOMS", "CONTRACTED", "EXPECTED", "PRESENT", "N_ACTUAL", "N_BILLED", "N_EXEMPT",
		          "CUM_ACTUAL", "CUM_BILLED", "CUM_EXEMPT"):
			put(f"CT.{k}.{acct}", per[acct][k], "int")
		for kind in ("BILLED", "EXEMPT"):
			for meal in "BLDX":
				val = per[acct].get(f"MEALS_{kind}.{meal}", 0)
				if val:
					put(f"CT.MEALS_{kind}.{acct}.{meal}", val, "int")


def _revenue(property, date, stays, put) -> None:
	"""The day's revenue as posted (basis reported): the package meals once,
	in meals; the service as its own lines; the tax as charged; approved
	settlements of earlier nights apart, never in the day's revenue."""
	adj = frappe.get_all("Contract Adjustment", filters={"property": property, "status": "Approved",
	                                                       "posting_date": date},
	                     fields=["name", "amount_minor", "nights", "group_contract"])
	stay = meals = extras = du = service = tax = 0.0
	adj_net = adj_tax = 0.0
	keys = {f"contract-adjustment:{a.name}" for a in adj}
	for r in _charges(property, date):
		amt, t = flt(r.amount), flt(r.tax)
		if r.charge_type == "Rate Adjustment" and any(k.split(":")[1] in r.description for k in keys):
			adj_net += amt
			adj_tax += t
			continue
		tax += t
		if r.charge_type == "Room Levy":
			service += amt
		elif r.charge_type in ("Room", "Rate Adjustment", "Extra Guests", "Discount", "Allowance"):
			if r.du:
				du += amt
			else:
				stay += amt
		elif r.charge_type == "Meal Plan":
			meals += amt
		else:
			extras += amt
	parts = {"STAY_NET": minor(stay), "MEALS_NET": minor(meals), "EXTRAS_NET": minor(extras),
	         "DU_NET": minor(du), "SERVICE": minor(service), "TAX": minor(tax)}
	levy_pct = flt(frappe.db.get_value("Property", property, "room_levy_percent"))
	for k, val in parts.items():
		put(f"REV.{k}", val, "minor")
		put(f"REV.BASIS.{k}", "reported", "code")
	if not levy_pct and not service:
		put("REV.SERVICE", None, "minor")
		put("REV.BASIS.SERVICE", "in_stay", "code")
	put("REV.GROSS", sum(x for x in parts.values()), "minor")
	put("REV.BASIS.GROSS", "reported", "code")
	pol_stay = pol_meals = exc = exempt = 0
	for s in stays:
		comp = json.loads(s.components or "{}") if s.components else {}
		pol = comp.get("policy_discount") or comp.get("discount") or {}
		m = sum(int(x or 0) for k, x in pol.items() if k == "meals" or str(k).startswith("meal:"))
		pol_meals += m
		pol_stay += cint(s.policy_discount_minor) - m
		exc += cint(s.exception_discount_minor)
		if s.billing_status == "CNB":
			exempt += cint(s.exempt_minor)
	put("REV.DISC_STATUTORY_STAY", pol_stay, "minor")
	put("REV.DISC_STATUTORY_MEALS", pol_meals, "minor")
	put("REV.DISC_EXCEPTION", exc, "minor")
	put("REV.EXEMPT_VALUE", exempt, "minor")
	put("REV.BASIS.EXEMPT_VALUE", "contract_inclusive", "code")
	n = 0
	for a in adj:
		for key in json.loads(a.nights or "[]"):
			n += 1
			night = key.split("|")[-1]
			per_night = round(cint(a.amount_minor) / max(len(json.loads(a.nights or "[]")), 1))
			put(f"EX.ADJ.{n}.NIGHT", night, "date")
			put(f"EX.ADJ.{n}.AMOUNT", per_night, "minor")
			put(f"EX.ADJ.{n}.REF", a.name, "code")


def totals(values: dict) -> dict:
	"""The check rows (spec 8.8), recomputed from the values."""
	out = defaultdict(int)
	for k, (val, t) in values.items():
		if t not in ("int", "minor") or val is None:
			continue
		parts = k.split(".")
		if parts[0] == "RM":
			out[f"TOT.RM.{parts[1]}"] += int(val)
		elif parts[0] == "CAT" and parts[1] == "R":
			out[f"TOT.CAT.R.{parts[3]}"] += int(val)
	if "REV.GROSS" in values:
		out["TOT.REV.GROSS"] = int(values["REV.GROSS"][0] or 0)
	return dict(out)


def checks(values: dict) -> list[str]:
	"""The spec's closed conditions; each broken one, in words."""
	bad = []
	g = lambda k: int(values.get(k, (0, "int"))[0] or 0)
	types = {k.split(".", 2)[2] for k in values if k.startswith("RM.PHY.")}
	for c in types:
		if g(f"RM.PHY.{c}") != g(f"RM.CAP.{c}") + g(f"RM.OOO.{c}"):
			bad.append(f"RM.PHY.{c} != RM.CAP + RM.OOO")
		if g(f"RM.CAP.{c}") != sum(g(f"RM.{x}.{c}") for x in ("OCC", "OOS", "HUB", "VIP", "VAC")):
			bad.append(f"RM.CAP.{c} != OCC + OOS + HUB + VIP + VAC")
		if g(f"RM.OCC.{c}") != sum(int(val or 0) for k, (val, _t) in values.items() if k.startswith(f"CAT.R.{c}.")):
			bad.append(f"RM.OCC.{c} != sum CAT.R.{c}.*")
	for k, (val, _t) in values.items():
		if k.startswith("USE.R."):
			_u, _r, c, cc, _k = k.split(".")
			if sum(int(x or 0) for kk, (x, _tt) in values.items() if kk.startswith(f"USE.R.{c}.{cc}.")) > g(f"CAT.R.{c}.{cc}"):
				bad.append(f"USE.R.{c}.{cc}.* > CAT.R.{c}.{cc}")
	parts = [values.get(f"REV.{k}", (None, "minor"))[0] for k in ("STAY_NET", "MEALS_NET", "EXTRAS_NET", "DU_NET",
	                                                                  "SERVICE", "TAX")]
	gross = values.get("REV.GROSS", (None, "minor"))[0]
	known = sum(int(x) for x in parts if x is not None)
	if gross is not None and (gross < known if None in parts else gross != known):
		bad.append("REV.GROSS != the sum of its parts")
	return sorted(set(bad))


# ------------------------------------------------------------ the snapshot


def _write(doc):
	doc.flags.via_daily = True
	doc.flags.ignore_permissions = True
	return doc.insert() if doc.is_new() else doc.save()


def _values(doc) -> dict:
	return {k: tuple(x) for k, x in json.loads(doc.snapshot or "{}").items()}


def _store(values: dict) -> str:
	return json.dumps({k: [val, t] for k, (val, t) in values.items()}, ensure_ascii=False)


def take_snapshot(property: str, business_date: str, audit: str | None = None) -> str:
	"""The night's daily, revision 1, taken once when the audit closes the
	date. Called again (a second audit run, a retry) it returns the one it
	took: the hotel, the date and the revision are unique."""
	business_date = str(getdate(business_date))
	key = f"{property}|{business_date}|1"
	have = frappe.db.get_value("Hotel Daily", {"daily_key": key}, "name")
	if have:
		return have
	frappe.db.sql("SELECT name FROM `tabProperty` WHERE name = %s FOR UPDATE", property)
	last = frappe.db.sql("""SELECT COALESCE(MAX(daily_no), 0) FROM `tabHotel Daily`
		WHERE property = %s AND revision = 1""", property)[0][0]
	no = cint(last) + 1
	closed = now_datetime()
	if audit:
		closed = frappe.db.get_value("Night Audit Run", audit, "modified") or closed
	user = frappe.session.user
	values = build(property, business_date, no, 1, closed)
	doc = frappe.get_doc({"doctype": "Hotel Daily", "property": property, "business_date": business_date,
	                      "daily_no": no, "revision": 1, "status": "Prepared", "spec_rev": SPEC_REV,
	                      "daily_key": key, "number_key": f"{property}|{no}|1", "audit": audit,
	                      "closed_at": closed, "prepared_by": user, "prepared_role": _role(user),
	                      "prepared_at": now_datetime(), "snapshot": _store(values)})
	try:
		_write(doc)
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
		# another run took it a moment ago: the hotel, date and revision are unique
		return frappe.db.get_value("Hotel Daily", {"daily_key": key}, "name")
	from kamra.savings import log_action
	log_action("hotel_daily_prepared", "Hotel Daily", doc.name, property,
	           rationale=f"{business_date} no. {no}")
	return doc.name


def _doc(name: str):
	doc = frappe.get_doc("Hotel Daily", name)
	assert_property_access(doc.property)
	return doc


@frappe.whitelist(methods=["POST"])
@require_perm("Night Audit Run", "run_audit")
def prepare_daily(property: str, business_date: str) -> str:
	"""Take the daily of a closed date that has none yet (a date closed
	before the daily existed, or a snapshot that failed at the audit)."""
	from kamra.business_date import get_business_date
	assert_property_access(property)
	if getdate(business_date) >= getdate(get_business_date(property)):
		frappe.throw(_("{0} is not closed yet. The daily is taken when the night audit closes it.")
		             .format(business_date))
	return take_snapshot(property, business_date)


def _approver(prepared_by: str) -> None:
	user = frappe.session.user
	if user != "Administrator" and not (APPROVERS & set(frappe.get_roles(user))):
		frappe.throw(_("Approving the daily needs a Hotel Admin."), frappe.PermissionError)
	if prepared_by == user:
		frappe.throw(_("The person who prepared the daily does not approve it."), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
@require_perm("Night Audit Run", "read")
def approve_daily(name: str) -> dict:
	"""Approve a prepared daily: its approval and fingerprint are fixed, and a
	correction it carries replaces the revision before it, which stays."""
	doc = _doc(name)
	_approver(doc.prepared_by)
	if doc.status != "Prepared":
		frappe.throw(_("Daily {0} is {1}.").format(name, doc.status))
	values = _values(doc)
	broken = checks(values)
	if broken:
		frappe.throw(_("The daily does not add up: {0}.").format("; ".join(broken)), title=_("Checks failed"))
	user = frappe.session.user
	at = now_datetime()
	values["AP.PREPARED_ROLE"] = (doc.prepared_role, "text")
	values["AP.PREPARED_USER"] = (doc.prepared_by, "code")
	values["AP.PREPARED_AT"] = (_utc(doc.prepared_at), "time")
	values["AP.APPROVED_ROLE"] = (_role(user), "text")
	values["AP.APPROVED_USER"] = (user, "code")
	values["AP.APPROVED_AT"] = (_utc(at), "time")
	if cint(doc.revision) >= 2:
		values["AP.CORRECTION_REF"] = (doc.correction_ref, "text")
		values["AP.CORRECTION_FIELDS"] = (doc.correction_fields, "text")
	values["ID.ISSUED_AT"] = (_utc(at), "time")
	doc.snapshot = _store(values)
	doc.hash, doc.hash_n = fingerprint(values), fingerprint(values, figures_only=True)
	doc.status, doc.approved_by, doc.approved_role, doc.approved_at = "Approved", user, _role(user), at
	doc.issued_at = at
	_write(doc)
	if doc.supersedes:
		old = frappe.get_doc("Hotel Daily", doc.supersedes)
		old.status, old.superseded_by = "Superseded", doc.name
		_write(old)
	from kamra.savings import log_action
	log_action("hotel_daily_approved", "Hotel Daily", name, doc.property, rationale=doc.hash_n[:16])
	return {"daily": name, "status": "Approved", "hash": doc.hash, "hash_n": doc.hash_n}


@frappe.whitelist(methods=["POST"])
@require_perm("Night Audit Run", "run_audit")
def request_correction(name: str, changes, reason: str, decision_ref: str) -> str:
	"""A corrective revision of an approved daily: the approved one stays as
	it was; the new revision carries the changed fields and waits for an
	approver other than the person who asked."""
	doc = _doc(name)
	if doc.status != "Approved":
		frappe.throw(_("Only the approved revision of a daily is corrected."))
	if len((reason or "").strip()) < 3 or len((decision_ref or "").strip()) < 3:
		frappe.throw(_("Give the reason and the decision number of the correction."))
	changes = json.loads(changes) if isinstance(changes, str) else (changes or {})
	values = {k: x for k, x in _values(doc).items() if not k.startswith(("AP.", "ID.ISSUED_AT"))}
	changed = []
	for key, val in changes.items():
		if key.startswith(("ID.", "AP.", "TOT.")):
			frappe.throw(_("{0} is not corrected by hand.").format(key))
		kind = values.get(key, (None, None))[1]
		if kind is None:
			frappe.throw(_("{0} is not a field of this daily.").format(key))
		if str(values[key][0]) != str(val):
			values[key] = (val, kind)
			changed.append(key)
	if not changed:
		frappe.throw(_("Nothing changes."))
	rev = cint(doc.revision) + 1
	values["ID.REVISION"] = (rev, "int")
	if frappe.db.exists("Hotel Daily", {"daily_key": f"{doc.property}|{doc.business_date}|{rev}"}):
		frappe.throw(_("A correction of this daily is already waiting for approval."))
	user = frappe.session.user
	new = frappe.get_doc({"doctype": "Hotel Daily", "property": doc.property,
	                      "business_date": doc.business_date, "daily_no": doc.daily_no, "revision": rev,
	                      "status": "Prepared", "spec_rev": SPEC_REV,
	                      "daily_key": f"{doc.property}|{doc.business_date}|{rev}",
	                      "number_key": f"{doc.property}|{doc.daily_no}|{rev}", "audit": doc.audit,
	                      "closed_at": doc.closed_at, "prepared_by": user, "prepared_role": _role(user),
	                      "prepared_at": now_datetime(), "supersedes": doc.name,
	                      "correction_ref": f"{decision_ref.strip()}: {reason.strip()}"[:140],
	                      "correction_reason": reason.strip(),
	                      "correction_fields": ", ".join(sorted(changed)), "snapshot": _store(values)})
	_write(new)
	from kamra.savings import log_action
	log_action("hotel_daily_correction", "Hotel Daily", new.name, doc.property, rationale=reason,
	           before_snapshot={k: _values(doc)[k][0] for k in changed},
	           after_snapshot={k: values[k][0] for k in changed})
	return new.name


@frappe.whitelist()
@require_perm("Night Audit Run", "read")
def dailies(property: str, from_date: str | None = None, to_date: str | None = None) -> list:
	assert_property_access(property)
	filters = {"property": property}
	if from_date and to_date:
		filters["business_date"] = ("between", [from_date, to_date])
	return frappe.get_all("Hotel Daily", filters=filters, order_by="business_date desc, revision desc",
	                      fields=["name", "business_date", "daily_no", "revision", "status", "hash_n",
	                              "prepared_by", "approved_by", "supersedes", "correction_fields"], limit=200)


# ------------------------------------------------------------ the outputs

AR = {
	"title": "اليومية الفندقية المرسلة للإدارة المركزية",
	"hotel": "الفندق", "date": "تاريخ العمل", "report": "تاريخ اليومية", "no": "رقم اليومية",
	"rev": "المراجعة", "model": "النموذج", "closed": "إقفال التدقيق (UTC)", "catalog": "إصدار الكتالوج",
	"page": "صفحة", "of": "من", "print": "البصمة",
	"rooms": "1. الطاقة وحالات الغرف", "cats": "2. الغرف والأفراد لكل فئة",
	"ct": "3. الإقامات التعاقدية (بلا أسماء)", "rev_t": "4. الإيرادات (جنيه)", "ex": "5. الاستثناءات والملاحظات",
	"ap": "6. الإعداد والاعتماد", "draft": "مسودة لم تُعتمد",
}
RM_COLS = [("PHY", "الفعلية"), ("OOO", "خارج الخدمة"), ("CAP", "الطاقة"), ("OCC", "المشغول"), ("OOS", "خارج البيع"),
           ("HUB", "حجب H.U"), ("VIP", "VIP"), ("VAC", "الشاغرة"), ("DU", "Day Use"), ("DU_A", "DU بالغون"),
           ("DU_C", "DU أطفال")]
CAT_COLS = [("R", "غرف"), ("A", "بالغون"), ("C", "أطفال")]
USE_KINDS = [("HU", "H.U"), ("COMP", "مجاني"), ("CNB", "CNB")]
CT_COLS = [("CAT", "الفئة"), ("CONTRACT", "العقد"), ("ROOMS", "غرف"), ("CONTRACTED", "متعاقد"),
           ("EXPECTED", "متوقع"), ("PRESENT", "موجود"), ("N_ACTUAL", "ليال فعلية"), ("N_BILLED", "مفوترة"),
           ("N_EXEMPT", "معفاة")]
REV_ROWS = [("STAY_NET", "صافي الإقامة"), ("MEALS_NET", "صافي وجبات الباقة"), ("EXTRAS_NET", "الإضافات"),
            ("DU_NET", "Day Use"), ("SERVICE", "الخدمة"), ("TAX", "الضريبة"), ("GROSS", "الإجمالي الشامل"),
            ("DISC_STATUTORY_STAY", "خصم نظامي على الإقامة"), ("DISC_STATUTORY_MEALS", "خصم نظامي على الوجبات"),
            ("DISC_EXCEPTION", "خصم استثنائي معتمد"), ("EXEMPT_VALUE", "قيمة إعفاءات CNB")]
ROWS_PER_PAGE = 22


def _layout(values: dict) -> list[tuple[str, list[str], list[list]]]:
	"""The printed sections: (title, column headings, rows); each cell is
	(text, field id or None). The same cells feed the XLSX, the PDF, the PNG
	and the print preview, so every output shows the same numbers."""
	types = sorted({k.split(".", 2)[2] for k in values if k.startswith("RM.PHY.")})
	sections = []
	rows = [[(t, None)] + [(None, f"RM.{c}.{t}") for c, _l in RM_COLS] for t in types]
	sections.append((AR["rooms"], ["النوع"] + [f"{lab} {c}" for c, lab in RM_COLS], rows))
	cats = sorted({tuple(k.split(".")[2:4]) for k in values if k.startswith("CAT.R.")})
	rows = []
	for t, cc in cats:
		row = [(t, None), (cc, None)] + [(None, f"CAT.{c}.{t}.{cc}") for c, _l in CAT_COLS]
		for kind, _l in USE_KINDS:
			row += [(None, f"USE.R.{t}.{cc}.{kind}") if f"USE.R.{t}.{cc}.{kind}" in values else ("0", None)]
		rows.append(row)
	sections.append((AR["cats"], ["النوع", "الفئة"] + [lab for _c, lab in CAT_COLS] +
	                 [f"منها {lab}" for _k, lab in USE_KINDS], rows))
	accts = sorted({k.split(".", 2)[2] for k in values if k.startswith("CT.CAT.")})
	rows = [[(a, None)] + [(None, f"CT.{c}.{a}") for c, _l in CT_COLS] for a in accts]
	if rows:
		sections.append((AR["ct"], ["الجهة"] + [lab for _c, lab in CT_COLS], rows))
	rows = [[(lab, None), (None, f"REV.{k}"), (None, f"REV.BASIS.{k}") if f"REV.BASIS.{k}" in values else ("", None)]
	        for k, lab in REV_ROWS if f"REV.{k}" in values]
	sections.append((AR["rev_t"], ["البند", "القيمة", "الأساس"], rows))
	ex = []
	for k in sorted(values):
		if k.startswith("EX.") and values[k][0] not in (None, ""):
			ex.append([(k, None), (None, k)])
	sections.append((AR["ex"], ["المعرف", "القيمة"], ex or [[("—", None), ("لا شيء", None)]]))
	ap = [[(k, None), (None, k)] for k in sorted(values) if k.startswith("AP.")]
	sections.append((AR["ap"], ["المعرف", "القيمة"], ap or [[(AR["draft"], None), ("", None)]]))
	return sections


def _shown(values: dict, key: str) -> str:
	val, t = values.get(key, (None, "int"))
	if val is None or val == "":
		return "—"
	if t == "minor":
		return f"{int(val) / 100:,.2f}"
	return str(val)


def _identity(doc, values) -> list[tuple[str, str]]:
	g = lambda k: _shown(values, k)
	return [(AR["hotel"], f"{g('ID.HOTEL')} {g('ID.HOTEL_NAME')}"), (AR["date"], g("ID.BUSINESS_DATE")),
	        (AR["report"], g("ID.REPORT_DATE")), (AR["no"], f"{g('ID.DAILY_NO')} ({g('ID.DAILY_CODE')})"),
	        (AR["rev"], g("ID.REVISION")),
	        (AR["model"], f"{g('ID.VERSION')} / {g('ID.SPEC_REV')}"), (AR["closed"], g("ID.CLOSED_AT")),
	        (AR["catalog"], g("ID.CATALOG_REV"))]


QR_VERSION = "Q1"


def qr_payload(doc) -> str | None:
	"""What the printed QR code carries (version Q1, fixed for WAFY's future
	reader): the daily's identity and both fingerprints, in this order, ASCII
	only. Nothing else: the figures are read from the page and checked against
	the fingerprint of the figures."""
	if not doc.hash:
		return None
	v = _values(doc)
	g = lambda k: str(v.get(k, (None,))[0] or "")
	return ";".join([f"WAFY04{QR_VERSION}", f"H={g('ID.HOTEL')}", f"D={g('ID.BUSINESS_DATE')}",
	                 f"N={g('ID.DAILY_NO')}", f"R={g('ID.REVISION')}", f"S={g('ID.SPEC_REV')}",
	                 f"HN={doc.hash_n}", f"HF={doc.hash}"])


def _qr(doc) -> str:
	payload = qr_payload(doc)
	if not payload:
		return ""
	from kamra.eta import qr_svg_data_uri
	return f'<img class="qr" alt="QR" data-qr="{html.escape(payload)}" src="{qr_svg_data_uri(payload)}">'


def _short(doc) -> str:
	h = (doc.hash_n or "")[:16]
	return " ".join(h[i:i + 4] for i in range(0, 16, 4)) if h else AR["draft"]


def pages(name: str) -> list[str]:
	"""The printed pages as HTML, from the snapshot alone: A4 landscape, right
	to left, black on white, grey only for headings, each page repeating the
	daily's identity, its number of pages and the short fingerprint."""
	doc = frappe.get_doc("Hotel Daily", name)
	values = _values(doc)
	chunks = []
	for title, heads, rows in _layout(values):
		for i in range(0, max(len(rows), 1), ROWS_PER_PAGE):
			chunks.append((title, heads, rows[i:i + ROWS_PER_PAGE]))
	pages_out, page, used = [], [], 0
	for chunk in chunks:
		need = len(chunk[2]) + 3
		if page and used + need > ROWS_PER_PAGE + 4:
			pages_out.append(page)
			page, used = [], 0
		page.append(chunk)
		used += need
	if page:
		pages_out.append(page)
	total = len(pages_out)
	ident = _identity(doc, values)
	out = []
	for n, page in enumerate(pages_out, start=1):
		head = "".join(f"<td><b>{html.escape(a)}</b><br>{html.escape(b)}</td>" for a, b in ident)
		body = []
		for title, heads, rows in page:
			th = "".join(f"<th>{html.escape(h)}</th>" for h in heads)
			tr = []
			for row in rows:
				cells = []
				for text, key in row:
					if key:
						cells.append(f'<td class="n" data-id="{html.escape(key)}">{html.escape(_shown(values, key))}</td>')
					else:
						cells.append(f"<td>{html.escape(text or '')}</td>")
				tr.append("<tr>" + "".join(cells) + "</tr>")
			body.append(f"<h2>{html.escape(title)}</h2><table><thead><tr>{th}</tr></thead>"
			            f"<tbody>{''.join(tr)}</tbody></table>")
		out.append(f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<style>
@page {{ size: A4 landscape; margin: 9mm; }}
body {{ font-family: "Noto Naskh Arabic", "Amiri", "Tahoma", "Arial", sans-serif; color: #000; background: #fff;
  margin: 0; width: 279mm; font-size: 11pt; }}
h1 {{ font-size: 14pt; margin: 0 0 2mm 0; }}
h2 {{ font-size: 11.5pt; margin: 3mm 0 1mm 0; background: #d9d9d9; padding: 1mm 2mm; }}
table {{ border-collapse: collapse; width: 100%; }}
td, th {{ border: 0.6pt solid #000; padding: 1mm 1.5mm; text-align: center; vertical-align: middle; }}
th {{ background: #d9d9d9; font-weight: bold; font-size: 10pt; }}
td.n {{ font-family: "DejaVu Sans Mono", "Consolas", monospace; font-size: 11pt; direction: ltr; }}
.ident td {{ font-size: 9.5pt; }}
.fp {{ font-family: "DejaVu Sans Mono", "Consolas", monospace; direction: ltr; font-size: 12pt; letter-spacing: 1pt; }}
table.top td.t {{ border: none; text-align: right; }}
table.top td.q {{ text-align: left; width: 28mm; }}
img.qr {{ width: 24mm; height: 24mm; }}
</style></head><body>
<table class="top"><tr><td class="t"><h1>{AR['title']}</h1></td>
<td class="t">{AR['print']}: <span class="fp" data-id="ID.HASH_N.SHORT">{html.escape(_short(doc))}</span>
 &nbsp; {AR['page']} {n} {AR['of']} {total}</td><td class="t q">{_qr(doc)}</td></tr></table>
<table class="ident"><tr>{head}</tr></table>
{''.join(body)}
</body></html>""")
	return out


def _binary(name: str) -> str:
	path = shutil.which(name)
	if not path:
		frappe.throw(_("{0} is not installed on this server, so the PDF and the picture cannot be made here. "
		               "The Excel file and the print preview still work.").format(name), title=_("Not installed"))
	return path


def _env() -> dict:
	# no display on a server: Qt draws off screen
	return {**os.environ, "QT_QPA_PLATFORM": "offscreen"}


def to_pdf(name: str) -> bytes:
	binary = _binary("wkhtmltopdf")
	with tempfile.TemporaryDirectory() as d:
		files = []
		for i, page in enumerate(pages(name)):
			p = f"{d}/p{i:03d}.html"
			open(p, "w", encoding="utf-8").write(page)
			files.append(p)
		out = f"{d}/daily.pdf"
		subprocess.run([binary, "--quiet", "--encoding", "utf-8", "--page-size", "A4", "--orientation",
		                "Landscape", "--margin-top", "6", "--margin-bottom", "6", "--margin-left", "6",
		                "--margin-right", "6", "--disable-smart-shrinking", *files, out],
		               check=True, timeout=120, capture_output=True, env=_env())
		return open(out, "rb").read()


def to_png(name: str) -> list[bytes]:
	"""One PNG per printed page, about 200 dots per inch across A4 landscape."""
	binary = _binary("wkhtmltoimage")
	out = []
	with tempfile.TemporaryDirectory() as d:
		for i, page in enumerate(pages(name)):
			src, dst = f"{d}/p{i:03d}.html", f"{d}/p{i:03d}.png"
			open(src, "w", encoding="utf-8").write(page)
			subprocess.run([binary, "--quiet", "--encoding", "utf-8", "--width", "1100", "--zoom", "2.1",
			                "--format", "png", src, dst], check=True, timeout=120, capture_output=True, env=_env())
			out.append(open(dst, "rb").read())
	return out


def to_xlsx(name: str) -> bytes:
	"""The workbook WAFY imports (spec 7): the daily sheet first, right to
	left, plain values only; the checks sheet with formulas for the sender;
	instructions; and the hidden identity, map and catalogue sheets."""
	from openpyxl import Workbook
	from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
	from openpyxl.utils import get_column_letter
	doc = frappe.get_doc("Hotel Daily", name)
	values = _values(doc)
	wb = Workbook()
	ws = wb.active
	ws.title = "اليومية"
	ws.sheet_view.rightToLeft = True
	thin = Side(style="thin", color="000000")
	box = Border(left=thin, right=thin, top=thin, bottom=thin)
	grey = PatternFill("solid", fgColor="D9D9D9")
	bold = Font(bold=True)
	cell_of = {}
	r = 1
	ws.cell(r, 1, AR["title"]).font = Font(bold=True, size=14)
	ws.cell(r, 6, f"{AR['print']}: {_short(doc)}")
	r += 1
	for i, (a, b) in enumerate(_identity(doc, values)):
		c = ws.cell(r, 1 + i, f"{a}: {b}")
		c.border = box
	r += 2
	for title, heads, rows in _layout(values):
		ws.cell(r, 1, title).font = bold
		ws.cell(r, 1).fill = grey
		r += 1
		for j, h in enumerate(heads, start=1):
			c = ws.cell(r, j, h)
			c.font, c.fill, c.border = bold, grey, box
			c.alignment = Alignment(horizontal="center", wrap_text=True)
		r += 1
		for row in rows:
			for j, (text, key) in enumerate(row, start=1):
				c = ws.cell(r, j)
				c.border = box
				if key:
					val, t = values.get(key, (None, "int"))
					if val is not None and t in ("int", "minor"):
						c.value = int(val)
					elif val is not None:
						c.value = str(val)
					cell_of[key] = f"{get_column_letter(j)}{r}"
				else:
					c.value = text
			r += 1
		r += 1
	for j in range(1, 16):
		ws.column_dimensions[get_column_letter(j)].width = 14
	# keys the layout does not print (identity, totals) still get a cell, beside the sheet
	extra_col = 18
	r2 = 1
	ws.cell(r2, extra_col, "المعرف").font = bold
	ws.cell(r2, extra_col + 1, "القيمة").font = bold
	for key in values:
		if key in cell_of:
			continue
		r2 += 1
		val, t = values[key]
		ws.cell(r2, extra_col, key)
		c = ws.cell(r2, extra_col + 1, int(val) if (val is not None and t in ("int", "minor")) else val)
		cell_of[key] = f"{get_column_letter(extra_col + 1)}{r2}"
	tot = totals(values)
	for key, val in tot.items():
		r2 += 1
		ws.cell(r2, extra_col, key)
		ws.cell(r2, extra_col + 1, val)
		cell_of[key] = f"{get_column_letter(extra_col + 1)}{r2}"
	# the sender's checks: formulas, never read by WAFY
	chk = wb.create_sheet("مراجعة")
	chk.sheet_view.rightToLeft = True
	chk.append(["الشرط", "النتيجة"])
	types = sorted({k.split(".", 2)[2] for k in values if k.startswith("RM.PHY.")})
	for t in types:
		ref = lambda x: f"'اليومية'!{cell_of[f'RM.{x}.{t}']}"
		chk.append([f"{t}: الفعلية = الطاقة + خارج الخدمة", f"={ref('PHY')}={ref('CAP')}+{ref('OOO')}"])
		chk.append([f"{t}: الطاقة = المشغول + خارج البيع + الحجب + VIP + الشاغرة",
		            f"={ref('CAP')}={ref('OCC')}+{ref('OOS')}+{ref('HUB')}+{ref('VIP')}+{ref('VAC')}"])
	ins = wb.create_sheet("تعليمات")
	ins.sheet_view.rightToLeft = True
	for line in ("هذه اليومية صادرة من KAMRA من لقطة إقفال التدقيق الليلي، ولا تُعدل يدويًا.",
	             "الخانة الفارغة مجهولة، والصفر صفر.",
	             "أي تصحيح بعد الإقفال يصدر مراجعة جديدة معتمدة برقم أعلى، والأصل محفوظ.",
	             "لا تحمل اليومية أسماء نزلاء أو متدربين ولا أرقام هوية ولا أرقام غرف."):
		ins.append([line])
	idw = wb.create_sheet("_id")
	for key in sorted(k for k in values if k.startswith("ID.")):
		idw.append([key, _shown(values, key) if values[key][0] is not None else None])
	idw.append(["ID.HASH", doc.hash])
	idw.append(["ID.HASH_N", doc.hash_n])
	idw.append(["ID.PAGES", len(pages(name))])
	idw.sheet_state = "veryHidden"
	mp = wb.create_sheet("_map")
	mp.append(["id", "cell", "type"])
	for key, (val, t) in values.items():
		if key.startswith("ID.") and key not in IN_HASH:
			continue
		mp.append([key, cell_of[key], t])
	mp.sheet_state = "veryHidden"
	cat = wb.create_sheet("_catalog")
	cat.append(["kind", "wafy", "kamra", "detail"])
	for rt in _type_codes(doc.property).values():
		cat.append(["room_type", rt.code if rt.mapped else None, rt.local, rt.label])
	for k in sorted({k.split(".")[3] for k in values if k.startswith("CAT.R.")}):
		cat.append(["category", k, k, None])
	for k in sorted({k.split(".", 2)[2] for k in values if k.startswith("CT.CAT.")}):
		cat.append(["account", k, k, None])
	cat.append(["catalog_rev", values.get("ID.CATALOG_REV", (None,))[0], None, None])
	cat.sheet_state = "veryHidden"
	buf = io.BytesIO()
	wb.save(buf)
	return buf.getvalue()


def read_xlsx(content: bytes) -> dict:
	"""What WAFY's reader would take from the workbook: the map's cells, by id
	(used by the tests to prove the file is the snapshot)."""
	from openpyxl import load_workbook
	wb = load_workbook(io.BytesIO(content))
	ws = wb["اليومية"]
	out = {}
	for row in wb["_map"].iter_rows(min_row=2, values_only=True):
		key, cell, t = row
		out[key] = (ws[cell].value, t)
	return out


def _file(content: bytes, fname: str) -> dict:
	return {"fname": fname, "content": base64.b64encode(content).decode()}


def _approved(name: str):
	doc = _doc(name)
	if doc.status not in ("Approved", "Superseded"):
		frappe.throw(_("Daily {0} is not approved yet. Its print preview shows it as a draft.").format(name))
	return doc


def _fname(doc, ext: str) -> str:
	values = _values(doc)
	return f"WAFY04_{values['ID.HOTEL'][0] or doc.property}_{doc.business_date}_r{doc.revision}.{ext}"


@frappe.whitelist()
@require_perm("Night Audit Run", "read")
def daily_xlsx(name: str) -> dict:
	doc = _approved(name)
	return _file(to_xlsx(name), _fname(doc, "xlsx"))


@frappe.whitelist()
@require_perm("Night Audit Run", "read")
def daily_pdf(name: str) -> dict:
	doc = _approved(name)
	return _file(to_pdf(name), _fname(doc, "pdf"))


@frappe.whitelist()
@require_perm("Night Audit Run", "read")
def daily_png(name: str) -> list[dict]:
	doc = _approved(name)
	return [_file(p, _fname(doc, f"p{i + 1}.png")) for i, p in enumerate(to_png(name))]


@frappe.whitelist()
@require_perm("Night Audit Run", "read")
def daily_print(name: str) -> dict:
	"""The print preview: the same pages, for the browser's own print (fax)."""
	doc = _doc(name)
	return {"name": name, "status": doc.status, "pages": pages(name)}
