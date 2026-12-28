"""The unified hotel daily in its approved design: spec 05.1, layout U1
(Batagonun's design of 28 Dec 2026, agreed with WAFY the same day).

The page is drawn from WAFY's reference layout itself, copied unchanged into
hotel_daily_layouts/U1.json: every box, frame, rule, label, column width and
row height comes from that file, never from a copy written by hand. The same
file gives the Excel sheet's cells. The figures are the close's snapshot
(hotel_daily_u, kept with the daily); nothing here reads the hotel again.

Every field has a place: a printed cell (_map) or a line of the detail sheet
(_detail). A field with neither stops the issue (spec 05.1, 13)."""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import unicodedata
from datetime import timezone

from frappe.utils import get_datetime

HERE = os.path.dirname(os.path.abspath(__file__))
LAYOUT_DIR = os.path.join(HERE, "hotel_daily_layouts")
VERSION, SPEC_REV, LAYOUT = "05", "05.2", "U1"
DU_BASIS, ADJ_BASIS = "POSTED", "POSTING"
QR_MAX = 61  # alphanumeric capacity of version 3 at level M (spec 05.2, 15.2)
QR_TOO_LONG = "تعذر رمز QR: الكود أطول من المسموح"
G1 = "E8E8E8"
HASH_TYPES = ("int", "money", "code", "date", "rooms", "pct")
HASH_IDS = ("ID.LAYOUT", "ID.DAILY_NO", "ID.HOTEL", "ID.BUSINESS_DATE", "ID.REVISION")
FREE_TEXT = ("text",)
SIGN = ("AP.PREPARED_BY", "AP.APPROVED_BY", "ID.APPROVED_AT_LOCAL")
NUMBER_PT, TEXT_MIN_PT, TEXT_MAX_PT = 9.0, 7.0, 9.0
_cache: dict = {}


def layout(name: str = LAYOUT) -> dict:
	if name not in _cache:
		with open(os.path.join(LAYOUT_DIR, f"{name}.json"), encoding="utf-8") as f:
			_cache[name] = json.load(f)
	return _cache[name]


def printed_fields(name: str = LAYOUT) -> dict:
	return {f["id"]: f for f in layout(name)["fields"]}


# ---------------------------------------------------------------- values

def canonical(value, kind: str):
	"""A value as text for the fingerprints (spec 05.1, 2.3): None stays
	None; whole numbers without separators; money in piasters; a percentage
	with at most two decimals and no trailing zeros; a room list without
	spaces; text NFC, trimmed."""
	if value is None or value == "":
		return None
	if value == "MULTI":
		return "MULTI"
	if kind in ("int", "money"):
		return str(int(value))
	if kind == "pct":
		s = f"{float(value):.2f}".rstrip("0").rstrip(".")
		return s or "0"
	if kind == "rooms":
		return ",".join(x.strip() for x in str(value).split(",") if x.strip())
	return unicodedata.normalize("NFC", str(value)).strip()


