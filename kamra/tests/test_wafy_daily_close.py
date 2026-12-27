"""KAMRA's daily close for WAFY (contract 0.4), checked against WAFY's own
JSON Schema (a copy in fixtures/wafy_contract_0_4, see SOURCE.md): amounts in
piasters, prices from the night snapshots, HU apart from STAY, and a night
priced before the policy sent as UNMAPPED with an exception, never as CIV.
Synthetic data only."""

from __future__ import annotations

import json
import os

from kamra.folio import post_room_night
from kamra.tests.audit_fixtures import make_reservation, make_room
from kamra.tests.test_entitlement_booking import CI, CO, EntitlementFixtures
from kamra.wafy_daily_close import daily_close

SCHEMA = os.path.join(os.path.dirname(__file__), "fixtures", "wafy_contract_0_4",
                      "daily_close.schema.json")


def _check(value, schema, path="$"):
	"""The schema's types, required fields and allowed values (enough of JSON
	Schema for this contract, without a library the site may not have)."""
	types = schema.get("type")
	if types:
		types = types if isinstance(types, list) else [types]
		py = {"object": dict, "array": list, "string": str, "integer": int,
		      "null": type(None), "boolean": bool, "number": (int, float)}
		ok = any(isinstance(value, py[t]) and not (t == "integer" and isinstance(value, bool))
		         for t in types)
		assert ok, f"{path}: {value!r} is not {types}"
	if "enum" in schema:
		assert value in schema["enum"], f"{path}: {value!r} not in {schema['enum']}"
	if isinstance(value, dict):
		for k in schema.get("required", []):
			assert k in value, f"{path}: missing {k}"
		for k, sub in (schema.get("properties") or {}).items():
			if k in value:
				_check(value[k], sub, f"{path}.{k}")
	if isinstance(value, list) and isinstance(schema.get("items"), dict):
		for i, item in enumerate(value):
			_check(item, schema["items"], f"{path}[{i}]")


class WafyDailyCloseTestCase(EntitlementFixtures):
	def test_close_matches_the_contract_and_keeps_categories_apart(self):
		self.po_and_rpo()
		rooms = [make_room(self.prop, self.rt, str(n)) for n in (301, 302, 303)]
		rpo = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       meal_plan=self.meal, auto_price=1, status="Checked In",
		                       room=rooms[0])
		make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["PO"],
		                 meal_plan=self.meal, auto_price=1, status="Checked In",
		                 room=rooms[1], market_segment="House Use")
		make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["OLD"],
		                 auto_price=1, status="Checked In", room=rooms[2])
		post_room_night(rpo, CI)

		payload = daily_close(self.prop, CI)
		with open(SCHEMA) as f:
			_check(payload, json.load(f))

		lines = {(ln["category"], ln["kind"]): ln for ln in payload["stay_lines"]}
		rpo_line = lines[("RPO", "STAY")]
		self.assertEqual((rpo_line["reference_price"], rpo_line["agreed_price"],
		                  rpo_line["meal_reference"], rpo_line["meal_discount"]),
		                 (100000, 80000, 20000, 0))
		self.assertGreaterEqual(rpo_line["posted_amount"], 100000)  # 800 room + 200 breakfast, and tax
		self.assertIn(("PO", "HU"), lines)
		self.assertIn(("UNMAPPED", "STAY"), lines)
		self.assertNotIn(("CIV", "STAY"), lines)
		exc = {e["code"]: e["count"] for e in payload["exceptions"]}
		self.assertEqual(exc["UNMAPPED_CATEGORY"], 1)
		self.assertEqual(exc["BENEFIT_WITHOUT_APPROVAL"], 1)
		self.assertEqual(payload["room_status"][0]["capacity"], 3)
		self.assertEqual(payload["revenue"]["room_discounts"], 20000)

	def test_close_sends_the_package_meal_discount(self):
		self.po_and_rpo(discount_package_meals=1, decision_ref="QR-20/2027")
		room = make_room(self.prop, self.rt, "311")
		make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                 meal_plan=self.meal, auto_price=1, status="Checked In", room=room)
		payload = daily_close(self.prop, CI)
		line = next(ln for ln in payload["stay_lines"] if ln["category"] == "RPO")
		self.assertEqual((line["meal_reference"], line["meal_discount"]), (20000, 4000))
		self.assertEqual(payload["revenue"]["package_meal_discounts"], 4000)
