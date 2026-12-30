"""Synthetic hotels whose dailies are issued in spec 06.0 (layout U2), written
as XLSX, PDF, PNG and JSON from KAMRA itself for the WAFY side's import test.
Run on a test site only:

    bench --site <test site> execute kamra.tests.hotel_daily_u2_samples.build --kwargs "{'out': '/tmp/daily'}"

Every name, code and figure is invented. Nothing is sent. The hotels:
- TR11 small: nothing past the page, one VIP, no day use (0 in the first box);
- TR22 medium: a contract team with exempt nights, five VIPs, a day-use room
  used twice, price exceptions, and a closed night whose number stays free;
- TR33 large: over 99 numbers in the supplementary list, codes that need it,
  codes that look alike, and a corrected list (revision 1);
- TR44: two nights on both sides of a year end."""

from __future__ import annotations

import hashlib
import os
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import add_days

from kamra.tests import hotel_daily_samples as base

NIGHT = "2026-12-28"
HOTELS = [
	("TR11", "فندق تجربة النيل", {"STD": 10, "DBL": 6, "STE": 2}, 1, "2026-12-01", [NIGHT],
	 {"paid": {"STD": [("PO", 4), ("RPO", 2)], "DBL": [("CIV", 2)]}, "hu": 1, "ooo": 1, "pending": 1}, 1),
	("TR22", "فندق تجربة الواحة", {"STD": 24, "DBL": 18, "TRPL": 4, "STE": 6}, 57, "2026-12-26",
	 ["2026-12-26", NIGHT],
	 {"paid": {"STD": [("PO", 7), ("RPO", 4), ("GAF", 2)], "DBL": [("GRP", 3), ("TA", 2)], "TRPL": [("CIV", 1)],
	           "STE": [("PO", 1)]},
	  "team": {"type": "DBL", "members": 8, "cnb": True}, "comp": 2, "hu": 1, "oos": 1, "ooo": 2,
	  "exceptions": [("STD", "RPO", 80000, 70000), ("STD", "PO", 100000, 85000)], "pending": 2,
	  "outlet": (45600, 5600)}, 5),
	("TR33", "فندق تجربة البحر الكبير", {"STD": 100, "DBL": 100, "TRPL": 100, "STE": 15, "FAM": 5}, 1200, NIGHT, [NIGHT],
	 {"paid": {"STD": [("PO", 25), ("RPO", 10), ("TA", 8)], "DBL": [("GAF", 6), ("SPT", 6)],
	           "STE": [("CIV", 4)], "FAM": [("PO", 2)], "TRPL": [("PO", 4)]},
	  "team": {"type": "DBL", "members": 20, "cnb": True}, "comp": 9, "hu": 1, "oos": 2, "pending": 3, "no_show": 1,
	  "outlet": (114000, 14000)}, 3),
	("TR44", "فندق تجربة رأس السنة", {"STD": 6, "DBL": 4}, 364, "2025-12-30", ["2025-12-31", "2026-01-01"],
	 {"paid": {"STD": [("PO", 1)], "DBL": [("CIV", 1)]}}, 0),
]
VIPS = [("ضيف تجربة أول", "رئيس هيئة تجريبية"), ("ضيف تجربة ثانٍ", "مستشار تجريبي"), ("ضيف تجربة ثالث", None),
        ("ضيف تجربة رابع", "مدير عام تجريبي"), ("ضيف تجربة خامس", "عميد كلية تجريبية")]


def _free(rooms, t, n):
	"""The last rooms of a type, which the night's plan never reaches."""
	return rooms[t][1][-n:] if n else []


def _vip(prop, rooms, ci, count):
	for i, room in enumerate(_free(rooms, "STE", count) if count else []):
		g = frappe.get_doc({"doctype": "Guest", "first_name": VIPS[i][0], "vip": 1, "position": VIPS[i][1],
		                    "phone": f"+2010000{abs(hash(prop)) % 90 + 10}{i:02d}"}).insert(ignore_permissions=True)
		base._stay(prop, rooms["STE"][0], room, ci, "PO", guest=g.name)


