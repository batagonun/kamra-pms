"""MIS reporting — the manager's flash and the trend behind it.

Everything is computed from folios (posted money) and reservations
(occupancy), never estimated: the same numbers the GST invoice and the
cash drawer reconcile to.
"""

import json

import frappe
from frappe.utils import add_days, getdate, nowdate

from kamra.authz import require_perm
from kamra.folio import STANDS_ON_ITS_DATE


def _out_of_order(property: str, date: str, open_date: bool) -> int:
	"""Rooms not for sale on date: Out of Order now for the open business
	date (as dashboards._sellable); for a closed date, as the night audit
	recorded them, plus Active Maintenance blocks."""
	if open_date:
		return frappe.db.count("Room", {
			"property": property, "housekeeping_status": "Out of Order"})
	# a closed date: the rooms the night audit recorded for it, and the
	# Maintenance blocks of that night (kamra.room_night_history)
	from kamra.room_night_history import out_of_order_on
	return len(out_of_order_on(property, str(date)))


def _held_rooms(property: str, date: str, open_date: bool) -> dict:
	"""Rooms in the night's inventory that are not sold to the public, each
	room counted once (review of 27 Dec 2026, 2.2, shared with WAFY): a room
	under two holds is held once, by the first that applies of out of service,
	a house-use block, then a VIP hold. An out-of-order room is outside the
	inventory and holds nothing; a room with a guest that night is occupied,
	so a house-use block in use is occupancy, not a hold. None of them changes
	the available rooms."""
	if open_date:
		ooo = set(frappe.get_all("Room", filters={"property": property, "housekeeping_status": "Out of Order"},
		                         pluck="name"))
		oos = set(frappe.get_all("Room", filters={"property": property, "service_status": "Out of Service"},
		                         pluck="name"))
	else:
		from kamra.room_night_history import out_of_order_on, out_of_service_on
		ooo, oos = set(out_of_order_on(property, date)), set(out_of_service_on(property, date))
	blocks: dict = {}
	for reason, room in frappe.db.sql(
		"""
		SELECT reason, room FROM `tabRoom Block`
		WHERE property = %(p)s AND block_status = 'Active'
		  AND reason IN ('VIP Hold', 'House Use')
		  AND from_date <= %(d)s AND to_date > %(d)s
		""", {"p": property, "d": date}):
		blocks.setdefault(reason, set()).add(room)
	occupied = set(frappe.get_all("Reservation", filters={
		"property": property, "status": ("in", ("Checked In", "Checked Out")), "is_day_use": 0,
		"check_in_date": ("<=", date), "check_out_date": (">", date), "room": ("is", "set")}, pluck="room"))
	oos = oos - ooo - occupied
	hub = blocks.get("House Use", set()) - ooo - occupied - oos
	vip = blocks.get("VIP Hold", set()) - ooo - occupied - oos - hub
	return {"out_of_service_rooms": len(oos), "vip_hold_rooms": len(vip),
	        "house_use_block_rooms": len(hub)}


# What a room night on a folio is, by its stay (hotel statistics as USALI
# and OPERA count them): a paid overnight room is sold; a complimentary or
# house-use stay occupies a room but sells none; a day use is not an
# overnight room; a no-show never slept. Their money is room revenue of
# its own kind, outside ADR. A team's contractual night that is not billed
# (CNB, kamra.teams) occupies its room and sells none: its own count.
_NIGHT_ROW = """LEFT JOIN `tabReservation Night Rate` nr ON nr.parent = r.name
		  AND nr.parenttype = 'Reservation' AND nr.stay_date = fc.posting_date
		  AND fc.charge_type = 'Room'"""
_STAY_KIND = """(CASE
	WHEN r.name IS NULL THEN 'paid'
	WHEN r.status = 'No Show' THEN 'no_show'
	WHEN IFNULL(r.is_day_use, 0) = 1 THEN 'day_use'
	WHEN nr.billing_status = 'CNB' THEN 'cnb'
	WHEN r.market_segment = 'Complimentary' THEN 'comp'
	WHEN r.market_segment = 'House Use' THEN 'house_use'
	ELSE 'paid' END)"""


def _contract_exempt(property: str, date) -> float:
	"""What the teams' contracts exempt on the night (CNB), in pounds: the
	value kept on the night next to its price, never revenue."""
	return int(frappe.db.sql(
		"""
		SELECT COALESCE(SUM(nr.exempt_minor), 0)
		FROM `tabReservation Night Rate` nr
		JOIN `tabReservation` r ON r.name = nr.parent AND nr.parenttype = 'Reservation'
		WHERE r.property = %(p)s AND nr.stay_date = %(d)s AND nr.billing_status = 'CNB'
		  AND r.status IN ('Confirmed', 'Checked In', 'Checked Out')
		""", {"p": property, "d": str(date)})[0][0] or 0) / 100


