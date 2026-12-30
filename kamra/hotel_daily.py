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

VERSION, SPEC_REV = "04", "04.4"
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


ROLE_AR = {"Hotel Admin": "مدير الفندق", "Night Auditor": "المراجع الليلي",
           "Front Office Manager": "مدير المكاتب الأمامية", "Revenue Manager": "مدير الإيرادات",
           "Finance": "المالية", "Front Desk": "الاستقبال", "System Manager": "مدير النظام", "User": "مستخدم"}


def _role(user: str) -> str:
	roles = set(frappe.get_roles(user))
	return next((r for r in ROLE_ORDER if r in roles), "User")


def _role_ar(role: str | None) -> str | None:
	"""The job as printed on the daily, in Arabic (role and code, not the name)."""
	return ROLE_AR.get(role, role) if role else None


def _user_code(user: str | None) -> str | None:
	"""The user's code on the daily: the user name, never the e-mail address."""
	if not user:
		return None
	return frappe.db.get_value("User", user, "username") or user.split("@")[0]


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
		       IF(r.status = 'No Show', 1, 0) AS ns,
		       SUM(fc.amount) AS amount, SUM(IFNULL(fc.gst_amount, 0)) AS tax
		FROM `tabFolio Charge` fc JOIN `tabFolio` f ON f.name = fc.parent
		LEFT JOIN `tabReservation` r ON r.name = COALESCE(NULLIF(fc.reservation, ''), f.reservation)
		WHERE f.property = %(p)s AND fc.posting_date = %(d)s AND IFNULL(fc.void_reason, '') = ''
		  AND fc.charge_type NOT IN ('Opening Balance')
		GROUP BY fc.charge_type, IFNULL(r.is_day_use, 0), IFNULL(fc.description, ''), IF(r.status = 'No Show', 1, 0)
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

	# ---- contract stays, no names (spec 8.4): the night is closed, so a
	# trainee who did not come is not on it
	closing = frappe.flags.get("kamra_closing_night")
	frappe.flags.kamra_closing_night = True
	try:
		_contracts(property, date, stays, put, unmapped)
	finally:
		frappe.flags.kamra_closing_night = closing

	# ---- revenue as the bill carries it (spec 8.5)
	_revenue(property, date, stays, put, LAYOUT)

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
		put(f"EX.UNMAPPED.{i}.LOCAL_CODE", local, "text")
		put(f"EX.UNMAPPED.{i}.REASON", why, "text")
	put("EX.NOTE", None, "text")
	v["__catalog__"] = (_catalog(property, types, v, n_by_type, len(unmapped)), "meta")
	return v


def _catalog(property, types, v, ooo_rows, unmapped_rows) -> dict:
	from kamra.central_catalog import wafy_label
	"""What layout L1 is drawn from: the hotel's room types, the categories
	and the contract parties, each by its WAFY code, sorted by code."""
	cats, accounts = {}, {}
	for name in frappe.get_all("Entitlement Category", filters={"status": "Approved"}, pluck="name"):
		doc = frappe.get_doc("Entitlement Category", name)
		listed = any(r.property == property and int(r.listed or 0) for r in doc.properties)
		used = any(k.startswith("CAT.R.") and k.split(".")[3] == doc.code for k in v)
		if listed or used:
			short = wafy_label("CAT", doc.code) or (doc.abbr or doc.category_name or "").strip()
			label = f"{short} {doc.code}".strip()
			cats[doc.code] = (doc.code, label, "contract" if doc.kind == "Contract" else "other")
	for k in v:  # a category on the night that the catalogue does not know
		if k.startswith("CAT.R.") and k.split(".")[3] not in cats and k.split(".")[3] != "NOCAT":
			c = k.split(".")[3]
			cats[c] = (c, c, "other")
	for k, (val, _t) in v.items():
		if k.startswith("CT.CAT."):
			acct = k.split(".", 2)[2]
			name = frappe.db.get_value("Corporate Account", {"central_code": acct}, "company_name")
			accounts[acct] = (acct, wafy_label("ACCT", acct) or name or acct)
	shown = [t for t in types.values() if f"RM.PHY.{t.code}" in v]
	adj = sum(1 for k in v if k.startswith("EX.ADJ.") and k.endswith(".NIGHT"))
	return {"types": sorted({(t.code, wafy_label("TYPE", t.code) or t.label) for t in shown}), "cats": sorted(cats.values()),
	        "accounts": sorted(accounts.values()), "ooo": dict(ooo_rows), "adj": adj, "price": 0,
	        "unmapped": unmapped_rows, "mapped": sorted(t.code for t in shown if t.mapped), "layout": LAYOUT,
	        "local": {t.code: t.local for t in shown}}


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
		put(f"CT.CONTRACT.{acct}", contract, "text")
		for k in ("ROOMS", "CONTRACTED", "EXPECTED", "PRESENT", "N_ACTUAL", "N_BILLED", "N_EXEMPT",
		          "CUM_ACTUAL", "CUM_BILLED", "CUM_EXEMPT"):
			put(f"CT.{k}.{acct}", per[acct][k], "int")
		for kind in ("BILLED", "EXEMPT"):
			for meal in "BLDX":
				val = per[acct].get(f"MEALS_{kind}.{meal}", 0)
				if val:
					put(f"CT.MEALS_{kind}.{acct}.{meal}", val, "int")


def _revenue(property, date, stays, put, layout: str = "L1") -> None:
	"""The day's revenue as posted (basis reported): the package meals once,
	in meals; the service as its own lines; the tax as charged; approved
	settlements of earlier nights apart, never in the day's revenue."""
	adj = frappe.get_all("Contract Adjustment", filters={"property": property, "status": "Approved",
	                                                       "posting_date": date},
	                     fields=["name", "amount_minor", "nights", "group_contract"])
	stay = meals = extras = du = no_show = service = tax = 0.0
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
			if r.ns and layout != "L1":  # the no-show fee: its own row from L2 (spec 04.5)
				no_show += amt
			elif r.du:
				du += amt
			else:
				stay += amt
		elif r.charge_type == "Meal Plan":
			meals += amt
		else:
			extras += amt
	parts = {"STAY_NET": minor(stay), "MEALS_NET": minor(meals), "EXTRAS_NET": minor(extras),
	         "DU_NET": minor(du), "SERVICE": minor(service), "TAX": minor(tax)}
	if layout != "L1":
		parts["NO_SHOW_NET"] = minor(no_show)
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
			put(f"EX.ADJ.{n}.REF", a.name, "text")


def totals(values: dict) -> dict:
	"""The check rows (spec 8.8), recomputed from the values."""
	out = defaultdict(int)
	for k, (val, t) in values.items():
		if t not in ("int", "minor") or val is None or k.startswith("TOT."):
			continue
		parts = k.split(".")
		if parts[0] == "RM":
			out[f"TOT.RM.{parts[1]}"] += int(val)
		elif parts[0] == "CAT" and parts[1] == "R":
			out[f"TOT.CAT.R.{parts[3]}"] += int(val)
	if "REV.GROSS" in values:
		out["TOT.REV.GROSS"] = int(values["REV.GROSS"][0] or 0)
	return dict(out)


FILLED = ("RM.", "CAT.", "USE.", "CT.", "TOT.")


