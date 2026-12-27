"""KAMRA's daily close for WAFY (contract 0.4), checked against WAFY's own
JSON Schema in full (the copy in kamra/integration_contract_0_4, see
SOURCE.md, with the jsonschema library): amounts in piasters, prices from
the night snapshots, HU apart from STAY, the reference as what the category
is due, a night priced before the policy counted and never sent with an
invented version, and an HU night without an approval number counted and
never sent as a benefit. Synthetic data only."""

from __future__ import annotations

from kamra.central_catalog import schema
from kamra.folio import post_room_night
from kamra.tests.audit_fixtures import make_reservation, make_room
from kamra.tests.test_entitlement_booking import CI, CO, EntitlementFixtures
from kamra.wafy_daily_close import daily_close
from kamra.wafy_exchange import validate_schema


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
		validate_schema(payload, schema("daily_close"))

		lines = {(ln["category"], ln["kind"]): ln for ln in payload["stay_lines"]}
		rpo_line = lines[("RPO", "STAY")]
		# RPO's reference is what it is due (800 room + 200 breakfast): its own
		# 20% is no deviation, so the line is at its reference
		self.assertEqual((rpo_line["reference_price"], rpo_line["agreed_price"],
		                  rpo_line["approved_price"], rpo_line["price_status"],
		                  rpo_line["meal_reference"], rpo_line["meal_discount"]),
		                 (100000, 100000, 100000, "reference", 20000, 0))
		self.assertGreaterEqual(rpo_line["posted_amount"], 100000)  # 800 room + 200 breakfast, and tax
		hu = lines[("PO", "HU")]
		self.assertEqual((hu["agreed_price"], hu["approved_price"], hu["price_status"]),
		                 (0, None, "needs_approval"))
		self.assertEqual(payload["benefits"], [])  # no approval number: not sent as one
		self.assertEqual(len(payload["stay_lines"]), 2)  # the old plan's night is not a line
		self.assertTrue(all(ln["plan_version"] >= 1 for ln in payload["stay_lines"]))
		exc = {e["code"]: e["count"] for e in payload["exceptions"]}
		self.assertEqual((exc["UNVERSIONED_NIGHT"], exc["HU_WITHOUT_APPROVAL"]), (1, 1))
		self.assertEqual(payload["room_status"][0]["capacity"], 3)
		self.assertEqual(payload["revenue"]["room_discounts"], 20000)

	def test_close_sends_the_package_meal_discount(self):
		self.po_and_rpo(discount_package_meals=1, decision_ref="QR-20/2027")
		room = make_room(self.prop, self.rt, "311")
		make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                 meal_plan=self.meal, auto_price=1, status="Checked In", room=room)
		payload = daily_close(self.prop, CI)
		validate_schema(payload, schema("daily_close"))
		line = next(ln for ln in payload["stay_lines"] if ln["category"] == "RPO")
		self.assertEqual((line["meal_reference"], line["meal_discount"]), (20000, 4000))
		self.assertEqual(payload["revenue"]["package_meal_discounts"], 4000)

	def test_a_contract_party_goes_by_its_wafy_code(self):
		"""The line's account is the party as WAFY knows it; a party with no
		code yet goes by its KAMRA name and is counted for mapping."""
		import frappe

		mapped = frappe.get_doc({"doctype": "Corporate Account", "central_code": "ACC-NILE",
		                         "company_name": f"UT Nile {frappe.generate_hash(length=4)}"}
		                        ).insert(ignore_permissions=True).name
		unmapped = frappe.get_doc({"doctype": "Corporate Account",
		                           "company_name": f"UT Delta {frappe.generate_hash(length=4)}"}
		                          ).insert(ignore_permissions=True).name
		self.plans["GRP"] = frappe.get_doc({
			"doctype": "Rate Plan", "property": self.prop, "rate_plan_name": "GRP BB",
			"code": "GRP-BB", "modifier_type": "Percent", "modifier_value": 0,
		}).insert(ignore_permissions=True).name
		self.approved("TA", contract_party=mapped, contract_from="2027-01-01",
		              contract_to="2027-12-31")
		self.approved("GRP", contract_party=unmapped, contract_from="2027-01-01",
		              contract_to="2027-12-31")
		for n, (plan, party) in enumerate((("TA", mapped), ("GRP", unmapped))):
			make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans[plan],
			                 meal_plan=self.meal, auto_price=1, status="Checked In",
			                 room=make_room(self.prop, self.rt, str(321 + n)), company=party)
		payload = daily_close(self.prop, CI)
		validate_schema(payload, schema("daily_close"))
		accounts = {ln["category"]: ln["account"] for ln in payload["stay_lines"]}
		self.assertEqual((accounts["TA"], accounts["GRP"]), ("ACC-NILE", unmapped))
		exc = {e["code"]: e["count"] for e in payload["exceptions"]}
		self.assertEqual(exc.get("UNMAPPED_PARTY"), 1)