def _day_stats(property: str, date: str, total_rooms: int) -> dict:
	room_night = "fc.charge_type = 'Room' AND " + STANDS_ON_ITS_DATE
	stay = "COALESCE(NULLIF(fc.reservation, ''), f.reservation)"

	def rooms(kind):
		return f"COUNT(DISTINCT CASE WHEN {room_night} AND {_STAY_KIND} = '{kind}' THEN {stay} END)"

	row = frappe.db.sql(
		"""
		SELECT
		  """ + rooms("paid") + """ AS rooms_sold,
		  """ + rooms("comp") + """ AS comp_rooms,
		  """ + rooms("house_use") + """ AS house_use_rooms,
		  """ + rooms("day_use") + """ AS day_use_rooms,
		  """ + rooms("no_show") + """ AS no_show_rooms,
		  """ + rooms("cnb") + """ AS cnb_rooms,
		  COALESCE(SUM(CASE WHEN fc.charge_type IN ('Room', 'Rate Adjustment')
		        AND """ + _STAY_KIND + """ = 'paid'
		        THEN fc.amount ELSE 0 END), 0) AS room_revenue,
		  COALESCE(SUM(CASE WHEN fc.charge_type IN ('Room', 'Rate Adjustment')
		        AND """ + _STAY_KIND + """ != 'paid'
		        THEN fc.amount ELSE 0 END), 0) AS other_room_revenue,
		  COALESCE(SUM(CASE WHEN fc.charge_type IN ('Room', 'Rate Adjustment')
		        AND """ + _STAY_KIND + """ = 'day_use'
		        THEN fc.amount ELSE 0 END), 0) AS day_use_revenue,
		  COALESCE(SUM(CASE WHEN fc.charge_type IN ('Room', 'Rate Adjustment')
		        AND """ + _STAY_KIND + """ = 'no_show'
		        THEN fc.amount ELSE 0 END), 0) AS no_show_revenue,
		  COALESCE(SUM(CASE WHEN fc.charge_type IN ('Food & Beverage',
		        'Meal Plan', 'Minibar') THEN fc.amount ELSE 0 END), 0)
		        AS fnb_revenue,
		  COALESCE(SUM(CASE WHEN fc.charge_type NOT IN ('Room', 'Rate Adjustment',
		        'Food & Beverage', 'Meal Plan', 'Minibar', 'Discount',
		        'Opening Balance', 'Allowance')
		        THEN fc.amount ELSE 0 END), 0) AS other_revenue,
		  -- a credit to the guest, not a revenue stream: its own figure
		  COALESCE(SUM(CASE WHEN fc.charge_type = 'Allowance'
		        THEN fc.amount ELSE 0 END), 0) AS allowances,
		  -- the tax charged on the day's lines: revenue with and without it
		  -- (Batagonun, 27 Dec 2026: prices include tax; reports show both)
		  COALESCE(SUM(CASE WHEN fc.charge_type NOT IN ('Opening Balance')
		        AND IFNULL(fc.void_reason, '') = '' THEN IFNULL(fc.gst_amount, 0) ELSE 0 END), 0) AS tax
		FROM `tabFolio Charge` fc
		JOIN `tabFolio` f ON fc.parent = f.name
		LEFT JOIN `tabReservation` r ON r.name = """ + stay + """
		""" + _NIGHT_ROW + """
		WHERE f.property = %(p)s AND fc.posting_date = %(d)s
		""",
		{"p": property, "d": date}, as_dict=True)[0]
	sold = int(row.rooms_sold or 0)
	comp = int(row.comp_rooms or 0)
	house = int(row.house_use_rooms or 0)
	cnb = int(row.cnb_rooms or 0)
	rev = float(row.room_revenue or 0)
	other_room = float(row.other_room_revenue or 0)
	fnb = float(row.fnb_revenue or 0)
	other = float(row.other_revenue or 0)
	allowances = float(row.allowances or 0)
	total_rev = rev + other_room + fnb + other + allowances
	# guests (pax) in-house that night — the denominator for RevPAX
	pax = int(frappe.db.sql(
		"""
		SELECT COALESCE(SUM(adults + IFNULL(children, 0)), 0)
		FROM `tabReservation`
		WHERE property = %(p)s AND status IN ('Checked In', 'Checked Out')
		  AND check_in_date <= %(d)s AND check_out_date > %(d)s
		""",
		{"p": property, "d": date})[0][0] or 0)
	# occupancy as OPERA's manager report counts it: rooms occupied over
	# rooms not out of order. Room nights post at night audit, so until the
	# audit closes the date the rooms occupied are the rooms in house.
	# Complimentary and house-use rooms are occupied; a day use is not an
	# overnight room.
	from kamra.business_date import get_business_date
	in_house = getdate(date) >= getdate(get_business_date(property))
	occupied = sold + comp + house + cnb
	if in_house:
		occupied = int(frappe.db.sql(
			"""
			SELECT COUNT(DISTINCT COALESCE(NULLIF(room, ''), name))
			FROM `tabReservation`
			WHERE property = %(p)s AND status = 'Checked In'
			  AND check_in_date <= %(d)s AND IFNULL(is_day_use, 0) = 0
			""",
			{"p": property, "d": date})[0][0] or 0)
	available = max(total_rooms - _out_of_order(property, date, in_house), 0)
	held = _held_rooms(property, str(date), in_house)
	# held from sale (shared with WAFY, 27 Dec 2026): a VIP hold and a house-use
	# block without a guest stay in the available rooms and are shown apart;
	# neither is occupancy. Out of service is kept in available too.
	held_from_sale = (held["out_of_service_rooms"] + held["vip_hold_rooms"]
	                  + held["house_use_block_rooms"])
	return {
		"date": str(date),
		"rooms_sold": sold,
		"rooms_occupied": occupied,
		"comp_rooms": comp,
		"house_use_rooms": house,
		"day_use_rooms": int(row.day_use_rooms or 0),
		"no_show_rooms": int(row.no_show_rooms or 0),
		# a team's contractual night not billed: occupied, not sold (kamra.teams)
		"cnb_rooms": cnb,
		"contract_exempt_value": _contract_exempt(property, date),
		**held,
		"available_rooms": available,
		"rooms_held_from_sale": held_from_sale,
		"rooms_for_sale": max(available - held_from_sale, 0),
		"occupancy_basis": "in_house" if in_house else "posted",
		"pax": pax,
		"occupancy_pct": round(100 * occupied / available, 1) if available else 0,
		"paid_occupancy_pct": round(100 * sold / available, 1) if available else 0,
		# the occupancy split (physical = paid + complimentary + house use)
		"comp_occupancy_pct": round(100 * comp / available, 1) if available else 0,
		"house_use_occupancy_pct": round(100 * house / available, 1) if available else 0,
		"cnb_occupancy_pct": round(100 * cnb / available, 1) if available else 0,
		"room_revenue": rev,
		# day use, no-show and complimentary / house-use room charges
		"other_room_revenue": other_room,
		"day_use_revenue": float(row.day_use_revenue or 0),
		"no_show_revenue": float(row.no_show_revenue or 0),
		"fnb_revenue": fnb,
		"other_revenue": other,
		"allowances": allowances,
		"total_revenue": total_rev,
		"tax": float(row.tax or 0),
		"total_revenue_incl_tax": round(total_rev + float(row.tax or 0), 2),
		"adr": round(rev / sold, 0) if sold else 0,
		# RevPAR on the night's available rooms (USALI; the contract with
		# WAFY, 0.4): a room out of order earns nothing and is not counted
		"revpar": round(rev / available, 0) if available else 0,
		# RevPAX — total guest spend (room + all ancillary) per in-house guest.
		# Captures the F&B / experiences / upgrades revenue that RevPAR misses.
		"revpax": round(total_rev / pax, 0) if pax else 0,
	}


