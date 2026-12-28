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


def rooms_and_categories(property: str, date: str, put, alerts: list) -> list:
	"""The main table, the category matrix and the special rooms."""
	from kamra.room_night_history import out_of_order_on, out_of_service_on
	types = room_types(property)
	rooms = frappe.get_all("Room", filters={"property": property}, fields=["name", "room_number", "room_type"])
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
			if r.name in ooo:
				alerts.append(f"الغرفة {r.room_number} عليها إقامة ومسجلة خارج الخدمة، فحُسبت مشغولة")
		elif here:
			state[r.name] = "HU"
			if r.name in ooo:
				alerts.append(f"الغرفة {r.room_number} عليها استخدام داخلي ومسجلة خارج الخدمة، فحُسبت استخدامًا داخليًا")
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
	for key in on_room:
		if key.startswith("no-room:"):
			alerts.append(f"إقامة {key.split(':', 1)[1]} بلا غرفة مخصصة، ولم تُحسب في الغرف")

	# ---- the main table, by standard row and by local type
	row = {}
	unmapped = set()
	for r in rooms:
		t = types.get(r.room_type) or frappe._dict(local=r.room_type, central="", std=None)
		row[r.name] = t.std
		if not t.std:
			unmapped.add(t.local)
	counts = defaultdict(lambda: defaultdict(int))
	local = defaultdict(lambda: defaultdict(int))
	for r in rooms:
		st = state[r.name]
		t = types.get(r.room_type)
		lc = t.local if t else r.room_type
		for c in (counts[row[r.name] or "UNMAPPED"], local[lc]):
			c["PHY"] += 1
			c[st] += 1
			if st == "OCC":
				c[kind[r.name]] += 1
	for c in sorted(unmapped):
		alerts.append(f"نوع الغرفة {c} غير مربوط بنوع معياري في الكتالوج المركزي، وغرفه محفوظة إلكترونيًا بكوده")
	for std in STANDARD + (("UNMAPPED",) if unmapped else ()):
		c = counts[std]
		_room_fields(put, f"{std}", c)
	for lc in sorted(local):
		_room_fields(put, f"LOCAL.{lc}", local[lc], prefix="RMX")

	# ---- the categories: a guest room once, under its lead stay's category
	columns = category_columns()
	cat = defaultdict(lambda: [0, 0, 0, 0])  # rooms, persons, adults, children
	use = defaultdict(lambda: [0, 0])
	other = set()
	for r in rooms:
		if state[r.name] != "OCC":
			continue
		std = row[r.name] or "UNMAPPED"
		cc = lead[r.name].entitlement_category or "NOCAT"
		col = cc if cc in columns or cc == "NOCAT" else "NOCAT"
		if col != cc:
			other.add(cc)
		cat[(std, col)][0] += 1
		if kind[r.name] in ("COMP", "CNB"):
			use[(std, col, kind[r.name])][0] += 1
		for s in on_room[r.name]:
			if _guest_kind(s) == "HU":
				continue
			scc = s.entitlement_category or "NOCAT"
			scol = scc if scc in columns or scc == "NOCAT" else "NOCAT"
			if scol != scc:
				other.add(scc)
			p = _persons(s)
			cat[(std, scol)][1] += p
			contract = s.price_status == "contract"
			cat[(std, scol)][2] += p if contract else cint(s.adults)
			cat[(std, scol)][3] += 0 if contract else cint(s.children)
			if _guest_kind(s) in ("COMP", "CNB"):
				use[(std, scol, _guest_kind(s))][1] += p
	for cc in sorted(other):
		alerts.append(f"الفئة {cc} خارج أعمدة اليومية، فطُبعت في «بلا فئة» ومحفوظة بكودها إلكترونيًا")
	for (std, col), (r_, p, a, ch) in sorted(cat.items()):
		put(f"CAT.R.{std}.{col}", r_, "int")
		put(f"CAT.P.{std}.{col}", p, "int")
		put(f"CATX.A.{std}.{col}", a, "int")
		put(f"CATX.C.{std}.{col}", ch, "int")
	for (std, col, k), (r_, p) in sorted(use.items()):
		put(f"USE.R.{std}.{col}.{k}", r_, "int")
		put(f"USE.P.{std}.{col}.{k}", p, "int")
	# the categories each stay really carries, outside the columns too
	by_code = defaultdict(lambda: [0, 0])
	for r in rooms:
		if state[r.name] == "OCC":
			for s in on_room[r.name]:
				if _guest_kind(s) != "HU":
					by_code[s.entitlement_category or "NOCAT"][1] += _persons(s)
			by_code[lead[r.name].entitlement_category or "NOCAT"][0] += 1
	for cc, (r_, p) in sorted(by_code.items()):
		put(f"CATX.CODE.{cc}.R", r_, "int")
		put(f"CATX.CODE.{cc}.P", p, "int")
	hu_persons = sum(_persons(s) for s in stays if _guest_kind(s) == "HU" and s.room)
	put("RMX.HU_PERSONS", hu_persons, "int")

	# ---- the rooms in special states, by their operating numbers
	number = {r.name: r.room_number or r.name for r in rooms}
	sr = {"OOO": [r for r in state if state[r] == "OOO"],
	      "COMP": [r for r in state if state[r] == "OCC" and kind[r] == "COMP"],
	      "CNB": [r for r in state if state[r] == "OCC" and kind[r] == "CNB"]}
	seen = {}
	for k, lst in sr.items():
		for r in lst:
			if r in seen:
				frappe.throw(f"Room {number[r]} is both {seen[r]} and {k} on {date}.")
			seen[r] = k
		put(f"SR.{k}", _numbers(number[r] for r in lst) or None, "text")
		put(f"SRX.{k}.COUNT", len(lst), "int")
	_ooo_history(property, date, [(r, number[r], row[r] or "UNMAPPED") for r in sr["OOO"]], put)
	return stays