def complete(values: dict, catalog: dict) -> dict:
	"""Every field of layout L1 for the catalogue, so the fingerprint covers
	the same fields as WAFY's map (spec 9.1): a count KAMRA knows and found
	none of is 0; an empty row of a list, a note or an approval not given
	yet is unknown (null). The totals are recomputed from the values."""
	out = dict(values)
	lay = layout_l1(catalog, catalog.get("layout") or "L1")
	fields = {k: kind for k, _c, kind in lay["fields"]}
	for k, kind in fields.items():
		if k not in out:
			out[k] = (0 if kind == "int" and k.startswith(FILLED) else None, kind)
	for k, val in totals(out).items():
		if k in fields:
			out[k] = (val, "int")
	extra = sorted(k for k in out if k not in fields and not k.startswith("ID."))
	catalog["outside_layout"] = extra
	if extra:  # never dropped: the layout has no cell for them, so every output says so
		frappe.log_error(title="Hotel daily fields outside the layout", message=", ".join(extra))
	return out


def outside_layout(doc) -> list[str]:
	"""Fields the snapshot holds that the sheet has no cell for (house use or
	complimentary on a category, until layout L2 gives them one). WAFY's
	fingerprint of the file then differs from KAMRA's: the outputs say so."""
	return list(_meta(doc).get("outside_layout") or [])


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
	keys = ["STAY_NET", "MEALS_NET", "EXTRAS_NET", "DU_NET", "SERVICE", "TAX"]
	if "REV.NO_SHOW_NET" in values:
		keys.append("NO_SHOW_NET")
	parts = [values.get(f"REV.{k}", (None, "minor"))[0] for k in keys]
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
	return {k: tuple(x) for k, x in json.loads(doc.snapshot or "{}").items() if not k.startswith("__")}


def _store(values: dict, catalog: dict | None = None, unified: dict | None = None) -> str:
	out = {k: [val, t] for k, (val, t) in values.items() if not k.startswith("__")}
	if catalog is not None:
		out["__catalog__"] = catalog
	if unified is not None:
		out["__unified__"] = unified
	return json.dumps(out, ensure_ascii=False)


def _unified_of(doc) -> dict | None:
	"""The night's figures for the approved design of 28 Dec 2026, taken
	with the snapshot and kept with every revision (outside the L1
	fingerprint until the shared spec gives them their cells)."""
	return json.loads(doc.snapshot or "{}").get("__unified__")


def _version(property: str) -> str:
	"""The form the hotel issues: 04, 05 (layout U1) or 06 (layout U2)."""
	from kamra.settings import get_setting
	return str(get_setting(property, "daily_version") or "04").strip()


def _version_of(doc) -> str:
	"""The form of one daily. A daily taken in 06 stays in 06, and one taken
	before the hotel moved to it stays in the form the hotel had then."""
	from kamra.settings import read_kv
	if str(doc.spec_rev or "").startswith("06"):
		return "06"
	version = _version(doc.property)
	return str(read_kv(doc.property, "daily_version_before_06") or "04") if version == "06" else version


def renumber_prepared(property: str) -> None:
	"""The start record was corrected before any 06 daily was approved: the
	prepared ones take the numbers it now gives their nights."""
	from kamra.hotel_daily_u2 import SPEC_REV as SPEC_06
	from kamra.hotel_daily_u2 import number_for
	docs = [frappe.get_doc("Hotel Daily", n) for n in frappe.get_all(
		"Hotel Daily", filters={"property": property, "spec_rev": SPEC_06, "status": "Prepared"}, pluck="name")]
	for doc in docs:  # first out of the way, so two dailies may exchange numbers
		frappe.db.set_value("Hotel Daily", doc.name, "number_key", f"{doc.name}|moving", update_modified=False)
	for doc in docs:
		values = _values(doc)
		doc.reload()
		doc.daily_no = number_for(property, doc.business_date)
		doc.number_key = f"{property}|{doc.daily_no}|{doc.revision}"
		values["ID.DAILY_NO"] = (doc.daily_no, "int")
		doc.snapshot = _store(values, _meta(doc), _unified_of(doc))
		_write(doc)


def _take_unified(property: str, business_date: str, spec: str = "05") -> dict:
	from kamra import hotel_daily_u
	try:
		u = hotel_daily_u.extract(property, business_date, spec=spec)
	except Exception:
		frappe.log_error(title=f"Unified daily figures {property} {business_date}")
		return {"error": "not read; see the error log", "values": {}, "alerts": []}
	alerts = u.pop("__alerts__")[0]
	catalog = u.pop("__catalog__")[0]
	vip = {"vip": u.pop("__vip__")[0]} if "__vip__" in u else {}
	return {**vip, "values": {k: [val, t] for k, (val, t) in u.items()}, "alerts": alerts,
	        "catalog": [list(r) for r in catalog]}


