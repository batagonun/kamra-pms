"""The organisation's pricing policy (WAFY-KAMRA contract 0.4, section 3),
in whole piasters (the currency's minor unit), with no Frappe in it: the
same function prices a night in KAMRA and is checked against WAFY's numbers.

Rules it holds:

- PO is a base tariff per hotel and meal plan. GAF is derived from PO at 0%,
  RPO at a 20% discount. CIV is an independent tariff. GRP, TA, SPT and TRN
  are contract tariffs, sold only with their party, inside the contract's
  dates, and never take the RPO discount.
- A derived plan is linked to one version of its base plan, of the same
  hotel and meal plan. No base price, no derived price: nothing is priced
  from a substitute. A loop of derivations is refused.
- The RPO discount takes the accommodation component. `discount_package_meals`
  (ACC_PKG) adds the meals in the package (BB, HB, FB; no effect on RO).
  `discount_extras` adds the extra bed and the child's stay. An infant's stay
  is never discounted. Nothing outside the package is ever touched here.
- Every component is rounded once per night, half a piaster away from zero.
- Four price layers stay apart: reference (the tariff), agreed, approved
  (None while it needs approval) and posted.

Amounts are int piasters; percentages are int basis points (2000 = 20%).
"""

from __future__ import annotations

from dataclasses import dataclass, field

BP = 10_000  # basis points in 100%

ENTITLEMENT = ("PO", "GAF", "RPO", "CIV")
CONTRACT = ("GRP", "TA", "SPT", "TRN")
MEAL_PLANS = ("RO", "BB", "HB", "FB")
USAGES = ("STAY", "DU")


# why a night is refused, and the contract 0.4 rejection code a message
# carrying it would get (None: KAMRA refuses it before anything is sent;
# proposed to the contract in the notes on 0.4)
REASONS = {
	"NOT_APPROVED": "E06",  # a plan version that is not approved or not known
	"UNKNOWN_CODE": "E06",
	"CONTRACT_PARTY": "E11",  # a contract plan without its party
	"CONTRACT_DATES": "E11",  # the party's contract does not cover the night
	"CONTRACT_DISCOUNT": "E11",
	"NO_BASE_PRICE": None,  # no PO price: no GAF / RPO price, no substitute
	"BASE_MISMATCH": "E06",  # another hotel's, meal plan's or usage's base
	"LOOP": "E06",
	"BAD_DISCOUNT": "E06",
}


class PricingRefused(Exception):
	"""A night that cannot be priced under the policy. `reason` is one of
	REASONS; `contract_code` the contract's rejection code for it, if any."""

	def __init__(self, reason: str, message: str):
		super().__init__(message)
		self.reason = reason
		self.contract_code = REASONS.get(reason)


def round_half_away(numerator: int, denominator: int) -> int:
	"""numerator / denominator to a whole piaster, half away from zero, in
	integers only (no float, no Decimal context to set)."""
	if denominator <= 0:
		raise ValueError("denominator must be positive")
	sign = -1 if numerator < 0 else 1
	q, r = divmod(abs(numerator), denominator)
	if 2 * r >= denominator:
		q += 1
	return sign * q


def less(amount: int, discount_bp: int) -> int:
	"""amount with discount_bp taken off, rounded once."""
	return round_half_away(amount * (BP - discount_bp), BP)


@dataclass(frozen=True)
class Tariff:
	"""What a base, independent or contract tariff charges for one night of
	one room type, occupancy and meal plan, before tax and service.
	`meals` holds each meal component of the package for the party (e.g.
	{"breakfast": 30000} for two breakfasts at 150.00)."""

	accommodation: int
	meals: dict = field(default_factory=dict)
	extra_bed: int = 0
	child: int = 0
	infant: int = 0


@dataclass(frozen=True)
class PlanVersion:
	"""One approved version of a rate plan, as the policy reads it."""

	name: str
	category: str
	property: str
	meal_plan: str
	usage: str = "STAY"
	base_version: str | None = None  # a derived plan's parent version
	discount_bp: int = 0  # GAF 0, RPO 2000
	discount_package_meals: bool = False  # ACC_PKG when True
	discount_extras: bool = False
	contract_party: str | None = None
	contract_from: str | None = None  # ISO dates, inclusive
	contract_to: str | None = None
	status: str = "Approved"
	# a contract category (from the category list); None: by the code (CONTRACT)
	contract: bool | None = None


@dataclass(frozen=True)
class NightPrice:
	reference: Tariff  # the tariff the plan derives from or is
	agreed: Tariff  # after the plan's own discount
	discount: dict  # component -> piasters taken off
	version: str
	base_version: str | None
	scope: str  # ACC or ACC_PKG
	discount_extras: bool

	@property
	def reference_total(self) -> int:
		return _total(self.reference)

	@property
	def agreed_total(self) -> int:
		return _total(self.agreed)