@frappe.whitelist()
@require_perm("Folio", "audit_voids")
def void_allowance_report(
	property: str,
	from_date: str | None = None,
	to_date: str | None = None,
):
	"""Audit trail of every void, allowance (with the manager who approved
	it, when one had to) and invoice cancellation on a property, plus
	allowances a manager rejected: who reversed what, when, and why. The compliance answer to
	"show me every write-off" - read straight from the action log, so it
	cannot drift from what actually happened."""
	from kamra.crs import assert_property_access

	assert_property_access(property)
	filters = [
		["property", "=", property],
		[
			"action_type",
			"in",
			["void_charge", "post_allowance", "allowance_rejected",
			 "cancel_invoice", "pos_void_item", "pos_cancel_order", "pos_refund"],
		],
	]
	if from_date:
		filters.append(["creation", ">=", from_date])
	if to_date:
		filters.append(["creation", "<=", f"{to_date} 23:59:59"])
	rows = frappe.get_all(
		"Agent Action Log",
		filters=filters,
		fields=["creation", "actor", "action_type", "reference_doctype",
		        "reference_name", "rationale", "approver", "after_snapshot"],
		order_by="creation desc",
		limit_page_length=0,
	)
	label = {
		"void_charge": "Void",
		"post_allowance": "Allowance",
		# asked for, refused by a manager: kept so the trail shows both
		"allowance_rejected": "Allowance rejected",
		"cancel_invoice": "Invoice cancelled",
		# restaurant bills: a voided line, or a whole bill cancelled
		"pos_void_item": "POS void",
		"pos_cancel_order": "POS bill cancelled",
		"pos_refund": "POS refund",
	}
	pos = {"pos_void_item", "pos_cancel_order", "pos_refund"}

	def serial(r):
		# the allowance voucher number (kamra.api.allowance_voucher)
		if r.action_type != "post_allowance" or not r.after_snapshot:
			return None
		try:
			return (json.loads(r.after_snapshot) or {}).get("serial")
		except ValueError:
			return None

	return [
		{
			"when": str(r.creation),
			"actor": r.actor,
			"action": label.get(r.action_type, r.action_type),
			# a folio, or the POS bill for the restaurant rows
			"folio": None if r.action_type in pos else r.reference_name,
			"pos_order": r.reference_name if r.action_type in pos else None,
			"approver": r.approver,
			"serial": serial(r),
			"detail": r.rationale,
		}
		for r in rows
	]


def movement_counts(property: str, start: str, date: str) -> dict:
	"""Arrivals, departures, no-shows over start..date, and who is in house."""
	def count(field, statuses):
		return frappe.db.count("Reservation", {
			"property": property, field: ("between", [start, date]),
			"status": ("in", statuses)})

	return {
		"arrivals": count("check_in_date", ["Confirmed", "Checked In"]),
		"departures": count("check_out_date", ["Checked In", "Checked Out"]),
		"in_house": frappe.db.count("Reservation", {
			"property": property, "status": "Checked In"}),
		"no_shows": count("check_in_date", ["No Show"]),
		# booked and cancelled on these days (any status / arrival date)
		"new_bookings": frappe.db.count("Reservation", {
			"property": property,
			"creation": ("between", [f"{start} 00:00:00", f"{date} 23:59:59.999999"])}),
		"cancellations": frappe.db.count("Reservation", {
			"property": property, "status": "Cancelled",
			"cancelled_on": ("between", [f"{start} 00:00:00", f"{date} 23:59:59.999999"])}),
	}


@frappe.whitelist()
@require_perm("Property", "view_flash")
def manager_flash(property: str, date: str | None = None,
                  from_date: str | None = None):
	"""The daily flash: yesterday's performance, month to date, today's
	movement, collections by mode, and the 7-day outlook. With from_date,
	the day figures, trend, movement and collections cover from_date..date."""
	from kamra.business_date import report_range_end

	date = date or nowdate()
	start = from_date or date
	report_range_end(start, date)
	total_rooms = frappe.db.count("Room", {"property": property}) or 0
	sellable = max(total_rooms - _out_of_order(property, date, True), 0)

	month = _days(property, getdate(date).replace(day=1), getdate(date), total_rooms)
	days = _days(property, getdate(start), getdate(date), total_rooms)

	movement = movement_counts(property, start, date)

	from kamra.api import cash_summary
	collections = cash_summary(property, start, date)

	outlook = []
	for i in range(1, 8):
		od = str(add_days(date, i))
		booked = frappe.db.sql(
			"""
			SELECT COUNT(*) FROM `tabReservation`
			WHERE property = %(p)s AND status IN ('Confirmed', 'Checked In')
			  AND check_in_date <= %(d)s AND check_out_date > %(d)s
			""", {"p": property, "d": od})[0][0]
		outlook.append({
			"date": od, "booked": int(booked),
			"occupancy_pct": round(100 * booked / sellable, 1)
			if sellable else 0,
		})

	return {
		"date": str(date), "from_date": str(start), "total_rooms": total_rooms,
		"available_rooms": days[-1]["available_rooms"],
		"today": days[-1] if len(days) == 1 else _sum_days(days, total_rooms),
		"mtd": _sum_days(month, total_rooms), "movement": movement,
		"collections": collections,
		"trend": days if len(days) > 1 else month[-14:],
		"outlook": outlook,
	}


# ── Business date and daily KPI snapshot (#542) ──────────────────────────────

KPI_RANGE_DAYS = 366