def take_snapshot(property: str, business_date: str, audit: str | None = None, closed_at=None) -> str:
	"""The night's daily, revision 1, taken once when the audit closes the
	date. Called again (a second audit run, a retry) it returns the one it
	took: the hotel, the date and the revision are unique."""
	business_date = str(getdate(business_date))
	key = f"{property}|{business_date}|1"
	have = frappe.db.get_value("Hotel Daily", {"daily_key": key}, "name")
	if have:
		return have
	frappe.db.sql("SELECT name FROM `tabProperty` WHERE name = %s FOR UPDATE", property)
	spec, spec_rev = "05", SPEC_REV
	start = None
	if _version(property) == "06":  # the night's own number, from the hotel's start record (06.0, 1)
		from kamra.hotel_daily_u2 import SPEC_REV as SPEC_06
		from kamra.hotel_daily_u2 import number_for
		start = frappe.db.get_value("Hotel Daily Numbering", property, ["start_no", "start_night"], as_dict=True)
		if not start or getdate(business_date) >= getdate(start.start_night):
			spec, spec_rev, no = "06", SPEC_06, number_for(property, business_date)
	if spec == "05":
		last = frappe.db.sql("""SELECT COALESCE(MAX(daily_no), 0) FROM `tabHotel Daily`
			WHERE property = %s AND revision = 1 AND IFNULL(spec_rev, '') != '06.0'""", property)[0][0]
		no = cint(last) + 1
		if start and no >= cint(start.start_no):  # a night before the start, in the form the hotel had then
			frappe.throw(_("{0} is before the start of 06, and its number {1} would reach the start number {2}.")
			             .format(business_date, no, start.start_no))
	closed = now_datetime()
	if audit:
		closed = frappe.db.get_value("Night Audit Run", audit, "modified") or closed
	elif closed_at:  # a sample or a back-filled date: the close as it happened
		from frappe.utils import get_datetime
		closed = get_datetime(closed_at)
	user = frappe.session.user
	values = build(property, business_date, no, 1, closed)
	catalog = values.pop("__catalog__")[0]
	values = complete(values, catalog)
	unified = _take_unified(property, business_date, spec)
	vip = unified.pop("vip", None)  # the names stay out of the snapshot every reader of the daily gets
	doc = frappe.get_doc({"doctype": "Hotel Daily", "property": property, "business_date": business_date,
	                      "daily_no": no, "revision": 1, "status": "Prepared", "spec_rev": spec_rev,
	                      "vip_count": len(vip or []),
	                      "vip_list": json.dumps(vip, ensure_ascii=False) if vip else None,
	                      "daily_key": key, "number_key": f"{property}|{no}|1", "audit": audit,
	                      "closed_at": closed, "prepared_by": user, "prepared_role": _role(user),
	                      "prepared_at": now_datetime(),
	                      "snapshot": _store(values, catalog, unified)})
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
def approve_daily(name: str, du_reason: str | None = None, du_note: str | None = None) -> dict:
	"""Approve a prepared daily: its approval and fingerprint are fixed, and a
	correction it carries replaces the revision before it, which stays. In 06 a
	day-use count that differs from its list needs the approver's reason."""
	doc = _doc(name)
	_approver(doc.prepared_by)
	if doc.status != "Prepared":
		frappe.throw(_("Daily {0} is {1}.").format(name, doc.status))
	values = _values(doc)
	broken = checks(values)
	from kamra import hotel_daily_u1 as u1
	version, warnings, review = _version_of(doc), [], None
	if version == "05":  # the hotel issues spec 05: its own conditions too
		unified = {k: tuple(x) for k, x in ((_unified_of(doc) or {}).get("values") or {}).items()}
		broken += u1.checks(unified, u1.ADJ_BASIS)
	elif version == "06":
		from kamra import hotel_daily_u2 as u2
		d = u2.daily(doc)
		more, warnings = u2.checks(d["values"], d["ids"], d["lists"], json.loads(doc.vip_list or "[]"))
		broken += more
	if broken:
		frappe.throw(_("The daily does not add up: {0}.").format("; ".join(broken)), title=_("Checks failed"))
	if version == "06":
		gap = u2.du_gap(d["values"], d["lists"])
		review = u2.du_review(gap, du_reason, du_note) if gap else None
	user = frappe.session.user
	at = now_datetime()
	if doc.closed_at and get_datetime(at) < get_datetime(doc.closed_at):
		frappe.throw(_("The night audit closed this date at {0}: the daily is approved after the close.")
		             .format(doc.closed_at), title=_("Not closed yet"))
	if version == "06":
		if str(doc.business_date) >= u1._cairo(at)[:10]:
			frappe.throw(_("The night of {0} is not over yet.").format(doc.business_date), title=_("Not closed yet"))
		if not doc.closed_at or u1._cairo(doc.closed_at)[:10] <= str(doc.business_date):  # as u2.night_closed
			# the central office does not take this close as proof (06.0, 12.2): two people there declare it
			warnings.append(_("the audit closed before the night ended, so the central office asks for a closing declaration"))
	values["AP.PREPARED_ROLE"] = (_role_ar(doc.prepared_role), "text")
	values["AP.PREPARED_USER"] = (_user_code(doc.prepared_by), "code")
	values["AP.PREPARED_AT"] = (_utc(doc.prepared_at), "time")
	values["AP.APPROVED_ROLE"] = (_role_ar(_role(user)), "text")
	values["AP.APPROVED_USER"] = (_user_code(user), "code")
	values["AP.APPROVED_AT"] = (_utc(at), "time")
	if cint(doc.revision) >= 2:
		values["AP.CORRECTION_REF"] = (doc.correction_ref, "text")
		values["AP.CORRECTION_FIELDS"] = (doc.correction_fields, "text")
	if review:
		values["AP.DU_REVIEW"], values["AP.DU_REVIEW_NOTE"] = (review[0], "code"), (review[1], "text")
	values["ID.ISSUED_AT"] = (_utc(at), "time")
	doc.snapshot = _store(values, _meta(doc), _unified_of(doc))
	doc.hash, doc.hash_n = fingerprint(values), fingerprint(values, figures_only=True)
	doc.status, doc.approved_by, doc.approved_role, doc.approved_at = "Approved", user, _role(user), at
	doc.issued_at = at
	_write(doc)
	if doc.supersedes:
		old = frappe.get_doc("Hotel Daily", doc.supersedes)
		old.status, old.superseded_by = "Superseded", doc.name
		_write(old)
	from kamra.savings import log_action
	log_action("hotel_daily_approved", "Hotel Daily", name, doc.property,
	           rationale=doc.hash_n[:16] + (f" DU {review[0]}: {review[1]}" if review else ""))
	out = {"daily": name, "status": "Approved", "hash": doc.hash, "hash_n": doc.hash_n}
	return {**out, "warnings": warnings} if version == "06" else out


@frappe.whitelist(methods=["POST"])
@require_perm("Night Audit Run", "read")
def reject_correction(name: str, reason: str) -> dict:
	"""Refuse a correction that waits for approval, by someone who could have
	approved it. It stays with its reason, and its revision is free again, so
	the right one can be asked for. The approved daily is untouched."""
	doc = _doc(name)
	_approver(doc.prepared_by)
	if doc.status != "Prepared" or not doc.supersedes:
		frappe.throw(_("Only a correction that waits for approval is refused."))
	reason = " ".join((reason or "").split())
	if len(reason) < 3:
		frappe.throw(_("Write why the correction is refused."))
	doc.status = "Rejected"
	doc.daily_key, doc.number_key = f"{doc.daily_key}|{doc.name}", f"{doc.number_key}|{doc.name}"
	_write(doc)
	from kamra.savings import log_action
	log_action("hotel_daily_rejected", "Hotel Daily", name, doc.property, rationale=reason[:140])
	return {"daily": name, "status": "Rejected"}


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
	unified = json.loads(json.dumps(_unified_of(doc) or {}))  # a copy: the approved revision stays as it was
	u_values = unified.get("values") or {}
	changed = []
	from kamra import hotel_daily_u1 as u1
	from kamra import hotel_daily_u2 as u2
	version = _version_of(doc)
	vip_list, vip_count = doc.vip_list, cint(doc.vip_count)
	if version == "06" and cint(doc.revision) - 1 >= u2.LAST_REV:
		frappe.throw(_("A daily has {0} revisions at most.").format(u2.LAST_REV))
	for key, val in changes.items():
		if key.startswith(("ID.", "AP.", "TOT.")):
			frappe.throw(_("{0} is not corrected by hand.").format(key))
		if version == "06":
			if key == "VIP":  # the whole list, by someone who may see it
				if not u2.may_see_vip():
					frappe.throw(_("Changing the VIP list needs the permission to see it."), frappe.PermissionError)
				rows = u2.vip_rows(val)
				if rows != json.loads(vip_list or "[]"):
					vip_list, vip_count = json.dumps(rows, ensure_ascii=False) if rows else None, len(rows)
					changed.append(key)
			elif u2.correct(u_values, unified.get("catalog") or [], key, val):
				changed.append(key)
			continue
		on_u1 = version == "05"  # a hotel on spec 05 corrects its U1 figures, never the 04 ones
		if key in values and not on_u1:
			if str(values[key][0]) != str(val):
				values[key] = (val, values[key][1])
				changed.append(key)
		elif key in u_values:  # a figure of the approved design (spec 05.1)
			if str(u_values[key][0]) != str(val):
				u_values[key] = [val, u_values[key][1]]
				changed.append(key)
		else:
			frappe.throw(_("{0} is not a field of this daily.").format(key))
	if not changed:
		frappe.throw(_("Nothing changes."))
	if _meta(doc):
		values = complete(values, _meta(doc))
	rev = cint(doc.revision) + 1
	values["ID.REVISION"] = (rev, "int")
	if frappe.db.exists("Hotel Daily", {"daily_key": f"{doc.property}|{doc.business_date}|{rev}"}):
		frappe.throw(_("A correction of this daily is already waiting for approval."))
	user = frappe.session.user
	new = frappe.get_doc({"doctype": "Hotel Daily", "property": doc.property,
	                      "business_date": doc.business_date, "daily_no": doc.daily_no, "revision": rev,
	                      "status": "Prepared", "spec_rev": doc.spec_rev if version == "06" else SPEC_REV,
	                      "vip_count": vip_count, "vip_list": vip_list,
	                      "daily_key": f"{doc.property}|{doc.business_date}|{rev}",
	                      "number_key": f"{doc.property}|{doc.daily_no}|{rev}", "audit": doc.audit,
	                      "closed_at": doc.closed_at, "prepared_by": user, "prepared_role": _role(user),
	                      "prepared_at": now_datetime(), "supersedes": doc.name,
	                      "correction_ref": f"{decision_ref.strip()}: {reason.strip()}"[:140],
	                      "correction_reason": reason.strip(),
	                      "correction_fields": ", ".join(sorted(changed)),
	                      "snapshot": _store(values, _meta(doc), unified or None)})
	_write(new)
	from kamra.savings import log_action
	before_l1, before_u = _values(doc), (_unified_of(doc) or {}).get("values") or {}
	# the log says how many VIPs, never who (06.0, 9.1)
	was, now = {"VIP": [cint(doc.vip_count)]}, {"VIP": [vip_count]}
	first, last = ({**before_l1, **before_u}, {**values, **u_values}) if version == "06" else (
		{**before_u, **before_l1}, {**u_values, **values})
	log_action("hotel_daily_correction", "Hotel Daily", new.name, doc.property, rationale=reason,
	           before_snapshot={k: (was.get(k) or first.get(k) or [None])[0] for k in changed},
	           after_snapshot={k: (now.get(k) or last.get(k))[0] for k in changed})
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


