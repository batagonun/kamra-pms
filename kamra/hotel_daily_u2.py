"""The hotel daily of spec 06.0, layout U2: the design of 29 Dec 2026 with the
day-use rooms, the VIP blocks and the working code (draft of the spec, second
edition, approved by Batagonun as the basis for testing; not in force).

A hotel issues it only after it is switched on (daily_version = 06), which
waits for its start record and its room codes. Everything the draft does not
name stays as spec 05.2 has it, so the names, the times and the rules of the
detail sheet come from hotel_daily_u1, which is left as it was.

What 06 changes here:
- the number is the start number plus the nights since the start night, so a
  closed or missing night keeps its own (section 1);
- rooms go by a printed code, 1 to 12 digits and capital letters compared one
  by one, refused and never changed into another (Batagonun, 30 Dec 2026);
  a box of the page takes five, and whatever the page cannot take goes whole
  to the supplementary list (sections 3 and 5);
- counts are whole or refused, never rounded or cut (section 4.6);
- the VIPs' names, positions and rooms are printed on the daily that goes to
  the higher management (Batagonun, 30 Dec 2026), so the roles that approve it
  hold Permission Type view_vip and issue it whole; any other role gets their
  count (section 9);
- an approved daily of a night that really closed says so in its notes, in the
  words the central office looks for (section 12.3);
- the code carries the identity, how many numbers are not on the page, and 24
  of the fingerprint (section 6). Neither the code nor the date says the night
  was closed: that is ID.CLOSED_AT inside a sound file (section 12)."""

from __future__ import annotations

import base64
import html
import io
import json
import os
import re

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate

from kamra import hotel_daily_u1 as u1
from kamra.hotel_daily_u1 import G1, LAYOUT_DIR, layout

VERSION, SPEC_REV, LAYOUT = "06", "06.0", "U2"
ROOM_CODE = re.compile(r"[0-9A-Z/-]{1,12}")
HOTEL_CODE = re.compile(r"[A-Z0-9]{2,5}")
LISTS = ("OOO", "COMP", "CNB", "DU")
BOXES = {"OOO": 6, "COMP": 6, "CNB": 6, "DU": 5}
BOX_CHARS, LIST_MAX, USES_MAX, COUNT_MAX = 5, 400, 99, 9999
LAST_NO, LAST_REV, VIP_BLOCKS = 999999, 99, 4
HASH_IDS = (*u1.HASH_IDS, "ID.UNPRINTED")
UNPRINTED = "أرقام غير مطبوعة: {0}"
VIP_MORE = "كبار زوار غير مطبوعين: {0}"
VIP_COUNT = "العدد: {0}"
CLOSED = "أُقفلت الليلة والبيانات نهائية"
DU_REASONS = {"NO_NUMBER": "غرفة بلا رقم مسجل", "LIST_SHORT": "رقم ناقص من الكشف", "OTHER": None}
DU_REVIEW = "مراجعة عدد غرف DU (العدد {0} والقائمة {1}): {2}. راجعها {3} في {4}"
ANNEX = "كشف أرقام الغرف"
ANNEX_HEAD = ("م", "خارج الخدمة OOO", "المجانية COMP", "المعفاة CNB", "استخدام نهاري DU", "مرات استخدام DU")
ANNEX_NOTE = "القوائم كاملة، ومنها المطبوع في الصفحة. تحل محل مربعات الصفحة ولا تُجمع عليها. رقم واحد في كل خانة"
ANNEX_ROWS = 42
MM = 36000  # a millimetre in the workbook's drawing units
FAMILIES = ("RM", "CAT", "USE", "REV", "PAY", "REC", "CT", "CTR", "SR", "PX", "AP", "VIP")


def printed_fields() -> dict:
	return u1.printed_fields(LAYOUT)


# ------------------------------------------------------------ the number (06.0, 1)

def number_for(property: str, business_date) -> int:
	"""The night's own number: the start number and one for every night since
	the start night, whether those nights sent a daily or not. Never the
	highest number plus one, so a late or missing night finds its number free."""
	rec = frappe.db.get_value("Hotel Daily Numbering", property, ["start_no", "start_night"], as_dict=True)
	if not rec:
		frappe.throw(_("{0} has no start record for its dailies. Record the start number and night first.")
		             .format(property))
	nights = (getdate(business_date) - getdate(rec.start_night)).days
	if nights < 0:
		frappe.throw(_("{0} is before the start of this hotel's numbering, {1}.")
		             .format(business_date, rec.start_night))
	number = cint(rec.start_no) + nights
	if number > LAST_NO:
		frappe.throw(_("The number of {0} would pass {1}. The central office gives a new start.")
		             .format(business_date, LAST_NO))
	return number


# ------------------------------------------------------------ room codes (06.0, 3)

def code_error(code) -> str | None:
	"""Why a printed code is refused, or None. Nothing is trimmed, padded or
	turned into another code: 101, 0101 and 101A are three rooms, and 101a is
	refused, since the database here would take it for 101A. The examples both
	programs read are in hotel_daily_layouts/room_codes_06.json."""
	if not isinstance(code, str) or not code:
		return _("a room code is text of 1 to 12 characters")
	if not ROOM_CODE.fullmatch(code):
		return _("a room code is 1 to 12 of 0-9, A-Z, - and /, with no spaces or small letters")
	return None


def _rooms(property: str) -> list:
	from kamra.hotel_daily_u import printed_code
	rows = frappe.get_all("Room", filters={"property": property}, fields=["name", "room_number", "daily_code"])
	return [(r.name, printed_code(r)) for r in rows]


def room_code(room: str) -> str:
	from kamra.hotel_daily_u import printed_code
	return printed_code(frappe.db.get_value("Room", room, ["name", "room_number", "daily_code"], as_dict=True))


def zeros_twin(code: str, others) -> str | None:
	"""A code that is another room's with zeros before it (0101 beside 101):
	two rooms, but someone should make sure they are."""
	return next((c for c in others if c != code and c.lstrip("0") == code.lstrip("0")), None)


def check_room(room) -> None:
	"""Refuse a room whose printed code the daily could not carry, or that
	another room of the hotel has. A hotel not on 06 keeps its numbers as they
	are; a printed code given by hand is always checked."""
	from kamra.settings import get_setting
	if not room.daily_code and str(get_setting(room.property, "daily_version") or "") != VERSION:
		return
	code = room.daily_code or room.room_number
	bad = code_error(code)
	if bad:
		frappe.throw(_("Room {0}: {1}.").format(code, bad))
	rest = [(n, c) for n, c in _rooms(room.property) if n != room.name]
	other = next((n for n, c in rest if c == code), None)
	if other:
		frappe.throw(_("The code {0} is already on room {1}.").format(code, other))
	twin = zeros_twin(code, [c for _n, c in rest])
	if twin:
		frappe.msgprint(_("This hotel also has a room {0}. {1} is another room: make sure both are real.")
		                .format(twin, code), title=_("Two room codes alike"), indicator="orange")