@frappe.whitelist()
@require_perm("Property", "read_business_date")
def business_date(property: str):
	"""The property's open business date (the day the night audit closes
	next) and the calendar date, so a connected app dates what it posts."""
	from kamra.business_date import get_business_date
	return {"property": property, "business_date": get_business_date(property),
	        "calendar_date": nowdate()}


def kpi_figures(property: str, date: str) -> dict:
	"""One date's figures as the manager flash shows them (its "today" and
	collections), plus the AR ledger balance at that date."""
	from kamra.api import cash_summary
	from kamra.ledger import ledger_balances
	total_rooms = frappe.db.count("Room", {"property": property}) or 0
	day = _day_stats(property, str(date), total_rooms)
	collections = cash_summary(property, str(date), str(date))
	ar = next(row["balance"] for row in ledger_balances(property, str(date))["ledgers"]
	          if row["ledger"] == "AR")
	return {**day, "total_rooms": total_rooms,
	        "revenue_by_group": {"rooms": day["room_revenue"],
	                             "other_rooms": day["other_room_revenue"],
	                             "fnb": day["fnb_revenue"],
	                             "other": day["other_revenue"],
	                             "allowances": day["allowances"]},
	        "collections": collections, "ar_balance": round(float(ar), 2)}


def write_kpi_snapshot(property: str, date: str) -> str:
	"""Store a closed business date's figures once. The night audit calls it
	after the date rolls; a second call for the same date keeps the first
	snapshot (the unique key refuses a duplicate even from two workers)."""
	key = f"{property}:{date}"
	if frappe.db.exists("Daily KPI Snapshot", key):
		return key
	f = kpi_figures(property, date)
	try:
		frappe.get_doc({
			"doctype": "Daily KPI Snapshot", "snapshot_key": key,
			"property": property, "business_date": str(date),
			"occupancy_pct": f["occupancy_pct"], "adr": f["adr"], "revpar": f["revpar"],
			"room_revenue": f["room_revenue"], "total_revenue": f["total_revenue"],
			"collections_total": float(f["collections"].get("grand_total") or 0),
			"ar_balance": f["ar_balance"],
			"figures": json.dumps(f, default=str),
		}).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# Two workers raced after the exists check; keep the first snapshot.
		pass
	return key


@frappe.whitelist()
@require_perm("Daily KPI Snapshot", "view_kpis")
def kpi_snapshots(property: str, from_date: str, to_date: str | None = None):
	"""The daily KPI snapshots of closed business dates from_date..to_date
	(both included, at most 366 days), oldest first. A date with no
	snapshot (not closed yet, or closed before snapshots existed) is
	absent, never estimated."""
	from frappe.utils import date_diff
	to_date = to_date or from_date
	if getdate(to_date) < getdate(from_date):
		frappe.throw("to_date is before from_date.")
	if date_diff(to_date, from_date) + 1 > KPI_RANGE_DAYS:
		frappe.throw(f"Ask for at most {KPI_RANGE_DAYS} days at a time.")
	rows = frappe.get_all(
		"Daily KPI Snapshot",
		filters={"property": property,
		         "business_date": ["between", [str(from_date), str(to_date)]]},
		fields=["business_date", "figures", "creation"],
		order_by="business_date asc", limit_page_length=0)
	return {"property": property, "from_date": str(from_date), "to_date": str(to_date),
	        "snapshots": [{**json.loads(r.figures or "{}"),
	                       "business_date": str(r.business_date),
	                       "written_at": str(r.creation)} for r in rows]}


def _days(property: str, d, end, total_rooms: int) -> list[dict]:
	out = []
	while d <= end:
		out.append(_day_stats(property, str(d), total_rooms))
		d = getdate(add_days(d, 1))
	return out


def _sum_days(days: list[dict], total_rooms: int) -> dict:
	"""Several days' stats as one: totals, with rates over the whole span."""
	tot = {k: sum(d[k] for d in days) for k in
	       ("rooms_sold", "rooms_occupied", "available_rooms", "pax", "room_revenue",
	        "fnb_revenue", "other_revenue", "total_revenue")}
	tot["tax"] = sum(d.get("tax", 0) for d in days)
	tot["total_revenue_incl_tax"] = round(tot["total_revenue"] + tot["tax"], 2)
	avail = tot["available_rooms"]
	return {**tot,
	        "occupancy_basis": "in_house" if any(
	            d["occupancy_basis"] == "in_house" for d in days) else "posted",
	        "occupancy_pct": round(100 * tot["rooms_occupied"] / avail, 1) if avail else 0,
	        "adr": round(tot["room_revenue"] / tot["rooms_sold"], 0) if tot["rooms_sold"] else 0,
	        "revpar": round(tot["room_revenue"] / avail, 0) if avail else 0,
	        "revpax": round(tot["total_revenue"] / tot["pax"], 0) if tot["pax"] else 0,
	        "allowances": sum(d["allowances"] for d in days),
	        "cnb_rooms": sum(d.get("cnb_rooms", 0) for d in days)}