# ------------------------------------------------------------ layout L1

COLS = "ABCDEFGHIJKLM"
SEC = ["١. الطاقة وحالات الغرف", "٢. الغرف والأفراد لكل فئة", "٣. منها: H.U والمجانية وCNB",
       "٤. الإقامات التعاقدية", "٥. الإيرادات", "٦. الخروج من الخدمة",
       "٧. التسويات والاستثناءات السعرية والأكواد غير المربوطة", "٨. الملاحظات", "٩. الإعداد والاعتماد"]
RM_COLS = [("PHY", "الفعلية PHY"), ("OOO", "خارج الخدمة OOO"), ("CAP", "الطاقة CAP"), ("OCC", "المشغول OCC"),
           ("OOS", "OOS"), ("HUB", "حجب H.U HUB"), ("VIP", "VIP"), ("VAC", "الشاغرة VAC"), ("DU", "Day Use"),
           ("DU_A", "DU بالغون"), ("DU_C", "DU أطفال")]
REV_ROWS = [("STAY_NET", "صافي الإقامة"), ("MEALS_NET", "صافي وجبات الباقة"), ("EXTRAS_NET", "الإضافات خارج الباقة"),
            ("DU_NET", "صافي Day Use"), ("NO_SHOW_NET", "صافي عدم الحضور"), ("SERVICE", "الخدمة"), ("TAX", "الضريبة"), ("GROSS", "الإجمالي الشامل"),
            ("DISC_STATUTORY_STAY", "الخصم النظامي على الإقامة"), ("DISC_STATUTORY_MEALS", "الخصم النظامي على الوجبات"),
            ("DISC_EXCEPTION", "الخصم الاستثنائي المعتمد"), ("EXEMPT_VALUE", "قيمة الإعفاءات التعاقدية CNB")]
AP_ROWS = [("PREPARED_ROLE", "وظيفة المعد", "text"), ("PREPARED_USER", "كود المعد", "code"),
           ("PREPARED_AT", "وقت الإعداد", "time"), ("APPROVED_ROLE", "وظيفة المعتمد", "text"),
           ("APPROVED_USER", "كود المعتمد", "code"), ("APPROVED_AT", "وقت الاعتماد", "time"),
           ("CORRECTION_REF", "رقم طلب التصحيح", "text"), ("CORRECTION_FIELDS", "الحقول المصححة", "text")]
SHEET = {"name": "اليومية", "rtl": True, "col_width": {"A": 9, "B": 20, "C:M": 9}, "row_height_pt": 18,
         "font": "Arial", "value_pt": 11, "header_pt": 10, "header_fill": "D9D9D9", "border": "thin black",
         "paper": "A4", "orientation": "landscape", "fit_width": 1, "print_title_rows": "1:3",
         "footer_center": "صفحة &P من &N", "qr_anchor": "N1", "qr_min_mm": 25}
CAT_SLICE = 11


LAYOUT = "L1"  # both sides move to L2 together (spec 04.5, 10.2)


