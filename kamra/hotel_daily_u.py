"""The figures of the unified hotel daily in its approved design (Batagonun,
28 Dec 2026): one A4 landscape page, five standard room types, the
categories, the hotel's revenue, the contract parties by room type, the
rooms in special states by their numbers and the price exceptions.

This module only reads the closed night. It keeps every detail the page has
no room for, so the hotel's figures are never lost or cut: the printed
fields and the electronic ones come back together, each (value, kind), with
the alerts the page's notes carry. The cells of the page wait for the shared
spec that WAFY writes; nothing here decides them.

What the page counts (sources file, integration-contract/
مصادر_بيانات_اليومية_الجديدة_داخل_KAMRA.md):
- a room is counted once in every classification; a room with a guest on it
  is occupied, whatever else it is marked;
- H.U is a room lived in under House Use; a House Use block with nobody in it
  is administrative and stays electronic;
- OCC is the rooms lived in by guests, complimentary and contract-exempt
  (CNB) included, house use left out;
- today's arrivals are counted apart, never added to occupancy, under an
  identifier of their own (not ARR, which the reports use for the average
  room rate)."""

from __future__ import annotations

import json
import re
from collections import defaultdict

import frappe
from frappe.utils import cint, flt, getdate

from kamra.entitlement_engine import minor

STANDARD = ("SGL", "DBL", "TRPL", "FAM", "STE")
PARTY_ROWS = 3
EXCEPTION_ROWS = 6
# KAMRA's meal plan codes in the words of the page (RO, BB, HB, FB, AI)
PLAN = {"EP": "RO", "CP": "BB", "MAP": "HB", "AP": "FB", "RO": "RO", "BB": "BB", "HB": "HB", "FB": "FB",
        "AI": "AI"}
FB_TYPES = ("Meal Plan", "Food & Beverage", "Minibar")
FB_OUTLETS = ("Restaurant", "Room Service", "Bar")


def category_columns() -> tuple:
	"""The category columns of the page, in their order: what the shared
	spec or WAFY's catalogue gave (kamra_daily_columns), else the approved
	categories in the order the catalogue made them. Never a list kept in the
	program."""
	given = frappe.defaults.get_global_default("kamra_daily_columns")
	if given:
		return tuple(json.loads(given))
	return tuple(frappe.get_all("Entitlement Category", filters={"status": "Approved", "kind": ("!=", "Historic")},
	                            order_by="creation asc", pluck="name"))


def standard_of(central_code: str | None) -> str | None:
	"""The standard row of a central room type: the code itself when it is
	one of the five, else what WAFY's catalogue said it stands for. Never a
	guess from the code's letters (STD is not SGL)."""
	code = (central_code or "").strip().upper()
	if not code:
		return None
	if code in STANDARD:
		return code
	std = frappe.defaults.get_global_default(f"kamra_wafy_std:{code}")
	return std if std in STANDARD else None


def room_types(property: str) -> dict:
	out = {}
	for rt in frappe.get_all("Room Type", filters={"property": property},
	                         fields=["name", "room_type_code", "central_code", "room_type_name"]):
		out[rt.name] = frappe._dict(local=rt.room_type_code or rt.name, central=(rt.central_code or "").strip(),
		                            std=standard_of(rt.central_code))
	return out


def _natural(n: str):
	return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", str(n or ""))]


def _numbers(rooms) -> str:
	return ", ".join(sorted(rooms, key=_natural))


def _stays(property: str, date: str) -> list:
	"""The overnight stays of the night, with the night's price row and the
	room's own number and type."""
	return frappe.db.sql(
		"""
		SELECT r.name, r.room, rm.room_number, COALESCE(rm.room_type, r.room_type) AS room_type,
		       r.room_type AS booked_type, r.adults, IFNULL(r.children, 0) AS children, r.check_in_date,
		       r.market_segment, r.group_booking, r.company, r.travel_agent, r.meal_plan, r.price_exception,
		       nr.entitlement_category, nr.billing_status, nr.members, nr.exempt_minor, nr.reference_minor,
		       nr.approved_minor, nr.agreed_minor, nr.exception_discount_minor, nr.components, nr.price_status
		FROM `tabReservation` r
		LEFT JOIN `tabRoom` rm ON rm.name = r.room
		LEFT JOIN `tabReservation Night Rate` nr ON nr.parent = r.name AND nr.parenttype = 'Reservation'
		  AND nr.stay_date = %(d)s
		WHERE r.property = %(p)s AND r.status IN ('Checked In', 'Checked Out')
		  AND IFNULL(r.is_day_use, 0) = 0 AND r.check_in_date <= %(d)s AND r.check_out_date > %(d)s
		ORDER BY r.check_in_date, r.name
		""", {"p": property, "d": date}, as_dict=True)


def _persons(s) -> int:
	if s.price_status == "contract" and s.members:
		return cint(s.members)
	return cint(s.adults) + cint(s.children)


def _guest_kind(s) -> str:
	"""COMP, CNB or SOLD for a guest stay; HU for house use."""
	if s.market_segment == "House Use":
		return "HU"
	if s.billing_status == "CNB":
		return "CNB"
	if s.market_segment == "Complimentary":
		return "COMP"
	return "SOLD"