def _room_fields(put, key, c, prefix="RM"):
	put(f"{prefix}.PHY.{key}", c["PHY"], "int")
	put(f"{prefix}.OOO.{key}", c["OOO"], "int")
	put(f"{prefix}.HU.{key}", c["HU"], "int")
	put(f"{prefix}.OCC.{key}", c["OCC"], "int")
	put(f"{prefix}.VAC.{key}", c["VAC"], "int")
	x = "RMX" if prefix == "RM" else prefix
	put(f"{x}.OOS.{key}", c["OOS"], "int")
	put(f"{x}.HUB.{key}", c["HUB"], "int")
	put(f"{x}.VIP.{key}", c["VIP"], "int")
	put(f"{x}.BLOCKED_OTHER.{key}", c["OOS"] + c["HUB"] + c["VIP"], "int")
	put(f"{x}.SOLD.{key}", c["SOLD"], "int")
	put(f"{x}.COMP.{key}", c["COMP"], "int")
	put(f"{x}.CNB.{key}", c["CNB"], "int")
	put(f"{x}.OCC_ACTUAL.{key}", c["OCC"] + c["HU"], "int")
	put(f"{x}.CAP.{key}", c["PHY"] - c["OOO"], "int")


def _ooo_history(property, date, rooms, put) -> None:
	"""For each room out of order: the first night of its unbroken run in the
	night audit's record (or its maintenance block), its reason and the date
	it is due back. WAFY keeps the history by room number."""
	for n, (room, num, std) in enumerate(sorted(rooms, key=lambda x: _natural(x[1])), start=1):
		nights = set(str(d) for d in frappe.get_all(
			"Room Night Status", filters={"property": property, "room": room, "status": "Out of Order",
			                              "business_date": ("<=", date)}, pluck="business_date"))
		block = frappe.db.sql(
			"""SELECT from_date, to_date, IFNULL(note, '') AS note FROM `tabRoom Block`
			WHERE property = %(p)s AND room = %(r)s AND reason = 'Maintenance' AND block_status = 'Active'
			  AND from_date <= %(d)s AND to_date > %(d)s ORDER BY from_date LIMIT 1""",
			{"p": property, "r": room, "d": date}, as_dict=True)
		since = getdate(date)
		from frappe.utils import add_days
		while str(add_days(since, -1)) in nights:
			since = getdate(add_days(since, -1))
		if block and getdate(block[0].from_date) < since:
			since = getdate(block[0].from_date)
		reason = (block[0].note if block else None) or frappe.db.get_value("Room", room, "service_reason")
		until = str(block[0].to_date) if block else frappe.db.get_value("Room", room, "service_until")
		put(f"SRX.OOO.{n}.ROOM", num, "text")
		put(f"SRX.OOO.{n}.TYPE", std, "code")
		put(f"SRX.OOO.{n}.SINCE", str(since), "date")
		put(f"SRX.OOO.{n}.REASON", reason or None, "text")
		put(f"SRX.OOO.{n}.UNTIL", str(until) if until else None, "date")