def layout_l1(catalog: dict, layout: str = "L1") -> dict:
	"""The fixed layout L1 of the daily sheet (WAFY 04.4, section 10.2), a
	function of the catalogue alone, written from the spec's text: every
	field's cell and kind, the merged ranges, the fixed labels and the sheet's
	settings. The WAFY side generates the same from the same catalogue, so the
	blank template and KAMRA's file match cell for cell.

	catalog: types [(code, name)], cats [(code, label, kind)] (NOCAT not
	included), accounts [(code, name)], ooo {type: rows}, adj, price, unmapped
	(rows used, at least the minimum)."""
	fields, merges, labels, identity = [], [], [], []
	cell = lambda c, r: f"{COLS[c]}{r}"

	def lab(c, r, text):
		labels.append([cell(c, r), text])

	def fld(key, c, r, kind):
		fields.append([key, cell(c, r), kind])

	def merge(c1, r1, c2, r2):
		merges.append(f"{cell(c1, r1)}:{cell(c2, r2)}")

	types = sorted(catalog.get("types") or [], key=lambda x: x[0])
	cats = sorted(catalog.get("cats") or [], key=lambda x: x[0]) + [("NOCAT", "بلا فئة NOCAT", "none")]
	contract = [c for c in cats if c[2] == "contract"]
	accounts = sorted(catalog.get("accounts") or [], key=lambda x: x[0])
	# identity, rows 1 to 3
	lab(0, 1, "يومية الإقامة الموحدة WAFY 04"); merge(0, 1, 12, 1)
	lab(0, 2, "الفندق"); identity.append(["ID.HOTEL", "B2"])
	identity.append(["ID.HOTEL_NAME", "C2"]); merge(2, 2, 4, 2)
	lab(5, 2, "تاريخ العمل"); identity.append(["ID.BUSINESS_DATE", "G2"]); merge(6, 2, 7, 2)
	lab(8, 2, "رقم اليومية"); identity.append(["ID.DAILY_CODE", "J2"]); merge(9, 2, 10, 2)
	lab(11, 2, "المراجعة"); identity.append(["ID.REVISION", "M2"])
	lab(0, 3, "الإصدار"); identity.append(["ID.VERSION", "B3"]); identity.append(["ID.SPEC_REV", "C3"])
	lab(3, 3, "إقفال التدقيق"); identity.append(["ID.CLOSED_AT", "E3"]); merge(4, 3, 6, 3)
	lab(7, 3, "الكتالوج"); identity.append(["ID.CATALOG_REV", "I3"])
	lab(9, 3, "البصمة"); identity.append(["ID.HASH_N16", "K3"]); merge(10, 3, 12, 3)
	r = 5

	def title(i):
		nonlocal r
		lab(0, r, SEC[i]); merge(0, r, 12, r)
		r += 1

	# 1. rooms
	title(0)
	lab(0, r, "الكود"); lab(1, r, "نوع الغرفة")
	for j, (_k, text) in enumerate(RM_COLS):
		lab(2 + j, r, text)
	r += 1
	for code, name in types:
		lab(0, r, code); lab(1, r, name)
		for j, (k, _t) in enumerate(RM_COLS):
			fld(f"RM.{k}.{code}", 2 + j, r, "int")
		r += 1
	lab(1, r, "المجموع")
	for j, (k, _t) in enumerate(RM_COLS):
		fld(f"TOT.RM.{k}", 2 + j, r, "int")
	r += 2
	# 2. categories, in slices of eleven
	title(1)
	for i in range(0, len(cats), CAT_SLICE):
		part = cats[i:i + CAT_SLICE]
		lab(0, r, "الكود"); lab(1, r, "البيان")
		for j, (code, label, _k) in enumerate(part):
			lab(2 + j, r, label)
		r += 1
		for t, _n in types:
			for kind, word in (("R", "غرف"), ("A", "بالغون"), ("C", "أطفال")):
				lab(0, r, t); lab(1, r, word)
				for j, (code, _l, _k) in enumerate(part):
					fld(f"CAT.{kind}.{t}.{code}", 2 + j, r, "int")
				r += 1
		lab(1, r, "مجموع الغرف")
		for j, (code, _l, _k) in enumerate(part):
			fld(f"TOT.CAT.R.{code}", 2 + j, r, "int")
		r += 1
	r += 1
	# 3. of which: house use and complimentary on NOCAT, CNB on the contract categories
	title(2)
	for j, text in enumerate(["كود النوع", "الفئة", "H.U غرف", "H.U بالغون", "H.U أطفال", "مجانية غرف",
	                          "مجانية بالغون", "مجانية أطفال", "CNB غرف", "CNB بالغون", "CNB أطفال"]):
		lab(j, r, text)
	r += 1
	for t, _n in types:
		lab(0, r, t); lab(1, r, "بلا فئة NOCAT")
		for j, (state, part) in enumerate((("HU", "RAC"), ("COMP", "RAC"))):
			for q, x in enumerate(part):
				fld(f"USE.{x}.{t}.NOCAT.{state}", 2 + 3 * j + q, r, "int")
		r += 1
		for code, label, _k in contract:
			lab(0, r, t); lab(1, r, label)
			for q, x in enumerate("RAC"):
				fld(f"USE.{x}.{t}.{code}.CNB", 8 + q, r, "int")
			r += 1
	r += 1
	# 4. contract stays, two rows a party
	title(3)
	for j, text in enumerate(["كود الجهة", "الاسم", "الفئة", "رقم العقد", "الغرف", "المتعاقد", "المتوقع", "الموجود",
	                          "ليالٍ فعلية", "مفوترة", "معفاة", "مجمع فعلي", "مجمع مفوتر"]):
		lab(j, r, text)
	r += 1
	for j, text in enumerate(["الوجبات", "مجمع معفى", "فطور مفوتر", "غداء مفوتر", "عشاء مفوتر", "غير مقسم مفوتر",
	                          "فطور معفى", "غداء معفى", "عشاء معفى", "غير مقسم معفى"]):
		lab(1 + j, r, text)
	r += 1
	ct1 = [("CAT", "code"), ("CONTRACT", "text"), ("ROOMS", "int"), ("CONTRACTED", "int"), ("EXPECTED", "int"),
	       ("PRESENT", "int"), ("N_ACTUAL", "int"), ("N_BILLED", "int"), ("N_EXEMPT", "int"),
	       ("CUM_ACTUAL", "int"), ("CUM_BILLED", "int")]
	for code, name in accounts:
		lab(0, r, code); lab(1, r, name)
		for j, (k, kind) in enumerate(ct1):
			fld(f"CT.{k}.{code}", 2 + j, r, kind)
		r += 1
		lab(0, r, code); lab(1, r, "الوجبات")
		fld(f"CT.CUM_EXEMPT.{code}", 2, r, "int")
		for j, (kind, meal) in enumerate([(k, m) for k in ("BILLED", "EXEMPT") for m in "BLDX"]):
			fld(f"CT.MEALS_{kind}.{code}.{meal}", 3 + j, r, "int")
		r += 1
	r += 1
	# 5. revenue
	title(4)
	for c1, text in ((0, "البند"), (2, "المبلغ بالجنيه"), (4, "الأساس")):
		lab(c1, r, text); merge(c1, r, c1 + 1, r)
	r += 1
	for k, text in REV_ROWS:
		if k == "NO_SHOW_NET" and layout == "L1":
			continue  # L2 and after only
		lab(0, r, text); merge(0, r, 1, r)
		fld(f"REV.{k}", 2, r, "minor"); merge(2, r, 3, r)
		fld(f"REV.BASIS.{k}", 4, r, "code"); merge(4, r, 5, r)
		r += 1
	r += 1
	# 6. out of order
	title(5)
	lab(0, r, "كود النوع"); lab(1, r, "السبب"); merge(1, r, 5, r); lab(6, r, "الغرف")
	lab(7, r, "منذ"); merge(7, r, 8, r); lab(9, r, "العودة المتوقعة"); merge(9, r, 10, r)
	r += 1
	for t, _n in types:
		for n in range(1, max(2, catalog.get("ooo", {}).get(t, 0)) + 1):
			lab(0, r, t)
			fld(f"EX.OOO.{t}.{n}.REASON", 1, r, "text"); merge(1, r, 5, r)
			fld(f"EX.OOO.{t}.{n}.ROOMS", 6, r, "int")
			fld(f"EX.OOO.{t}.{n}.SINCE", 7, r, "date"); merge(7, r, 8, r)
			fld(f"EX.OOO.{t}.{n}.UNTIL", 9, r, "date"); merge(9, r, 10, r)
			r += 1
	r += 1
	# 7. settlements, price exceptions, unmapped codes
	title(6)
	lab(0, r, "ADJ"); lab(1, r, "الليلة الأصلية"); merge(1, r, 2, r); lab(3, r, "المبلغ بالجنيه"); merge(3, r, 4, r)
	lab(5, r, "رقم التسوية"); merge(5, r, 7, r)
	r += 1
	for n in range(1, max(3, catalog.get("adj", 0)) + 1):
		lab(0, r, str(n))
		fld(f"EX.ADJ.{n}.NIGHT", 1, r, "date"); merge(1, r, 2, r)
		fld(f"EX.ADJ.{n}.AMOUNT", 3, r, "minor"); merge(3, r, 4, r)
		fld(f"EX.ADJ.{n}.REF", 5, r, "text"); merge(5, r, 7, r)
		r += 1
	lab(0, r, "PRICE"); lab(1, r, "الفئة"); lab(2, r, "الجهة"); lab(3, r, "الغرف"); lab(4, r, "رقم القرار")
	merge(4, r, 6, r)
	r += 1
	for n in range(1, max(3, catalog.get("price", 0)) + 1):
		lab(0, r, str(n))
		fld(f"EX.PRICE.{n}.CAT", 1, r, "code"); fld(f"EX.PRICE.{n}.ACCT", 2, r, "code")
		fld(f"EX.PRICE.{n}.ROOMS", 3, r, "int"); fld(f"EX.PRICE.{n}.REF", 4, r, "text"); merge(4, r, 6, r)
		r += 1
	lab(0, r, "UNMAPPED"); lab(1, r, "النوع"); lab(2, r, "الكود المحلي"); merge(2, r, 3, r)
	lab(4, r, "السبب"); merge(4, r, 7, r)
	r += 1
	for n in range(1, max(3, catalog.get("unmapped", 0)) + 1):
		lab(0, r, str(n))
		fld(f"EX.UNMAPPED.{n}.KIND", 1, r, "code")
		fld(f"EX.UNMAPPED.{n}.LOCAL_CODE", 2, r, "text"); merge(2, r, 3, r)
		fld(f"EX.UNMAPPED.{n}.REASON", 4, r, "text"); merge(4, r, 7, r)
		r += 1
	r += 1
	# 8. notes
	title(7)
	fld("EX.NOTE", 0, r, "text"); merge(0, r, 12, r + 2)
	r += 4
	# 9. preparation and approval
	title(8)
	for k, text, kind in AP_ROWS:
		lab(0, r, text); merge(0, r, 1, r)
		fld(f"AP.{k}", 2, r, kind); merge(2, r, 7, r)
		r += 1
	return {"layout": layout, "last_row": r - 1, "columns": 13, "identity": identity, "fields": fields,
	        "merges": merges, "labels": labels, "sheet": SHEET}