def note(alerts: list, text: str) -> None:
	"""A line the page's notes carry, in the spec's fixed words (05.0, 11)."""
	alerts.append(text)


def printed_code(room) -> str:
	"""The room's code on the daily in spec 06: its own printed code where the
	hotel's numbers need one (the building before the number), else the number."""
	return room.daily_code or room.room_number or room.name


def rooms_and_categories(property: str, date: str, put, alerts: list, spec: str = "05") -> list:
	"""The main table, the category matrix and the special rooms (spec 05.0,
	sections 4 to 6 and 9)."""
	from kamra.room_night_history import out_of_order_on, out_of_service_on
	types = room_types(property)
	rooms = frappe.get_all("Room", filters={"property": property},
	                       fields=["name", "room_number", "room_type", "daily_code"])
	ooo = set(out_of_order_on(property, date))
	oos = set(out_of_service_on(property, date))
	blocks = defaultdict(set)
	for b in frappe.db.sql(
		"""SELECT reason, room FROM `tabRoom Block`
		WHERE property = %(p)s AND block_status = 'Active' AND from_date <= %(d)s AND to_date > %(d)s""",
		{"p": property, "d": date}, as_dict=True):
		blocks[b.reason].add(b.room)
	stays = _stays(property, date)
	on_room = defaultdict(list)
	for s in stays:
		on_room[s.room or f"no-room:{s.name}"].append(s)
	number = {r.name: printed_code(r) if spec == "06" else r.room_number or r.name for r in rooms}
	if spec == "06":
		for s in stays:  # the price exceptions print the same code
			s.room_number = number.get(s.room)

	state = {}  # room -> OCC, HU, OOO, OOS, HUB, VIP, VAC
	kind = {}   # guest room -> SOLD, COMP, CNB
	lead = {}   # guest room -> the stay whose category the room takes
	for r in rooms:
		here = on_room.get(r.name, [])
		guests = [s for s in here if _guest_kind(s) != "HU"]
		if guests:
			state[r.name] = "OCC"
			kinds = {_guest_kind(s) for s in guests}
			kind[r.name] = "SOLD" if "SOLD" in kinds or len(kinds) > 1 else kinds.pop()
			lead[r.name] = sorted(guests, key=lambda s: (-_persons(s), str(s.check_in_date), s.name))[0]
		elif here:
			state[r.name] = "HU"
		elif r.name in ooo:
			state[r.name] = "OOO"
		elif r.name in oos:
			state[r.name] = "OOS"
		elif r.name in blocks["House Use"]:
			state[r.name] = "HUB"
		elif r.name in blocks["VIP Hold"]:
			state[r.name] = "VIP"
		else:
			state[r.name] = "VAC"
		if here and r.name in ooo:  # lived in, so counted as lived in (KAMRA's reply, objection a)
			put(f"RM.CONFLICT.{number[r.name]}", "OOO", "code")
			note(alerts, f"غرفة {number[r.name]} مسجلة خارج الخدمة وعليها إقامة، فحُسبت مشغولة")
	for key in on_room:
		if key.startswith("no-room:"):
			note(alerts, f"إقامة بلا غرفة مخصصة لم تُحسب في الغرف: {key.split(':', 1)[1]}")

	# ---- the main table: the five standard rows, and every local type in the detail
	std_of = {}
	local_of = {}
	for r in rooms:
		t = types.get(r.room_type) or frappe._dict(local=r.room_type, std=None)
		std_of[r.name], local_of[r.name] = t.std, t.local
	counts = defaultdict(lambda: defaultdict(int))
	for r in rooms:
		st = state[r.name]
		for key in ([std_of[r.name]] if std_of[r.name] else []) + [f"L:{local_of[r.name]}"]:
			c = counts[key]
			c["PHY"] += 1
			c[st] += 1
			if st == "OCC":
				c[kind[r.name]] += 1
	unmapped = sorted({local_of[r.name] for r in rooms if not std_of[r.name]})
	for lc in unmapped:
		c = counts[f"L:{lc}"]
		note(alerts, f"نوع غير مربوط {lc}: PHY {c['PHY']} OCC {c['OCC']}")
	put("ID.UNMAPPED_TYPES", ",".join(unmapped) or None, "code")
	for key in list(STANDARD) + sorted(k for k in counts if k.startswith("L:")):
		_room_fields(put, key, counts[key])

	# ---- the categories: a guest room once, under its lead stay's category
	columns = category_columns()
	cat = defaultdict(lambda: [0, 0, 0, 0])  # rooms, persons, adults, children
	use = defaultdict(lambda: [0, 0])
	outside = defaultdict(lambda: [0, 0])     # a category outside the columns, by its own code

	def column(cc):
		return cc if cc in columns or cc == "NOCAT" else "NOCAT"

	for r in rooms:
		if state[r.name] != "OCC":
			continue
		std = std_of[r.name] or f"L:{local_of[r.name]}"
		cc = lead[r.name].entitlement_category or "NOCAT"
		cat[(std, column(cc))][0] += 1
		if column(cc) != cc:
			outside[(std, cc)][0] += 1
		if kind[r.name] in ("COMP", "CNB"):
			use[(std, column(cc), kind[r.name])][0] += 1
		for s in on_room[r.name]:
			if _guest_kind(s) == "HU":
				continue
			scc = s.entitlement_category or "NOCAT"
			p = _persons(s)
			contract = s.price_status == "contract"
			row = cat[(std, column(scc))]
			row[1] += p
			row[2] += p if contract else cint(s.adults)
			row[3] += 0 if contract else cint(s.children)
			if column(scc) != scc:
				outside[(std, scc)][1] += p
			if _guest_kind(s) in ("COMP", "CNB"):
				use[(std, column(scc), _guest_kind(s))][1] += p
	for (std, col), (r_, p, a, ch) in sorted(cat.items()):
		put(f"CAT.R.{std}.{col}", r_, "int")
		put(f"CAT.P.{std}.{col}", p, "int")
		put(f"CAT.A.{std}.{col}", a, "int")
		put(f"CAT.C.{std}.{col}", ch, "int")
	by_code = defaultdict(lambda: [0, 0])
	for (std, cc), (r_, p) in sorted(outside.items()):
		put(f"CAT.R.{std}.{cc}", r_, "int")
		put(f"CAT.P.{std}.{cc}", p, "int")
		by_code[cc][0] += r_
		by_code[cc][1] += p
	for cc, (r_, p) in sorted(by_code.items()):
		note(alerts, f"فئة {cc} ضمن بلا فئة: {r_} غرف {p} أفراد")
	for (std, col, k), (r_, p) in sorted(use.items()):
		put(f"USE.R.{std}.{col}.{k}", r_, "int")
		put(f"USE.P.{std}.{col}.{k}", p, "int")
	put("RM.HU_PERSONS", sum(_persons(s) for s in stays if _guest_kind(s) == "HU" and s.room), "int")

	# ---- the rooms in special states, by their operating numbers
	sr = {"OOO": [r for r in state if state[r] == "OOO"],
	      "COMP": [r for r in state if state[r] == "OCC" and kind[r] == "COMP"],
	      "CNB": [r for r in state if state[r] == "OCC" and kind[r] == "CNB"]}
	seen = {}
	for k, lst in sr.items():
		for r in lst:
			if number[r] in seen:
				frappe.throw(f"Room number {number[r]} is listed as {seen[number[r]]} and as {k} on {date}.")
			seen[number[r]] = k
		put(f"SR.{k}", _numbers(number[r] for r in lst) or None, "rooms")
		for r in lst:
			put(f"SR.{k}.{number[r]}.STD", std_of[r], "code")
			put(f"SR.{k}.{number[r]}.LOCAL", local_of[r], "code")
	_ooo_history(property, date, [(r, number[r]) for r in sr["OOO"]], put)
	return stays