# ------------------------------------------------------------ switching a hotel on

def readiness(property: str) -> dict:
	"""What still stops the hotel from issuing 06, and what a person should
	look at though it does not stop it."""
	from kamra.hotel_daily_u import room_types
	from kamra.settings import get_setting
	errors, warnings = [], []
	code = str(get_setting(property, "central_property_code") or "")
	if not HOTEL_CODE.fullmatch(code):
		errors.append(_("the hotel's code {0} is not 2 to 5 capital letters and digits").format(code or "-"))
	start = frappe.db.get_value("Hotel Daily Numbering", property, ["start_no", "start_night"], as_dict=True)
	if not start:
		errors.append(_("the hotel has no start record for its numbering"))
	else:  # dailies may have gone out since it was recorded
		last_no, last_night = frappe.db.sql("""SELECT MAX(daily_no), MAX(business_date) FROM `tabHotel Daily`
			WHERE property = %s AND IFNULL(spec_rev, '') != %s""", (property, SPEC_REV))[0]
		if last_no and (cint(last_no) >= cint(start.start_no) or getdate(last_night) >= getdate(start.start_night)):
			errors.append(_("the start record ({0} on {1}) is not after the last daily ({2} on {3})").format(
				start.start_no, start.start_night, last_no, last_night))
	seen = {}
	for name, c in _rooms(property):
		bad = code_error(c)
		if bad:
			errors.append(_("room {0}: {1}").format(c, bad))
		elif c in seen:
			errors.append(_("rooms {0} and {1} have the same code {2}").format(seen[c], name, c))
		else:
			twin = zeros_twin(c, seen)
			if twin:
				warnings.append(_("the codes {0} and {1} differ only in the zeros before the number").format(twin, c))
		seen[c] = name
	for t in room_types(property).values():
		if not t.std:
			errors.append(_("the room type {0} is on none of the five rows of the page").format(t.local))
	return {"errors": errors, "warnings": warnings}


def switch(property: str, before: str | None, after: str | None) -> list:
	"""The hotel's form changes: into 06 only when it is ready, and never out
	of it once a night has its 06 number."""
	from kamra.settings import write_kv
	before, after = str(before or "04"), str(after or "04")
	if before == after:
		return []
	if before == VERSION and frappe.db.exists("Hotel Daily", {"property": property, "spec_rev": SPEC_REV}):
		frappe.throw(_("This hotel already issued dailies in 06, so it does not go back to {0}.").format(after))
	if after != VERSION:
		return []
	ready = readiness(property)
	if ready["errors"]:
		frappe.throw(_("The hotel is not ready for 06: {0}.").format("; ".join(ready["errors"][:20])),
		             title=_("Not ready"))
	write_kv(property, "daily_version_before_06", before)
	return ready["warnings"]


# ------------------------------------------------------------ VIP (06.0, 9)

def may_see_vip() -> bool:
	return bool(frappe.has_permission("Hotel Daily", "view_vip", ignore_share_permissions=True))


def vip_rows(rows) -> list:
	"""A VIP list given by hand, checked: a code or none, a name and a post."""
	out = []
	for r in rows or []:
		room = r.get("ROOM") or None
		if room and code_error(room):
			frappe.throw(_("Room {0}: {1}.").format(room, code_error(room)))
		if not str(r.get("NAME") or "").strip():
			frappe.throw(_("A VIP on the list has a name."))
		out.append({"ROOM": room, "NAME": str(r["NAME"]).strip(), "POSITION": str(r.get("POSITION") or "").strip() or None})
	return out


# ------------------------------------------------------------ values (06.0, 4.6)

def canonical(value, kind: str, key: str = "") -> str | None:
	"""A value as text for the fingerprints, as in 05.2, but a count is whole,
	from 0 to 9,999, or it is refused: never rounded, never cut."""
	if value is None or value == "":
		return None
	if value == "MULTI":
		return "MULTI"
	if kind in ("int", "money"):
		if isinstance(value, bool) or not isinstance(value, int):
			raise ValueError(f"{key}: {value!r} is not a whole number")
		if kind == "int" and not key.startswith("ID.") and not 0 <= value <= COUNT_MAX:
			raise ValueError(f"{key}: {value} is not from 0 to {COUNT_MAX}")
		return str(value)
	return u1.canonical(value, kind)


def as_count(value, key: str) -> int:
	"""A count typed by a person: digits only."""
	if isinstance(value, str) and re.fullmatch(r"[0-9]{1,4}", value):
		value = int(value)
	if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= COUNT_MAX:
		frappe.throw(_("{0}: {1} is not a whole number from 0 to {2}.").format(key, value, COUNT_MAX))
	return value


def hash_p(values: dict) -> str:
	"""The printed fingerprint, as in 05.2 over the fields of U2, with how many
	numbers are not on the page. The names, the posts and the notes never."""
	pairs = {}
	for fid, f in printed_fields().items():
		if f["derived"] or f["type"] not in u1.HASH_TYPES:
			continue
		val, kind = values.get(fid, (None, f["type"]))[:2]
		pairs[fid] = canonical(val, kind, fid)
	for fid in HASH_IDS:
		val, kind = values.get(fid, (None, "code"))[:2]
		pairs[fid] = canonical(val, kind, fid)
	return u1._sha(pairs)


def hash_d(values: dict, ids: dict) -> str:
	"""The detail fingerprint, as in 05.2, without the VIPs' names and posts:
	those may be erased one day and the daily stays sound."""
	pf = printed_fields()
	pairs = {}
	for fid, (val, kind) in values.items():
		if (fid.startswith("ID.") and fid not in pf) or (fid in pf and pf[fid]["derived"]) or _is_vip_text(fid):
			continue
		pairs[fid] = canonical(val, kind, fid)
	for fid, (val, kind) in ids.items():
		if fid.startswith("ID.HASH_") or (fid in pf and pf[fid]["derived"]):
			continue
		pairs[fid] = canonical(val, kind, fid)
	return u1._sha(pairs)


def _is_vip_text(fid: str) -> bool:
	return fid.startswith("VIP.") and fid.endswith((".NAME", ".POSITION"))


def hash_k(lists: dict, ids: dict) -> str:
	"""The supplementary list's own fingerprint: the daily's identity and the
	four lists in their order, each day-use room with its uses."""
	pairs = {k: canonical(*ids[k], k) for k in ("ID.HOTEL", "ID.BUSINESS_DATE", "ID.DAILY_NO", "ID.REVISION")}
	for k in LISTS:
		pairs[f"SR.{k}"] = ",".join(f"{c}:{n}" for c, n in lists[k]) if k == "DU" else ",".join(lists[k])
	return u1._sha(pairs)


