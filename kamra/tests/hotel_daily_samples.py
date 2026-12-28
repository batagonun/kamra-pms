"""Three synthetic hotels of different sizes, each with one closed night and
its hotel daily in the approved design (spec 05.1, layout U1), written as
XLSX, PDF and PNG from KAMRA itself for the WAFY side's import test and for
the review. Run on a test site only:

    bench --site <test site> execute kamra.tests.hotel_daily_samples.build --kwargs "{'out': '/tmp/daily'}"

Every name, code and figure is invented. Nothing is sent."""

from __future__ import annotations

import base64
import os

import frappe
from frappe.utils import add_days, today

HOTELS = [
	# code, name, rooms per type, categories sold, what the night holds
	("HS01", "فندق الواحة (صغير)", {"STD": 8, "DBL": 4}, ["PO", "RPO", "CIV"],
	 {"paid": {"STD": [("PO", 4), ("RPO", 2)], "DBL": [("CIV", 1)]}, "hu_block": 1, "vip": 1, "ooo": 1,
	  "pending": 1}),
	("HM02", "فندق النخيل (متوسط)", {"STD": 20, "DBL": 15, "STE": 5}, ["PO", "RPO", "GAF", "GRP", "TRN"],
	 {"paid": {"STD": [("PO", 9), ("RPO", 4), ("GAF", 2)], "DBL": [("GRP", 5)], "STE": [("PO", 2)]},
	  "team": {"type": "DBL", "members": 8, "cnb": True}, "comp": 1, "hu": 1, "oos": 1, "ooo": 2,
	  "exceptions": [("STD", "RPO", 80000, 70000)], "pending": 2, "outlet": (45600, 5600)}),
	("HL03", "فندق البحر الكبير (كبير)", {"STD": 60, "DBL": 40, "TRPL": 10, "STE": 15, "FAM": 5},
	 ["PO", "RPO", "GAF", "CIV", "TA", "SPT", "TRN", "MED"],
	 {"paid": {"STD": [("PO", 25), ("RPO", 10), ("TA", 8), ("MED", 3)], "DBL": [("GAF", 6), ("SPT", 6)],
	           "STE": [("CIV", 4), ("PO", 3)], "FAM": [("PO", 2)], "TRPL": [("PO", 4)]},
	  "team": {"type": "DBL", "members": 20, "cnb": False}, "comp": 2, "hu": 1, "hu_nocat": True,
	  "day_use": {"STD": 3}, "hu_block": 2, "vip": 2, "oos": 2, "ooo": 3, "correct": True,
	  "exceptions": [("STD", "PO", 100000, 85000), ("STE", "CIV", 180000, 150000)], "pending": 3, "no_show": 1,
	  "outlet": (114000, 14000)}),
]


def _hotel(code, name, types):
	from kamra.settings import clear_cache, write_kv
	from kamra.tests.audit_fixtures import make_property, make_room, make_room_type
	prop = make_property(f"SAMPLE {code}")
	# prices include the service (12 %) and the tax (14 %), as Batagonun decided
	frappe.db.set_value("Property", prop, {"property_name": name, "room_levy_label": "خدمة",
	                                       "room_levy_percent": 12, "room_levy_basis": "Percent of room rate",
	                                       "room_levy_taxable": 1, "rates_include_levy": 1,
	                                       "rates_include_tax": 1})
	write_kv(prop, "central_property_code", code)
	write_kv(prop, "daily_version", "05")  # the hotel issues the approved design
	clear_cache()
	rooms = {}
	n = 100
	for t, count in types.items():
		rt = make_room_type(prop, t, base_price=1000, base_occupancy=2, adults_capacity=3 if t == "FAM" else 2)
		frappe.db.set_value("Room Type", rt, {"central_code": t, "tax_percent": 14})
		rooms[t] = (rt, [make_room(prop, rt, str(n + i)) for i in range(count)])
		n += 100
	frappe.defaults.set_global_default(f"kamra_catalog_rev:{prop}", "3")
	return prop, rooms