def arrivals(property: str, date: str, put) -> None:
	"""Today's arrivals (حجز اليوم): the confirmed bookings due on the date,
	whether or not the guest came by the close; a booking is one room in
	KAMRA. The ones who came and the ones still due are kept apart. Day use
	is not a stay. Never added to occupancy."""
	types = room_types(property)
	rows = frappe.db.sql(
		"""SELECT room_type, status FROM `tabReservation`
		WHERE property = %(p)s AND check_in_date = %(d)s AND IFNULL(is_day_use, 0) = 0
		  AND status IN ('Confirmed', 'Checked In', 'Checked Out')""",
		{"p": property, "d": date}, as_dict=True)
	due, came = defaultdict(int), defaultdict(int)
	for r in rows:
		t = types.get(r.room_type)
		std = (t.std if t else None) or "UNMAPPED"
		if r.status == "Confirmed":
			due[std] += 1
		else:
			came[std] += 1
	for std in STANDARD + (("UNMAPPED",) if (due.get("UNMAPPED") or came.get("UNMAPPED")) else ()):
		put(f"RM.ARRIVALS.{std}", due[std] + came[std], "int")
		put(f"RMX.ARRIVALS_DUE.{std}", due[std], "int")
		put(f"RMX.ARRIVALS_CAME.{std}", came[std], "int")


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