# ------------------------------------------------------------ the lists (06.0, 5)

def lists_of(values: dict) -> dict:
	"""The four lists as the night left them; day use as (code, uses)."""
	out = {}
	for k in LISTS:
		codes = [c.strip() for c in str(values.get(f"SR.{k}", (None,))[0] or "").split(",") if c.strip()]
		out[k] = [(c, values.get(f"SR.DU.{c}.USES", (None,))[0]) for c in codes] if k == "DU" else codes
	return out


def codes_of(lists: dict, k: str) -> list:
	return [c for c, _n in lists[k]] if k == "DU" else list(lists[k])


def list_errors(lists: dict) -> list:
	bad = []
	for k in LISTS:
		codes = codes_of(lists, k)
		if len(codes) > LIST_MAX:
			bad.append(_("{0} has {1} rooms; a list takes {2}").format(k, len(codes), LIST_MAX))
		bad += [_("{0} {1}: {2}").format(k, c, code_error(c)) for c in codes if code_error(c)]
		bad += [_("{0} has {1} twice").format(k, c) for c in sorted({c for c in codes if codes.count(c) > 1})]
	for c, n in lists["DU"]:
		if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= USES_MAX:
			bad.append(_("DU {0}: its uses are a whole number from 1 to {1}").format(c, USES_MAX))
	return bad


def boxes(lists: dict) -> tuple[dict, int]:
	"""The boxes of the page and how many numbers they leave out. «0» in the
	first box: there is no such room. A box left empty after a number says
	nothing; the count beside it does."""
	out, left = {}, 0
	for k in LISTS:
		codes = codes_of(lists, k)
		here = [c for c in codes if len(c) <= BOX_CHARS][:BOXES[k]]
		left += len(codes) - len(here)
		shown_ = here or ([] if codes else ["0"])
		for i in range(BOXES[k]):
			out[f"BX.{k}.{i + 1}"] = (shown_[i] if i < len(shown_) else None, "rooms")
	return out, left


def annex_pages(lists: dict, rows: int = ANNEX_ROWS) -> list:
	n = max(len(lists[k]) for k in LISTS)

	def at(k, i):
		return lists[k][i] if i < len(lists[k]) else None
	all_rows = []
	for i in range(n):
		du = at("DU", i)
		all_rows.append({"N": i + 1, "OOO": at("OOO", i), "COMP": at("COMP", i), "CNB": at("CNB", i),
		                 "DU": du[0] if du else None, "USES": du[1] if du else None})
	return [all_rows[i:i + rows] for i in range(0, n, rows)]


# ------------------------------------------------------------ the daily

def night_closed(doc) -> bool:
	"""Whether the daily may say its night is closed and its figures final: it
	is approved, and the night audit closed the date after the night ended in
	Cairo and not after the approval (06.0, 12.2). A revision that a later one
	replaced keeps the words, as its copy went out with them."""
	if doc.status not in ("Approved", "Superseded") or not doc.closed_at or not doc.approved_at:
		return False
	return (u1._cairo(doc.closed_at)[:10] > str(doc.business_date)
	        and get_datetime(doc.closed_at) <= get_datetime(doc.approved_at))


def du_gap(values: dict, lists: dict) -> tuple[int, int] | None:
	"""The day-use rooms counted and listed when they differ, a use with no
	room on it counted among them, or None. Both stay as they came."""
	total = values.get("RM.DU_ROOMS", (None,))[0]
	if total is None:
		return None
	counted = cint(total) + cint(values.get("RM.DU_NO_ROOM", (0,))[0])
	return None if counted == len(lists["DU"]) else (counted, len(lists["DU"]))


def du_review(gap: tuple[int, int], reason: str | None, note: str | None) -> tuple[str, str]:
	"""The reason the approver gives for a count and a list that differ, as
	(code, words). The approver never prepared the daily, so it is a second
	person's. A count that is simply wrong is not a reason: it is corrected."""
	reason, note = (reason or "").strip().upper(), " ".join((note or "").split())
	if reason not in DU_REASONS:
		frappe.throw(_("The day-use rooms are {0} and their list has {1}. Say why before approving: {2}. A wrong "
		               "count is refused and corrected instead.").format(*gap, ", ".join(DU_REASONS)),
		             title=_("Day use needs a review"))
	if len(note) > 140:
		frappe.throw(_("The reason is 140 characters at most, so it fits the notes of the page."))
	if reason == "OTHER" and len(note) < 3:
		frappe.throw(_("Write the reason the day-use count and list differ."), title=_("Day use needs a review"))
	return reason, (DU_REASONS[reason] + (f": {note}" if note else "")) if DU_REASONS[reason] else note