def _room_fields(put, t, c):
	put(f"RM.PHY.{t}", c["PHY"], "int")
	put(f"RM.OOO.{t}", c["OOO"], "int")
	put(f"RM.HU.{t}", c["HU"], "int")
	put(f"RM.OCC.{t}", c["OCC"], "int")
	put(f"RM.VAC.{t}", c["VAC"], "int")
	put(f"RM.OOS.{t}", c["OOS"], "int")
	put(f"RM.HUB.{t}", c["HUB"], "int")
	put(f"RM.VIP.{t}", c["VIP"], "int")
	put(f"RM.BLOCKED_OTHER.{t}", c["OOS"] + c["HUB"] + c["VIP"], "int")
	put(f"RM.SOLD.{t}", c["SOLD"], "int")
	put(f"RM.COMP.{t}", c["COMP"], "int")
	put(f"RM.CNB.{t}", c["CNB"], "int")
	put(f"RM.OCC_ACTUAL.{t}", c["OCC"] + c["HU"], "int")
	put(f"RM.CAP.{t}", c["PHY"] - c["OOO"], "int")


def _ooo_history(property, date, rooms, put) -> None:
	"""For each room out of order: the first night of its unbroken run in the
	night audit's record (or its maintenance block), its reason and the date
	it is due back. WAFY keeps the history by room number."""
	from frappe.utils import add_days
	for room, num in rooms:
		nights = {str(d) for d in frappe.get_all(
			"Room Night Status", filters={"property": property, "room": room, "status": "Out of Order",
			                              "business_date": ("<=", date)}, pluck="business_date")}
		block = frappe.db.sql(
			"""SELECT from_date, to_date, IFNULL(note, '') AS note FROM `tabRoom Block`
			WHERE property = %(p)s AND room = %(r)s AND reason = 'Maintenance' AND block_status = 'Active'
			  AND from_date <= %(d)s AND to_date > %(d)s ORDER BY from_date LIMIT 1""",
			{"p": property, "r": room, "d": date}, as_dict=True)
		since = getdate(date)
		while str(add_days(since, -1)) in nights:
			since = getdate(add_days(since, -1))
		if block and getdate(block[0].from_date) < since:
			since = getdate(block[0].from_date)
		reason = (block[0].note if block else None) or frappe.db.get_value("Room", room, "service_reason")
		until = str(block[0].to_date) if block else frappe.db.get_value("Room", room, "service_until")
		put(f"SR.OOO.{num}.SINCE", str(since), "date")
		put(f"SR.OOO.{num}.REASON", reason or None, "text")
		put(f"SR.OOO.{num}.UNTIL", str(until) if until else None, "date")