def revenue(property: str, date: str, put) -> None:
	"""The hotel's revenue for the day as its books carry it.

	The gross is every line posted on the business date: the stay, the
	package meals, food and drink, the extras, day use, no-show fees, the
	service and the tax, a settlement of an earlier night on the day it was
	posted (its recognition date is unchanged), plus the outlets' bills that
	never went on a room's folio and the functions held. A bill posted to a
	room from an outlet is on the folio and is counted there once.

	Food and drink carries its own service and tax (levy_link), so the total
	without it is gross less all of it. The stay's own revenue is kept apart
	and is the only base of ADR and RevPAR; the gross never is."""
	from frappe.utils import nowdate
	adj = {a.name: a for a in frappe.get_all("Contract Adjustment", filters={
		"property": property, "status": "Approved", "posting_date": date}, fields=["name", "amount_minor"])}
	lines = _lines(property, date)
	parent_of = {l.levy_link: l for l in lines if l.levy_link and l.charge_type != "Room Levy"}
	g = defaultdict(float)
	for l in lines:
		amt, tax = flt(l.amount), flt(l.tax)
		g["TAX"] += tax
		head = l
		if l.charge_type == "Room Levy":
			g["SERVICE"] += amt
			head = parent_of.get(l.levy_link) or l
		settlement = l.charge_type == "Rate Adjustment" and any(a in l.description for a in adj)
		fb = head.charge_type in FB_TYPES
		if fb:
			g["FB_GROSS"] += amt + tax
			g["FB_TAX"] += tax
		if head.du:
			g["DU_GROSS"] += amt + tax
		if l.charge_type == "Room Levy":
			continue
		if settlement:
			g["SETTLEMENT_PRIOR"] += amt + tax
		elif l.charge_type in ("Room", "Rate Adjustment", "Extra Guests", "Discount", "Allowance"):
			key = "NO_SHOW" if l.ns else ("DU_NET" if l.du else "STAY_NET")
			g[key] += amt
		elif l.charge_type == "Meal Plan":
			g["MEALS_NET"] += amt
		elif l.charge_type in FB_TYPES:
			g["FB_NET_FOLIO"] += amt
		else:
			g["EXTRAS_NET"] += amt
	folio = sum(flt(l.amount) + flt(l.tax) for l in lines)
	# outlet bills paid at the outlet: on no folio, so not counted above
	pos = frappe.db.sql(
		"""SELECT o.order_total, IFNULL(o.menu_tax, 0) AS tax, IFNULL(o.levy_amount, 0) AS levy,
		          IFNULL(po.outlet_type, 'Other') AS outlet_type
		FROM `tabPOS Order` o LEFT JOIN `tabPOS Outlet` po ON po.name = o.outlet
		WHERE o.property = %(p)s AND o.status = 'Delivered' AND IFNULL(o.nc, 0) = 0
		  AND IFNULL(o.posted_to_folio, 0) = 0 AND COALESCE(o.business_date, DATE(o.creation)) = %(d)s""",
		{"p": property, "d": date}, as_dict=True)
	pos_gross = pos_tax = pos_fb = pos_fb_tax = 0.0
	for o in pos:
		pos_gross += flt(o.order_total)
		pos_tax += flt(o.tax)
		if o.outlet_type in FB_OUTLETS:
			pos_fb += flt(o.order_total)
			pos_fb_tax += flt(o.tax)
	events = frappe.db.sql(
		"""SELECT COALESCE(SUM(grand_total), 0) AS gross, COALESCE(SUM(tax_amount), 0) AS tax
		FROM `tabVenue Booking` WHERE property = %(p)s AND IFNULL(folio, '') = '' AND event_date = %(d)s
		  AND (status = 'Completed' OR (status = 'Confirmed' AND event_date <= %(t)s))""",
		{"p": property, "d": date, "t": nowdate()}, as_dict=True)[0]
	gross = folio + pos_gross + flt(events.gross)
	tax = g["TAX"] + pos_tax + flt(events.tax)
	fb = g["FB_GROSS"] + pos_fb + flt(events.gross)
	put("REV.HOTEL_GROSS", minor(gross), "minor")
	put("REV.HOTEL_EX_TAX", minor(gross - tax), "minor")
	put("REV.HOTEL_EX_FB", minor(gross - fb), "minor")
	put("REV.DU_GROSS", minor(g["DU_GROSS"]), "minor")
	for k in ("STAY_NET", "MEALS_NET", "EXTRAS_NET", "DU_NET", "NO_SHOW", "SERVICE", "SETTLEMENT_PRIOR"):
		put(f"REVX.{k}", minor(g[k]), "minor")
	put("REVX.TAX", minor(tax), "minor")
	put("REVX.FOLIO_GROSS", minor(folio), "minor")
	put("REVX.FB_GROSS", minor(fb), "minor")
	put("REVX.FB_TAX", minor(g["FB_TAX"] + pos_fb_tax + flt(events.tax)), "minor")
	put("REVX.POS_DIRECT_GROSS", minor(pos_gross), "minor")
	put("REVX.EVENTS_GROSS", minor(flt(events.gross)), "minor")
	# collections, apart from revenue: what came in on the day
	pay = frappe.db.sql(
		"""SELECT IFNULL(r.is_day_use, 0) AS du,
		          SUM(CASE WHEN fp.payment_kind = 'Refund' THEN -fp.amount ELSE fp.amount END) AS amount
		FROM `tabFolio Payment` fp JOIN `tabFolio` f ON f.name = fp.parent
		LEFT JOIN `tabReservation` r ON r.name = f.reservation
		WHERE f.property = %(p)s AND fp.posting_date = %(d)s AND fp.payment_kind != 'Security Deposit'
		GROUP BY IFNULL(r.is_day_use, 0)""", {"p": property, "d": date}, as_dict=True)
	put("PAY.DAY", minor(sum(flt(x.amount) for x in pay)), "minor")
	put("PAY.DU", minor(sum(flt(x.amount) for x in pay if x.du)), "minor")
	put("RM.DU_ROOMS", cint(frappe.db.sql(
		"""SELECT COUNT(*) FROM `tabReservation` WHERE property = %(p)s AND IFNULL(is_day_use, 0) = 1
		AND status IN ('Checked In', 'Checked Out') AND check_in_date = %(d)s""",
		{"p": property, "d": date})[0][0]), "int")