def _sha(pairs: dict) -> str:
	text = json.dumps(pairs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
	return hashlib.sha256(unicodedata.normalize("NFC", text).encode("utf-8")).hexdigest()


def hash_p(values: dict) -> str:
	"""The printed fingerprint: the printed fields that are not derived, of
	the countable kinds, with the daily's identity. Free text never: a
	reader of a picture cannot read it letter for letter."""
	pairs = {}
	for fid, f in printed_fields().items():
		if f["derived"] or f["type"] not in HASH_TYPES:
			continue
		val, kind = values.get(fid, (None, f["type"]))
		pairs[fid] = canonical(val, kind)
	for fid in HASH_IDS:
		val, kind = values.get(fid, (None, "code"))
		pairs[fid] = canonical(val, kind)
	return _sha(pairs)


def hash_d(values: dict, ids: dict) -> str:
	"""The detail fingerprint: every field of _map and _detail, text too, and
	every key of _id but the two fingerprints. Derived fields never."""
	pf = printed_fields()
	pairs = {}
	for fid, (val, kind) in values.items():
		# every field of _map, the hotel's name included (spec 05.2, 14.1(3));
		# an identity key off the page comes from _id below
		if fid.startswith("__") or (fid.startswith("ID.") and fid not in pf) or (fid in pf and pf[fid]["derived"]):
			continue
		pairs[fid] = canonical(val, kind)
	for fid, (val, kind) in ids.items():
		if fid in ("ID.HASH_P", "ID.HASH_D") or (fid in pf and pf[fid]["derived"]):
			continue
		pairs[fid] = canonical(val, kind)
	return _sha(pairs)


def totals(values: dict) -> dict:
	"""The grey cells, worked out from the cells above them (spec 05.1, 5.1
	and 6): the reader works them out again and compares."""
	from kamra.hotel_daily_u import STANDARD
	pf = printed_fields()
	cols = sorted({fid.split(".")[3] for fid in pf if fid.startswith("CAT.R.")})
	out = {}

	def n(k):
		v = values.get(k, (None,))[0]
		return int(v) if isinstance(v, int | float) else 0
	for k in ("PHY", "OOO", "HU", "OCC", "VAC", "ARRIVALS"):
		out[f"TOT.RM.{k}"] = (sum(n(f"RM.{k}.{t}") for t in STANDARD), "int")
	for x in ("R", "P"):
		for t in STANDARD:
			out[f"TOT.CAT.{x}.{t}"] = (sum(n(f"CAT.{x}.{t}.{c}") for c in cols), "int")
		for c in cols:
			out[f"TOT.CAT.{x}.{c}"] = (sum(n(f"CAT.{x}.{t}.{c}") for t in STANDARD), "int")
		out[f"TOT.CAT.{x}.ALL"] = (sum(n(f"CAT.{x}.{t}.{c}") for t in STANDARD for c in cols), "int")
	return out


def checks(values: dict, adj_basis: str = "POSTING") -> list[str]:
	"""The conditions WAFY checks on every channel (spec 05.1, 17), checked
	by KAMRA before it approves, so no daily that fails them leaves it."""
	from kamra.hotel_daily_u import STANDARD
	bad = []

	def g(k):
		v = values.get(k, (None,))[0]
		return int(v) if isinstance(v, int | float) or (isinstance(v, str) and v.lstrip("-").isdigit()) else 0
	for t in STANDARD:
		if g(f"RM.PHY.{t}") != sum(g(f"RM.{x}.{t}") for x in ("OOO", "HU", "OCC", "VAC", "BLOCKED_OTHER")):
			bad.append(f"RM.PHY.{t} != OOO + HU + OCC + VAC + BLOCKED_OTHER")
		if g(f"RM.OCC.{t}") != sum(g(k) for k in values if k.startswith(f"CAT.R.{t}.") and k.count(".") == 3
		                           and k.split(".")[3] in _columns()):
			bad.append(f"RM.OCC.{t} != the rooms of its categories")
		if g(f"RM.ARRIVALS.{t}") != g(f"RM.ARRIVED.{t}") + g(f"RM.ARR_PENDING.{t}"):
			bad.append(f"RM.ARRIVALS.{t} != ARRIVED + ARR_PENDING")
		for k in ("OOO", "COMP", "CNB"):
			listed = sum(1 for key in values if key.startswith(f"SR.{k}.") and key.endswith(".STD")
			             and values[key][0] == t)
			if listed != g(f"RM.{k}.{t}"):
				bad.append(f"SR.{k} rooms of {t} != RM.{k}.{t}")
	gross = g("REV.HOTEL_GROSS")
	for k in ("REV.HOTEL_EX_TAX", "REV.HOTEL_EX_FB"):
		if g(k) > gross:
			bad.append(f"{k} > REV.HOTEL_GROSS")
	posted = g("REC.POSTED_TODAY")
	want = gross if adj_basis == "POSTING" else gross + g("REV.ADJ_PRIOR_POSTED")
	if "REC.POSTED_TODAY" in values and posted != want:
		bad.append("REC.POSTED_TODAY != the printed gross and its settlements")
	return sorted(set(bad))


def _columns() -> set:
	from kamra.hotel_daily_u import category_columns
	return set(category_columns()) | {"NOCAT"}


def _cairo(dt) -> str | None:
	if not dt:
		return None
	from zoneinfo import ZoneInfo
	d = get_datetime(dt)
	if d.tzinfo is None:
		from frappe.utils import get_system_timezone
		d = d.replace(tzinfo=ZoneInfo(get_system_timezone()))
	return d.astimezone(ZoneInfo("Africa/Cairo")).strftime("%Y-%m-%d %H:%M")


def _utc(dt) -> str | None:
	if not dt:
		return None
	from zoneinfo import ZoneInfo
	d = get_datetime(dt)
	if d.tzinfo is None:
		from frappe.utils import get_system_timezone
		d = d.replace(tzinfo=ZoneInfo(get_system_timezone()))
	return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def daily(doc) -> dict:
	"""The daily's fields for U1, from its snapshot: identity, the night's
	figures, the notes, the names of the person who prepared it and the one
	who approved it, the grey totals and both fingerprints. Returns the
	printed and detail fields together, the _id keys apart, and the lines of
	the notes."""
	import frappe

	from kamra import hotel_daily as hd
	from kamra.hotel_daily_u import STANDARD
	u = hd._unified_of(doc) or {}
	if u.get("error"):
		frappe.throw(f"The figures of daily {doc.name} were not read at the close: {u['error']}")
	l1 = hd._values(doc)
	v = {k: tuple(x) for k, x in (u.get("values") or {}).items()}
	year = str(doc.business_date)[:4]
	code = f"{year}/{int(doc.daily_no):06d}"
	ids = {"ID.FORMAT": ("WAFY", "code"), "ID.VERSION": (VERSION, "code"), "ID.SPEC_REV": (SPEC_REV, "code"),
	       "ID.LAYOUT": (LAYOUT, "code"), "ID.SOURCE": ("kamra", "code"),
	       "ID.HOTEL": (l1.get("ID.HOTEL", (None,))[0], "code"),
	       "ID.BUSINESS_DATE": (str(doc.business_date), "date"), "ID.DAILY_NO": (int(doc.daily_no), "int"),
	       "ID.REVISION": (int(doc.revision) - 1, "int"),  # 0 is the original in 05 (spec 05.1, 15.2)
	       "ID.CATALOG_REV": (l1.get("ID.CATALOG_REV", (None,))[0], "int"),
	       "ID.CLOSED_AT": (_utc(doc.closed_at), "time"), "ID.PREPARED_AT": (_utc(doc.prepared_at), "time"),
	       "ID.APPROVED_AT": (_utc(doc.approved_at), "time"),
	       # both settled by Batagonun on 28 Dec 2026; WAFY refuses any other value (spec 05.2)
	       "ID.ADJ_BASIS": (ADJ_BASIS, "code")}
	for k in ("ID.DU_BASIS", "ID.UNMAPPED_TYPES", "ID.OVERFLOW"):
		if k in v:
			ids[k] = v.pop(k)
	v["ID.HOTEL_NAME"] = (l1.get("ID.HOTEL_NAME", (None,))[0], "text")
	v["ID.DAILY_CODE"] = (code, "code")
	v["ID.APPROVED_AT_LOCAL"] = (_cairo(doc.approved_at), "datetime_local")
	for k in ("ID.HOTEL", "ID.BUSINESS_DATE", "ID.REVISION"):
		v[k] = ids[k]
	# the names on the page; the role and the user's code kept apart (Batagonun, 28 Dec 2026)
	v["AP.PREPARED_BY"] = (_name(doc.prepared_by), "text")
	v["AP.PREPARED_USER"] = (hd._user_code(doc.prepared_by), "code")
	v["AP.PREPARED_ROLE"] = (hd._role_ar(doc.prepared_role), "text")
	v["AP.APPROVED_BY"] = (_name(doc.approved_by), "text")
	v["AP.APPROVED_USER"] = (hd._user_code(doc.approved_by), "code")
	v["AP.APPROVED_ROLE"] = (hd._role_ar(doc.approved_role), "text")
	lines = []
	own = l1.get("EX.NOTE", (None,))[0]
	if own:
		lines.append(str(own))
	lines += [a.replace("{DAILY_CODE}", code) for a in (u.get("alerts") or [])]
	if len(_qr_head(ids)) + 24 > QR_MAX:
		lines.append(QR_TOO_LONG)
	v["NOTES"] = ("\n".join(f"• {x}" for x in lines) or None, "text")
	# a type the hotel does not have: zeros, for its absence is certain (spec 05.1, 2.2)
	pf = printed_fields()
	for fid, f in pf.items():
		if fid.startswith(("RM.", "CAT.")) and fid not in v and fid.split(".")[2] in STANDARD:
			v[fid] = (0, f["type"])
	v.update(totals(v))
	return {"values": v, "ids": ids, "notes": lines}


def _name(user):
	import frappe
	if not user:
		return None
	return frappe.db.get_value("User", user, "full_name") or user


def sheets(d: dict) -> tuple[dict, dict, dict]:
	"""The printed fields (_map), the detail fields (_detail, with printed 0
	past the page's room) and the _id keys with both fingerprints. Refuses a
	field that has no place."""
	pf = printed_fields()
	values, ids = d["values"], dict(d["ids"])
	printed = {k: values.get(k, (None, f["type"])) for k, f in pf.items()}
	detail = {}
	for k, x in values.items():
		if k in pf or k.startswith("ID."):
			continue
		if k.split(".")[0] not in ("RM", "CAT", "USE", "REV", "PAY", "REC", "CT", "CTR", "SR", "PX", "AP"):
			raise ValueError(f"{k} has no place on the daily (spec 05.1, 13)")
		parts = k.split(".")
		over = (parts[0] == "CT" and parts[1].isdigit() and int(parts[1]) > 3) or \
			(parts[0] == "PX" and parts[1].isdigit() and int(parts[1]) > 6)
		detail[k] = (x[0], x[1], 0 if over else 1)
	ids["ID.HASH_P"] = (hash_p({**values, **ids}), "code")
	ids["ID.HASH_D"] = (hash_d({**printed, **{k: x[:2] for k, x in detail.items()}}, ids), "code")
	return printed, detail, ids


def _qr_head(ids: dict) -> str:
	date = str(ids["ID.BUSINESS_DATE"][0]).replace("-", "")[2:]
	return (f"W5.{LAYOUT}.{ids['ID.HOTEL'][0] or ''}.{date}.{int(ids['ID.DAILY_NO'][0]):06d}"
	        f".R{ids['ID.REVISION'][0]}.")


def qr_payload(d: dict, ids: dict) -> str | None:
	"""W5, U1, the hotel, the business date as yymmdd, the number in six
	digits, R and the revision, and the first 24 of the printed fingerprint
	in capitals, parted by dots (spec 05.2, 15.2). Nothing about anyone. Too
	long for version 3 at level M: no code, and a line in the notes."""
	text = _qr_head(ids) + ids["ID.HASH_P"][0][:24].upper()
	return text if len(text) <= QR_MAX else None


# ---------------------------------------------------------------- the page

def shown(value, kind: str) -> str:
	"""A value as the page prints it (spec 05.1, 2.4): pounds with two
	decimals, Latin digits, «متعدد» where a party has several prices."""
	if value is None or value == "":
		return ""
	if value == "MULTI":
		return "متعدد"
	if kind == "money":
		return f"{int(value) / 100:.2f}"
	if kind == "pct":
		return canonical(value, "pct")
	return str(value)


def _width(text: str, size: float) -> float:
	"""A generous estimate of a line's width in points."""
	return sum(size * (0.56 if ch.isdigit() or ch in ".,:/" else 0.5 if ch.isascii() else 0.45) for ch in text)


def _fit(text: str, box, kind: str):
	"""The size a field prints at: numbers and codes always 9 pt; free text
	from 9 down to 7 pt; past that, what fits and a mark that the rest is in
	the file (spec 05.1, 16)."""
	w = box[2] - box[0] - 4
	h = box[3] - box[1]
	if kind not in FREE_TEXT:
		return NUMBER_PT, text, 1
	lines_room = max(int(h // (TEXT_MIN_PT * 1.15)), 1)
	size = TEXT_MAX_PT
	while size > TEXT_MIN_PT and sum(max(1, -(-_width(x, size) // w)) for x in text.split("\n")) > max(int(h // (size * 1.15)), 1):
		size -= 0.5
	need = sum(max(1, -(-_width(x, size) // w)) for x in text.split("\n"))
	if need <= max(int(h // (size * 1.15)), 1):
		return size, text, lines_room
	# what fits at 7 pt, and the mark: the whole text is in the file
	out, used = [], 0
	for x in text.split("\n"):
		n = max(1, -(-_width(x, TEXT_MIN_PT) // w))
		if used + n > lines_room:
			break
		out.append(x)
		used += n
	mark = " (التتمة في ملف اليومية)"
	while out and _width(out[-1] + mark, TEXT_MIN_PT) > w * (lines_room - used + 1):
		out[-1] = out[-1][:-4]
	return TEXT_MIN_PT, "\n".join(out) + mark, lines_room


def _qr_svg(payload: str, box) -> str:
	import pyqrcode
	matrix = pyqrcode.create(payload, error="M", version=3, mode="alphanumeric").code
	n = len(matrix)
	size = box[2] - box[0]
	cell = size / n
	rects = "".join(f'<rect x="{x * cell:.3f}" y="{y * cell:.3f}" width="{cell + 0.02:.3f}" height="{cell + 0.02:.3f}"/>'
	                for y, row in enumerate(matrix) for x, bit in enumerate(row) if bit)
	return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}pt" height="{size}pt" '
	        f'viewBox="0 0 {size} {size}" style="position:absolute;left:{box[0]}pt;top:{box[1]}pt">'
	        f'<g fill="#000">{rects}</g></svg>')


def page_html(printed: dict, qr: str | None = None, logo: str | None = None) -> str:
	"""The one A4 landscape page, every element at its box in points."""
	import base64
	lay = layout()
	css = ("@page{size:841.89pt 595.28pt;margin:0}*{box-sizing:border-box}"
	       "html,body{margin:0;padding:0;background:#fff;color:#000}"
	       "body{font-family:'Noto Sans Arabic','Arial',sans-serif}"
	       ".pg{position:relative;width:841.89pt;height:595.28pt;overflow:hidden}"
	       ".b{position:absolute;display:table;table-layout:fixed;overflow:hidden}"
	       ".b>span{display:table-cell;vertical-align:middle;padding:0 2pt;line-height:1.12;white-space:pre-wrap}"
	       ".ln{position:absolute;border:0.75pt solid #000}"
	       ".r>span{text-align:right}.c>span{text-align:center}.l>span{text-align:left}")
	out = [f'<!DOCTYPE html><html dir="rtl" lang="ar"><head><meta charset="utf-8"><style>{css}</style></head>'
	       '<body><div class="pg">']

	def frame(b, fill=None):
		x0, y0, x1, y1 = b
		bg = f"background:#{fill};" if fill else ""
		out.append(f'<div class="ln" style="left:{x0 - 0.375:.3f}pt;top:{y0 - 0.375:.3f}pt;'
		           f'width:{x1 - x0 + 0.75:.3f}pt;height:{y1 - y0 + 0.75:.3f}pt;{bg}"></div>')

	def text(b, s, size, bold, align, ltr=False):
		x0, y0, x1, y1 = b
		cls = {"right": "r", "center": "c", "left": "l"}.get(align, "c")
		d = ' dir="ltr"' if ltr else ""
		# a box drawn in the right-to-left page: flex end is the right
		out.append(f'<div class="b {cls}" style="left:{x0}pt;top:{y0}pt;width:{x1 - x0}pt;height:{y1 - y0}pt;'
		           f'font-size:{size}pt;font-weight:{"700" if bold else "400"}"><span{d}>{html.escape(s)}</span></div>')

	for s in lay["static"]:
		b = s["box"]
		if s.get("logo"):
			if logo:
				data = base64.b64encode(open(logo, "rb").read()).decode()
				out.append(f'<img src="data:image/png;base64,{data}" style="position:absolute;left:{b[0]}pt;'
				           f'top:{b[1]}pt;width:{b[2] - b[0]}pt;height:{b[3] - b[1]}pt">')
			continue
		if s.get("rule"):
			out.append(f'<div style="position:absolute;left:{b[0]}pt;top:{b[1] - s.get("width", 1) / 2}pt;'
			           f'width:{b[2] - b[0]}pt;border-top:{s.get("width", 1)}pt solid #000"></div>')
			continue
		if s.get("frame"):
			frame(b)
			continue
		if s.get("border") or s.get("fill"):
			if s.get("border", True):
				frame(b, s.get("fill"))
			else:
				out.append(f'<div style="position:absolute;left:{b[0]}pt;top:{b[1]}pt;width:{b[2] - b[0]}pt;'
				           f'height:{b[3] - b[1]}pt;background:#{s["fill"]}"></div>')
		size, label = s.get("size", 8), s["text"]
		room = b[2] - b[0] - 4
		if "\n" not in label and (b[3] - b[1]) < size * 2.3 and _width(label, size) > room:
			size = max(6.0, round(size * room / _width(label, size), 1))  # a one-line label kept on one line
		text(b, label, size, s.get("bold", True), s.get("align", "center"))
	for fid, f in printed_fields().items():
		b = f["box"]
		val, kind = printed.get(fid, (None, f["type"]))
		if fid in SIGN:
			out.append(f'<div style="position:absolute;left:{b[0] + 4}pt;top:{b[3] - 4}pt;width:{b[2] - b[0] - 8}pt;'
			           'border-top:0.75pt solid #000"></div>')
		else:
			frame(b, G1 if f["derived"] and fid.startswith("TOT.") else None)
		s = shown(val, kind)
		if not s:
			continue
		size, s, _n = _fit(s, b, f["type"])
		ltr = f["type"] in ("int", "money", "pct", "date", "code", "rooms", "datetime_local") and s.isascii()
		text(b, s, size, f["derived"] and fid not in SIGN, f.get("align", "center"), ltr)
	if qr:
		out.append(_qr_svg(qr, lay["qr"]["box"]))
	out.append("</div></body></html>")
	return "".join(out)


def to_pdf(page: str) -> bytes:
	import subprocess
	import tempfile

	from kamra.hotel_daily import _binary, _env
	binary = _binary("wkhtmltopdf")
	with tempfile.TemporaryDirectory() as d:
		src, out = f"{d}/u1.html", f"{d}/u1.pdf"
		open(src, "w", encoding="utf-8").write(page)
		subprocess.run([binary, "--quiet", "--encoding", "utf-8", "--page-width", "297mm", "--page-height", "210mm",
		                "--margin-top", "0", "--margin-bottom", "0", "--margin-left", "0", "--margin-right", "0",
		                "--disable-smart-shrinking", src, out],
		               check=True, timeout=120, capture_output=True, env=_env())
		return open(out, "rb").read()


def to_png(page: str) -> bytes:
	"""A picture of the page, about 200 dots per inch, drawn from the same
	HTML as the PDF by wkhtmltoimage (installed with wkhtmltopdf)."""
	import subprocess
	import tempfile

	from kamra.hotel_daily import _binary, _env
	binary = _binary("wkhtmltoimage")
	with tempfile.TemporaryDirectory() as d:
		src, out = f"{d}/u1.html", f"{d}/u1.png"
		open(src, "w", encoding="utf-8").write(page)
		subprocess.run([binary, "--quiet", "--encoding", "utf-8", "--width", "2339", "--height", "1654", "--zoom",
		                "2.0833", "--disable-smart-width", "--format", "png", src, out],
		               check=True, timeout=120, capture_output=True, env=_env())
		return open(out, "rb").read()


# ---------------------------------------------------------------- Excel

def _col(n: int) -> str:
	s, n = "", n + 1
	while n:
		n, r = divmod(n - 1, 26)
		s = chr(65 + r) + s
	return s


def to_xlsx(printed: dict, detail: dict, ids: dict, catalog: list, qr: str | None = None,
            logo: str | None = None) -> bytes:
	"""The workbook: the page on sheet اليومية, cell for cell as the
	reference layout, and the four hidden sheets _id, _map, _catalog and
	_detail (spec 05.1, 13). Amounts in pounds on the page, in piasters in
	_detail."""
	from openpyxl import Workbook
	from openpyxl.drawing.image import Image as XLImage
	from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
	from openpyxl.drawing.xdr import XDRPositiveSize2D
	from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
	from openpyxl.utils import range_boundaries
	from openpyxl.utils.units import pixels_to_EMU
	lay = layout()
	wb = Workbook()
	ws = wb.active
	ws.title = lay["sheet"]
	ws.sheet_view.rightToLeft = True
	ws.sheet_view.showGridLines = False
	colw, rowh = lay["col_widths_pt"], lay["row_heights_pt"]
	for k, w in enumerate(colw):  # the reference's own conversion and calibration (WAFY, 05.1)
		ws.column_dimensions[_col(k)].width = round(w / 0.75 / 7.0 * 0.944, 4)
	for k, h in enumerate(rowh):
		ws.row_dimensions[k + 1].height = h
	thin = Side(style="thin", color="000000")

	def box(rng, value, fill=None, bold=False, size=8, al="center", border=True, fmt=None, ltr=False):
		a = rng.split(":")[0]
		ws[a] = value
		if ":" in rng:
			ws.merge_cells(rng)
		for row in (ws[rng] if ":" in rng else ((ws[rng],),)):
			for c in row:
				if border:
					c.border = Border(left=thin, right=thin, top=thin, bottom=thin)
				if fill:
					c.fill = PatternFill("solid", fgColor=fill)
		ws[a].font = Font(name="Arial", bold=bold, size=size)
		ws[a].alignment = Alignment(horizontal=al, vertical="center", wrap_text=True, readingOrder=1 if ltr else 2)
		if fmt:
			ws[a].number_format = fmt

	for s in lay["static"]:
		if "text" in s:
			box(s["xlsx"], s["text"], s["fill"], s["bold"], max(6, s["size"] - 0.5), s["align"], s["border"])
	for s in lay["static"]:
		if s.get("frame"):
			c0, r0, c1, r1 = range_boundaries(s["xlsx"])
			for r in range(r0, r1 + 1):
				for c in range(c0, c1 + 1):
					cell = ws.cell(r, c)
					b = cell.border
					cell.border = Border(left=thin if c in (c0, c1) else b.left, right=thin if c in (c0, c1) else b.right,
					                     top=thin if r == r0 else b.top, bottom=thin if r == r1 else b.bottom)
	for fid, f in printed_fields().items():
		val, kind = printed.get(fid, (None, f["type"]))
		if val == "MULTI":
			cell = "متعدد"
		elif kind == "money" and val is not None:
			cell = int(val) / 100
		elif kind in ("int", "pct") and val is not None:
			cell = val
		else:
			cell = shown(val, kind) or None
		fmt = "0.00" if kind == "money" else ("@" if f["type"] in ("code", "date", "rooms", "text", "datetime_local")
		                                      else None)
		ltr = isinstance(cell, str) and cell.isascii()
		box(f["xlsx"], cell, G1 if f["derived"] and fid.startswith("TOT.") else None,
		    f["derived"] and fid not in SIGN, NUMBER_PT if f["type"] not in FREE_TEXT else 8, f.get("align", "center"),
		    fid not in SIGN, fmt, ltr)
		if fid in SIGN:
			for row in (ws[f["xlsx"]] if ":" in f["xlsx"] else ((ws[f["xlsx"]],),)):
				for c in row:
					c.border = Border(bottom=thin)
	ws.print_area = f"A1:{_col(len(colw) - 1)}{len(rowh)}"
	ws.page_setup.orientation = "landscape"
	ws.page_setup.paperSize = ws.PAPERSIZE_A4
	ws.page_setup.fitToWidth = ws.page_setup.fitToHeight = 1
	ws.sheet_properties.pageSetUpPr.fitToPage = True
	ws.page_margins.left = ws.page_margins.right = round(14 / 72, 3)
	ws.page_margins.top = round(lay["row_offset_pt"] / 72, 3)
	ws.page_margins.bottom = 0.05
	ws.page_margins.header = ws.page_margins.footer = 0
	ws.print_options.horizontalCentered = True
	xs = [828.0]
	for w in colw:
		xs.append(xs[-1] - w)
	ys = [lay["row_offset_pt"]]
	for h in rowh:
		ys.append(ys[-1] + h)

	def place(img, b):
		c = min(range(len(xs) - 1), key=lambda k: abs(xs[k] - b[2]) if xs[k] >= b[2] - 0.01 else 1e9)
		r = max(k for k in range(len(ys) - 1) if ys[k] <= b[1] + 0.01) if b[1] >= ys[0] else 0
		w, h = (b[2] - b[0]) / 0.75, (b[3] - b[1]) / 0.75
		img.width, img.height = w, h
		dx, dy = max(xs[c] - b[2], 0) / 0.75, max(b[1] - ys[r], 0) / 0.75
		img.anchor = OneCellAnchor(_from=AnchorMarker(col=c, colOff=pixels_to_EMU(dx), row=r, rowOff=pixels_to_EMU(dy)),
		                           ext=XDRPositiveSize2D(pixels_to_EMU(w), pixels_to_EMU(h)))
		ws.add_image(img)

	if logo:
		place(XLImage(logo), next(s for s in lay["static"] if s.get("logo"))["box"])
	if qr:
		import pyqrcode
		from PIL import Image as PILImage
		m = pyqrcode.create(qr, error="M", version=3, mode="alphanumeric").code
		scale, quiet = 12, 0
		n = len(m) + 2 * quiet
		im = PILImage.new("1", (n * scale, n * scale), 1)
		px = im.load()
		for y, row in enumerate(m):
			for x, bit in enumerate(row):
				if bit:
					for dy in range(scale):
						for dx in range(scale):
							px[(x + quiet) * scale + dx, (y + quiet) * scale + dy] = 0
		buf = io.BytesIO()
		im.save(buf, "PNG")
		buf.seek(0)
		place(XLImage(buf), lay["qr"]["box"])
	sheet = wb.create_sheet("_id")
	sheet.append(["key", "value"])
	for k in sorted(ids):
		sheet.append([k, canonical(*ids[k])])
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
		sheet.append([k, canonical(val, kind), kind, pr])
	for n in ("_id", "_map", "_catalog", "_detail"):
		wb[n].sheet_state = "hidden"
	buf = io.BytesIO()
	wb.save(buf)
	return buf.getvalue()


def read_xlsx(content: bytes) -> dict:
	"""What a reader takes back from the workbook: the printed values by
	_map, the detail, the _id keys; for the round trip test and WAFY's
	import."""
	from openpyxl import load_workbook
	wb = load_workbook(io.BytesIO(content), data_only=True)
	ws = wb[layout()["sheet"]]
	printed = {}
	for fid, cell, kind, _derived in list(wb["_map"].iter_rows(min_row=2, values_only=True)):
		val = ws[cell].value
		if val == "متعدد":
			val = "MULTI"
		elif kind == "money" and val is not None:
			val = round(float(val) * 100)
		printed[fid] = (val, kind)
	ids = {k: v for k, v in wb["_id"].iter_rows(min_row=2, values_only=True)}
	detail = {r[0]: (r[1], r[2], r[3]) for r in wb["_detail"].iter_rows(min_row=2, values_only=True)}
	return {"printed": printed, "ids": ids, "detail": detail}


# ---------------------------------------------------------------- the files

def files(name: str) -> dict:
	"""The approved daily in U1: the workbook, the PDF and a picture of the
	page, with both fingerprints and the QR text. The QR is printed unless
	the setting kamra_daily_qr is 0 (the management's decision is awaited)."""
	import frappe
	doc = frappe.get_doc("Hotel Daily", name)
	d = daily(doc)
	printed, detail, ids = sheets(d)
	qr = qr_payload(d, ids) if (frappe.defaults.get_global_default("kamra_daily_qr") or "1") != "0" else None
	logo = os.path.join(LAYOUT_DIR, "wafy_logo.png")
	from kamra import hotel_daily as hd
	catalog = (hd._unified_of(doc) or {}).get("catalog") or []
	page = page_html(printed, qr, logo)
	pdf = to_pdf(page)
	return {"xlsx": to_xlsx(printed, detail, ids, catalog, qr, logo), "pdf": pdf, "png": to_png(page),
	        "html": page, "hash_p": ids["ID.HASH_P"][0], "hash_d": ids["ID.HASH_D"][0], "qr": qr,
	        "printed": printed, "detail": detail, "ids": ids}


def uses_u1(property: str) -> bool:
	"""Whether the hotel issues the daily in spec 05 (U1). A hotel issues one
	version a day, never both (spec 05.1, 18)."""
	from kamra.settings import get_setting
	return str(get_setting(property, "daily_version") or "04").strip() == "05"


def fname(doc, ext: str) -> str:
	from kamra import hotel_daily as hd
	hotel = hd._values(doc).get("ID.HOTEL", (None,))[0] or doc.property
	return f"WAFY05_U1_{hotel}_{doc.business_date}_r{int(doc.revision) - 1}.{ext}"