def range_stats(property: str, start, end, total_rooms: int) -> dict:
	"""start..end as one span in a single query: the totals _sum_days(_days())
	would give (a room sold is one reservation on one posting date), without
	a query per day - year to date is a year of days."""
	row = frappe.db.sql(
		"""
		SELECT
		  COUNT(DISTINCT CASE WHEN fc.charge_type = 'Room' AND """ + _STAY_KIND + """ = 'paid'
		        AND """ + STANDS_ON_ITS_DATE + """ THEN CONCAT(
		        COALESCE(fc.reservation, f.reservation), '|', fc.posting_date) END)
		        AS rooms_sold,
		  COUNT(DISTINCT CASE WHEN fc.charge_type = 'Room' AND """ + _STAY_KIND + """ IN
		        ('paid', 'comp', 'house_use', 'cnb') AND """ + STANDS_ON_ITS_DATE + """ THEN CONCAT(
		        COALESCE(fc.reservation, f.reservation), '|', fc.posting_date) END)
		        AS rooms_occupied,
		  -- paid overnight rooms only, as the day figures count them (Room and
		  -- Rate Adjustment of paid stays, kamra.reports._day_stats)
		  COALESCE(SUM(CASE WHEN fc.charge_type IN ('Room', 'Rate Adjustment') AND """ + _STAY_KIND + """ = 'paid'
		        THEN fc.amount ELSE 0 END), 0) AS room_revenue,
		  COALESCE(SUM(CASE WHEN fc.charge_type NOT IN ('Discount', 'Opening Balance')
		        THEN fc.amount ELSE 0 END), 0) AS total_revenue,
		  COALESCE(SUM(CASE WHEN fc.charge_type NOT IN ('Opening Balance')
		        AND IFNULL(fc.void_reason, '') = '' THEN IFNULL(fc.gst_amount, 0) ELSE 0 END), 0) AS tax
		FROM `tabFolio Charge` fc
		JOIN `tabFolio` f ON fc.parent = f.name
		LEFT JOIN `tabReservation` r ON r.name = COALESCE(fc.reservation, f.reservation)
		""" + _NIGHT_ROW + """
		WHERE f.property = %(p)s AND fc.posting_date BETWEEN %(s)s AND %(e)s
		""",
		{"p": property, "s": str(start), "e": str(end)}, as_dict=True)[0]
	sold = int(row.rooms_sold or 0)
	rev = float(row.room_revenue or 0)
	# available room nights: every room each day, less the rooms the night
	# audit recorded out of order (kamra.room_night_history) and, for the
	# open business date, the rooms out of order now
	n = total_rooms * ((getdate(end) - getdate(start)).days + 1)
	n -= frappe.db.count("Room Night Status", {
		"property": property, "status": "Out of Order",
		"business_date": ("between", [str(start), str(end)])})
	from kamra.business_date import get_business_date
	open_date = str(get_business_date(property))
	if str(start) <= open_date <= str(end):
		n -= _out_of_order(property, open_date, True)
	n = max(n, 0)
	occupied = int(row.rooms_occupied or 0)
	return {"rooms_sold": sold, "room_revenue": rev, "rooms_occupied": occupied,
	        "total_revenue": float(row.total_revenue or 0),
	        "tax": float(row.tax or 0),
	        "total_revenue_incl_tax": round(float(row.total_revenue or 0) + float(row.tax or 0), 2),
	        "available_room_nights": n,
	        # one definition with the day figures: occupied (paid, complimentary,
	        # house use, contract nights not billed) over the available rooms;
	        # the paid share apart; ADR and RevPAR on paid rooms (review 2.5)
	        "occupancy_pct": round(100 * occupied / n, 1) if n else 0,
	        "paid_occupancy_pct": round(100 * sold / n, 1) if n else 0,
	        "adr": round(rev / sold, 0) if sold else 0,
	        "revpar": round(rev / n, 0) if n else 0}


def _month_bounds(period: str):
	"""'2026-07' -> (first day, first day of next month, days in month)."""
	from datetime import datetime

	from frappe.utils import add_days, date_diff, get_first_day, get_last_day

	start = get_first_day(datetime.strptime(period + "-01", "%Y-%m-%d"))
	last = get_last_day(start)
	nxt = add_days(last, 1)
	return str(start), str(nxt), date_diff(nxt, start)


@frappe.whitelist()
@require_perm("Property", "view_performance")
def budget_vs_actual(property: str, period: str | None = None):
	"""Monthly target vs actual: room revenue, occupancy %, ADR, RevPAR - with
	variance. period is 'YYYY-MM' (defaults to the current month).

	"Actual" is posted money: Room charges on folios, dated inside the month.
	A room night reaches a folio when End of Day (night audit) posts it, so a
	stay in-house tonight counts once its night is audited - not before.
	Occupancy and RevPAR divide by the room nights elapsed so far (to the
	business date), not the whole month, so a month-to-date figure compares
	with a monthly occupancy target. `on_books_nights` / `unposted_nights`
	say how many sold nights in the same window are still waiting for End
	of Day, so a zero is explained rather than mysterious."""
	from frappe.utils import date_diff, nowdate

	period = period or nowdate()[:7]
	start, nxt, days = _month_bounds(period)
	total_rooms = frappe.db.count("Room", {"property": property}) or 0

	# the nights that have happened: up to the business date (the night
	# being audited next), else through today
	business = frappe.db.get_value("Property", property, "business_date") \
		if frappe.db.has_column("Property", "business_date") else None
	upto = str(getdate(business)) if business else str(add_days(nowdate(), 1))
	window_end = min(max(upto, start), nxt)
	elapsed = date_diff(window_end, start)
	room_nights = total_rooms * elapsed

	agg = frappe.db.sql(
		"""
		SELECT
		  COUNT(DISTINCT CASE WHEN fc.charge_type='Room' AND """ + STANDS_ON_ITS_DATE + """
		        THEN CONCAT(COALESCE(fc.reservation,f.reservation),'|',fc.posting_date) END) AS rooms_sold,
		  COALESCE(SUM(CASE WHEN fc.charge_type IN ('Room','Rate Adjustment')
		                    THEN fc.amount ELSE 0 END),0) AS room_revenue,
		  MAX(CASE WHEN fc.charge_type='Room' AND """ + STANDS_ON_ITS_DATE + """
		      THEN fc.posting_date END) AS posted_through
		FROM `tabFolio Charge` fc JOIN `tabFolio` f ON fc.parent=f.name
		WHERE f.property=%(p)s AND fc.posting_date>=%(s)s AND fc.posting_date<%(n)s
		""",
		{"p": property, "s": start, "n": nxt}, as_dict=True)[0]
	sold = int(agg.rooms_sold or 0)
	room_rev = float(agg.room_revenue or 0)
	# sold nights in the same elapsed window, whether posted yet or not -
	# and, stay by stay, how many of them End of Day hasn't posted. Per stay,
	# not house totals: a no-show or cancellation fee posts a Room charge for
	# a stay that isn't on the books, and must not hide another stay's gap.
	stays = frappe.db.sql(
		"""
		SELECT name, DATEDIFF(LEAST(check_out_date, %(e)s),
		                      GREATEST(check_in_date, %(s)s)) AS nights
		FROM `tabReservation`
		WHERE property=%(p)s
		  AND status IN ('Confirmed', 'Checked In', 'Checked Out')
		  AND check_in_date < %(e)s AND check_out_date > %(s)s
		""",
		{"p": property, "s": start, "e": window_end}, as_dict=True)
	on_books = sum(int(r.nights or 0) for r in stays)
	posted_by_stay = dict(frappe.db.sql(
		"""
		SELECT COALESCE(fc.reservation, f.reservation) AS res,
		       COUNT(DISTINCT fc.posting_date)
		FROM `tabFolio Charge` fc JOIN `tabFolio` f ON fc.parent=f.name
		WHERE f.property=%(p)s AND fc.charge_type='Room'
		  AND """ + STANDS_ON_ITS_DATE + """
		  AND fc.posting_date>=%(s)s AND fc.posting_date<%(e)s
		GROUP BY res
		""",
		{"p": property, "s": start, "e": window_end})) if stays else {}
	unposted = sum(max(0, int(r.nights or 0) - int(posted_by_stay.get(r.name) or 0))
	               for r in stays)

	actual = {
		"room_revenue": round(room_rev, 0),
		"occupancy_pct": round(100 * sold / room_nights, 1) if room_nights else 0,
		"adr": round(room_rev / sold, 0) if sold else 0,
		"revpar": round(room_rev / room_nights, 0) if room_nights else 0,
	}
	b = frappe.db.get_value(
		"Revenue Budget", {"property": property, "period": period},
		["name", "room_revenue_target", "occupancy_target", "adr_target",
		 "revpar_target"], as_dict=True) or {}
	target = {
		"room_revenue": float(b.get("room_revenue_target") or 0),
		"occupancy_pct": float(b.get("occupancy_target") or 0),
		"adr": float(b.get("adr_target") or 0),
		"revpar": float(b.get("revpar_target") or 0),
	}
	rows = []
	for key, label in [("room_revenue", "Room Revenue"),
	                   ("occupancy_pct", "Occupancy %"),
	                   ("adr", "ADR / ARR"), ("revpar", "RevPAR")]:
		a, t = actual[key], target[key]
		rows.append({
			"metric": label, "key": key, "actual": a, "target": t,
			"variance": round(a - t, 1),
			"attainment": round(100 * a / t, 0) if t else None,
		})
	return {"period": period, "days_elapsed": elapsed,
	        "total_days": days, "rows": rows, "has_budget": bool(b),
	        "basis": "posted",
	        "posted_nights": sold,
	        "posted_through": str(agg.posted_through) if agg.posted_through else None,
	        "on_books_nights": on_books,
	        "unposted_nights": unposted,
	        "elapsed_room_nights": room_nights}