def daily(doc) -> dict:
	"""The daily's fields in U2 from its snapshot, as hotel_daily_u1.daily
	gives them for U1: the figures and the names together, the _id keys apart."""
	from kamra import hotel_daily as hd
	from kamra.hotel_daily_u import STANDARD
	u = hd._unified_of(doc) or {}
	if u.get("error"):
		frappe.throw(_("The figures of daily {0} were not read at the close: {1}").format(doc.name, u["error"]))
	l1 = hd._values(doc)
	v = {k: tuple(x) for k, x in (u.get("values") or {}).items()}
	number = f"{int(doc.daily_no):06d}"
	code = f"{str(doc.business_date)[:4]}/{number}"
	ids = {"ID.FORMAT": ("WAFY", "code"), "ID.VERSION": (VERSION, "code"), "ID.SPEC_REV": (SPEC_REV, "code"),
	       "ID.LAYOUT": (LAYOUT, "code"), "ID.SOURCE": ("kamra", "code"),
	       "ID.HOTEL": (l1.get("ID.HOTEL", (None,))[0], "code"),
	       "ID.BUSINESS_DATE": (str(doc.business_date), "date"), "ID.DAILY_NO": (number, "code"),
	       "ID.REVISION": (int(doc.revision) - 1, "int"),
	       "ID.CATALOG_REV": (l1.get("ID.CATALOG_REV", (None,))[0], "code"),
	       "ID.CLOSED_AT": (u1._utc(doc.closed_at), "time"), "ID.PREPARED_AT": (u1._utc(doc.prepared_at), "time"),
	       "ID.APPROVED_AT": (u1._utc(doc.approved_at), "time"), "ID.ADJ_BASIS": (u1.ADJ_BASIS, "code")}
	for k in ("ID.DU_BASIS", "ID.UNMAPPED_TYPES", "ID.OVERFLOW"):
		if k in v:
			ids[k] = v.pop(k)
	v["ID.HOTEL_NAME"] = (l1.get("ID.HOTEL_NAME", (None,))[0], "text")
	v["ID.DAILY_CODE"] = (code, "code")
	v["ID.APPROVED_AT_LOCAL"] = (u1._cairo(doc.approved_at), "datetime_local")
	for k in ("ID.HOTEL", "ID.BUSINESS_DATE", "ID.REVISION"):
		v[k] = ids[k]
	for who, user, role in (("PREPARED", doc.prepared_by, doc.prepared_role),
	                        ("APPROVED", doc.approved_by, doc.approved_role)):
		v[f"AP.{who}_BY"] = (u1._name(user), "text")
		v[f"AP.{who}_USER"] = (hd._user_code(user), "code")
		v[f"AP.{who}_ROLE"] = (hd._role_ar(role), "text")
	lists = lists_of(v)
	filled, left = boxes(lists)
	v.update(filled)
	ids["ID.UNPRINTED"] = (left, "int")
	vip = json.loads(doc.get("vip_list") or "[]")
	v["VIP.COUNT"] = (len(vip), "int")
	for n, x in enumerate(vip, start=1):
		v[f"VIP.{n}.ROOM"] = (x["ROOM"], "rooms")
		v[f"VIP.{n}.NAME"] = (x["NAME"], "text")
		v[f"VIP.{n}.POSITION"] = (x["POSITION"], "text")
	lines = [UNPRINTED.format(left)] if left else []
	if night_closed(doc):
		lines.append(CLOSED)
	if len(vip) > VIP_BLOCKS:
		lines.append(VIP_MORE.format(len(vip) - VIP_BLOCKS))
	if "AP.DU_REVIEW" in l1:
		v["AP.DU_REVIEW"], v["AP.DU_REVIEW_NOTE"] = l1["AP.DU_REVIEW"], l1["AP.DU_REVIEW_NOTE"]
		lines.append(DU_REVIEW.format(*(du_gap(v, lists) or ("-", "-")), l1["AP.DU_REVIEW_NOTE"][0],
		                              u1._name(doc.approved_by), u1._cairo(doc.approved_at)))
	own = l1.get("EX.NOTE", (None,))[0]
	if own:
		lines.append(str(own))
	lines += [a.replace("{DAILY_CODE}", code) for a in (u.get("alerts") or [])]
	if len(_head("U2", ids)) + 25 > u1.QR_MAX:
		lines.append(u1.QR_TOO_LONG)
	v["NOTES"] = (" ".join(f"• {' '.join(x.split())}" for x in lines) or None, "text")
	for fid, f in printed_fields().items():
		if fid.startswith(("RM.", "CAT.")) and fid not in v and fid.split(".")[2] in STANDARD:
			v[fid] = (0, f["type"])
	v.update(u1.totals(v))
	return {"values": v, "ids": ids, "lists": lists, "vip": len(vip)}


def sheets(d: dict) -> tuple[dict, dict, dict]:
	"""The printed fields, the detail and the _id keys with the fingerprints.
	Refuses a field that has no place."""
	pf = printed_fields()
	values, ids = d["values"], dict(d["ids"])
	printed = {k: values.get(k, (None, f["type"])) for k, f in pf.items()}
	detail = {}
	for k, x in values.items():
		if k in pf or k.startswith("ID."):
			continue
		parts = k.split(".")
		if parts[0] not in FAMILIES:
			raise ValueError(f"{k} has no place on the daily (spec 05.1, 13)")
		over = any(parts[0] == fam and parts[1].isdigit() and int(parts[1]) > room
		           for fam, room in (("CT", 3), ("PX", 6), ("VIP", VIP_BLOCKS)))
		detail[k] = (x[0], x[1], 0 if over else 1)
	ids["ID.HASH_P"] = (hash_p({**values, **ids}), "code")
	ids["ID.HASH_D"] = (hash_d({**printed, **{k: x[:2] for k, x in detail.items()}}, ids), "code")
	if ids["ID.UNPRINTED"][0]:
		ids["ID.HASH_K"] = (hash_k(d["lists"], ids), "code")
	return printed, detail, ids


def without_vip(printed: dict, count: int) -> dict:
	"""The page for someone who may not see the VIPs: how many, and no more."""
	out = {k: (None, x[1]) if k.startswith("VIP.") else x for k, x in printed.items()}
	out["VIP.1.NAME"] = (VIP_COUNT.format(count), "text")
	return out


def checks(values: dict, ids: dict, lists: dict, vip: list | None = None) -> tuple[list, list]:
	"""What stops the approval and what is only said (06.0, 4, 5 and 8)."""
	bad = u1.checks(values, u1.ADJ_BASIS) + list_errors(lists)
	for k, (val, kind) in values.items():
		try:
			canonical(val, kind, k)
		except ValueError as e:
			bad.append(str(e))
	if not HOTEL_CODE.fullmatch(str(ids["ID.HOTEL"][0] or "")):
		bad.append(_("the hotel's code {0} is not 2 to 5 capital letters and digits").format(ids["ID.HOTEL"][0]))
	if not 0 <= ids["ID.REVISION"][0] <= LAST_REV:
		bad.append(_("the revision is from 0 to {0}").format(LAST_REV))
	for x in vip or []:
		if x["ROOM"] and code_error(x["ROOM"]):
			bad.append(_("VIP room {0}: {1}").format(x["ROOM"], code_error(x["ROOM"])))
	said = []
	gap = du_gap(values, lists)
	if gap:
		said.append(_("the day-use rooms are {0} and their list has {1}").format(*gap))
	return bad, said


# ------------------------------------------------------------ the code (06.0, 6)

def _head(kind: str, ids: dict) -> str:
	date = str(ids["ID.BUSINESS_DATE"][0]).replace("-", "")[2:]
	head = f"W6.{kind}.{ids['ID.HOTEL'][0] or ''}.{date}.{ids['ID.DAILY_NO'][0]}.R{ids['ID.REVISION'][0]}"
	left = ids.get("ID.UNPRINTED", (0,))[0]
	return head + (f".X{left}" if kind == "U2" and left else "")


def qr_mode() -> str:
	"""kamra_daily_qr: 1 the identity and the fingerprint, id the identity
	alone (if the fingerprint in the code is not approved), 0 no code."""
	return str(frappe.defaults.get_global_default("kamra_daily_qr") or "1")


def qr_payload(ids: dict, mode: str | None = None) -> str | None:
	mode = mode or qr_mode()
	if mode == "0":
		return None
	text = _head("U2", ids) + ("" if mode == "id" else f".{ids['ID.HASH_P'][0][:24].upper()}")
	return text if len(text) <= u1.QR_MAX else None


def annex_payload(ids: dict, lists: dict, mode: str | None = None) -> str | None:
	mode = mode or qr_mode()
	if mode == "0":
		return None
	total = sum(len(lists[k]) for k in LISTS)
	text = f"{_head('K2', ids)}.N{total}" + ("" if mode == "id" else f".{hash_k(lists, ids)[:24].upper()}")
	return text if len(text) <= u1.QR_MAX else None