def _day_use_charge(res, ci, amount=600, tax=14):
	"""The day-use room's charge on its bill, as the desk posts it: the DU
	cell prints what is posted (Batagonun, 28 Dec 2026)."""
	from kamra.folio import _recalculate, open_folio
	from kamra.ledger import save_folio
	folio = frappe.get_doc("Folio", open_folio(res))
	folio.append("charges", {"posting_date": ci, "stay_date": ci, "charge_type": "Room", "reservation": res.name,
	                         "description": "استخدام نهاري", "qty": 1, "rate": amount, "amount": amount,
	                         "gst_rate": tax, "auto_posted": 1})
	_recalculate(folio)
	save_folio(folio)


def _stay(prop, rt, room, ci, category, **fields):
	from kamra.folio import post_room_night
	from kamra.tests.audit_fixtures import make_reservation
	res = make_reservation(prop, rt, ci, add_days(ci, 2), status="Checked In", room=room, **fields)
	res.reload()
	for row in res.night_rates:
		row.db_set("entitlement_category", category, update_modified=False)
	post_room_night(frappe.get_doc("Reservation", res.name), ci)
	return res.name


def _block(prop, room, reason, ci, note=""):
	frappe.get_doc({"doctype": "Room Block", "property": prop, "room": room, "reason": reason, "note": note,
	                "from_date": ci, "to_date": add_days(ci, 3), "block_status": "Active"}).db_insert()