def arrivals(property: str, date: str, put) -> None:
	"""Today's arrivals (حجز اليوم, spec 05.0, 5.4): the rooms of the
	confirmed bookings due on the date, whether the guest came by the close
	or not; one who did not come became a no-show at the close and is still
	one who was due. A booking is one room in KAMRA. Day use is not a stay,
	and a booking cancelled is not due. Never added to occupancy."""
	types = room_types(property)
	rows = frappe.db.sql(
		"""SELECT room_type, status FROM `tabReservation`
		WHERE property = %(p)s AND check_in_date = %(d)s AND IFNULL(is_day_use, 0) = 0
		  AND status IN ('Confirmed', 'No Show', 'Checked In', 'Checked Out')""",
		{"p": property, "d": date}, as_dict=True)
	pending, came = defaultdict(int), defaultdict(int)
	for r in rows:
		t = types.get(r.room_type)
		keys = ([t.std] if t and t.std else []) + [f"L:{t.local if t else r.room_type}"]
		for key in keys:
			if r.status in ("Confirmed", "No Show"):
				pending[key] += 1
			else:
				came[key] += 1
	for key in list(STANDARD) + sorted({k for k in (*pending, *came) if k.startswith("L:")}):
		put(f"RM.ARRIVALS.{key}", pending[key] + came[key], "int")
		put(f"RM.ARRIVED.{key}", came[key], "int")
		put(f"RM.ARR_PENDING.{key}", pending[key], "int")


def _lines(property: str, date: str) -> list:
	return frappe.db.sql(
		"""
		SELECT fc.name, fc.charge_type, IFNULL(fc.levy_link, '') AS levy_link, IFNULL(fc.description, '') AS description,
		       IFNULL(r.is_day_use, 0) AS du, IF(r.status = 'No Show', 1, 0) AS ns,
		       fc.amount, IFNULL(fc.gst_amount, 0) AS tax, fc.parent AS folio
		FROM `tabFolio Charge` fc JOIN `tabFolio` f ON f.name = fc.parent
		LEFT JOIN `tabReservation` r ON r.name = COALESCE(NULLIF(fc.reservation, ''), f.reservation)
		WHERE f.property = %(p)s AND fc.posting_date = %(d)s AND IFNULL(fc.void_reason, '') = ''
		  AND fc.charge_type != 'Opening Balance'
		""", {"p": property, "d": date}, as_dict=True)


