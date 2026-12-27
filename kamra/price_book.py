"""The prices an approved version sells at, frozen with it (phase 3 review,
section 2).

A version with its own prices (PO, CIV, a contract) carries a price book:
for every night it covers, every room type of the hotel and every party the
room takes, the room price split into accommodation, extra adults and
children, and the package meals per adult and child. The book is made when
the version is sent for review, so the reviewer and the approver approve
these figures, and its SHA-256 goes into the version's own hash. A season,
calendar price, room-type price or meal price changed afterwards does not
reach a night sold under the version: the next version carries it, through
the same three people.

A derived version (GAF, RPO) has no book of its own. It prices from its
base version's book and its approved discount; its hash holds the base's.

A book is made either from the hotel's own price setup (build) or from a
version WAFY published (from_catalog), so both price the same way.

Amounts are whole piasters, as the guest is shown them before the engine
backs any tax out (kamra.pricing.room_net_rate), the way the engine always
read the rate card. Each room type and party keeps runs of consecutive
nights at one price: [first night, last night, accommodation, extra adults,
children]."""

from __future__ import annotations

import hashlib
import json
from datetime import date as _date

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, getdate

BOOK_FORMAT = 1
# an open-ended version freezes this many nights; it is extended by a new one
OPEN_ENDED_NIGHTS = 400


