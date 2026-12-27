"""Checks KAMRA runs on a message from WAFY (contract 0.4) before anything
is read, beyond the JSON Schema: the contract version and the amount unit,
and the catalog rules the schema cannot hold (three different people per
version, the RPO-only options and their decision number, derived plans
without prices, DU as a usage only). No Frappe: the same checks run in the
tests and at import.

Order on receipt (contract 0.4): signature, hash, schema, duplicate, codes,
number rules. The signature and hash are checked by the caller with the
registered key; this module covers the envelope fields and the catalog."""

from __future__ import annotations

SUPPORTED_CONTRACTS = ("0.4",)
AMOUNT_UNIT = "minor"
MEAL_PLANS = ("RO", "BB", "HB", "FB")


class ExchangeRejected(Exception):
	def __init__(self, code: str, message: str):
		super().__init__(f"{code}: {message}")
		self.code = code


def check_envelope(msg: dict) -> None:
	"""E10 for a contract version KAMRA does not read or a missing or other
	amount unit: amounts of another version are never read in the wrong
	unit (before 0.3 they were in pounds)."""
	version = msg.get("contract_version")
	if version not in SUPPORTED_CONTRACTS:
		raise ExchangeRejected("E10", f"contract version {version!r} is not supported "
		                              f"(supported: {', '.join(SUPPORTED_CONTRACTS)})")
	if msg.get("amount_unit") != AMOUNT_UNIT:
		raise ExchangeRejected("E10", f"amount unit {msg.get('amount_unit')!r}: only "
		                              f"{AMOUNT_UNIT!r} (piasters) is read")
	if msg.get("schema") != "wafy.exchange":
		raise ExchangeRejected("E04", "not a wafy.exchange message")


def check_catalog(payload: dict) -> None:
	"""The catalog rules beyond the schema. Raises on the first problem."""
	categories = {c["code"]: c for c in payload.get("categories") or []}
	plans = {}
	for v in payload.get("versions") or []:
		# plan codes repeat across hotels (PO-BB in each): a plan is its hotel's
		plans.setdefault((v.get("property_code"), v["plan"]), {})[v["version"]] = v
	for v in payload.get("versions") or []:
		where = f"{v.get('plan')} v{v.get('version')}"
		a = v.get("approval") or {}
		people = [a.get("prepared_by"), a.get("reviewed_by"), a.get("approved_by")]
		if not all(people):
			raise ExchangeRejected("E08", f"{where}: approval is missing a person")
		if len(set(people)) != 3:
			raise ExchangeRejected("E08", f"{where}: prepared, reviewed and approved by "
			                              "three different people is required")
		stamps = [a.get("prepared_at"), a.get("reviewed_at"), a.get("approved_at")]
		if not all(stamps) or not (stamps[0] <= stamps[1] <= stamps[2]):
			raise ExchangeRejected("E08", f"{where}: approval steps are out of order")
		if v.get("meal_plan") not in MEAL_PLANS:
			raise ExchangeRejected("E11", f"{where}: meal plan {v.get('meal_plan')!r} "
			                              "(DU is a usage, not a meal plan)")
		cat = categories.get(v.get("category"))
		if cat is None:
			raise ExchangeRejected("E06", f"{where}: unknown category {v.get('category')!r}")
		if not cat.get("active"):
			raise ExchangeRejected("E06", f"{where}: category {cat['code']} is disabled")
		for flag in ("discount_package_meals", "discount_extras"):
			if v.get(flag) is True:
				if v.get("category") != "RPO":
					raise ExchangeRejected("E11", f"{where}: {flag} is for RPO only")
				if len((v.get("decision_ref") or "").strip()) < 3:
					raise ExchangeRejected("E11", f"{where}: {flag} needs the decision number")
		if v.get("discount_package_meals") is True and v.get("meal_plan") == "RO":
			raise ExchangeRejected("E11", f"{where}: room only has no package meals")
		if v.get("kind") == "derived":
			parent = v.get("parent") or {}
			if v.get("amounts") or v.get("meals") or v.get("extras"):
				raise ExchangeRejected("E11", f"{where}: a derived plan carries no prices")
			base = plans.get((v.get("property_code"), parent.get("plan")), {}).get(parent.get("version"))
			if base is None:
				raise ExchangeRejected("E06", f"{where}: parent {parent} is not in the catalog")
			if base.get("property_code") != v.get("property_code"):
				raise ExchangeRejected("E11", f"{where}: derives from another hotel's plan")
			if (base.get("meal_plan"), base.get("usage")) != (v.get("meal_plan"), v.get("usage")):
				raise ExchangeRejected("E11", f"{where}: parent is for another meal plan or usage")
			if cat.get("rule_parent") and base.get("category") != cat["rule_parent"]:
				raise ExchangeRejected("E11", f"{where}: {v['category']} derives from "
				                              f"{cat['rule_parent']}, not {base.get('category')}")
		if v.get("kind") == "contract" and not v.get("account"):
			raise ExchangeRejected("E11", f"{where}: a contract plan without its party")