def _matrix(text: str) -> list:
	import pyqrcode
	return pyqrcode.create(text, error="M", version=3, mode="alphanumeric").code


def _qr_shape(text: str, box, modules: int = 29, quiet: int = 4) -> str:
	"""The code inside its picture box, with the white margin in the box; part
	of the page's one drawing, so its size is the design's to the point."""
	cell = (box[2] - box[0]) / (modules + 2 * quiet)
	dots = "".join(f'<rect x="{(x + quiet) * cell:.3f}" y="{(y + quiet) * cell:.3f}" width="{cell + 0.02:.3f}" '
	               f'height="{cell + 0.02:.3f}"/>'
	               for y, row in enumerate(_matrix(text)) for x, bit in enumerate(row) if bit)
	return f'<g fill="#000" transform="translate({box[0]} {box[1]})">{dots}</g>'


def _qr_png(text: str, quiet: int = 4, scale: int = 10) -> io.BytesIO:
	from PIL import Image, ImageDraw
	m = _matrix(text)
	n = (len(m) + 2 * quiet) * scale
	im = Image.new("1", (n, n), 1)
	pen = ImageDraw.Draw(im)
	for y, row in enumerate(m):
		for x, bit in enumerate(row):
			if bit:
				x0, y0 = (x + quiet) * scale, (y + quiet) * scale
				pen.rectangle((x0, y0, x0 + scale - 1, y0 + scale - 1), fill=0)
	buf = io.BytesIO()
	im.save(buf, "PNG")
	buf.seek(0)
	return buf


# ------------------------------------------------------------ the page

def _day(value) -> str:
	y, m, d = str(value)[:10].split("-")
	return f"{d}/{m}/{y}"


def shown(value, kind: str) -> str:
	"""A value as the page prints it (06.0, 2.2 and 4.7)."""
	if value is None or value == "":
		return ""
	if kind == "money" and value != "MULTI":
		return f"{int(value) / 100:,.2f}"
	if kind == "date":
		return _day(value)
	if kind == "datetime_local":
		return f"{_day(value)} {str(value)[11:16]}"
	return u1.shown(value, kind)