def _party(s) -> tuple[str | None, str | None, object]:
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
	included, with the meals of its plan; a contract that prices the person
	gives the person's price times the persons listed in the room."""
	comp = json.loads(s.components or "{}") if s.components else {}
	c = comp.get("contract") or {}
	persons = cint(s.members) or _persons(s)
	if c:
		value = flt(c.get("room_reference")) + flt(c.get("meals_reference"))
		basis = contract.pricing_basis if contract else "contract"
		per_person = round(value / persons, 2) if persons and basis and basis.startswith("Per person") else None
		return {"price": value, "per_person": per_person, "persons": persons, "basis": basis,
		        "due": flt(c.get("room")) + flt(c.get("meals"))}
	value = cint(s.reference_minor or s.approved_minor or s.agreed_minor) / 100
	return {"price": value, "per_person": None, "persons": persons, "basis": "Per room per night",
	        "due": cint(s.approved_minor or s.agreed_minor) / 100}


def contracts(property: str, date: str, stays: list, put, alerts: list) -> None:
	"""The contract parties by room type: rooms, meal plan and the room's
	contract price. Prices that differ within a party and a type are never
	averaged: the cell says so and each price is kept with its rooms."""
	types = room_types(property)
	groups = defaultdict(lambda: defaultdict(lambda: [0, 0]))  # (party, std) -> (plan, price, basis, pp) -> rooms, persons
	names, dues, exempt = {}, defaultdict(float), defaultdict(int)
	seen = set()
	for s in stays:
		if not s.room or s.market_segment == "House Use":
			continue
		party, code, contract = _party(s)
		if not party:
			continue
		key = code or f"LOCAL:{party}"
		if not code:
			alerts.append(f"الجهة {party} بلا كود مركزي، ومحفوظة بكودها المحلي")
		names[key] = frappe.db.get_value("Corporate Account", party, "company_name") or party
		t = types.get(s.room_type)
		std = (t.std if t else None) or "UNMAPPED"
		meal = frappe.db.get_value("Meal Plan", s.meal_plan, "code") if s.meal_plan else None
		plan = PLAN.get((meal or "").upper(), meal or "RO")
		p = _contract_price(s, contract)
		g = groups[(key, std)][(plan, round(p["price"], 2), p["basis"], p["per_person"])]
		if (key, s.room) not in seen:
			g[0] += 1
			seen.add((key, s.room))
		g[1] += p["persons"]
		dues[(key, std)] += p["due"]
		if s.billing_status == "CNB":
			exempt[(key, std)] += 1
	parties = defaultdict(int)
	for (key, _std), gs in groups.items():
		parties[key] += sum(x[0] for x in gs.values())
	order = sorted(parties, key=lambda k: (-parties[k], k))
	if len(order) > PARTY_ROWS:
		alerts.append(f"الجهات المتعاقدة {len(order)} والصفحة تتسع لـ{PARTY_ROWS}: الباقي محفوظ كاملًا بالتفصيل الإلكتروني لليومية")
	for i, key in enumerate(order, start=1):
		put(f"CTR.{i}.CODE", key, "code")
		put(f"CTR.{i}.NAME", names[key], "text")
		put(f"CTR.{i}.PRINTED", 1 if i <= PARTY_ROWS else 0, "int")
		for std in (*STANDARD, "UNMAPPED"):
			gs = groups.get((key, std))
			if not gs:
				continue
			rooms = sum(x[0] for x in gs.values())
			plans = {k[0] for k in gs}
			prices = {k[1] for k in gs}
			put(f"CTR.{i}.ROOMS.{std}", rooms, "int")
			put(f"CTR.{i}.PLAN.{std}", plans.pop() if len(plans) == 1 else "متعدد", "text")
			put(f"CTR.{i}.PRICE.{std}", minor(prices.pop()) if len(prices) == 1 else None, "minor")
			if len(prices) > 1 or len({k[0] for k in gs}) > 1:
				put(f"CTR.{i}.MULTI.{std}", 1, "int")
				alerts.append(f"الجهة {key} في النوع {std} بأكثر من سعر أو نوع إقامة: التفصيل محفوظ إلكترونيًا دون متوسط")
			put(f"CTRX.{i}.DUE.{std}", minor(dues[(key, std)]), "minor")
			put(f"CTRX.{i}.CNB_ROOMS.{std}", exempt[(key, std)], "int")
			for n, ((plan, price, basis, pp), (r_, persons)) in enumerate(sorted(gs.items(), key=str), start=1):
				put(f"CTRX.{i}.{std}.{n}.ROOMS", r_, "int")
				put(f"CTRX.{i}.{std}.{n}.PLAN", plan, "code")
				put(f"CTRX.{i}.{std}.{n}.PRICE", minor(price), "minor")
				put(f"CTRX.{i}.{std}.{n}.PERSONS", persons, "int")
				put(f"CTRX.{i}.{std}.{n}.BASIS", basis, "text")
				put(f"CTRX.{i}.{std}.{n}.PER_PERSON", minor(pp) if pp is not None else None, "minor")
	put("CTRX.COUNT", len(order), "int")