def _team(prop, rooms, spec, ci):
	from kamra import teams
	from kamra.tests.audit_fixtures import ensure_user
	prep = ensure_user("sample.prep@test.local", ["Revenue Manager", "Front Desk"])
	appr = ensure_user("sample.approve@test.local", ["Hotel Admin"])
	frappe.db.set_value("Entitlement Category", "TRN", "status", "Approved")
	body = frappe.get_doc({"doctype": "Corporate Account", "credit_allowed": 1, "central_code": f"ACD-{prop[-4:]}",
	                       "company_name": f"أكاديمية التدريب {prop[-4:]}"}).insert(ignore_permissions=True).name
	as_ = lambda u, fn, *a: (frappe.set_user(u), fn(*a), frappe.set_user("Administrator"))[1]  # nosemgrep
	rt, room_list = rooms[spec["type"]]
	t = as_(prep, teams.save_team, {"team_name": f"دورة {prop[-4:]}", "team_type": "Training team",
	                                "contract_party": body, "category": "TRN", "planned_members": spec["members"]})
	c = as_(prep, teams.save_contract, {"property": prop, "contract_party": body, "category": "TRN",
	                                    "valid_from": add_days(ci, -30), "valid_to": add_days(ci, 60),
	                                    "pricing_basis": "Per person per night", "exemption_scope": "Full package",
	                                    "night_rule": "Night starting on the holiday", "decision_ref": "SMP-1",
	                                    "gst_rate": 14,
	                                    "rates": [{"room_type": rt, "accommodation_rate": 500, "meal_rate": 100}]})
	as_(appr, teams.approve_contract, c)
	if spec.get("cnb"):
		h = as_(prep, teams.save_holiday, {"group_contract": c, "kind": "Official", "date_from": ci, "date_to": ci,
		                                   "decision_ref": "SMP-H", "reason": "إجازة رسمية"})
		as_(appr, teams.approve_holiday, h)
	stay = as_(prep, teams.open_team_stay, t, prop, c, ci, add_days(ci, 3))
	rows = [{"full_name": f"متدرب {i}", "id_type": "National ID", "id_number": f"29{prop[-4:]}{i:08d}",
	         "arrival_date": ci, "departure_date": add_days(ci, 3)} for i in range(spec["members"])]
	members = as_(prep, teams.import_members, t, stay, rows)["added"]
	free = [r for r in room_list if not frappe.db.exists("Reservation", {"room": r, "status": "Checked In"})]
	from kamra.folio import post_room_night
	for i, m in enumerate(members):
		teams.assign_room(m, free[-(1 + i // 2)])
		if i < spec["members"] - 2:  # two still expected
			teams.check_in_member(m)
	for res in {frappe.db.get_value("Team Member", m, "reservation") for m in members}:
		if frappe.db.get_value("Reservation", res, "status") == "Checked In":
			post_room_night(frappe.get_doc("Reservation", res), ci)


def _night(prop, rooms, plan, ci):
	used = {t: 0 for t in rooms}

	def next_room(t):
		used[t] += 1
		return rooms[t][1][used[t] - 1]

	for t, lines in plan.get("paid", {}).items():
		for cat, count in lines:
			for _i in range(count):
				_stay(prop, rooms[t][0], next_room(t), ci, cat)
	for _i in range(plan.get("comp", 0)):
		_stay(prop, rooms["STD"][0], next_room("STD"), ci, "PO", market_segment="Complimentary")
	for _i in range(plan.get("hu", 0)):
		_stay(prop, rooms["STD"][0], next_room("STD"), ci, None if plan.get("hu_nocat") else "PO",
		      market_segment="House Use")
	for t, count in plan.get("day_use", {}).items():
		from kamra.tests.audit_fixtures import make_reservation
		for _i in range(count):
			du = make_reservation(prop, rooms[t][0], ci, ci, status="Checked In",
			                      room=next_room(t), is_day_use=1)
			_day_use_charge(du, ci)
	t_last = list(rooms)[-1]
	for _i in range(plan.get("hu_block", 0)):
		_block(prop, next_room("STD"), "House Use", ci)
	for _i in range(plan.get("vip", 0)):
		_block(prop, next_room(t_last if t_last != "FAM" else "STE"), "VIP Hold", ci)
	for _i in range(plan.get("oos", 0)):
		frappe.db.set_value("Room", next_room("STD"), "service_status", "Out of Service")
	for i in range(plan.get("ooo", 0)):
		room = next_room("DBL" if "DBL" in rooms else "STD")
		_block(prop, room, "Maintenance", ci, note=["إصلاح تكييف", "تسرب مياه", "تجديد حمام"][i % 3])
	if plan.get("team"):
		_team(prop, rooms, plan["team"], ci)
	from kamra.tests.audit_fixtures import ensure_user, make_reservation
	boss = ensure_user("sample.rm@test.local", ["Revenue Manager", "Hotel Admin"])
	for i, (t, cat, ref, approved) in enumerate(plan.get("exceptions", []), start=1):
		res = _stay(prop, rooms[t][0], next_room(t), ci, cat)
		px = frappe.get_doc({"doctype": "Price Exception", "property": prop, "kind": "Stay price", "reservation": res,
		                     "stay_from": ci, "stay_to": add_days(ci, 2), "category": cat, "price_minor": approved,
		                     "reason": "عرض إقامة طويلة", "status": "Approved", "decision_ref": f"PX-{prop[-4:]}-{i}",
		                     "requested_by": "sample.audit@test.local", "approved_by": boss})
		px.db_insert()
		frappe.db.set_value("Reservation", res, "price_exception", px.name)
		nr = frappe.db.get_value("Reservation Night Rate", {"parent": res, "stay_date": ci}, "name")
		frappe.db.set_value("Reservation Night Rate", nr, {"reference_minor": ref, "approved_minor": approved})
	first = rooms[next(iter(rooms))][0]
	for _i in range(plan.get("pending", 0)):  # due today, not come by the close
		make_reservation(prop, first, ci, add_days(ci, 2), status="Confirmed")
	for _i in range(plan.get("no_show", 0)):
		ns = make_reservation(prop, first, ci, add_days(ci, 1), status="Confirmed")
		frappe.db.set_value("Reservation", ns.name, "status", "No Show")
	if plan.get("outlet"):
		total, tax = plan["outlet"]
		outlet = frappe.get_doc({"doctype": "POS Outlet", "property": prop, "outlet_name": "مقهى اللوبي",
		                         "outlet_type": "Restaurant"})
		outlet.db_insert()
		frappe.get_doc({"doctype": "POS Order", "property": prop, "outlet": outlet.name, "status": "Delivered",
		                "order_total": total / 100, "menu_tax": tax / 100, "business_date": ci}).db_insert()


def build(out: str = "/tmp/hotel-daily-samples") -> list[str]:
	from kamra import hotel_daily as hd
	from kamra.entitlement_categories import seed_categories
	from kamra.tests.audit_fixtures import ensure_user
	frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- a test site's sample build
	seed_categories()
	if not frappe.db.exists("Entitlement Category", "MED"):
		frappe.get_doc({"doctype": "Entitlement Category", "code": "MED", "category_name": "الطواقم الطبية",
		                "kind": "Entitlement", "pricing_rule": "Independent", "status": "Approved"}).insert(ignore_permissions=True)
	auditor = ensure_user("sample.audit@test.local", ["Hotel Admin", "Front Desk"])
	approver = ensure_user("sample.gm@test.local", ["Hotel Admin"])
	rm = ensure_user("sample.rm@test.local", ["Revenue Manager", "Hotel Admin"])
	for u, first, last in ((auditor, "سامح", "المراجع"), (approver, "هالة", "المديرة"), (rm, "كريم", "الإيرادات")):
		frappe.db.set_value("User", u, {"first_name": first, "last_name": last, "full_name": f"{first} {last}"})
	# WAFY's catalogue: the local type STD is the standard single row (never assumed from its letters)
	frappe.defaults.set_global_default("kamra_wafy_std:STD", "SGL")
	os.makedirs(out, exist_ok=True)
	ci = today()
	written = []
	for code, name, types, _cats, plan in HOTELS:
		prop, rooms = _hotel(code, name, types)
		_night(prop, rooms, plan, ci)
		frappe.set_user(auditor)  # nosemgrep: frappe-setuser -- the night auditor's run
		# a real close: the night audit after the business day, 02:30 the next morning
		# (Cairo, UTC+2): 00:30 UTC, written in the site's own time zone
		from datetime import UTC, datetime

		from frappe.utils import convert_utc_to_system_timezone, getdate
		d = getdate(add_days(ci, 1))
		closed = convert_utc_to_system_timezone(datetime(d.year, d.month, d.day, 0, 30, tzinfo=UTC)).replace(tzinfo=None)
		# the clock as on that morning: prepared at the close, approved at 10:30 Cairo
		from datetime import timedelta
		from unittest.mock import patch
		with patch.object(hd, "now_datetime", lambda: closed + timedelta(minutes=5)):
			daily = hd.take_snapshot(prop, ci, closed_at=closed)
		frappe.set_user(approver)  # nosemgrep: frappe-setuser -- the general manager approves
		with patch.object(hd, "now_datetime", lambda: closed + timedelta(hours=8)):
			hd.approve_daily(daily)
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- sample build
		names = [daily]
		if plan.get("correct"):
			u = hd._unified_of(frappe.get_doc("Hotel Daily", daily))["values"]
			add = {"REV.EXTRAS": 10000, "REV.TAX": 1400, "REV.HOTEL_GROSS": 11400, "REV.HOTEL_EX_TAX": 10000,
			       "REV.HOTEL_EX_FB": 11400, "REC.POSTED_TODAY": 11400}
			frappe.set_user(auditor)  # nosemgrep: frappe-setuser
			with patch.object(hd, "now_datetime", lambda: closed + timedelta(hours=26)):
				fix = hd.request_correction(daily, {k: int(u[k][0]) + d for k, d in add.items()},
				                            "خدمة غسيل رُحّلت بعد الإقفال", "DEC-2027-014")
			frappe.set_user(approver)  # nosemgrep: frappe-setuser
			with patch.object(hd, "now_datetime", lambda: closed + timedelta(hours=28)):
				hd.approve_daily(fix)
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser
			names.append(fix)
		from kamra import hotel_daily_u1 as u1
		for n in names:
			doc = frappe.get_doc("Hotel Daily", n)
			base = f"{out}/" + u1.fname(doc, "x")[:-2]
			f = u1.files(n)
			open(base + ".xlsx", "wb").write(f["xlsx"])
			open(base + ".pdf", "wb").write(f["pdf"])
			open(base + ".png", "wb").write(f["png"])
			open(base + ".hash.txt", "w").write(f"ID.HASH_P {f['hash_p']}\nID.HASH_D {f['hash_d']}\nQR {f['qr']}\n")
			written += [x for x in sorted(os.listdir(out)) if x.startswith(os.path.basename(base))]
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a test site's sample build keeps its data
	return written


def dump(out: str = "/tmp/hotel-daily-samples") -> None:
	"""Print the files into the log (FILE-BEGIN / FILE / FILE-END), since the
	runner's artifacts cannot be downloaded from where the review is read."""
	for f in sorted(os.listdir(out)):
		data = base64.b64encode(open(f"{out}/{f}", "rb").read()).decode()
		print(f"FILE-BEGIN {f}")
		for i in range(0, len(data), 3000):
			print("FILE " + data[i:i + 3000])
		print(f"FILE-END {f}")