def _fit(text: str, box, size: float, kind: str) -> tuple[float, str]:
	"""The size a field prints at: the design's, smaller only when the value
	needs it. A number or a code is never cut; a text that does not fit at
	6.5 pt ends with a mark that the rest is in the file."""
	w, h = box[2] - box[0] - 4, box[3] - box[1]
	if kind != "text":
		width = sum(size * (0.68 if ch.isupper() else 0.57) for ch in text)
		return min(size, max(5.0, round(size * w / max(width, 0.1), 1))), text

	def lines(s):
		return max(1, int(-(-u1._width(text, s) // w)))
	s = size
	while s > 6.5 and lines(s) > max(int(h // (s * 1.13)), 1):
		s -= 0.25
	room = max(int(h // (s * 1.13)), 1)
	if lines(s) <= room:
		return s, text
	mark = " (التتمة في ملف اليومية)"
	keep = text
	while keep and u1._width(keep + mark, s) > w * room * 0.94:
		keep = keep[:-1]
	return s, keep.rstrip() + mark


CSS = ("*{box-sizing:border-box}html,body{margin:0;padding:0;background:#fff;color:#000}"
       "body{font-family:'Noto Sans Arabic','Arial',sans-serif}.b{position:absolute;display:table;table-layout:fixed;overflow:hidden}"
       ".b>span{display:table-cell;vertical-align:middle;padding:0 2pt;line-height:1.1;white-space:pre-wrap}"
       ".b.n>span{white-space:pre}"
       ".right>span{text-align:right}.center>span{text-align:center}.left>span{text-align:left}")


def _page(w: float, h: float) -> str:
	return f".pg{{position:relative;width:{w}pt;height:{h}pt;overflow:hidden;page-break-after:always}}"


def _frame(b, width: float = 0.5, fill: str | None = None) -> str:
	"""A box of the drawing: its line and its gray, in points."""
	x0, y0, x1, y1 = b[:4]
	return (f'<rect x="{x0}" y="{y0}" width="{x1 - x0:.2f}" height="{y1 - y0:.2f}" '
	        f'fill="{"#" + fill if fill else "none"}" stroke="{"#000" if width else "none"}" stroke-width="{width}"/>')


def _drawing(shapes: list, w: float, h: float) -> str:
	"""The lines and grays under the text. Drawn, not CSS borders: the PDF
	maker drops a border thinner than a dot of the screen."""
	return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}pt" height="{h}pt" viewBox="0 0 {w} {h}" '
	        f'style="position:absolute;left:0;top:0">{"".join(shapes)}</svg>')


def _text(b, s: str, size: float, bold: bool, align: str, ltr: bool = False, wrap: bool = True) -> str:
	x0, y0, x1, y1 = b
	d = ' dir="ltr"' if ltr else ""
	return (f'<div class="b {align}{"" if wrap else " n"}" style="left:{x0}pt;top:{y0}pt;width:{x1 - x0:.3f}pt;height:{y1 - y0:.3f}pt;'
	        f'font-size:{size}pt;font-weight:{700 if bold else 400}"><span{d}>{html.escape(s)}</span></div>')


def _logo(box) -> str:
	with open(os.path.join(LAYOUT_DIR, "wafy_logo.png"), "rb") as f:
		data = base64.b64encode(f.read()).decode()
	return (f'<img src="data:image/png;base64,{data}" style="position:absolute;left:{box[0]}pt;top:{box[1]}pt;'
	        f'width:{box[2] - box[0]}pt;height:{box[3] - box[1]}pt">')


def _html(body: str, w: float, h: float) -> str:
	return (f'<!DOCTYPE html><html dir="rtl" lang="ar"><head><meta charset="utf-8"><style>@page{{margin:0}}{CSS}'
	        f"{_page(w, h)}</style></head><body>{body}</body></html>")


def page_html(printed: dict, qr: str | None = None, trial: bool = False) -> str:
	"""The one A4 landscape page, every element at its place in the design."""
	lay = layout(LAYOUT)
	w, h = lay["page"]["w_pt"], lay["page"]["h_pt"]
	shapes, out = [], []
	for x in sorted(lay["static"], key=lambda x: x["border"]):
		if x["border"] or x["fill"]:
			shapes.append(_frame(x["box"], 0.5 if x["border"] else 0, x["fill"]))
		size, room = x["size"], x["box"][2] - x["box"][0] - 4
		for line in x["text"].split("\n"):  # a label keeps its lines: smaller, never broken
			width = u1._width(line, x["size"]) * (1.22 if x["bold"] else 1.05)
			if width > room:
				size = min(size, max(5.5, round(x["size"] * room / width, 1)))
		out.append(_text(x["box"], x["text"], size, x["bold"], x["align"], wrap=False))
	for fid, f in printed_fields().items():
		if f["border"]:
			shapes.append(_frame(f["box"], 0.5, G1 if fid.startswith("TOT.") else None))
		val, kind = printed.get(fid, (None, f["type"]))
		s = shown(val, kind if val != "MULTI" else "code")
		if s:
			size, s = _fit(s, f["box"], f["size"], f["type"])
			out.append(_text(f["box"], s, size, fid.startswith("TOT."), f["align"], f["type"] != "text" and s.isascii()))
	shapes += [_frame(b, b[4]) for b in lay["frames"]]
	shapes += [f'<line x1="{x0}" y1="{y0}" x2="{x1}" y2="{y1}" stroke="#000" stroke-width="{width}"/>'
	           for x0, y0, x1, y1, width in lay["lines"]]
	if qr:
		shapes.append(_qr_shape(qr, lay["qr"]["picture"], lay["qr"]["modules"], lay["qr"]["quiet"]))
	out = ['<div class="pg">', _drawing(shapes, w, h), _logo(lay["logo"]), *out]
	if trial and qr:
		t = lay["trial"]
		out.append(_text(t["box"], t["text"], t["size"], t["bold"], t["align"]))
	return _html("".join([*out, "</div>"]), w, h)


ANNEX_X = (566.9, 510.0, 419.0, 328.0, 237.0, 128.0, 28.35)  # the column edges, from the right


def annex_html(lists: dict, ids: dict, hotel_name: str | None, qr: str | None, only: int | None = None) -> str:
	"""The supplementary list on A4 pages: every page has the daily's
	identity, the code, the count, and its own number of how many."""
	pages = annex_pages(lists)
	total = sum(len(lists[k]) for k in LISTS)
	number = f"{str(ids['ID.BUSINESS_DATE'][0])[:4]}/{ids['ID.DAILY_NO'][0]}"
	head = ((("الفندق", f"{hotel_name or ''} ({ids['ID.HOTEL'][0] or ''})"), ("تاريخ اليومية", _day(ids["ID.BUSINESS_DATE"][0]))),
	        (("رقم اليومية", number), ("المراجعة", str(ids["ID.REVISION"][0]))),
	        (("عدد الأرقام", str(total)), ("غير المطبوع في الصفحة", str(ids["ID.UNPRINTED"][0]))))
	out = []
	for k, rows in enumerate(pages, start=1):
		if only and k != only:
			continue
		g, p = [], [_text([28.35, 26, 493, 52], ANNEX, 16, True, "center")]
		for i, pair in enumerate(head):
			y = 58 + i * 16
			for j, (label, value) in enumerate(pair):
				x = 493 - j * 232
				g += [_frame([x - 82, y, x, y + 16], 0.5, "F5F5F5"), _frame([x - 232, y, x - 82, y + 16])]
				p.append(_text([x - 82, y, x, y + 16], label, 7, True, "right", wrap=False))
				size, s = _fit(value, [x - 232, y, x - 82, y + 16], 9, "text")
				p.append(_text([x - 232, y, x - 82, y + 16], s, size, False, "center", s.isascii()))
		if qr:
			g.append(_qr_shape(qr, [503.2, 30, 566.9, 93.7]))
		p.append(_text([28.35, 108, 566.9, 122], ANNEX_NOTE, 7.5, False, "right"))
		y = 124.0
		count = ("العدد", *(str(len(lists[x])) for x in LISTS), str(sum(n or 0 for _c, n in lists["DU"])))
		for line, fill, bold in ((ANNEX_HEAD, G1, True), (count, "F5F5F5", True)):
			for c, s in enumerate(line):
				b = [ANNEX_X[c + 1], y, ANNEX_X[c], y + 16]
				g.append(_frame(b, 0.5, fill))
				p.append(_text(b, s, 8.5, bold, "center", wrap=False))
			y += 16
		for row in rows:
			for c, key in enumerate(("N", *LISTS, "USES")):
				b = [ANNEX_X[c + 1], y, ANNEX_X[c], y + 15]
				g.append(_frame(b))
				if row[key] is not None:
					p.append(_text(b, str(row[key]), 9, False, "center", True))
			y += 15
		p.append(_text([28.35, 800, 566.9, 816], f"صفحة {k} من {len(pages)}", 8.5, False, "center"))
		out.append("".join(['<div class="pg">', _drawing(g, 595.28, 841.89), *p, "</div>"]))
	return _html("".join(out), 595.28, 841.89)


def _render(page: str, kind: str, w_mm: int, h_mm: int) -> bytes:
	"""The PDF or the picture (about 200 dots per inch) of an HTML page."""
	import subprocess
	import tempfile

	from kamra.hotel_daily import _binary, _env
	pdf = kind == "pdf"
	dots = [str(round(x / 25.4 * 200)) for x in (w_mm, h_mm)]
	size = ["--page-width", f"{w_mm}mm", "--page-height", f"{h_mm}mm", "--margin-top", "0", "--margin-bottom", "0",
	        "--margin-left", "0", "--margin-right", "0", "--disable-smart-shrinking"] if pdf else \
		["--width", dots[0], "--height", dots[1], "--zoom", "2.0833", "--disable-smart-width", "--format", "png"]
	with tempfile.TemporaryDirectory() as d:
		src, out = f"{d}/u2.html", f"{d}/u2.{kind}"
		with open(src, "w", encoding="utf-8") as f:
			f.write(page)
		subprocess.run([_binary("wkhtmltopdf" if pdf else "wkhtmltoimage"), "--quiet", "--encoding", "utf-8", *size,
		                src, out], check=True, timeout=120, capture_output=True, env=_env())
		with open(out, "rb") as f:
			data = f.read()
	if pdf:
		return data
	from PIL import Image  # wkhtmltoimage writes the picture without compressing it
	buf = io.BytesIO()
	Image.open(io.BytesIO(data)).convert("RGB").save(buf, "PNG", optimize=True, dpi=(200, 200))
	return buf.getvalue()


# ------------------------------------------------------------ Excel

def _cell_value(val, kind: str):
	if val is None or val == "":
		return None
	if val == "MULTI":
		return "متعدد"
	if kind == "money":
		return int(val) / 100
	if kind == "date":
		import datetime
		return datetime.datetime.combine(getdate(val), datetime.time())
	if kind in ("int", "pct"):
		return val
	return shown(val, kind)


FORMATS = {"money": "#,##0.00", "date": "dd/mm/yyyy", "int": "0", "pct": "0.##"}


def to_xlsx(printed: dict, detail: dict, ids: dict, catalog: list, lists: dict, qr: str | None = None,
            annex_qr: str | None = None, trial: bool = False) -> bytes:
	"""The workbook: the approved design's own file, filled; the supplementary
	list when the page needs one; and the hidden sheets of 05.2."""
	from openpyxl import load_workbook
	from openpyxl.drawing.image import Image as XLImage
	from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor
	from openpyxl.styles import Alignment
	lay = layout(LAYOUT)
	wb = load_workbook(os.path.join(LAYOUT_DIR, "U2.xlsx"))
	ws = wb[lay["sheet"]]
	for m in ws.merged_cells.ranges:  # openpyxl drops the inner cells' lines as it reads; the design has them
		line = ws.cell(m.min_row, m.min_col).border.copy()
		for row in ws.iter_rows(m.min_row, m.max_row, m.min_col, m.max_col):
			for c in row:
				c.border = line
	for fid, f in printed_fields().items():
		val, kind = printed.get(fid, (None, f["type"]))
		cell = ws[f["xlsx"].split(":")[0]]
		cell.value = _cell_value(val, kind)
		cell.number_format = FORMATS.get(f["type"], "@")
		if f["type"] == "text" and cell.value:
			size, _s = _fit(str(cell.value), f["box"], f["size"], "text")
			cell.font = cell.font.copy(sz=size)
			cell.alignment = Alignment(horizontal=f["align"], vertical="center", wrap_text=True, readingOrder=2)
	if trial and qr:
		ws["B1"].value = lay["trial"]["text"]
	if qr:
		img = XLImage(_qr_png(qr))
		a, b = lay["qr"]["xlsx"]["frm"], lay["qr"]["xlsx"]["to"]
		img.anchor = TwoCellAnchor(editAs="oneCell", _from=AnchorMarker(col=a[0], colOff=a[1], row=a[2], rowOff=a[3]),
		                           to=AnchorMarker(col=b[0], colOff=b[1], row=b[2], rowOff=b[3]))
		ws.add_image(img)
	if ids["ID.UNPRINTED"][0]:
		_annex_sheet(wb, lists, ids, printed["ID.HOTEL_NAME"][0], annex_qr)
	sheet = wb.create_sheet("_id")
	sheet.append(["key", "value"])
	for k in sorted(ids):
		sheet.append([k, canonical(*ids[k], k)])
	sheet = wb.create_sheet("_map")
	sheet.append(["id", "cell", "type", "derived"])
	for fid, f in printed_fields().items():
		sheet.append([fid, f["xlsx"].split(":")[0], f["type"], "yes" if f["derived"] else "no"])
	sheet = wb.create_sheet("_catalog")
	sheet.append(["kind", "code", "label", "std", "local"])
	for row in catalog:
		sheet.append(list(row))
	sheet = wb.create_sheet("_detail")
	sheet.append(["id", "value", "type", "printed"])
	for k in sorted(detail):
		val, kind, pr = detail[k]
		sheet.append([k, canonical(val, kind, k), kind, pr])
	for n in ("_id", "_map", "_catalog", "_detail"):
		wb[n].sheet_state = "hidden"
		for row in wb[n].iter_rows():
			for c in row:
				if isinstance(c.value, str):
					c.number_format, c.data_type = "@", "s"  # a value that begins with = stays text
	wb.active = 0
	buf = io.BytesIO()
	wb.save(buf)
	return buf.getvalue()


def _annex_sheet(wb, lists: dict, ids: dict, hotel_name, qr: str | None) -> None:
	"""The supplementary list, whole, one number to a cell as text, with its
	head repeated on every printed page and the page's number at the foot."""
	from openpyxl.drawing.image import Image as XLImage
	from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
	from openpyxl.drawing.xdr import XDRPositiveSize2D
	from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
	ws = wb.create_sheet(ANNEX)
	ws.sheet_view.rightToLeft = True
	ws.sheet_view.showGridLines = False
	thin = Side(style="thin", color="000000")
	line = Border(left=thin, right=thin, top=thin, bottom=thin)
	for col, width in zip("ABCDEF", (14, 17, 17, 17, 17, 14), strict=True):
		ws.column_dimensions[col].width = width

	def put(ref, value, size=10, bold=False, fill=None, border=True, al="center", fmt="@"):
		c = ws[ref.split(":")[0]]
		c.value = value
		c.font = Font(name="Arial", size=size, bold=bold)
		c.alignment = Alignment(horizontal=al, vertical="center", wrap_text=True,
		                        readingOrder=2 if isinstance(value, str) and not value.isascii() else 0)
		c.number_format = fmt
		if ":" in ref:
			ws.merge_cells(ref)
		for row in ws[ref] if ":" in ref else ((c,),):
			for x in row:
				if border:
					x.border = line
				if fill:
					x.fill = PatternFill("solid", fgColor=fill)
	total = sum(len(lists[k]) for k in LISTS)
	put("B1:F1", ANNEX, 16, True, border=False)
	put("B2:F2", f"{ids['ID.HOTEL'][0]} | {hotel_name or ''}", 10)
	put("B3", "تاريخ اليومية", bold=True, fill="F5F5F5")
	put("C3", _cell_value(ids["ID.BUSINESS_DATE"][0], "date"), fmt="dd/mm/yyyy")
	put("D3", "رقم اليومية", bold=True, fill="F5F5F5")
	put("E3:F3", f"{str(ids['ID.BUSINESS_DATE'][0])[:4]}/{ids['ID.DAILY_NO'][0]}")
	put("B4", "المراجعة", bold=True, fill="F5F5F5")
	put("C4", ids["ID.REVISION"][0], fmt="0")
	put("D4", "عدد الأرقام", bold=True, fill="F5F5F5")
	put("E4:F4", total, fmt="0")
	put("A6:F6", ANNEX_NOTE, 9, border=False, al="right")
	count = ("العدد", *(len(lists[k]) for k in LISTS), sum(n or 0 for _c, n in lists["DU"]))
	for i, col in enumerate("ABCDEF"):
		put(f"{col}7", count[i], bold=True, fill="F5F5F5", fmt="0")
		put(f"{col}8", ANNEX_HEAD[i], 9.5, True, G1)
	for r, h in zip(range(1, 9), (24, 18, 18, 18, 6, 18, 18, 18), strict=True):
		ws.row_dimensions[r].height = h
	r = 8
	for page in annex_pages(lists):
		for row in page:
			r += 1
			for col, key in zip("ABCDEF", ("N", *LISTS, "USES"), strict=True):
				put(f"{col}{r}", row[key], fmt="0" if key in ("N", "USES") else "@")
	if qr:
		img = XLImage(_qr_png(qr))
		side = round(22.5 * MM)
		img.anchor = OneCellAnchor(_from=AnchorMarker(col=0, colOff=2 * MM, row=0, rowOff=MM),
		                           ext=XDRPositiveSize2D(side, side))
		ws.add_image(img)
	ws.print_title_rows = "1:8"
	ws.print_area = f"A1:F{r}"
	ws.page_setup.orientation, ws.page_setup.paperSize = "portrait", ws.PAPERSIZE_A4
	ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
	ws.sheet_properties.pageSetUpPr.fitToPage = True
	ws.print_options.horizontalCentered = True
	ws.page_margins.left = ws.page_margins.right = ws.page_margins.top = 0.4
	ws.page_margins.bottom, ws.page_margins.footer = 0.6, 0.25
	ws.page_setup.firstPageNumber, ws.page_setup.useFirstPageNumber = 1, True
	ws.oddFooter.center.text = "&P / &N"


# ------------------------------------------------------------ the files

def files(name: str, want: tuple = ("xlsx", "pdf", "png")) -> dict:
	"""The daily in U2: the workbook, the page and its picture, and the
	supplementary list on its own pages when the page needs one. Someone who
	may not see the VIPs gets the page with their count, a code that has the
	identity alone, and no workbook."""
	from kamra import hotel_daily as hd
	doc = frappe.get_doc("Hotel Daily", name)
	d = daily(doc)
	bad = list_errors(d["lists"])
	if bad:
		frappe.throw(_("The daily is not issued: {0}.").format("; ".join(bad[:10])))
	printed, detail, ids = sheets(d)
	lists, mode = d["lists"], qr_mode()
	open_ = not d["vip"] or may_see_vip()
	if not open_:
		printed = without_vip(printed, d["vip"])
		detail = {k: x for k, x in detail.items() if not re.match(r"VIP\.\d", k)}
		mode = "id" if mode == "1" else mode
	qr = qr_payload(ids, mode)
	if not open_:
		ids = {k: x for k, x in ids.items() if k not in ("ID.HASH_P", "ID.HASH_D")}
	more = bool(ids["ID.UNPRINTED"][0])
	annex_qr = annex_payload(ids, lists) if more else None
	trial = str(frappe.defaults.get_global_default("kamra_daily_trial") or "0") == "1"
	page = page_html(printed, qr, trial)
	hotel_name = printed["ID.HOTEL_NAME"][0]
	annex = annex_html(lists, ids, hotel_name, annex_qr) if more else None
	catalog = (hd._unified_of(doc) or {}).get("catalog") or []
	return {"html": page, "annex_html": annex, "qr": qr, "annex_qr": annex_qr, "lists": lists, "catalog": catalog,
	        "printed": printed, "detail": detail, "ids": ids,
	        "hash_p": ids.get("ID.HASH_P", (None,))[0], "hash_d": ids.get("ID.HASH_D", (None,))[0],
	        "xlsx": to_xlsx(printed, detail, ids, catalog, lists, qr, annex_qr, trial) if open_ and "xlsx" in want else None,
	        "pdf": _render(page, "pdf", 297, 210) if "pdf" in want else None,
	        "annex_pdf": _render(annex, "pdf", 210, 297) if more and "pdf" in want else None,
	        "png": _render(page, "png", 297, 210) if "png" in want else None,
	        "annex_png": [_render(annex_html(lists, ids, hotel_name, annex_qr, k), "png", 210, 297)
	                      for k in range(1, len(annex_pages(lists)) + 1)] if more and "png" in want else []}


def as_json(f: dict) -> str:
	"""The daily's values as they are, for a test that reads neither Excel nor
	paper: each field with its kind, as text, unknown as null."""
	flat = {k: [canonical(x[0], x[1], k), x[1]] for k, x in {**f["printed"], **f["detail"]}.items()}
	return json.dumps({"ids": {k: canonical(*x, k) for k, x in f["ids"].items()},
	                   "printed": {k: flat[k] for k in f["printed"]}, "detail": {k: flat[k] for k in f["detail"]},
	                   "derived": sorted(k for k, x in printed_fields().items() if x["derived"]),
	                   "lists": {k: [list(x) if isinstance(x, tuple) else x for x in v] for k, v in f["lists"].items()},
	                   "catalog": f["catalog"], "qr": f["qr"], "annex_qr": f["annex_qr"]},
	                  ensure_ascii=False, indent=1, sort_keys=True)


def fname(doc, ext: str, part: str = "") -> str:
	from kamra import hotel_daily as hd
	hotel = hd._values(doc).get("ID.HOTEL", (None,))[0] or doc.property
	return f"WAFY06_U2_{hotel}_{doc.business_date}_r{int(doc.revision) - 1}{part}.{ext}"


# ------------------------------------------------------------ corrections

def correct(u_values: dict, catalog: list, key: str, val) -> bool:
	"""One change to a 06 daily's figures, in place; whether it changes
	anything. A list is given whole and its rooms are found in the hotel's
	directory as the close kept it; a count is whole; the rest as it is."""
	if key in {f"SR.{k}" for k in LISTS}:
		return _correct_list(u_values, catalog, key.split(".")[1], val)
	if key.startswith(("SR.", "BX.")) or key not in u_values:
		frappe.throw(_("{0} is not a field of this daily.").format(key))
	kind = u_values[key][1]
	if kind == "int":
		val = as_count(val, key)
	elif kind == "money" and val != "MULTI":
		if isinstance(val, bool) or not isinstance(val, int):
			frappe.throw(_("{0}: {1} is not whole piasters.").format(key, val))
	if str(u_values[key][0]) == str(val):
		return False
	u_values[key] = [val, kind]
	return True


def _correct_list(u_values: dict, catalog: list, k: str, val) -> bool:
	if k == "DU":
		if not isinstance(val, dict):
			frappe.throw(_("The day-use rooms are given with the uses of each."))
		items = list(val.items())
	else:
		items = [c.strip() for c in val.split(",") if c.strip()] if isinstance(val, str) else list(val or [])
	bad = list_errors({**{x: [] for x in LISTS}, k: items})
	directory = {r[1]: (r[3] or None, r[4]) for r in catalog if r[0] == "room"}
	codes = [c for c, _n in items] if k == "DU" else items
	bad += [_("{0} is not a room of this hotel").format(c) for c in codes if c not in directory]
	if bad:
		frappe.throw("; ".join(bad))
	before = {x: v for x, v in u_values.items() if x == f"SR.{k}" or x.startswith(f"SR.{k}.")}
	for x in before:
		del u_values[x]
	u_values[f"SR.{k}"] = [", ".join(codes) or None, "rooms"]
	for c in codes:
		kept = {x: v for x, v in before.items() if x.startswith(f"SR.{k}.{c}.")}
		u_values.update(kept)
		u_values[f"SR.{k}.{c}.STD"], u_values[f"SR.{k}.{c}.LOCAL"] = [directory[c][0], "code"], [directory[c][1], "code"]
	for c, n in items if k == "DU" else []:
		u_values[f"SR.DU.{c}.USES"] = [n, "int"]
	if k == "DU":
		u_values["RM.DU_USES"] = [sum(n for _c, n in items) + (u_values.get("RM.DU_NO_ROOM") or [0])[0], "int"]
	return {x: v for x, v in u_values.items() if x == f"SR.{k}" or x.startswith(f"SR.{k}.")} != before