@frappe.whitelist(methods=["POST"])
@require_perm("Revenue Budget", "set_budget")
def save_budget(property: str, period: str, room_revenue_target: float = 0,
                occupancy_target: float = 0, adr_target: float = 0,
                revpar_target: float = 0):
	name = frappe.db.get_value(
		"Revenue Budget", {"property": property, "period": period})
	doc = frappe.get_doc("Revenue Budget", name) if name \
		else frappe.new_doc("Revenue Budget")
	doc.update({
		"property": property, "period": period,
		"room_revenue_target": room_revenue_target,
		"occupancy_target": occupancy_target,
		"adr_target": adr_target, "revpar_target": revpar_target,
	})
	doc.save(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persists the completed operation before returning to an external/public caller; reviewed as intentional
	return {"ok": True}


@frappe.whitelist()
@require_perm("Property", "view_performance")
def contribution(property: str, from_date: str, to_date: str,
                 by: str = "source"):
	"""Who brings the business: revenue + room nights + share + the
	commission paid for it (travel agent or OTA), grouped by booking source,
	company, travel agent or OTA channel.
	by = source | company | travel_agent | channel."""
	col = {"source": "r.source", "company": "r.company",
	       "travel_agent": "r.travel_agent",
	       "channel": "r.channel"}.get(by, "r.source")
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- values are parameterized; interpolated text is a constant or whitelisted identifier, not user input
		f"""
		SELECT COALESCE({col}, 'Direct') AS label,
		       COUNT(*) AS bookings,
		       COALESCE(SUM(r.nights),0) AS room_nights,
		       COALESCE(SUM(r.amount_after_tax),0) AS revenue,
		       COALESCE(SUM(r.commission_amount),0) AS commission
		FROM `tabReservation` r
		WHERE r.property=%(p)s
		  AND r.status IN ('Confirmed','Checked In','Checked Out')
		  AND r.check_in_date>=%(f)s AND r.check_in_date<=%(t)s
		GROUP BY label
		ORDER BY revenue DESC
		""",
		{"p": property, "f": from_date, "t": to_date}, as_dict=True)
	total = sum(float(x.revenue or 0) for x in rows) or 1
	for x in rows:
		x["revenue"] = round(float(x.revenue or 0), 0)
		x["commission"] = round(float(x.commission or 0), 0)
		x["share"] = round(100 * x["revenue"] / total, 1)
	return {"by": by, "total": round(total, 0), "rows": rows}