# ------------------------------------------------------------ the outputs


def _meta(doc) -> dict:
	return json.loads(doc.snapshot or "{}").get("__catalog__") or {}


def _shown(values: dict, key: str) -> str:
	val, t = values.get(key, (None, "int"))
	if val is None or val == "":
		return "—"
	if t == "minor":
		return f"{int(val) / 100:.2f}"
	return str(val)


# the basis codes stay as they are in the file; the printed page from L2 on
# shows them in Arabic (proposal for the shared reference, 27 Dec 2026)
BASIS_AR = {"reported": "كما رُحّل", "in_stay": "ضمن الإقامة", "contract_inclusive": "شامل بسعر العقد",
            "split_inclusive": "مفصول من الشامل", "unknown": "غير معروف"}


def _short(doc) -> str:
	h = (doc.hash_n or "")[:16]
	return " ".join(h[i:i + 4] for i in range(0, 16, 4)) if h else "—"


def _id_value(doc, values, key):
	if key == "ID.HASH_N16":
		return _short(doc) if doc.hash_n else None
	return values.get(key, (None,))[0]


QR_VERSION = "Q1"


def qr_payload(doc) -> str | None:
	"""What the printed QR code carries (version Q1, WAFY 04.4 section 10.1):
	the daily's identity and both fingerprints, in this order, ASCII only.
	Only on an approved daily."""
	if not doc.hash or doc.status not in ("Approved", "Superseded"):
		return None
	v = _values(doc)
	g = lambda k: str(v.get(k, (None,))[0] or "")
	return ";".join([f"WAFY04{QR_VERSION}", f"H={g('ID.HOTEL')}", f"D={g('ID.BUSINESS_DATE')}",
	                 f"N={g('ID.DAILY_NO')}", f"R={g('ID.REVISION')}", f"S={g('ID.SPEC_REV')}",
	                 f"HN={doc.hash_n}", f"HF={doc.hash}"])


def _grid(doc):
	"""The sheet as a grid of cells: {cell: (text, field id, kind)} and the
	merges, from layout L1 and the snapshot alone."""
	values = _values(doc)
	meta = _meta(doc)
	lay = layout_l1(meta, meta.get("layout") or "L1")
	grid = {}
	for c, text in lay["labels"]:
		grid[c] = (text, None, "label")
	for key, c in lay["identity"]:
		val = _id_value(doc, values, key)
		grid[c] = ("—" if val in (None, "") else str(val), key, "id")
	for key, c, kind in lay["fields"]:
		shown = _shown(values, key)
		if key.startswith("REV.BASIS.") and lay["layout"] != "L1":
			shown = BASIS_AR.get(shown, shown)
		grid[c] = (shown, key, kind)
	return lay, grid, values


def _split(ref: str):
	col = "".join(ch for ch in ref if ch.isalpha())
	return COLS.index(col), int(ref[len(col):])