def _total(t: Tariff) -> int:
	return t.accommodation + sum(t.meals.values()) + t.extra_bed + t.child + t.infant


def _chain(version: PlanVersion, versions: dict) -> list[PlanVersion]:
	"""The version and its parents up to a plan with its own prices."""
	seen, out, v = set(), [], version
	while v is not None:
		if v.name in seen:
			raise PricingRefused("LOOP", f"rate plan {version.name} derives from itself")
		seen.add(v.name)
		out.append(v)
		if not v.base_version:
			break
		parent = versions.get(v.base_version)
		if parent is None:
			raise PricingRefused("BASE_MISMATCH", f"{v.name}: base version {v.base_version} not found")
		if parent.property != v.property:
			raise PricingRefused("BASE_MISMATCH", f"{v.name}: base plan belongs to another hotel")
		if parent.meal_plan != v.meal_plan or parent.usage != v.usage:
			raise PricingRefused("BASE_MISMATCH", f"{v.name}: base plan is for another meal plan or usage")
		v = parent
	return out


def price_night(version: PlanVersion, versions: dict, tariff_of, night: str,
                party: str | None = None) -> NightPrice:
	"""Price one night under `version`.

	`versions`: name -> PlanVersion, for the parents. `tariff_of(version_name,
	night)` returns the Tariff a plan with its own prices holds for that
	night, or None when it has none. `party`: the company or agency booking a
	contract plan."""
	if version.status != "Approved":
		raise PricingRefused("NOT_APPROVED", f"{version.name} is not approved")
	if version.meal_plan not in MEAL_PLANS or version.usage not in USAGES:
		raise PricingRefused("UNKNOWN_CODE", f"{version.name}: unknown meal plan or usage")
	is_contract = version.contract if version.contract is not None else version.category in CONTRACT
	if is_contract:
		if not party or party != version.contract_party:
			raise PricingRefused("CONTRACT_PARTY", f"{version.name} is sold only to {version.contract_party}")
		if (version.contract_from and night < version.contract_from) or (
				version.contract_to and night > version.contract_to):
			raise PricingRefused("CONTRACT_DATES", f"{version.name}: the contract does not cover {night}")
		if version.base_version or version.discount_bp:
			raise PricingRefused("CONTRACT_DISCOUNT", f"{version.name}: a contract plan has its own prices")
	chain = _chain(version, versions)
	root = chain[-1]
	reference = tariff_of(root.name, night)
	if reference is None:
		raise PricingRefused("NO_BASE_PRICE", f"no {root.category} price on {night} ({root.name})")
	agreed, discount = reference, {}
	# a parent's discount first, then its child's (GAF and RPO derive straight
	# from PO, so in practice one step)
	for v in reversed(chain[:-1]):
		agreed, step = _derive(agreed, v)
		for k, amount in step.items():
			discount[k] = discount.get(k, 0) + amount
	scope = "ACC_PKG" if version.discount_package_meals and version.meal_plan != "RO" else "ACC"
	return NightPrice(reference=reference, agreed=agreed, discount=discount,
	                  version=version.name, base_version=version.base_version,
	                  scope=scope, discount_extras=bool(version.discount_extras))


def _derive(t: Tariff, v: PlanVersion) -> tuple[Tariff, dict]:
	bp = int(v.discount_bp or 0)
	if bp < 0 or bp >= BP:
		raise PricingRefused("BAD_DISCOUNT", f"{v.name}: discount out of range")
	if v.category in CONTRACT and bp:
		raise PricingRefused("CONTRACT_DISCOUNT", f"{v.name}: no RPO discount on a contract plan")
	off = {}

	def take(name, amount):
		new = less(amount, bp)
		if amount - new:
			off[name] = off.get(name, 0) + amount - new
		return new

	accommodation = take("accommodation", t.accommodation)
	if v.discount_package_meals and v.meal_plan != "RO":
		meals = {k: take(f"meal:{k}", a) for k, a in t.meals.items()}
	else:
		meals = dict(t.meals)
	if v.discount_extras:
		extra_bed, child = take("extra_bed", t.extra_bed), take("child", t.child)
	else:
		extra_bed, child = t.extra_bed, t.child
	# an infant's stay is never discounted
	return Tariff(accommodation, meals, extra_bed, child, t.infant), off


def price_layers(agreed: int, approved: int | None = None,
                 posted: int | None = None, reference: int | None = None) -> dict:
	"""The four layers of one line as the contract sends them: an approved
	price that still needs approval is None with status needs_approval."""
	status = "approved" if approved is not None else "needs_approval"
	return {"reference_price": reference, "agreed_price": agreed,
	        "approved_price": approved, "posted_amount": posted,
	        "price_status": status}