def revenue(property: str, date: str, put, alerts: list, du_basis: str = "POSTED", spec: str = "05") -> None:
	"""The hotel's revenue for the day as its books carry it (spec 05.0, 7).

	The gross is every line posted on the business date: the stay, the
	package meals, food and drink, the extras, day use, no-show fees, the
	service and the tax, plus the outlets' bills that never went on a room's
	folio and the functions held. A bill posted to a room from an outlet is
	on the folio and is counted there once. A settlement of an earlier night
	is in the gross on the day it was posted, the day the books recognise it,
	so the printed totals are the day's books; it stays out of the stay's own
	revenue, the only base of ADR and RevPAR (KAMRA's reply, objection c).

	Food and drink carries its own service and tax (levy_link), so the total
	without it is gross less all of it."""
	from frappe.utils import nowdate
	adj = {a.name: a for a in frappe.get_all("Contract Adjustment", filters={
		"property": property, "status": "Approved", "posting_date": date},
		fields=["name", "amount_minor", "nights"])}
	lines = _lines(property, date)
	parent_of = {l.levy_link: l for l in lines if l.levy_link and l.charge_type != "Room Levy"}
	g = defaultdict(float)
	settled = defaultdict(float)
	for l in lines:
		amt, tax = flt(l.amount), flt(l.tax)
		g["TAX"] += tax
		head = l
		if l.charge_type == "Room Levy":
			g["SERVICE"] += amt
			head = parent_of.get(l.levy_link) or l
		if head.charge_type in FB_TYPES:
			g["FB_GROSS"] += amt + tax
			g["FB_TAX"] += tax
			if l.charge_type != "Room Levy":
				g["FB_NET"] += amt
		if head.du:
			g["DU_POSTED"] += amt + tax
		if l.charge_type == "Room Levy":
			continue
		ref = next((a for a in adj if a in l.description), None) if l.charge_type == "Rate Adjustment" else None
		if ref:
			settled[ref] += amt + tax
		elif l.charge_type in ("Room", "Rate Adjustment", "Extra Guests", "Discount", "Allowance"):
			key = "NO_SHOW" if l.ns else (None if l.du else "STAY_NET")
			if key:
				g[key] += amt
		elif l.charge_type == "Meal Plan":
			g["PKG_MEALS"] += amt
		elif l.charge_type not in FB_TYPES:
			g["EXTRAS"] += amt
	folio = sum(flt(l.amount) + flt(l.tax) for l in lines)
	# outlet bills paid at the outlet: on no folio, so not counted above
	pos = frappe.db.sql(
		"""SELECT o.order_total, IFNULL(o.menu_tax, 0) AS tax, IFNULL(o.levy_amount, 0) AS levy,
		          IFNULL(po.outlet_type, 'Other') AS outlet_type
		FROM `tabPOS Order` o LEFT JOIN `tabPOS Outlet` po ON po.name = o.outlet
		WHERE o.property = %(p)s AND o.status = 'Delivered' AND IFNULL(o.nc, 0) = 0
		  AND IFNULL(o.posted_to_folio, 0) = 0 AND COALESCE(o.business_date, DATE(o.creation)) = %(d)s""",
		{"p": property, "d": date}, as_dict=True)
	outlet = outlet_tax = outlet_fb = outlet_fb_tax = outlet_fb_net = 0.0
	for o in pos:
		outlet += flt(o.order_total)
		outlet_tax += flt(o.tax)
		if o.outlet_type in FB_OUTLETS:
			outlet_fb += flt(o.order_total)
			outlet_fb_tax += flt(o.tax)
			outlet_fb_net += flt(o.order_total) - flt(o.tax) - flt(o.levy)
	events = frappe.db.sql(
		"""SELECT COALESCE(SUM(grand_total), 0) AS gross, COALESCE(SUM(tax_amount), 0) AS tax,
		          COALESCE(SUM(service_charge), 0) AS service
		FROM `tabVenue Booking` WHERE property = %(p)s AND IFNULL(folio, '') = '' AND event_date = %(d)s
		  AND (status = 'Completed' OR (status = 'Confirmed' AND event_date <= %(t)s))""",
		{"p": property, "d": date, "t": nowdate()}, as_dict=True)[0]
	posted = folio + outlet + flt(events.gross)
	gross = posted
	tax = g["TAX"] + outlet_tax + flt(events.tax)
	fb = g["FB_GROSS"] + outlet_fb + flt(events.gross)
	put("REV.HOTEL_GROSS", minor(gross), "money")
	put("REV.HOTEL_EX_TAX", minor(gross - tax), "money")
	put("REV.HOTEL_EX_FB", minor(gross - fb), "money")
	put("ID.DU_BASIS", du_basis, "code")
	put("REV.DU_POSTED", minor(g["DU_POSTED"]), "money")
	put("REV.STAY_NET", minor(g["STAY_NET"]), "money")
	put("REV.PKG_MEALS", minor(g["PKG_MEALS"]), "money")
	put("REV.FB_GROSS", minor(fb), "money")
	put("REV.FB_NET", minor(g["FB_NET"] + outlet_fb_net + flt(events.gross) - flt(events.tax) - flt(events.service)),
	    "money")
	put("REV.EXTRAS", minor(g["EXTRAS"]), "money")
	put("REV.NO_SHOW", minor(g["NO_SHOW"]), "money")
	put("REV.SERVICE", minor(g["SERVICE"]), "money")
	put("REV.TAX", minor(tax), "money")
	put("REV.OUTLET_DIRECT", minor(outlet), "money")
	put("REV.EVENTS", minor(flt(events.gross)), "money")
	put("REV.ADJ_PRIOR_POSTED", minor(sum(settled.values())), "money")
	for n, (ref, amount) in enumerate(sorted(settled.items()), start=1):
		nights = json.loads(adj[ref].nights or "[]")
		put(f"REV.ADJ_PRIOR.{n}.REF", ref, "code")
		put(f"REV.ADJ_PRIOR.{n}.NIGHTS", ",".join(sorted(k.split("|")[-1] for k in nights)) or None, "text")
		put(f"REV.ADJ_PRIOR.{n}.AMOUNT", minor(amount), "money")
	if settled:
		note(alerts, f"منها تسويات عن ليالٍ سابقة: {sum(settled.values()):.2f}")
	put("REC.POSTED_TODAY", minor(posted), "money")
	# collections, apart from revenue: what came in on the day
	day, du = money_in(property, date)
	put("PAY.DAY", minor(day), "money")
	put("PAY.DU", minor(du), "money")
	if spec == "06":  # 06.0, 4.1: the page prints PAY.DU and the posted value stays beside it
		return
	put("REV.DU_PRINTED", minor(g["DU_POSTED"]) if du_basis == "POSTED" else
	    minor(sum(flt(x.amount) for x in pay if x.du)), "money")
	put("RM.DU_ROOMS", cint(frappe.db.sql(
		"""SELECT COUNT(*) FROM `tabReservation` WHERE property = %(p)s AND IFNULL(is_day_use, 0) = 1
		AND status IN ('Checked In', 'Checked Out') AND check_in_date = %(d)s""",
		{"p": property, "d": date})[0][0]), "int")


def money_in(property: str, date: str) -> tuple[float, float]:
	"""Money taken on the folios on a day, (all, day use), less what was given
	back. A refund is a negative row already, so the rows are only added.
	Left out: a bill moved to a company account (Company Credit: the company
	pays later), a security deposit and its refund (held, not earned), and a
	deposit brought over at go-live (the old system took it). The first and
	the last are left out by cashier.collections too."""
	from kamra.deposit import REFUND_REASON
	from kamra.golive import DEPOSIT_REF
	rows = frappe.db.sql(
		"""SELECT IFNULL(r.is_day_use, 0) AS du, SUM(fp.amount) AS amount
		FROM `tabFolio Payment` fp
		JOIN `tabFolio` f ON f.name = fp.parent AND fp.parenttype = 'Folio'
		LEFT JOIN `tabReservation` r ON r.name = f.reservation
		LEFT JOIN `tabFolio Payment` undone ON undone.name = fp.refund_of
		WHERE f.property = %(p)s AND fp.posting_date = %(d)s
		AND fp.payment_kind != 'Security Deposit'
		AND IFNULL(fp.mode, '') != 'Company Credit'
		AND IFNULL(fp.reference, '') NOT LIKE %(opening)s
		AND NOT (fp.payment_kind = 'Refund' AND (
			IFNULL(fp.deposit_reservation, '') != ''
			OR IFNULL(fp.reference, '') LIKE %(deposit_back)s
			OR IFNULL(undone.payment_kind, '') = 'Security Deposit'))
		GROUP BY IFNULL(r.is_day_use, 0)""",
		{"p": property, "d": date, "opening": DEPOSIT_REF + "%", "deposit_back": REFUND_REASON + "%"},
		as_dict=True)
	return sum(flt(x.amount) for x in rows), sum(flt(x.amount) for x in rows if x.du)