@frappe.whitelist()
@require_perm("Service Ticket", "handle_requests")
def sla_report(property: str, from_date: str, to_date: str):
	"""Operations SLA health from Service Tickets over a window: overall
	resolution and breach rates, a breakdown by category and by priority,
	and the currently-overdue queue aged by how long it's past its due time.

	Time-to-resolve is measured creation -> resolved_on; a ticket counts as
	breached if it was resolved after due_by, or is still open past due_by."""
	tickets = frappe.db.sql(
		"""
		SELECT name, subject, category, priority, status, breached,
		       creation, due_by, resolved_on, resolved_by, assigned_to_user
		FROM `tabService Ticket`
		WHERE property=%(p)s AND DATE(creation)>=%(f)s AND DATE(creation)<=%(t)s
		""",
		{"p": property, "f": from_date, "t": to_date}, as_dict=True)

	from frappe.utils import get_datetime, now_datetime, time_diff_in_seconds
	now = now_datetime()

	def resolve_mins(tk):
		if tk.resolved_on:
			return time_diff_in_seconds(get_datetime(tk.resolved_on),
			                            get_datetime(tk.creation)) / 60
		return None

	def is_breached(tk):
		if tk.breached:
			return True
		if not tk.due_by:
			return False
		end = get_datetime(tk.resolved_on) if tk.resolved_on else now
		return end > get_datetime(tk.due_by)

	# a ticket is resolved when it is Resolved or Closed - one rule for the
	# headline and every breakdown. A ticket closed without passing through
	# Resolved has no resolved_on, so it counts as resolved but adds no
	# time to the averages.
	done = ("Resolved", "Closed")
	total = len(tickets)
	resolved = [t for t in tickets if t.status in done]
	breached = [t for t in tickets if is_breached(t)]
	res_mins = [m for m in (resolve_mins(t) for t in resolved) if m is not None]

	def group_by(key):
		g: dict[str, dict] = {}
		for t in tickets:
			k = t.get(key) or "Other"
			row = g.setdefault(k, {"label": k, "count": 0, "breached": 0,
			                       "resolved": 0, "mins": []})
			row["count"] += 1
			if is_breached(t):
				row["breached"] += 1
			if t.status in done:
				row["resolved"] += 1
				m = resolve_mins(t)
				if m is not None:
					row["mins"].append(m)
		out = []
		for row in g.values():
			mins = row.pop("mins")
			row["avg_resolve_mins"] = round(sum(mins) / len(mins)) if mins else None
			row["breach_pct"] = round(100 * row["breached"] / row["count"], 1) \
				if row["count"] else 0
			out.append(row)
		return sorted(out, key=lambda r: r["count"], reverse=True)

	# overdue queue: still open, past due, aged
	overdue = []
	for t in tickets:
		if t.status in ("Resolved", "Closed", "Cancelled") or not t.due_by:
			continue
		over_min = time_diff_in_seconds(now, get_datetime(t.due_by)) / 60
		if over_min <= 0:
			continue
		overdue.append({
			"name": t.name, "category": t.category, "priority": t.priority,
			"subject": t.subject, "assigned_to_user": t.assigned_to_user,
			"overdue_hours": round(over_min / 60, 1),
		})
	overdue.sort(key=lambda r: r["overdue_hours"], reverse=True)

	# who solved them, and the whole open backlog - not only this window's
	solver: dict[str, dict] = {}
	for t in resolved:
		who = t.resolved_by or ""
		row = solver.setdefault(who, {"user": who or None, "resolved": 0, "breached": 0, "mins": []})
		row["resolved"] += 1
		if is_breached(t):
			row["breached"] += 1
		m = resolve_mins(t)
		if m is not None:
			row["mins"].append(m)
	people = {u.name: u.full_name for u in frappe.get_all(
		"User", filters={"name": ["in", [k for k in solver if k]]}, fields=["name", "full_name"])} if solver else {}
	by_resolver = []
	for row in solver.values():
		mins = row.pop("mins")
		row["name"] = people.get(row["user"]) or row["user"] or "Not recorded"
		row["avg_resolve_mins"] = round(sum(mins) / len(mins)) if mins else None
		by_resolver.append(row)
	by_resolver.sort(key=lambda x: x["resolved"], reverse=True)

	open_all = frappe.db.sql(
		"""SELECT name, subject, category, priority, status, creation, due_by, assigned_to_user
		   FROM `tabService Ticket` WHERE property=%s AND status IN ('Open','In Progress')
		   ORDER BY creation ASC""", property, as_dict=True)
	buckets = [("Under 1 day", 0, 1), ("1 to 3 days", 1, 3), ("3 to 7 days", 3, 7), ("Over 7 days", 7, 10**6)]
	aging = []
	for label, lo, hi in buckets:
		n = sum(1 for t in open_all
		        if lo <= time_diff_in_seconds(now, get_datetime(t.creation)) / 86400 < hi)
		aging.append({"label": label, "count": n})
	asg = {u.name: u.full_name for u in frappe.get_all(
		"User", filters={"name": ["in", [t.assigned_to_user for t in open_all if t.assigned_to_user] or [""]]},
		fields=["name", "full_name"])}
	oldest_open = [{
		"name": t.name, "subject": t.subject, "category": t.category, "priority": t.priority,
		"status": t.status, "age_days": round(time_diff_in_seconds(now, get_datetime(t.creation)) / 86400, 1),
		"assigned_to_user": t.assigned_to_user, "assigned_to_name": asg.get(t.assigned_to_user),
	} for t in open_all[:15]]

	return {
		"from": from_date, "to": to_date,
		"total": total,
		"resolved": len(resolved),
		"open": total - len(resolved),
		"breached": len(breached),
		"breach_pct": round(100 * len(breached) / total, 1) if total else 0,
		"avg_resolve_mins": round(sum(res_mins) / len(res_mins)) if res_mins else None,
		"by_category": group_by("category"),
		"by_priority": group_by("priority"),
		"overdue": overdue,
		"by_resolver": by_resolver,
		"aging": aging,
		"oldest_open": oldest_open,
		"open_total": len(open_all),
		"unassigned_open": sum(1 for t in open_all if not t.assigned_to_user),
	}


@frappe.whitelist()
@require_perm("Reservation", "view_booking_links")
def booking_link_sources(property: str, from_date: str | None = None,
                         to_date: str | None = None):
	"""Bookings made from booking links, per source tag (#560): how many,
	room nights and booked value, by the date the booking was made
	(default: the last 90 days). Cancelled bookings are left out."""
	from frappe.utils import date_diff

	from kamra.authz import assert_property_access
	assert_property_access(property)
	to_date = str(getdate(to_date or nowdate()))
	from_date = str(getdate(from_date or add_days(to_date, -90)))
	if date_diff(to_date, from_date) > 366:
		frappe.throw("Pick at most a year.")
	rows = frappe.db.sql(
		"""SELECT source_tag AS tag, COUNT(*) AS bookings,
		          COALESCE(SUM(DATEDIFF(check_out_date, check_in_date)), 0) AS room_nights,
		          COALESCE(SUM(amount_after_tax), 0) AS amount
		   FROM `tabReservation`
		   WHERE property = %s AND IFNULL(source_tag, '') != ''
		     AND status != 'Cancelled' AND DATE(creation) BETWEEN %s AND %s
		   GROUP BY source_tag ORDER BY bookings DESC, source_tag""",
		(property, from_date, to_date), as_dict=True)
	for r in rows:
		r["amount"] = round(float(r["amount"] or 0), 2)
		r["room_nights"] = int(r["room_nights"] or 0)
	from frappe.utils import cint

	from kamra.settings import get_setting
	return {"from_date": from_date, "to_date": to_date, "rows": rows,
	        "enabled": bool(cint(get_setting(property, "booking_links")))}


