"""The booking engine's side of the entitlement pricing (phase 3, step 3-3).

A rate plan is *governed* once any version of it has been approved (Rate
Plan Version). From then on every night sold on it must fall inside an
approved version for its meal plan and usage, and is priced by that
version (kamra.entitlement_pricing):

- a base version (PO, CIV, a contract) prices from its own plan's prices,
  as the engine always did;
- a derived version (GAF, RPO) prices from its parent's plan for the same
  night, and takes its discount off the accommodation, the package meals
  when the version says so (ACC_PKG), and the extra bed and child charges
  when the version says so. Never off an infant.

A plan with no approved version is not governed and prices exactly as
before, so bookings and plans that predate the policy are untouched.

Each night keeps a snapshot of how it was priced (category, version, scope,
reference / agreed / approved price and the discount, in piasters), which
apply_quote writes on the night-rate rows."""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _

from kamra.entitlement_pricing import (
	PlanVersion,
	PricingRefused,
	Tariff,
	price_night,
)

# KAMRA's meal plan codes and the contract's (0.4)
MEAL_CODES = {None: "RO", "": "RO", "EP": "RO", "CP": "BB", "MAP": "HB", "AP": "FB"}

_FIELDS = ["name", "property", "rate_plan", "category", "meal_plan_code", "usage",
           "status", "valid_from", "valid_to", "base_version", "discount_bp",
           "discount_package_meals", "discount_extras", "contract_party",
           "contract_from", "contract_to", "version_no", "decision_ref",
           "price_source", "price_book_hash"]