def day_use_rooms(property: str, date: str, put, alerts: list) -> None:
	"""The day-use rooms in spec 06.0 (4.2): each room once however often it
	was used, with how many times, by its printed code. A use with no room on
	it is kept in the detail and said in the notes, never given a number."""
	types = room_types(property)
	uses = defaultdict(int)
	bare = 0
	for r in frappe.get_all("Reservation", filters={"property": property, "is_day_use": 1, "check_in_date": date,
	                                                "status": ("in", ("Checked In", "Checked Out"))}, fields=["room"]):
		if r.room:
			uses[r.room] += 1
		else:
			bare += 1
	rooms = {r.name: r for r in frappe.get_all("Room", filters={"name": ("in", list(uses) or [""])},
	                                           fields=["name", "room_number", "daily_code", "room_type"])}
	put("RM.DU_ROOMS", len(uses), "int")
	put("RM.DU_USES", sum(uses.values()) + bare, "int")
	put("RM.DU_NO_ROOM", bare, "int")
	if bare:
		note(alerts, f"استخدام نهاري بلا غرفة مخصصة: {bare}")
	put("SR.DU", _numbers(printed_code(rooms[r]) for r in uses) or None, "rooms")
	for r, n in uses.items():
		t = types.get(rooms[r].room_type) or frappe._dict(local=rooms[r].room_type, std=None)
		base = f"SR.DU.{printed_code(rooms[r])}"
		put(f"{base}.STD", t.std, "code")
		put(f"{base}.LOCAL", t.local, "code")
		put(f"{base}.USES", n, "int")


def vips(property: str, stays: list) -> list:
	"""The VIPs who slept in the hotel that night (06.0, 4.5), in the order of
	their rooms: the code of the room, the name and the position. They are
	among the guests already counted, so nothing is added anywhere. Kept apart
	from the figures: only Permission Type view_vip opens them."""
	out = []
	for s in stays:
		doc = frappe.db.get_value("Reservation", s.name, "guest")
		people = [doc] + frappe.get_all("Stay Occupant", filters={"parent": s.name, "parenttype": "Reservation",
		                                                          "guest": ("is", "set")}, pluck="guest")
		for g in frappe.get_all("Guest", filters={"name": ("in", [p for p in people if p] or [""]), "vip": 1},
		                        fields=["full_name", "position"], order_by="full_name asc"):
			row = {"ROOM": s.room_number if s.room else None, "NAME": g.full_name, "POSITION": g.position or None}
			if row not in out:
				out.append(row)
	return sorted(out, key=lambda x: (x["ROOM"] is None, _natural(x["ROOM"]), x["NAME"] or ""))


def _party(s) -> tuple:
	"""The contract party of a stay, by its central code, with its contract."""
	if s.group_booking:
		gb = frappe.db.get_value("Group Booking", s.group_booking, ["company", "group_contract"], as_dict=True)
		if gb and gb.group_contract:
			c = frappe.get_cached_doc("Group Contract", gb.group_contract)
			party = c.contract_party or gb.company
			return party, frappe.db.get_value("Corporate Account", party, "central_code"), c
	cc = s.entitlement_category
	if cc and frappe.db.get_value("Entitlement Category", cc, "kind") == "Contract":
		if s.company:
			return s.company, frappe.db.get_value("Corporate Account", s.company, "central_code"), None
		if s.travel_agent:
			return s.travel_agent, None, None
	return None, None, None


def _contract_price(s, contract) -> dict:
	"""What the contract makes the room worth for the night, service and tax
	included, with the meals of its plan. A contract that prices the person:
	the person's price times the persons counted in the room that night (who
	came and has not left), so rooms with different numbers have different
	prices and the page says «متعدد» (KAMRA's reply, objection d). An exempt
	night keeps the contract's price; what is due on it is zero."""
	comp = json.loads(s.components or "{}") if s.components else {}
	c = comp.get("contract") or {}
	persons = cint(s.members) or _persons(s)
	if c:
		value = flt(c.get("room_reference")) + flt(c.get("meals_reference"))
		basis = "PERSON" if contract and (contract.pricing_basis or "").startswith("Per person") else "ROOM"
		per_person = round(value / persons, 2) if persons and basis == "PERSON" else None
		return {"price": value, "per_person": per_person, "persons": persons, "basis": basis,
		        "due": flt(c.get("room")) + flt(c.get("meals"))}
	value = cint(s.reference_minor or s.approved_minor or s.agreed_minor) / 100
	return {"price": value, "per_person": None, "persons": persons, "basis": "ROOM",
	        "due": cint(s.approved_minor or s.agreed_minor) / 100}