def pages(name: str) -> list[str]:
	"""The printed pages as HTML, drawn from layout L1 and the snapshot alone:
	A4 landscape, right to left, black on white, grey only for headings; rows
	1 to 3 (the identity) repeated on every page with the page number, the
	short fingerprint and, on an approved daily, the QR code."""
	doc = frappe.get_doc("Hotel Daily", name)
	lay, grid, _values_ = _grid(doc)
	spans, covered = {}, set()
	for m in lay["merges"]:
		a, b = m.split(":")
		(c1, r1), (c2, r2) = _split(a), _split(b)
		spans[(c1, r1)] = (c2 - c1 + 1, r2 - r1 + 1)
		for c in range(c1, c2 + 1):
			for r in range(r1, r2 + 1):
				if (c, r) != (c1, r1):
					covered.add((c, r))
	heads = {1} | {_split(c)[1] for c, t in lay["labels"] if t in SEC}

	used_rows = {_split(c)[1] for c in grid} | {_split(m.split(":")[0])[1] for m in lay["merges"]}

	def row_html(r):
		if r not in used_rows:  # the blank row between sections: no grid
			return '<tr class="gap"><td colspan="13"></td></tr>'
		cells = []
		for c in range(13):
			if (c, r) in covered:
				continue
			cs, rs = spans.get((c, r), (1, 1))
			text, key, kind = grid.get(f"{COLS[c]}{r}", ("", None, None))
			cls = "h" if (kind == "label" and r in heads) else ("l" if kind == "label" else "v")
			attr = f' colspan="{cs}"' if cs > 1 else ""
			attr += f' rowspan="{rs}"' if rs > 1 else ""
			if text and text.isascii() and kind != "label":
				attr += ' dir="ltr"'  # a code, a date or the fingerprint reads left to right
			if key:
				attr += f' data-id="{html.escape(key)}"'
			cells.append(f'<td class="{cls}"{attr}>{html.escape(text or "")}</td>')
		return "<tr>" + "".join(cells) + "</tr>"

	body_rows = list(range(4, lay["last_row"] + 1))
	cont_rows = set()  # rows inside a block merged downwards (the notes): never the first of a page
	span_end = {}
	for m in lay["merges"]:
		a, b = m.split(":")
		(_c1, r1), (_c2, r2) = _split(a), _split(b)
		cont_rows.update(range(r1 + 1, r2 + 1))
		if r2 > r1:
			span_end[r1] = max(span_end.get(r1, r1), r2)
	# room on one A4 landscape page, in row units (measured with the same
	# wkhtmltopdf: 25 plain rows fit): a heading row counts by the lines its
	# longest label wraps to, the blank row between sections half. A section
	# that goes on to the next page repeats its title and headings there.
	import math
	lines = defaultdict(lambda: 1)
	for c, t in lay["labels"]:
		col, row = _split(c)
		if col >= 2 and t not in SEC:
			lines[row] = max(lines[row], math.ceil(len(t) / 9))
	label_rows = set(lines)
	weight = {r: (0.5 if r not in used_rows else 0.3 + 0.7 * lines[r] if r in label_rows else 1) for r in body_rows}
	gap_list = outside_layout(doc)
	# the notice under the grid: a line of words, then the field names, about 90 characters a line
	room = 24 - ((1.5 + math.ceil(len(", ".join(gap_list)) / 90)) if gap_list else 0)
	sec_of, head_rows, cur = {}, {}, None
	for r in body_rows:
		if r in heads:
			cur = r
			head_rows[cur] = [r]
		elif cur and r in label_rows and head_rows[cur][-1] == r - 1 and len(head_rows[cur]) < 3:
			head_rows[cur].append(r)  # the column headings right under the title
		sec_of[r] = cur
	chunks, page, used = [], [], 0.0
	for idx, r in enumerate(body_rows):
		def span_w(x):  # a row that starts a block merged downwards goes with the whole block
			return sum(weight[y] for y in range(x, span_end.get(x, x) + 1) if y in weight)

		w = weight[r]
		nxt = body_rows[idx + 1] if idx + 1 < len(body_rows) else None
		# a title and its headings do not stay alone at the foot of a page
		lead = (sum(weight[x] for x in head_rows.get(r, [r])) + (span_w(nxt) if nxt else 0)) if r in heads \
			else span_w(r) if r in span_end else None
		if page and (used + (lead or w) > room) and r not in cont_rows:
			chunks.append(page)
			page, used = [], 0.0
			if r not in used_rows:  # the blank row between sections does not open a page
				continue
			sec = sec_of.get(r)
			if sec and r not in head_rows.get(sec, []) and r not in heads:
				page = list(head_rows[sec])  # the section goes on: its title and headings again
				used = sum(weight[x] for x in page)
		page.append(r)
		used += w
	if page:
		chunks.append(page)
	qr = qr_payload(doc)
	img = ""
	if qr:
		from kamra.eta import qr_svg_data_uri
		img = f'<img class="qr" alt="QR" data-qr="{html.escape(qr)}" src="{qr_svg_data_uri(qr)}">'
	gap = outside_layout(doc)
	warn = (f'<div class="warn">تنبيه: في هذه اليومية {len(gap)} حقلًا لا خانة لها في التخطيط '
	        f'{html.escape(lay["layout"])} (H.U أو مجانية على فئة)، فلا تطابق بصمة الملف بصمة KAMRA: '
	        f'<span dir="ltr">{html.escape(", ".join(gap))}</span></div>') if gap else ""
	out = []
	colw = [9, 20] + [9] * 11
	cols = "".join(f'<col style="width:{w / sum(colw) * 100:.2f}%">' for w in colw)
	for n, rows in enumerate(chunks, start=1):
		top = "".join(row_html(r) for r in (1, 2, 3))
		body = "".join(row_html(r) for r in rows)
		out.append(f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<style>
@page {{ size: A4 landscape; margin: 8mm; }}
body {{ font-family: "Arial", "Noto Naskh Arabic", "Tahoma", sans-serif; color: #000; background: #fff;
  margin: 0; width: 279mm; font-size: 11pt; }}
table.g {{ border-collapse: collapse; width: 100%; table-layout: fixed; }}
table.g td {{ border: 1px solid #000; height: 6.3mm; padding: 0 1mm; text-align: center; vertical-align: middle;
  overflow: hidden; white-space: nowrap; }}
table.g td.h {{ background: #d9d9d9; font-weight: bold; font-size: 10pt; text-align: right; }}
table.g td.l {{ font-size: 9pt; font-weight: bold; white-space: normal; line-height: 1.15; padding: 0.5mm 0.6mm; }}
table.g tr.gap td {{ border: none; height: 2.5mm; }}
td.v {{ font-size: 11pt; }}
table.top {{ width: 100%; border-collapse: collapse; }}
table.top td {{ border: none; vertical-align: top; }}
img.qr {{ width: 25mm; height: 25mm; }}
.pg {{ font-size: 10pt; text-align: center; margin-top: 2mm; }}
.warn {{ font-size: 9pt; font-weight: bold; border: 1px solid #000; padding: 1mm; margin-top: 2mm; }}
</style></head><body>
<table class="top"><tr><td><table class="g">{cols}{top}</table></td>
<td style="width:28mm; text-align:left">{img}</td></tr></table>
<table class="g">{cols}{body}</table>
{warn}<div class="pg">صفحة {n} من {len(chunks)}</div>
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
	"""The workbook WAFY imports (spec 7 and layout L1): the daily sheet
	first, right to left, plain values only, every field in its L1 cell; the
	checks sheet with formulas for the sender; instructions; and the hidden
	identity, map and catalogue sheets."""
	from openpyxl import Workbook
	from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
	doc = frappe.get_doc("Hotel Daily", name)
	lay, grid, values = _grid(doc)
	wb = Workbook()
	ws = wb.active
	ws.title = SHEET["name"]
	ws.sheet_view.rightToLeft = True
	thin = Side(style="thin", color="000000")
	box = Border(left=thin, right=thin, top=thin, bottom=thin)
	grey = PatternFill("solid", fgColor=SHEET["header_fill"])
	ws.column_dimensions["A"].width = 9
	ws.column_dimensions["B"].width = 20
	for c in COLS[2:]:
		ws.column_dimensions[c].width = 9
	for r in range(1, lay["last_row"] + 1):
		ws.row_dimensions[r].height = SHEET["row_height_pt"]
	titles = {f"A{_split(c)[1]}" for c, t in lay["labels"] if t in SEC}
	for ref, (text, key, kind) in grid.items():
		c = ws[ref]
		if kind == "label":
			c.value = text
			c.font = Font(name="Arial", size=SHEET["header_pt"], bold=True)
			if ref in titles or ref.startswith("A1"):
				c.fill = grey
		else:
			val = _id_value(doc, values, key) if kind == "id" else values.get(key, (None, kind))[0]
			if val is not None and kind in ("int",):
				c.value = int(val)
			elif val is not None and kind == "minor":
				c.value = round(int(val) / 100, 2)
				c.number_format = "0.00"
			elif val is not None:
				c.value = str(val)
			c.font = Font(name="Arial", size=SHEET["value_pt"])
		c.border = box
		ltr = isinstance(c.value, str) and c.value.isascii()
		c.alignment = Alignment(horizontal="center", vertical="center", readingOrder=1 if ltr else 0)
	for r in titles:
		ws[r].fill = grey
	for m in lay["merges"]:
		ws.merge_cells(m)
	ws.print_title_rows = SHEET["print_title_rows"]
	ws.page_setup.orientation = "landscape"
	ws.page_setup.paperSize = ws.PAPERSIZE_A4
	ws.page_setup.fitToWidth = 1
	ws.page_setup.fitToHeight = 0
	ws.sheet_properties.pageSetUpPr.fitToPage = True
	ws.oddFooter.center.text = SHEET["footer_center"]
	qr = qr_payload(doc)
	if qr:
		try:
			import pyqrcode
			from openpyxl.drawing.image import Image
			from PIL import Image as PILImage
			# drawn from the code's matrix: no PNG writer needed beside Pillow
			matrix = pyqrcode.create(qr, error="M", encoding="utf-8").code
			n, scale, quiet = len(matrix), 4, 2
			pic = PILImage.new("1", ((n + 2 * quiet) * scale,) * 2, 1)
			for y, row in enumerate(matrix):
				for x, bit in enumerate(row):
					if bit:
						pic.paste(0, ((x + quiet) * scale, (y + quiet) * scale,
						              (x + quiet + 1) * scale, (y + quiet + 1) * scale))
			buf = io.BytesIO()
			pic.save(buf, format="PNG")
			buf.seek(0)
			img = Image(buf)
			img.width = img.height = 96  # about 25 mm
			ws.add_image(img, SHEET["qr_anchor"])
		except Exception:
			frappe.log_error(title=f"Hotel daily QR image failed: {name}")
	# the sender's checks: formulas, never read by WAFY
	cell_of = {k: c for k, c, _t in lay["fields"]}
	chk = wb.create_sheet("مراجعة")
	chk.sheet_view.rightToLeft = True
	chk.append(["الشرط", "النتيجة"])
	for t, _n in sorted(_meta(doc).get("types") or []):
		ref = lambda x: f"'اليومية'!{cell_of[f'RM.{x}.{t}']}"
		chk.append([f"{t}: الفعلية = الطاقة + خارج الخدمة", f"={ref('PHY')}={ref('CAP')}+{ref('OOO')}"])
		chk.append([f"{t}: الطاقة = المشغول + خارج البيع + الحجب + VIP + الشاغرة",
		            f"={ref('CAP')}={ref('OCC')}+{ref('OOS')}+{ref('HUB')}+{ref('VIP')}+{ref('VAC')}"])
	ins = wb.create_sheet("تعليمات")
	ins.sheet_view.rightToLeft = True
	for line in ("هذه اليومية صادرة من KAMRA من لقطة إقفال التدقيق الليلي، ولا تُعدل يدويًا.",
	             "الخانة الفارغة مجهولة، والصفر صفر. المبالغ بالجنيه بكسرين.",
	             "أي تصحيح بعد الإقفال يصدر مراجعة جديدة معتمدة برقم أعلى، والأصل محفوظ.",
	             "لا تحمل اليومية أسماء نزلاء أو متدربين ولا أرقام هوية ولا أرقام غرف."):
		ins.append([line])
	gap = outside_layout(doc)
	if gap:
		ins.append([f"تنبيه: {len(gap)} حقلًا في لقطة KAMRA لا خانة لها في التخطيط {lay['layout']} "
		            "(H.U أو مجانية على فئة)، فبصمة الملف لا تطابق بصمة KAMRA. لا تُحفظ دون تأكيد."])
		for k in gap:
			ins.append([k, values.get(k, (None,))[0]])
	idw = wb.create_sheet("_id")
	for key in ("ID.FORMAT", "ID.VERSION", "ID.SPEC_REV", "ID.HOTEL", "ID.HOTEL_NAME", "ID.BUSINESS_DATE",
	            "ID.REPORT_DATE", "ID.DAILY_NO", "ID.DAILY_CODE", "ID.REVISION", "ID.CATALOG_REV", "ID.CLOSED_AT",
	            "ID.ISSUED_AT", "ID.SOURCE"):
		val = values.get(key, (None,))[0]
		idw.append([key, None if val is None else str(val)])
	idw.append(["ID.PAGES", str(len(pages(name)))])
	idw.append(["ID.HASH", doc.hash])
	idw.append(["ID.HASH_N", doc.hash_n])
	idw.append(["ID.LAYOUT", lay["layout"]])  # outside the fingerprint
	idw.sheet_state = "veryHidden"
	mp = wb.create_sheet("_map")
	mp.append(["id", "cell", "type"])
	for key, c, kind in lay["fields"]:
		mp.append([key, c, kind])
	mp.sheet_state = "veryHidden"
	cat = wb.create_sheet("_catalog")  # spec 04.5: kind, code, local_code, label, contract, capacity
	cat.append(["kind", "code", "local_code", "label", "contract", "capacity"])
	meta = _meta(doc)
	for code, label in meta.get("types") or []:
		local = (meta.get("local") or {}).get(code, code)
		cap = values.get(f"RM.PHY.{code}", (None,))[0]  # the physical rooms (agreed with WAFY, 27 Dec)
		cat.append(["TYPE", code if code in (meta.get("mapped") or []) else None, local, label, None, cap])
	for code, label, kind in meta.get("cats") or []:
		cat.append(["CAT", code, code, label.rsplit(" ", 1)[0] if label.endswith(" " + code) else label,
		            1 if kind == "contract" else 0, None])
	for code, label in meta.get("accounts") or []:
		cat.append(["ACCT", code, code, label, None, None])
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
		val = ws[cell].value
		if t == "minor" and val is not None:
			val = round(float(val) * 100)
		out[key] = (val, t)
	for key, val in wb["_id"].iter_rows(values_only=True):  # the identity, from its own sheet
		if key in IN_HASH:
			out[key] = (val, "code")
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
	version = _version_of(doc)
	if version == "06":  # layout U2: the workbook has the VIPs' names
		from kamra import hotel_daily_u2 as u2
		if cint(doc.vip_count) and not u2.may_see_vip():
			frappe.throw(_("The workbook carries the VIPs' names: it needs the permission to see them."),
			             frappe.PermissionError)
		return _file(u2.files(name, ("xlsx",))["xlsx"], u2.fname(doc, "xlsx"))
	from kamra import hotel_daily_u1 as u1
	if version == "05":  # the approved design, spec 05.1 (U1)
		return _file(u1.files(name)["xlsx"], u1.fname(doc, "xlsx"))
	return _file(to_xlsx(name), _fname(doc, "xlsx"))


@frappe.whitelist()
@require_perm("Night Audit Run", "read")
def daily_pdf(name: str) -> dict:
	doc = _approved(name)
	version = _version_of(doc)
	if version == "06":  # the page, and the supplementary list when it has one: the page is not complete without it
		from kamra import hotel_daily_u2 as u2
		f = u2.files(name, ("pdf",))
		annex = {"annex": _file(f["annex_pdf"], u2.fname(doc, "pdf", "_annex"))} if f["annex_pdf"] else {}
		return {**_file(f["pdf"], u2.fname(doc, "pdf")), **annex}
	from kamra import hotel_daily_u1 as u1
	if version == "05":  # the approved design, spec 05.1 (U1)
		return _file(u1.files(name)["pdf"], u1.fname(doc, "pdf"))
	return _file(to_pdf(name), _fname(doc, "pdf"))


@frappe.whitelist()
@require_perm("Night Audit Run", "read")
def daily_png(name: str) -> list[dict]:
	doc = _approved(name)
	version = _version_of(doc)
	if version == "06":
		from kamra import hotel_daily_u2 as u2
		f = u2.files(name, ("png",))
		return [_file(f["png"], u2.fname(doc, "png"))] + [
			_file(p, u2.fname(doc, "png", f"_annex{i}")) for i, p in enumerate(f["annex_png"], start=1)]
	from kamra import hotel_daily_u1 as u1
	if version == "05":
		return [_file(u1.files(name)["png"], u1.fname(doc, "png"))]
	return [_file(p, _fname(doc, f"p{i + 1}.png")) for i, p in enumerate(to_png(name))]


@frappe.whitelist()
@require_perm("Night Audit Run", "read")
def daily_print(name: str) -> dict:
	"""The print preview: the same pages, for the browser's own print (fax)."""
	doc = _doc(name)
	if _version_of(doc) == "06":
		from kamra import hotel_daily_u2 as u2
		f = u2.files(name, ())
		return {"name": name, "status": doc.status, "pages": [f["html"], *([f["annex_html"]] if f["annex_html"] else [])]}
	return {"name": name, "status": doc.status, "pages": pages(name)}