def _day_use(prop, rooms, ci, uses):
	from kamra.tests.audit_fixtures import make_reservation
	rt = rooms["DBL"][0]
	for room, n in uses:
		for k in range(n):
			res = make_reservation(prop, rt, ci, ci, status="Checked In", room=room, is_day_use=1)
			base._day_use_charge(res, ci, amount=600)
			folio = frappe.get_doc("Folio", frappe.db.get_value("Folio", {"reservation": res.name}))
			row = folio.append("payments", {"posting_date": ci, "amount": 684 if k == 0 else 500, "mode": "Cash",
			                                "payment_kind": "Payment"})
			row.db_insert()
			frappe.db.set_value("Reservation", res.name, "status", "Checked Out")


def _special(code, prop, rooms, ci):
	"""What is this hotel's own: the codes that need the list, the day use."""
	if code == "TR22":
		_day_use(prop, rooms, ci, [(r, 1 + (i == 0)) for i, r in enumerate(rooms["DBL"][1][-8:-5])])
	if code == "TR33":
		for i, r in enumerate(rooms["STD"][1]):
			frappe.db.set_value("Room", r, "daily_code", f"A{1000 + i}")
		out = _free(rooms, "TRPL", 95) + rooms["DBL"][1][33:54]
		alike = ["101", "0101", "101A", "101B", "B-12/3", "TOWER-1204", "TOWER-1205"]
		for r, c in zip(out, alike, strict=False):
			frappe.db.set_value("Room", r, "daily_code", c)
		for i, r in enumerate(out):
			base._block(prop, r, "Maintenance", ci, note=["إصلاح تكييف", "تسرب مياه", "تجديد حمام"][i % 3])
		dbl = rooms["DBL"][1][25:32]  # away from the plan's rooms and the team's
		_day_use(prop, rooms, ci, [(r, 1 + (i == 0) * 2) for i, r in enumerate(dbl)])


def _write(out, name):
	from kamra import hotel_daily_u2 as u2
	doc = frappe.get_doc("Hotel Daily", name)
	f = u2.files(name)
	stem = f"{out}/" + u2.fname(doc, "x")[:-2]
	made = {".xlsx": f["xlsx"], ".pdf": f["pdf"], ".png": f["png"], ".json": u2.as_json(f).encode()}
	if f["annex_pdf"]:
		made["_annex.pdf"] = f["annex_pdf"]
		made.update({f"_annex{i}.png": p for i, p in enumerate(f["annex_png"], start=1)})
	made[".hash.txt"] = "".join(f"{k} {v}\n" for k, v in (
		("ID.HASH_P", f["hash_p"]), ("ID.HASH_D", f["hash_d"]), ("ID.HASH_K", (f["ids"].get("ID.HASH_K") or [None])[0]),
		("QR", f["qr"]), ("QR_ANNEX", f["annex_qr"])) if v).encode()
	for ext, data in made.items():
		with open(stem + ext, "wb") as w:
			w.write(data)
	return [os.path.basename(stem) + e for e in made]


def build(out: str = "/tmp/hotel-daily-u2", start: str = "TRIAL") -> list[str]:
	"""With a start number, as GL-0001, the same nights as each hotel's real
	dailies, counted from 000001; without one, as a training site's."""
	from kamra import hotel_daily_u2 as u2
	with patch.object(u2, "site_start", lambda: start):
		return _build(out, start != u2.TRIAL)