def contracts(property: str, date: str, stays: list, put, alerts: list) -> int:
	"""The contract parties by room type (spec 05.0, 8): rooms, meal plan and
	the room's contract price. Prices or plans that differ within a party and
	a type are never averaged: the cell says MULTI and each group is kept
	with its rooms. Every party is kept; the page shows three."""
	types = room_types(property)
	groups = defaultdict(lambda: defaultdict(lambda: [0, 0, 0.0, 0]))
	names, contract_of = {}, {}
	seen = set()
	for s in stays:
		if not s.room or s.market_segment == "House Use":
			continue
		party, code, contract = _party(s)
		if not party:
			continue
		key = code or f"LOCAL-{party}"
		if not code and key not in names:
			note(alerts, f"جهة بلا كود مركزي محفوظة بكودها المحلي: {party}")
		names[key] = frappe.db.get_value("Corporate Account", party, "company_name") or party
		if contract:
			contract_of[key] = contract
		t = types.get(s.room_type)
		std = (t.std if t else None) or f"L:{t.local if t else s.room_type}"
		meal = frappe.db.get_value("Meal Plan", s.meal_plan, "code") if s.meal_plan else None
		plan = PLAN.get((meal or "").upper(), meal or "RO")
		p = _contract_price(s, contract)
		g = groups[(key, std)][(plan, round(p["price"], 2), p["basis"], p["per_person"])]
		if (key, s.room) not in seen:
			g[0] += 1
			seen.add((key, s.room))
			if s.billing_status == "CNB":
				g[3] += 1
		g[1] += p["persons"]
		g[2] += p["due"]
	parties = defaultdict(int)
	for (key, _std), gs in groups.items():
		parties[key] += sum(x[0] for x in gs.values())
	order = sorted(parties, key=lambda k: (-parties[k], k))
	for slot, key in enumerate(order, start=1):
		put(f"CT.{slot}.NAME", names[key], "text")
		put(f"CT.{slot}.CODE", key, "code")
		c = contract_of.get(key)
		if c:
			put(f"CTR.{key}.CONTRACT", c.contract_no or c.name, "text")
			put(f"CTR.{key}.FROM", str(c.valid_from) if c.valid_from else None, "date")
			put(f"CTR.{key}.TO", str(c.valid_to) if c.valid_to else None, "date")
		stds = [k for k in (*STANDARD, *sorted({s for (p, s) in groups if p == key and s.startswith("L:")}))
		        if (key, k) in groups]
		cnb = 0
		for std in stds:
			gs = groups[(key, std)]
			rooms = sum(x[0] for x in gs.values())
			plans = {k[0] for k in gs}
			prices = {k[1] for k in gs}
			if not std.startswith("L:"):
				put(f"CT.{slot}.ROOMS.{std}", rooms, "int")
				put(f"CT.{slot}.PLAN.{std}", plans.pop() if len(plans) == 1 else "MULTI", "code")
				put(f"CT.{slot}.PRICE.{std}", minor(prices.pop()) if len(prices) == 1 else "MULTI", "money")
			if len({k[1] for k in gs}) > 1 or len({k[0] for k in gs}) > 1:
				note(alerts, f"{names[key]} {std}: أسعار متعددة، التفصيل إلكتروني")
			for n, ((plan, price, basis, pp), (r_, persons, due, ex)) in enumerate(sorted(gs.items(), key=str),
			                                                                       start=1):
				base = f"CTR.{key}.{std}.{n}"
				put(f"{base}.ROOMS", r_, "int")
				put(f"{base}.PLAN", plan, "code")
				put(f"{base}.PRICE", minor(price), "money")
				put(f"{base}.PERSONS", persons, "int")
				put(f"{base}.BASIS", basis, "code")
				put(f"{base}.PER_PERSON", minor(pp) if pp is not None else None, "money")
				put(f"{base}.CNB", ex, "int")
				put(f"{base}.DUE", minor(due), "money")
				cnb += ex
		put(f"CTR.{key}.CNB_ROOMS", cnb, "int")
	return max(len(order) - PARTY_ROWS, 0)


def _full_name(user: str | None) -> str | None:
	if not user:
		return None
	return frappe.db.get_value("User", user, "full_name") or user


