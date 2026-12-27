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


def _when(text):
	from datetime import datetime, timezone
	t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
	return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def check_approval(a, where: str) -> None:
	"""E12, as WAFY's own check (Studio/Contract.cs checkCatalog): the four
	people and their times are all there; preparing, reviewing and approving
	are three different users (case ignored); and the times run prepared,
	reviewed, approved, published."""
	who = ("prepared_by", "reviewed_by", "approved_by", "published_by")
	when = ("prepared_at", "reviewed_at", "approved_at", "published_at")
	if not isinstance(a, dict) or any(not str(a.get(k) or "").strip() for k in who + when):
		raise ExchangeRejected("E12", f"{where}: approval is missing a person or a time "
		                              "(prepared, reviewed, approved and published)")
	people = [str(a[k]).strip().lower() for k in who[:3]]
	if len(set(people)) != 3:
		raise ExchangeRejected("E12", f"{where}: prepared, reviewed and approved by three "
		                              "different people is required")
	try:
		times = [_when(a[k]) for k in when]
	except (TypeError, ValueError):
		raise ExchangeRejected("E12", f"{where}: an approval time is not a date and time") from None
	if any(times[i] < times[i - 1] for i in range(1, 4)):
		raise ExchangeRejected("E12", f"{where}: the steps run prepared, reviewed, approved, "
		                              "then published")


def _registry():
	"""The contract's schemas by their $id, read from the copy kept with the
	app, so a $ref between them never reaches the network."""
	import json
	import os

	from referencing import Registry, Resource
	here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "integration_contract_0_4")
	resources = []
	for name in sorted(os.listdir(here)):
		if name.endswith(".schema.json"):
			with open(os.path.join(here, name), encoding="utf-8") as f:
				doc = json.load(f)
			resources.append((doc["$id"], Resource.from_contents(doc)))
	return Registry().with_resources(resources)


def validate_schema(instance, schema: dict) -> None:
	"""The whole JSON Schema (draft 2020-12), not only the required fields and
	types: minimums, lengths, patterns, enums and the if / then rules. E04."""
	try:
		from jsonschema import Draft202012Validator, FormatChecker
	except ImportError:  # fail closed: nothing is read unchecked
		raise ExchangeRejected("E04", "the JSON Schema library is not installed") from None
	validator = Draft202012Validator(schema, format_checker=FormatChecker(), registry=_registry())
	errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.absolute_path))
	if errors:
		e = errors[0]
		path = "/".join(str(p) for p in e.absolute_path) or "(root)"
		raise ExchangeRejected("E04", f"{path}: {e.message}" + (
			f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""))


def check_catalog(payload: dict) -> None:
	"""The catalog rules beyond the schema. Raises on the first problem."""
	categories = {c["code"]: c for c in payload.get("categories") or []}
	plans = {}
	for v in payload.get("versions") or []:
		# plan codes repeat across hotels (PO-BB in each): a plan is its hotel's
		plans.setdefault((v.get("property_code"), v["plan"]), {})[v["version"]] = v
	for v in payload.get("versions") or []:
		where = f"{v.get('plan')} v{v.get('version')}"
		if v.get("status") not in ("published", "active"):
			raise ExchangeRejected("E12", f"{where}: status {v.get('status')!r}: only a published "
			                              "version is received")
		check_approval(v.get("approval"), where)
		if v.get("meal_plan") not in MEAL_PLANS:
			raise ExchangeRejected("E11", f"{where}: meal plan {v.get('meal_plan')!r} "
			                              "(DU is a usage, not a meal plan)")
		cat = categories.get(v.get("category"))
		if cat is None:
			raise ExchangeRejected("E06", f"{where}: unknown category {v.get('category')!r}")
		if not cat.get("active"):
			raise ExchangeRejected("E06", f"{where}: category {cat['code']} is disabled")
		if v.get("usage") not in ("STAY", "DU"):
			raise ExchangeRejected("E11", f"{where}: usage is STAY or DU")
		for flag in ("discount_package_meals", "discount_extras"):
			if v.get(flag) is True:
				# the catalogue's own category says whether a discount exists
				# to extend: a derived category with one (no code list here)
				if cat.get("rule_kind") != "derived" or not int(cat.get("rule_bp") or 0):
					raise ExchangeRejected("E11", f"{where}: {flag} is for a derived category "
					                              "with a discount")
				if len((v.get("decision_ref") or "").strip()) < 3:
					raise ExchangeRejected("E11", f"{where}: {flag} needs the decision number")
		if v.get("discount_package_meals") is True and v.get("meal_plan") not in ("BB", "HB", "FB"):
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