def _build(out: str, real: bool) -> list[str]:
	from freezegun import freeze_time

	from kamra import hotel_daily as hd
	from kamra import hotel_daily_u2 as u2
	from kamra.entitlement_categories import seed_categories
	from kamra.settings import clear_cache, write_kv
	from kamra.tests.audit_fixtures import ensure_user
	frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- a test site's sample build
	seed_categories()
	auditor = ensure_user("sample.audit@test.local", ["Hotel Admin", "Front Desk"])
	approver = ensure_user("sample.gm@test.local", ["Hotel Admin"])
	rm = ensure_user("sample.rm@test.local", ["Revenue Manager", "Hotel Admin"])
	for u, first, last in ((auditor, "سامح", "المراجع"), (approver, "هالة", "المديرة"), (rm, "كريم", "الإيرادات")):
		frappe.db.set_value("User", u, {"first_name": first, "last_name": last, "full_name": f"{first} {last}"})
	frappe.defaults.set_global_default("kamra_wafy_std:STD", "SGL")
	os.makedirs(out, exist_ok=True)
	written = []

	def as_(user, fn, *a, **k):
		frappe.set_user(user)  # nosemgrep: frappe-setuser -- a test site's sample build
		try:
			return fn(*a, **k)
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- a test site's sample build

	def at(moment, fn, *a):
		with patch.object(hd, "now_datetime", lambda: moment):
			return fn(*a)
	for code, name, types, start_no, start_night, nights, plan, vip in HOTELS:
		prop, rooms = base._hotel(code, name, types)
		write_kv(prop, "daily_version", "04")
		clear_cache()
		for ci in nights:
			with freeze_time(f"{ci} 10:00:00.123456", tick=True):  # the day itself: a booking is not made for a past date
				if ci == (nights[0] if code == "TR44" else nights[-1]):
					base._night(prop, rooms, plan, ci)
				if ci == nights[-1]:
					_vip(prop, rooms, ci, vip)
					_special(code, prop, rooms, ci)
		frappe.get_doc({"doctype": "Hotel Daily Numbering", "property": prop, "start_no": 1 if real else start_no,
		                "start_night": start_night, "source_ref": "بيانات اصطناعية"}).insert(ignore_permissions=True)
		if u2.readiness(prop)["errors"]:
			raise ValueError(u2.readiness(prop)["errors"])
		write_kv(prop, "daily_version", "06")
		clear_cache()
		for ci in nights:
			from datetime import UTC, datetime

			from frappe.utils import convert_utc_to_system_timezone, getdate
			d = getdate(add_days(ci, 1))  # closed 02:30 the next morning in Cairo
			closed = convert_utc_to_system_timezone(datetime(d.year, d.month, d.day, 0, 30, tzinfo=UTC)).replace(tzinfo=None)
			daily = at(closed + timedelta(minutes=5), lambda c=closed, n=ci, p=prop: as_(auditor, hd.take_snapshot, p, n,
			                                                                      closed_at=c))
			at(closed + timedelta(hours=8), as_, approver, hd.approve_daily, daily)
			written += _write(out, daily)
		if code == "TR33":  # a room came back into service: the list is corrected whole
			doc = frappe.get_doc("Hotel Daily", daily)
			lists = u2.daily(doc)["lists"]
			v = hd._unified_of(doc)["values"]
			t = v[f"SR.OOO.{lists['OOO'][-1]}.STD"][0]
			fix = at(closed + timedelta(hours=26), as_, auditor, hd.request_correction, daily,
			         {"SR.OOO": lists["OOO"][:-1], f"RM.OOO.{t}": v[f"RM.OOO.{t}"][0] - 1,
			          f"RM.VAC.{t}": v[f"RM.VAC.{t}"][0] + 1},
			         "غرفة عادت للخدمة قبل الإقفال", "DEC-2026-101")
			at(closed + timedelta(hours=28), as_, approver, hd.approve_daily, fix)
			written += _write(out, fix)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a test site's sample build keeps its data
	with open(f"{out}/sha256.txt", "w") as w:
		for f in sorted(written):
			with open(f"{out}/{f}", "rb") as r:
				w.write(f"{hashlib.sha256(r.read()).hexdigest()}  {f}\n")
	return written