def canonical(book: dict) -> str:
	return json.dumps(book, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def book_hash(text: str) -> str:
	return hashlib.sha256(text.encode()).hexdigest()


def window(valid_from, valid_to) -> tuple[_date, _date]:
	start = getdate(valid_from)
	end = getdate(valid_to) if valid_to else getdate(add_days(start, OPEN_ENDED_NIGHTS - 1))
	return start, end


def parties(rt) -> list[tuple[int, int]]:
	"""Every (adults, billable children) the room type takes."""
	max_a = max(int(rt.get("adults_capacity") or 0), int(rt.get("base_occupancy") or 0), 1)
	max_c = int(rt.get("children_capacity") or 0)
	total = int(rt.get("max_total_occupants") or 0)
	return [(a, c) for a in range(1, max_a + 1) for c in range(0, max_c + 1)
	        if not total or a + c <= total]


def _key(adults: int, children: int, small_ok: bool = True) -> str:
	return f"{adults}-{children}" + ("" if small_ok else "-x")


class _Runs:
	def __init__(self):
		self.runs: dict[str, list] = {}

	def add(self, key: str, night: str, parts: tuple[int, int, int]):
		runs = self.runs.setdefault(key, [])
		if runs and tuple(runs[-1][2:]) == parts and runs[-1][1] == str(add_days(night, -1)):
			runs[-1][1] = night
		else:
			runs.append([night, night, *parts])


def build(doc) -> dict | None:
	"""The book of a version with its own prices, from the hotel's price
	setup as it stands: what the version is sent for review with."""
	if doc.get("base_version"):
		return None
	from kamra.entitlement_engine import minor, split_rate
	from kamra.pricing import (
		_dec,
		active_season,
		own_price_plan,
		price_cache,
		seasoned_rate,
	)
	start, end = window(doc.valid_from, doc.valid_to)
	plan = own_price_plan(doc.rate_plan)

	@price_cache
	def _rooms():
		out = {}
		for name in frappe.get_all("Room Type", filters={"property": doc.property, "disabled": 0},
		                           pluck="name", order_by="name"):
			rt = frappe.get_doc("Room Type", name)
			runs = _Runs()
			small = bool(rt.get("small_group_price_per_adult"))
			for i in range(date_diff(end, start) + 1):
				night = str(add_days(start, i))
				season = active_season(doc.property, night, name, plan)
				for a, c in parties(rt):
					for small_ok in ((True, False) if small else (True,)):
						full = seasoned_rate(season, rt, a, c, night, allow_small_group=small_ok)
						if full is None:
							continue
						parts = split_rate(season, rt, a, c, night, _dec(full), small_ok)
						if not small_ok and parts == _parts_of(runs, _key(a, c), night):
							continue  # the same as with the small-group rate: no second entry
						runs.add(_key(a, c, small_ok), night, parts)
			out[rt.get("room_type_code") or name] = {"room_type": name, "runs": runs.runs}
		return out

	meals = {}
	code = _kamra_meal_code(doc.meal_plan_code)
	if code:
		mp = frappe.get_all("Meal Plan", filters={"property": doc.property, "code": code, "disabled": 0},
		                    fields=["name", "price_per_adult", "price_per_child", "is_default"],
		                    order_by="is_default desc, name")
		if mp:
			meals = {"adult": minor(mp[0].price_per_adult or 0), "child": minor(mp[0].price_per_child or 0),
			         "meal_plan": mp[0].name}
	return {"format": BOOK_FORMAT, "source": "KAMRA", "rate_plan": doc.rate_plan,
	        "from": str(start), "to": str(end), "meals": meals, "rooms": _rooms()}


def _parts_of(runs: _Runs, key: str, night: str):
	r = runs.runs.get(key)
	if r and r[-1][1] == night:
		return tuple(r[-1][2:])
	return None


def _kamra_meal_code(contract_code: str | None) -> str | None:
	from kamra.entitlement_engine import MEAL_CODES
	for k, v in MEAL_CODES.items():
		if v == contract_code and k:
			return k if contract_code != "RO" else None
	return None


def from_catalog(entry: dict, catalog: dict, room_map: dict[str, str]) -> dict:
	"""The book of a base or contract version WAFY published (contract 0.4,
	rate_catalog), night by night as WAFY's engine reads it: of the seasons
	this version has prices for, the one covering the night (and its weekday,
	Sunday = 0) with the highest priority, else the version's base price;
	the accommodation for the party's adults (per person when the plan's
	basis is person), the child extra per child, and the package meals per
	adult and child. `room_map`: WAFY room code -> KAMRA room type."""
	start, end = window(entry["valid_from"], entry.get("valid_to"))
	seasons = {s["code"]: s for s in catalog.get("seasons") or []
	           if s.get("property_code") in (None, entry["property_code"])}
	amounts: dict = {}
	for a in entry.get("amounts") or []:
		amounts[(a["room_type"], a.get("season"), int(a["occupancy"]))] = int(a["accommodation_amount"])
	extras = {}
	for e in entry.get("extras") or []:
		extras[(e["kind"], e.get("room_type"))] = int(e["amount"])
	meals = {}
	for m in entry.get("meals") or []:
		if m["meal_plan"] == entry["meal_plan"]:
			meals[m["age_band"]] = int(m["amount"])
	person = entry.get("basis") == "person"
	rooms = {}
	for wafy_rt in sorted({k[0] for k in amounts}):
		kamra_rt = room_map.get(wafy_rt)
		if not kamra_rt:
			raise CatalogRefused("E11", _("Room type {0} has no KAMRA room type in the map.").format(wafy_rt))
		rt = frappe.get_doc("Room Type", kamra_rt)
		child_each = extras.get(("child", wafy_rt), extras.get(("child", None)))
		runs = _Runs()
		for i in range(date_diff(end, start) + 1):
			night = getdate(add_days(start, i))
			dow = str((night.weekday() + 1) % 7)
			covering = sorted(
				(s for code, s in seasons.items()
				 if any(k[0] == wafy_rt and k[1] == code for k in amounts)
				 and s["date_from"] <= str(night) <= s["date_to"]
				 and (not s.get("weekdays") or dow in s["weekdays"])),
				key=lambda s: -int(s["priority"]))
			if len(covering) > 1 and int(covering[0]["priority"]) == int(covering[1]["priority"]):
				raise CatalogRefused("E11", _("Two seasons with one priority on {0}: {1} and {2}.")
				                     .format(night, covering[0]["code"], covering[1]["code"]))
			season = covering[0]["code"] if covering else None
			for a, c in parties(rt):
				acc = amounts.get((wafy_rt, season, a))
				if acc is None:
					continue  # WAFY sells no such party: KAMRA refuses it too
				if c and child_each is None:
					continue
				acc = acc * a if person else acc
				runs.add(_key(a, c), str(night), (acc, 0, (child_each or 0) * c))
		rooms[rt.get("room_type_code") or kamra_rt] = {"room_type": kamra_rt, "runs": runs.runs}
	book_meals = {}
	if entry["meal_plan"] != "RO" and meals:
		book_meals = {"adult": meals.get("adult", 0), "child": meals.get("child", 0)}
	return {"format": BOOK_FORMAT, "source": "WAFY", "plan": entry["plan"],
	        "from": str(start), "to": str(end), "meals": book_meals, "rooms": rooms}


class CatalogRefused(Exception):
	def __init__(self, code: str, message: str):
		super().__init__(message)
		self.code = code


class Book:
	"""A loaded book: the party's price for a night."""

	def __init__(self, version: str, text: str | None, expected_hash: str | None):
		if not text:
			frappe.throw(_("Version {0} has no price book: prepare it again so its prices are "
			               "frozen with it.").format(version), title=_("No approved price"))
		if book_hash(text) != (expected_hash or ""):
			frappe.throw(_("The prices stored with version {0} do not match what was approved. "
			               "Nothing is sold on it until it is checked.").format(version),
			             title=_("Price book changed"))
		self.version = version
		self.data = json.loads(text)
		self._by_type = {v["room_type"]: v["runs"] for v in self.data.get("rooms", {}).values()}

	def room(self, night: str, room_type: str, adults: int, children: int,
	         small_ok: bool = True) -> tuple[int, int, int]:
		runs = self._by_type.get(room_type)
		if runs is None:
			frappe.throw(_("Version {0} has no price for room type {1}.").format(self.version, room_type),
			             title=_("No approved price"))
		for key in ((_key(adults, children, False), _key(adults, children)) if not small_ok
		            else (_key(adults, children),)):
			for r in runs.get(key) or []:
				if r[0] <= night <= r[1]:
					return int(r[2]), int(r[3]), int(r[4])
		frappe.throw(_("Version {0} has no price for {1} adults and {2} children in {3} on {4}.")
		             .format(self.version, adults, children, room_type, night),
		             title=_("No approved price"))

	def meals(self) -> dict:
		m = self.data.get("meals") or {}
		return {"price_per_adult": (m.get("adult") or 0) / 100, "price_per_child": (m.get("child") or 0) / 100}