# ── Pickup and booking window ────────────────────────────────────────────────

PICKUP_WINDOWS = (1, 7, 30)
# (first day, last day) of lead time before arrival; None = no upper end
LEAD_BUCKETS = ((0, 0), (1, 7), (8, 14), (15, 30), (31, 60), (61, 90), (91, None))
LIVE = ("Confirmed", "Checked In", "Checked Out")


def future_part(check_in, check_out, amount, as_of) -> tuple[int, float]:
	"""(room nights, revenue) of one stay that fall on or after as_of.
	Revenue is the stay's amount spread evenly over its nights. A day-use
	stay (out on the day it came) is one night."""
	check_in, as_of = getdate(check_in), getdate(as_of)
	check_out = max(getdate(check_out), getdate(add_days(check_in, 1)))
	nights = (check_out - check_in).days
	future = max((check_out - max(check_in, as_of)).days, 0)
	return future, float(amount or 0) * future / nights


def _pickup_at(property: str, as_of) -> list[dict]:
	"""Bookings made in the last 1, 7 and 30 days up to as_of (included),
	still on the books, counted for their nights from as_of on."""
	as_of = getdate(as_of)
	longest = max(PICKUP_WINDOWS)
	rows = frappe.db.sql(
		"""SELECT DATE(creation) AS made, check_in_date, check_out_date,
		          amount_before_tax
		   FROM `tabReservation`
		   WHERE property = %(p)s AND status IN %(live)s
		     AND creation >= %(s)s AND creation < %(e)s
		     AND GREATEST(check_out_date, DATE_ADD(check_in_date, INTERVAL 1 DAY)) > %(d)s""",
		{"p": property, "live": LIVE, "d": str(as_of),
		 "s": str(add_days(as_of, 1 - longest)), "e": str(add_days(as_of, 1))},
		as_dict=True)
	out = []
	for days in PICKUP_WINDOWS:
		since = getdate(add_days(as_of, 1 - days))
		bookings, nights, revenue = 0, 0, 0.0
		for r in rows:
			if getdate(r.made) >= since:
				n, rev = future_part(r.check_in_date, r.check_out_date,
				                     r.amount_before_tax, as_of)
				bookings, nights, revenue = bookings + 1, nights + n, revenue + rev
		out.append({"days": days, "bookings": bookings, "room_nights": nights,
		            "revenue": round(revenue, 2)})
	return out


@frappe.whitelist()
@require_perm("Property", "view_performance")
def pickup(property: str, as_of: str | None = None):
	"""Pickup: room nights and revenue (before tax) booked in the last 1, 7
	and 30 days for stay dates from as_of on, next to the same point a year
	earlier. `last_year` is None when the property has no booking that old.
	Bookings since cancelled are left out."""
	from frappe.utils import add_years
	as_of = getdate(as_of or nowdate())
	ly = getdate(add_years(as_of, -1))
	has_ly = frappe.db.exists("Reservation", {
		"property": property, "creation": ("<", str(add_days(ly, 1 - max(PICKUP_WINDOWS))))})
	return {"as_of": str(as_of), "last_year_as_of": str(ly),
	        "windows": _pickup_at(property, as_of),
	        "last_year": _pickup_at(property, ly) if has_ly else None}


def lead_bucket(lead_days: int) -> int:
	"""Index into LEAD_BUCKETS for a lead time in days (negative = 0)."""
	lead_days = max(int(lead_days), 0)
	return next(i for i, (lo, hi) in enumerate(LEAD_BUCKETS)
	            if lead_days >= lo and (hi is None or lead_days <= hi))


@frappe.whitelist()
@require_perm("Property", "view_performance")
def booking_window(property: str, from_date: str | None = None,
                   to_date: str | None = None):
	"""How far ahead guests book: stays arriving from_date..to_date (default
	the last 90 days), grouped by the days between booking and arrival.
	Cancelled bookings and no-shows are left out."""
	from frappe.utils import date_diff
	to_date = str(getdate(to_date or nowdate()))
	from_date = str(getdate(from_date or add_days(to_date, -90)))
	if date_diff(to_date, from_date) < 0:
		frappe.throw("to_date is before from_date.")
	if date_diff(to_date, from_date) > 366:
		frappe.throw("Pick at most a year.")
	rows = frappe.db.sql(
		"""SELECT DATEDIFF(check_in_date, DATE(creation)) AS lead_days,
		          GREATEST(DATEDIFF(check_out_date, check_in_date), 1) AS nights
		   FROM `tabReservation`
		   WHERE property = %(p)s AND status IN %(live)s
		     AND check_in_date BETWEEN %(f)s AND %(t)s""",
		{"p": property, "live": LIVE, "f": from_date, "t": to_date}, as_dict=True)
	buckets = [{"from_days": lo, "to_days": hi, "bookings": 0, "room_nights": 0}
	           for lo, hi in LEAD_BUCKETS]
	for r in rows:
		b = buckets[lead_bucket(r.lead_days or 0)]
		b["bookings"] += 1
		b["room_nights"] += int(r.nights)
	total = len(rows)
	for b in buckets:
		b["share"] = round(100 * b["bookings"] / total, 1) if total else 0
	leads = [max(int(r.lead_days or 0), 0) for r in rows]
	return {"from_date": from_date, "to_date": to_date, "bookings": total,
	        "average_lead_days": round(sum(leads) / total, 1) if total else 0,
	        "buckets": buckets}