def exceptions(property: str, date: str, stays: list, put, alerts: list) -> int:
	"""The price exceptions in force on the night (spec 05.0, 10): each from
	its approved record, with the room, the guest's category, the room type,
	the discount on the night and the person who decided it. The name alone
	proves nothing: the record, its decision number and its approval go with
	it. An exception that made a room complimentary or house use is linked to
	its room, not printed here."""
	from kamra.hotel_daily import _role, _role_ar
	types = room_types(property)
	rows = []
	for s in stays:
		if not s.price_exception or not s.room:
			continue
		px = frappe.db.get_value("Price Exception", s.price_exception,
		                         ["name", "kind", "status", "approved_by", "approved_on", "decision_ref",
		                          "requested_by", "category"], as_dict=True)
		if not px or px.status not in ("Approved", "Used"):
			continue
		if px.kind != "Stay price":
			put(f"PX.LINKED.{s.room_number or s.room}", px.name, "code")
			continue
		reference = cint(s.reference_minor)
		approved = cint(s.approved_minor or s.agreed_minor)
		disc = max(reference - approved, 0)
		t = types.get(s.room_type)
		rows.append({"room": s.room_number or s.room, "cat": s.entitlement_category or px.category or "NOCAT",
		             "type": (t.std if t else None) or f"L:{t.local if t else s.room_type}",
		             "pct": round(disc * 100 / reference, 2) if reference else None, "amount": disc,
		             "approver": _full_name(px.approved_by), "px": px, "reference": reference, "approved": approved})
	rows.sort(key=lambda x: _natural(x["room"]))
	for n, x in enumerate(rows, start=1):
		px = x["px"]
		put(f"PX.{n}.ROOM", x["room"], "code")
		put(f"PX.{n}.CAT", x["cat"], "code")
		put(f"PX.{n}.TYPE", x["type"], "code")
		put(f"PX.{n}.PCT", x["pct"], "pct")
		put(f"PX.{n}.AMOUNT", x["amount"], "money")
		put(f"PX.{n}.APPROVER", x["approver"], "text")
		put(f"PX.{n}.KAMRA_ID", px.name, "code")
		put(f"PX.{n}.DECISION_REF", px.decision_ref or None, "text")
		put(f"PX.{n}.APPROVER_USER", px.approved_by, "code")
		put(f"PX.{n}.APPROVER_ROLE", _role_ar(_role(px.approved_by)) if px.approved_by else None, "text")
		put(f"PX.{n}.APPROVED_AT", _utc(px.approved_on), "time")
		put(f"PX.{n}.REF_PRICE", x["reference"], "money")
		put(f"PX.{n}.APPROVED_PRICE", x["approved"], "money")
		put(f"PX.{n}.REQUESTED_BY", px.requested_by, "code")
	return max(len(rows) - EXCEPTION_ROWS, 0)


def _utc(dt) -> str | None:
	from kamra.hotel_daily import _utc as utc
	return utc(dt)


def extract(property: str, date: str, du_basis: str = "POSTED", spec: str = "05") -> dict:
	"""Every figure of the night for the approved design, printed and
	electronic (spec 05.0), with the lines the page's notes carry. The
	overflow line names the daily by {DAILY_CODE}, filled in when the daily
	takes its number. In spec 06 the rooms go by their printed codes, day use
	by its rooms and what was collected, and the VIPs come apart (__vip__)."""
	if spec == "06":
		du_basis = "COLLECTED"
	date = str(getdate(date))
	v: dict = {}
	alerts: list[str] = []

	def put(key, value, kind):
		if key in v:
			frappe.throw(f"{key} is written twice.")
		v[key] = (value, kind)

	stays = rooms_and_categories(property, date, put, alerts, spec)
	arrivals(property, date, put)
	revenue(property, date, put, alerts, du_basis, spec)
	if spec == "06":
		day_use_rooms(property, date, put, alerts)
	ct_over = contracts(property, date, stays, put, alerts)
	px_over = exceptions(property, date, stays, put, alerts)
	put("ID.OVERFLOW", f"CT:{ct_over};PX:{px_over}" if (ct_over or px_over) else None, "code")
	if ct_over or px_over:
		note(alerts, f"جهات غير مطبوعة: {ct_over}، استثناءات غير مطبوعة: {px_over}، التفصيل مع اليومية {{DAILY_CODE}}")
	v["__alerts__"] = (list(dict.fromkeys(alerts)), "meta")
	v["__catalog__"] = (catalog_rows(property, v, spec), "meta")
	if spec == "06":
		v["__vip__"] = (vips(property, stays), "meta")
	return v


def catalog_rows(property: str, v: dict, spec: str = "05") -> list:
	"""The _catalog sheet (spec 05.1, 13): the hotel's room types with their
	standard rows, the categories, the parties of the night and every room by
	its number, so the reader checks each number against the hotel."""
	from kamra.central_catalog import wafy_label
	types = room_types(property)
	rows = []
	for t in sorted(types.values(), key=lambda t: t.local):
		rows.append(("room_type", t.central or t.local, wafy_label("TYPE", t.central) or t.local, t.std or "", t.local))
	for c in frappe.get_all("Entitlement Category", filters={"status": "Approved"}, fields=["name", "category_name"],
	                        order_by="creation asc"):
		rows.append(("category", c.name, wafy_label("CAT", c.name) or c.category_name or c.name, "", ""))
	for k, (val, _t) in sorted(v.items()):
		if k.startswith("CT.") and k.endswith(".CODE"):
			name = v.get(k.replace(".CODE", ".NAME"), (None,))[0]
			rows.append(("party", val, wafy_label("ACCT", val) or name or val, "", ""))
	for r in sorted(frappe.get_all("Room", filters={"property": property},
	                               fields=["name", "room_number", "room_type", "daily_code"]),
	                key=lambda r: _natural(printed_code(r) if spec == "06" else r.room_number)):
		t = types.get(r.room_type)
		rows.append(("room", printed_code(r) if spec == "06" else r.room_number, "", (t.std if t else "") or "", t.local if t else r.room_type))
	return rows