def _full_name(user: str | None) -> str | None:
	if not user:
		return None
	return frappe.db.get_value("User", user, "full_name") or user


def exceptions(property: str, date: str, stays: list, put, alerts: list) -> None:
	"""The price exceptions in force on the night: each from its approved
	record, with the room, the guest's category, the room type, the discount
	on the night and the person who decided it. The name alone proves
	nothing: the record, its decision number and its approval are kept with
	it."""
	types = room_types(property)
	rows = []
	for s in stays:
		if not s.price_exception or not s.room:
			continue
		px = frappe.db.get_value("Price Exception", s.price_exception,
		                         ["name", "kind", "status", "approved_by", "approved_on", "decision_ref",
		                          "requested_by", "price_minor", "category"], as_dict=True)
		if not px or px.status not in ("Approved", "Used") or px.kind != "Stay price":
			continue
		reference = cint(s.reference_minor)
		approved = cint(s.approved_minor or s.agreed_minor)
		disc = max(reference - approved, 0)
		t = types.get(s.room_type)
		rows.append({"room": s.room_number or s.room, "cat": s.entitlement_category or px.category or "NOCAT",
		             "type": (t.std if t else None) or "UNMAPPED", "pct": round(disc * 100 / reference, 2) if reference else None,
		             "amount": disc, "approver": _full_name(px.approved_by), "ref": px.name,
		             "decision": px.decision_ref, "approved_by": px.approved_by,
		             "approved_on": str(px.approved_on) if px.approved_on else None, "reference": reference,
		             "approved": approved, "requested_by": px.requested_by})
	rows.sort(key=lambda x: _natural(x["room"]))
	if len(rows) > EXCEPTION_ROWS:
		alerts.append(f"الاستثناءات السعرية {len(rows)} والصفحة تتسع لـ{EXCEPTION_ROWS}: الباقي محفوظ كاملًا بالتفصيل الإلكتروني لليومية")
	for n, x in enumerate(rows, start=1):
		put(f"PX.{n}.ROOM", x["room"], "text")
		put(f"PX.{n}.CAT", x["cat"], "code")
		put(f"PX.{n}.TYPE", x["type"], "code")
		put(f"PX.{n}.PCT", x["pct"], "dec")
		put(f"PX.{n}.AMOUNT", x["amount"], "minor")
		put(f"PX.{n}.APPROVER", x["approver"], "text")
		put(f"PX.{n}.PRINTED", 1 if n <= EXCEPTION_ROWS else 0, "int")
		put(f"PXX.{n}.REF", x["ref"], "text")
		put(f"PXX.{n}.DECISION_REF", x["decision"], "text")
		put(f"PXX.{n}.APPROVED_BY", x["approved_by"], "code")
		put(f"PXX.{n}.APPROVED_ON", x["approved_on"], "time")
		put(f"PXX.{n}.REQUESTED_BY", x["requested_by"], "code")
		put(f"PXX.{n}.REFERENCE", x["reference"], "minor")
		put(f"PXX.{n}.APPROVED", x["approved"], "minor")
	put("PXX.COUNT", len(rows), "int")


def extract(property: str, date: str) -> dict:
	"""Every figure of the night for the approved design, printed and
	electronic, with the alerts the page's notes carry."""
	date = str(getdate(date))
	v: dict = {}
	alerts: list[str] = []

	def put(key, value, kind):
		if key in v:
			frappe.throw(f"{key} is written twice.")
		v[key] = (value, kind)

	stays = rooms_and_categories(property, date, put, alerts)
	arrivals(property, date, put)
	revenue(property, date, put)
	contracts(property, date, stays, put, alerts)
	exceptions(property, date, stays, put, alerts)
	v["__alerts__"] = (list(dict.fromkeys(alerts)), "meta")
	return v