def minor(amount) -> int:
	"""Pounds to piasters, half away from zero."""
	d = Decimal(str(amount)) * 100
	sign = -1 if d < 0 else 1
	return sign * int(abs(d).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def governed(rate_plan: str | None) -> bool:
	return bool(rate_plan) and bool(frappe.db.exists(
		"Rate Plan Version",
		{"rate_plan": rate_plan, "status": ("in", ["Approved", "Retired"])}))


def meal_code(meal_plan: str | None) -> str:
	code = frappe.db.get_value("Meal Plan", meal_plan, "code") if meal_plan else None
	return MEAL_CODES.get(code, "RO")


def _as_version(row) -> PlanVersion:
	return PlanVersion(
		name=row.name, category=row.category, property=row.property,
		meal_plan=row.meal_plan_code, usage=row.usage,
		base_version=row.base_version or None, discount_bp=int(row.discount_bp or 0),
		discount_package_meals=bool(row.discount_package_meals),
		discount_extras=bool(row.discount_extras),
		contract_party=row.contract_party or None,
		contract_from=str(row.contract_from) if row.contract_from else None,
		contract_to=str(row.contract_to) if row.contract_to else None,
		status="Approved" if row.status in ("Approved",) else row.status,
		contract=frappe.db.get_value("Entitlement Category", row.category, "kind") == "Contract")


def _covering(rate_plan: str, meal: str, usage: str, night: str, party: str | None = None):
	"""The approved version for the night: the party's own contract first,
	then a version for no party (the scope approve() keeps from overlapping)."""
	rows = frappe.get_all(
		"Rate Plan Version",
		filters={"rate_plan": rate_plan, "meal_plan_code": meal, "usage": usage,
		         "status": "Approved", "valid_from": ("<=", night)},
		or_filters=[["valid_to", "is", "not set"], ["valid_to", ">=", night]],
		fields=_FIELDS, order_by="version_no desc")
	for want in ([party] if party else []) + [None]:
		for r in rows:
			if (r.contract_party or None) == want:
				return r
	return rows[0] if rows else None  # another party's contract: price_night refuses it


class Plan:
	"""The approved versions a stay on `rate_plan` sells under, night by night."""

	def __init__(self, property: str, rate_plan: str, meal_plan: str | None,
	             day_use: bool, party: str | None):
		self.property, self.rate_plan, self.party = property, rate_plan, party
		self.meal = meal_code(meal_plan)
		if not meal_plan:
			# a quote with no meal plan named (the channel push, a room-only
			# price check) reads the plan's one meal plan when it has only one
			codes = set(frappe.get_all("Rate Plan Version", pluck="meal_plan_code", filters={
				"rate_plan": rate_plan, "status": "Approved"}))
			if len(codes) == 1:
				self.meal = codes.pop()
		self.usage = "DU" if day_use else "STAY"
		self.nights: dict[str, object] = {}
		self.parents: dict[str, object] = {}
		self.books: dict[str, object] = {}
		from kamra.settings import get_setting
		# promotions (busy-house premium, long stay, early bird, vouchers) on
		# a policy plan: off unless the hotel's settings allow them
		# promotions on the categories' own plans are off unless switched on
		# with the number of the decision that approved them
		self.promotions = bool(get_setting(property, "promotions_on_policy_plans")) and len(
			(get_setting(property, "promotions_decision_ref") or "").strip()) >= 3

	def version(self, night: str):
		"""The approved version for the night, or a refusal."""
		if night not in self.nights:
			row = _covering(self.rate_plan, self.meal, self.usage, night, self.party)
			if row is None:
				frappe.throw(
					_("Rate plan {0} has no approved version for {1} ({2}, {3}). "
					  "A night on a governed plan is sold only under an approved version.")
					.format(self.rate_plan, night, self.meal, self.usage),
					title=_("No approved price"))
			if row.property != self.property:
				frappe.throw(_("Version {0} belongs to another hotel.").format(row.name))
			from kamra.entitlement_categories import available
			ok, why = available(row.category, self.property)
			if not ok:
				frappe.throw(why, title=_("Category not sold here"))
			self.nights[night] = row
			base = row.base_version
			while base and base not in self.parents:
				parent = frappe.db.get_value("Rate Plan Version", base, _FIELDS, as_dict=True)
				self.parents[base] = parent
				base = parent.base_version if parent else None
			# no derived price without an approved base price for the same night
			p = row
			while p and p.base_version:
				p = self.parents.get(p.base_version)
				if not p or p.status != "Approved" or str(p.valid_from) > night or (
						p.valid_to and str(p.valid_to) < night):
					frappe.throw(_("Version {0} has no approved base price for {1}.")
					             .format(row.name, night), title=_("No approved price"))
		return self.nights[night]

	def root(self, night: str):
		"""The version whose own prices the night is priced from."""
		row = self.version(night)
		while row.base_version:
			row = self.parents[row.base_version]
		return row

	def book(self, night: str):
		"""The price book the night sells from: its root version's, frozen
		when that version was sent for review (kamra.price_book)."""
		from kamra.price_book import Book
		row = self.root(night)
		if row.name not in self.books:
			text = frappe.db.get_value("Rate Plan Version", row.name, "price_book")
			self.books[row.name] = Book(row.name, text, row.price_book_hash)
		return self.books[row.name]

	def room(self, night: str, room_type: str, adults: int, children: int,
	         small_ok: bool = True) -> tuple[int, int, int]:
		"""The party's room price for the night in the version's book, as
		(accommodation, extra adults, children) in piasters, as shown."""
		return self.book(night).room(night, room_type, adults, children, small_ok)

	def meal_prices(self, night: str) -> dict:
		"""The package meals' prices per adult and child in the book."""
		return self.book(night).meals()

	def price(self, night: str, accommodation: int, extra_bed: int, child: int,
	          meals: int, agreed_room: int | None = None, promotion: bool = False) -> dict:
		"""The night under its version (piasters). The layers, from the root's
		price down to what is agreed (phase 3 review, section 4):

		base       the root version's price for the party (PO for GAF and RPO)
		policy     the category's own discount, as approved (RPO 20%)
		reference  what the category is due: base less policy. Selling at it
		           is no deviation, whatever the category's discount
		agreed     the price the stay is sold at: the reference, or a price a
		           person set (agreed_room for the room part), or a promotion
		exception  reference less agreed: a deviation, which needs an approved
		           exception (kamra.price_policy) unless it is a promotion the
		           hotel's settings allow
		approved   the agreed price once nothing about it waits on approval

		`agreed_room` is the room part (accommodation, extra adults, children)
		as shown; the meals stay the version's."""
		row = self.version(night)
		versions = {k: _as_version(v) for k, v in self.parents.items() if v}
		versions[row.name] = _as_version(row)
		tariff = Tariff(accommodation=accommodation, meals={"PKG": meals} if meals else {},
		                extra_bed=extra_bed, child=child)
		try:
			p = price_night(versions[row.name], versions, lambda _v, _n: tariff, night,
			                party=self.party)
		except PricingRefused as e:
			frappe.throw(_("Version {0}: {1}").format(row.name, str(e)),
			             title=_("Price refused ({0})").format(e.contract_code or e.reason))
		base = _sum(p.reference)
		due = _sum(p.agreed)
		due_room = p.agreed.accommodation + p.agreed.extra_bed + p.agreed.child
		meals_due = sum(p.agreed.meals.values())
		room = due_room if agreed_room is None else int(agreed_room)
		agreed = room + meals_due + p.agreed.infant
		if agreed == due:
			status = "reference"
		elif promotion:
			status = "within_limit"
		else:
			status = "needs_approval"
		snap = {
			"entitlement_category": row.category,
			"rate_plan_version": row.name,
			"price_scope": p.scope,
			"base_minor": base,
			"policy_discount_minor": base - due,
			"reference_minor": due,
			"agreed_minor": agreed,
			"approved_minor": agreed if status != "needs_approval" else 0,
			"exception_discount_minor": due - agreed,
			"discount_minor": base - agreed,
			"price_status": status,
			"components": json.dumps({
				"basis": "shown",
				"base": _parts(p.reference), "reference": _parts(p.agreed),
				"policy_discount": p.discount, "agreed_room": room,
				"decision_ref": row.decision_ref or None,
				"base_version": p.base_version, "discount_extras": p.discount_extras,
				"book": self.book(night).version, "price_source": row.price_source or "Local"},
				sort_keys=True),
		}
		return {"room": room, "meals": meals_due, "snapshot": snap}


def to_net(snap: dict, factor) -> dict:
	"""The snapshot's room layers before tax: a property that shows its
	prices with tax inside keeps the layers on the same basis as the meals
	and the folio (contract 0.4: amounts before service and tax). `factor`
	is the night's net room rate over its shown rate."""
	from decimal import Decimal
	f = Decimal(str(factor))
	if f == 1:
		return snap
	parts = json.loads(snap["components"])
	meals = parts["reference"]["meals"]
	out = dict(snap)

	def net(total_with_meals, meal_part):
		room = total_with_meals - meal_part
		return minor(Decimal(room) * f / 100) + meal_part

	base_meals = parts["base"]["meals"]
	out["base_minor"] = net(snap["base_minor"], base_meals)
	out["reference_minor"] = net(snap["reference_minor"], meals)
	out["agreed_minor"] = net(snap["agreed_minor"], meals)
	out["approved_minor"] = out["agreed_minor"] if snap["price_status"] != "needs_approval" else 0
	out["policy_discount_minor"] = out["base_minor"] - out["reference_minor"]
	out["exception_discount_minor"] = out["reference_minor"] - out["agreed_minor"]
	out["discount_minor"] = out["base_minor"] - out["agreed_minor"]
	parts["basis"] = "net"
	parts["net_factor"] = str(f)
	out["components"] = json.dumps(parts, sort_keys=True)
	return out


def _sum(t: Tariff) -> int:
	return t.accommodation + sum(t.meals.values()) + t.extra_bed + t.child + t.infant


def _parts(t: Tariff) -> dict:
	return {"accommodation": t.accommodation, "meals": sum(t.meals.values()),
	        "extra_bed": t.extra_bed, "child": t.child, "infant": t.infant}


def plan_for(property: str, rate_plan: str | None, meal_plan: str | None,
             day_use: bool, party: str | None, booked_on=None) -> Plan | None:
	"""None for a plan that is not governed: it prices as before. A stay booked
	before the plan's first approval also prices as before, so a booking made
	under the old prices can still be changed (its kept nights keep their
	price either way)."""
	if not governed(rate_plan):
		return None
	if booked_on:
		first = frappe.db.sql(
			"""SELECT MIN(approved_on) FROM `tabRate Plan Version`
			WHERE rate_plan = %s AND status IN ('Approved', 'Retired')""", rate_plan)[0][0]
		if first and str(booked_on) < str(first)[:10]:
			return None
	modifier = frappe.db.get_value("Rate Plan", rate_plan,
	                               ["modifier_type", "modifier_value"], as_dict=True) or {}
	if modifier.get("modifier_value") or modifier.get("modifier_type") not in (None, "", "Percent"):
		frappe.throw(_("Rate plan {0} is governed by approved versions, so it cannot "
		               "also carry its own modifier. Its discount is in its version.")
		             .format(rate_plan), title=_("Two discounts on one plan"))
	return Plan(property, rate_plan, meal_plan, day_use, party)


def split_rate(season, rt, adults: int, children: int, date, rate: Decimal,
               small_ok: bool = True) -> tuple[int, int, int]:
	"""The night's room price (as shown, before the engine backs tax out) as
	(accommodation, extra bed, child) in piasters: the card's own split for
	this party, scaled to the price the engine reached (demand, long stay,
	early bird), the last piaster on the accommodation."""
	from kamra.pricing import seasoned_rate
	base_adults = min(int(adults or 1), int(rt.get("base_occupancy") or 2))
	full = seasoned_rate(season, rt, adults, children, date, allow_small_group=small_ok)
	no_child = seasoned_rate(season, rt, adults, 0, date, allow_small_group=small_ok)
	room = seasoned_rate(season, rt, base_adults, 0, date, allow_small_group=small_ok)
	total = minor(rate)
	if not full or full <= 0:
		return total, 0, 0
	child = max(0, minor(rate * (full - no_child) / full))
	bed = max(0, minor(rate * (no_child - room) / full))
	return total - child - bed, bed, child
