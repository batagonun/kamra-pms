"""Guest categories managed from their own screen (requirement of 27 Dec
2026): the ten points, each through the same calls the screen makes, down
to the database, the booking, the night audit, the bill, the reports and
the daily close for WAFY. Synthetic data only.

1 add with a unique code and name; 2 kind, pricing rule, eligibility;
3 linked hotels, rate plans and contract parties; 4 edit, approve, disable,
enable again; 5 disabled at one hotel only; 6 no delete once used;
7 a disabled category sells no new night and keeps the old ones;
8 WAFY approves where it approves the prices, and its catalogue brings the
codes; 9 every section reads the list; 10 every step is in the audit log."""

from __future__ import annotations

import json

import frappe

from kamra import entitlement_categories as ec
from kamra import rate_versions as rv
from kamra.central_catalog import receive, schema
from kamra.folio import post_room_night
from kamra.settings import clear_cache, write_kv
from kamra.tests.audit_fixtures import make_property, make_reservation, make_room, make_room_type
from kamra.tests.test_entitlement_booking import APP, CI, CO, PREP, REV, EntitlementFixtures
from kamra.wafy_daily_close import daily_close
from kamra.wafy_exchange import validate_schema


class CategoryManagementTestCase(EntitlementFixtures):
	def as_user(self, user, fn, *a, **kw):
		frappe.set_user(user)  # nosemgrep: frappe-setuser -- the step's own person
		try:
			return fn(*a, **kw)
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture

	def new_code(self):
		return "UT" + frappe.generate_hash(length=4).upper().replace("0", "A")

	def propose(self, **kw):
		code = kw.pop("code", None) or self.new_code()
		data = {"code": code, "category_name": f"UT {code}", "kind": "Entitlement",
		        "pricing_rule": "Independent", "new": 1, **kw}
		self.as_user(APP, ec.save_category, data)
		return code

	def approved_category(self, **kw):
		code = self.propose(**kw)
		self.as_user(REV, ec.approve_category, code)
		return code

	def plan_for(self, code, prop=None):
		prop = prop or self.prop
		return frappe.get_doc({"doctype": "Rate Plan", "property": prop, "rate_plan_name": f"{code} BB",
		                       "code": f"{code}-BB-{frappe.generate_hash(length=3)}",
		                       "modifier_type": "Percent", "modifier_value": 0}
		                      ).insert(ignore_permissions=True).name

	def version(self, code, plan, prop=None, **kw):
		doc = frappe.get_doc({"doctype": "Rate Plan Version", "property": prop or self.prop,
		                      "rate_plan": plan, "category": code, "meal_plan_code": "BB",
		                      "usage": "STAY", "valid_from": "2027-01-01", "valid_to": "2027-12-31", **kw}
		                     ).insert(ignore_permissions=True)
		for user, step in ((PREP, rv.submit_for_review), (REV, rv.review), (APP, rv.approve)):
			self.as_user(user, step, doc.name)
		return doc.name

	def history(self, code):
		return [r.action_type for r in ec.category_history(code)]

	# 1 and 2 -------------------------------------------------------------------

	def test_a_category_is_added_with_a_unique_code_and_name_and_its_rules(self):
		code = self.propose(eligibility="UT: serving members with a valid card", requires_proof=1,
		                    abbr="UT")
		row = frappe.db.get_value("Entitlement Category", code,
		                          ["status", "kind", "pricing_rule", "eligibility", "requires_proof",
		                           "proposed_by", "source"], as_dict=True)
		self.assertEqual((row.status, row.kind, row.pricing_rule, row.requires_proof, row.proposed_by,
		                  row.source), ("Proposed", "Entitlement", "Independent", 1, APP, "Local"))
		self.assertIn("valid card", row.eligibility)
		with self.assertRaises(frappe.ValidationError):  # the same code
			self.propose(code=code)
		with self.assertRaises(frappe.ValidationError):  # the same name, other case
			self.propose(category_name=f"ut {code}".upper())
		with self.assertRaises(frappe.ValidationError):  # not a code WAFY can read
			self.propose(code="u-1")
		with self.assertRaises(frappe.ValidationError):  # a contract is priced by its contract
			self.propose(kind="Contract", pricing_rule="Independent")
		with self.assertRaises(frappe.ValidationError):  # meals discount only where a discount exists
			self.propose(allows_package_meal_discount=1)
		# a plain save cannot approve it
		doc = frappe.get_doc("Entitlement Category", code)
		doc.status = "Approved"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)

	# 4 and 10 ------------------------------------------------------------------

	def test_edit_approve_disable_and_enable_again_each_by_its_step_and_on_record(self):
		code = self.propose()
		with self.assertRaises(frappe.PermissionError):  # the proposer does not approve
			self.as_user(APP, ec.approve_category, code)
		with self.assertRaises(frappe.PermissionError):  # needs the approve permission
			self.as_user(PREP, ec.approve_category, code)
		self.as_user(REV, ec.approve_category, code)
		self.as_user(APP, ec.save_category, {"code": code, "category_name": f"UT edited {code}"})
		with self.assertRaises(frappe.ValidationError):  # disabling needs a reason
			self.as_user(APP, ec.disable_category, code, "")
		self.as_user(APP, ec.disable_category, code, "UT: paused")
		self.assertEqual(frappe.db.get_value("Entitlement Category", code, "status"), "Disabled")
		self.as_user(APP, ec.enable_category, code, "UT: back")
		self.assertEqual(frappe.db.get_value("Entitlement Category", code, "status"), "Approved")
		log = ec.category_history(code)
		self.assertEqual([r.action_type for r in reversed(log)],
		                 ["entitlement_category_added", "entitlement_category_approved",
		                  "entitlement_category_edited", "entitlement_category_disabled",
		                  "entitlement_category_enabled"])
		self.assertEqual([r.actor for r in reversed(log)], [APP, REV, APP, APP, APP])
		disabled = next(r for r in log if r.action_type == "entitlement_category_disabled")
		self.assertEqual(disabled.rationale, "UT: paused")
		self.assertEqual((json.loads(disabled.before_snapshot)["status"],
		                  json.loads(disabled.after_snapshot)["status"]), ("Approved", "Disabled"))

	# 3 and 5 ------------------------------------------------------------------

	def test_disabled_at_one_hotel_it_still_sells_at_another(self):
		code = self.approved_category()
		plan = self.plan_for(code)
		self.plans[code] = plan
		self.version(code, plan)
		other = make_property("UT ECM " + frappe.generate_hash(length=6))
		ort = make_room_type(other, "DBL", base_price=1000, base_occupancy=2)
		oplan = self.plan_for(code, other)
		self.version(code, oplan, other)
		self.as_user(APP, ec.set_hotel_status, code, self.prop, "Disabled", "UT: not at this hotel")
		with self.assertRaises(frappe.ValidationError):
			self.q(code)
		from kamra.pricing import quote
		out = quote(other, ort, CI, CO, adults=2, rate_plan=oplan, check_restrictions=False)
		self.assertTrue(out["nightly"])
		self.assertEqual(ec.available(code, other), (True, ""))
		self.as_user(APP, ec.set_hotel_status, code, self.prop, "Active")
		self.assertEqual(ec.available(code, self.prop), (True, ""))
		self.assertEqual(self.history(code)[:2], ["entitlement_category_hotel_enabled",
		                                          "entitlement_category_hotel_disabled"])

	def test_enabling_again_at_one_hotel_never_touches_another(self):
		"""The independent review's case: disabled at hotel A, then enabled again
		at A, the category must still sell at hotel B (it did not, because the
		row left at A read as a list of the only hotels it applies to)."""
		code = self.approved_category()
		other = make_property("UT ECM B " + frappe.generate_hash(length=6))
		self.as_user(APP, ec.set_hotel_status, code, self.prop, "Disabled", "UT: closed here")
		self.assertEqual(ec.available(code, other), (True, ""))
		self.as_user(APP, ec.set_hotel_status, code, self.prop, "Active")
		self.assertEqual(ec.available(code, self.prop), (True, ""))
		self.assertEqual(ec.available(code, other), (True, ""))

	def test_the_list_of_hotels_and_each_hotel_status_stay_apart(self):
		code = self.approved_category()
		other = make_property("UT ECM C " + frappe.generate_hash(length=6))
		third = make_property("UT ECM D " + frappe.generate_hash(length=6))
		self.as_user(APP, ec.set_hotel_list, code, [self.prop, other])
		self.assertFalse(ec.available(code, third)[0])  # not on its list
		self.as_user(APP, ec.set_hotel_status, code, other, "Disabled", "UT: closed")
		self.as_user(APP, ec.set_hotel_status, code, other, "Active")
		self.assertEqual((ec.available(code, self.prop)[0], ec.available(code, other)[0],
		                  ec.available(code, third)[0]), (True, True, False))
		self.as_user(APP, ec.set_hotel_list, code, [])  # every hotel again
		self.assertTrue(ec.available(code, third)[0])

	def test_a_hotel_restricted_user_manages_only_its_own_hotel(self):
		from kamra.tests.audit_fixtures import ensure_user
		code = self.approved_category()
		other = make_property("UT ECM E " + frappe.generate_hash(length=6))
		local = ensure_user("ecm.local@test.local", ["Hotel Admin"])
		frappe.get_doc({"doctype": "User Permission", "user": local, "allow": "Property",
		                "for_value": self.prop}).insert(ignore_permissions=True)
		self.as_user(local, ec.set_hotel_status, code, self.prop, "Disabled", "UT: here only")
		with self.assertRaises(frappe.PermissionError):
			self.as_user(local, ec.set_hotel_status, code, other, "Disabled", "UT: not mine")
		with self.assertRaises(frappe.PermissionError):
			self.as_user(local, ec.set_hotel_list, code, [other])
		with self.assertRaises(frappe.PermissionError):  # reading only: no management
			self.as_user(REV, ec.set_hotel_status, code, self.prop, "Active")
		self.assertTrue(ec.available(code, other)[0])

	def test_a_new_catalogue_keeps_each_hotel_status(self):
		write_kv(self.prop, "price_authority", rv.CENTRAL)
		write_kv(self.prop, "central_property_code", "H001")
		clear_cache()
		code = self.new_code()
		cat = {"code": code, "name": f"UT {code}", "rule_kind": "base", "rule_parent": None,
		       "rule_bp": None, "active": True}
		receive(self.prop, "H001", {"categories": [cat], "versions": [], "room_type_map": []})
		self.as_user(APP, ec.set_hotel_status, code, self.prop, "Disabled", "UT: not here")
		receive(self.prop, "H001", {"categories": [dict(cat, name=f"UT renamed {code}")],
		                            "versions": [], "room_type_map": []})
		self.assertEqual(frappe.db.get_value("Entitlement Category", code, "category_name"), f"UT renamed {code}")
		self.assertFalse(ec.available(code, self.prop)[0])  # still disabled here
		# the hotel back to approving its own prices: the tests that follow
		# run with no hotel under WAFY (ec.central reads every hotel)
		write_kv(self.prop, "price_authority", "The hotel")
		clear_cache()

	def test_history_still_reads_after_a_hotel_disables_it(self):
		code = self.approved_category()
		plan = self.plan_for(code)
		self.plans[code] = plan
		self.version(code, plan)
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=plan, meal_plan=self.meal, auto_price=1,
		                       status="Checked In", room=make_room(self.prop, self.rt, "481"))
		post_room_night(res, CI)
		self.as_user(APP, ec.set_hotel_status, code, self.prop, "Disabled", "UT: closed")
		res.reload()
		res.save(ignore_permissions=True)
		self.assertEqual({r.entitlement_category for r in res.night_rates}, {code})
		self.assertEqual({r.category: r.nights for r in rv.category_mix(self.prop, CI, CO)}.get(code), 2)
		payload = daily_close(self.prop, CI)
		self.assertIn(code, {ln["category"] for ln in payload["stay_lines"]})

	def test_linked_rate_plans_and_contract_parties_take_no_other(self):
		code = self.approved_category()
		plan, other_plan = self.plan_for(code), self.plan_for(code)
		self.as_user(APP, ec.save_category, {"code": code, "rate_plans": [plan]})
		self.version(code, plan)
		with self.assertRaises(frappe.ValidationError):
			self.version(code, other_plan)
		party = frappe.get_doc({"doctype": "Corporate Account", "company_name": f"UT Nile {code}"}
		                       ).insert(ignore_permissions=True).name
		stranger = frappe.get_doc({"doctype": "Corporate Account", "company_name": f"UT Delta {code}"}
		                          ).insert(ignore_permissions=True).name
		ccode = self.approved_category(kind="Contract", pricing_rule="Contract")
		with self.assertRaises(frappe.ValidationError):  # parties are for contract categories
			self.as_user(APP, ec.save_category, {"code": code, "contract_parties": [party]})
		self.as_user(APP, ec.save_category, {"code": ccode, "contract_parties": [party]})
		cplan = self.plan_for(ccode)
		self.version(ccode, cplan, contract_party=party, contract_from="2027-01-01", contract_to="2027-12-31")
		with self.assertRaises(frappe.ValidationError):
			self.version(ccode, self.plan_for(ccode), contract_party=stranger,
			             contract_from="2027-01-01", contract_to="2027-12-31")

	# 6 and 7 ------------------------------------------------------------------

	def test_a_used_category_is_never_deleted_and_disabled_it_keeps_what_was_sold(self):
		unused = self.propose()
		self.as_user(APP, ec.delete_category, unused)
		self.assertFalse(frappe.db.exists("Entitlement Category", unused))
		code = self.approved_category()
		plan = self.plan_for(code)
		self.plans[code] = plan
		self.version(code, plan)
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=plan, meal_plan=self.meal, auto_price=1)
		with self.assertRaises(frappe.ValidationError):
			self.as_user(APP, ec.delete_category, code)
		with self.assertRaises(frappe.ValidationError):  # its pricing rule is fixed once used
			self.as_user(APP, ec.save_category, {"code": code, "pricing_rule": "Base"})
		self.as_user(APP, ec.disable_category, code, "UT: closed")
		with self.assertRaises(frappe.ValidationError):
			make_reservation(self.prop, self.rt, CI, CO, rate_plan=plan, meal_plan=self.meal, auto_price=1)
		res.reload()
		res.save(ignore_permissions=True)
		self.assertEqual({r.entitlement_category for r in res.night_rates}, {code})
		self.assertEqual({r.category: r.nights for r in rv.category_mix(self.prop, CI, CO)}.get(code), 2)

	# 9 ------------------------------------------------------------------------

	def test_a_new_category_reaches_every_section_with_no_code_change(self):
		"""Booking, check-in, the night audit's posting, the bill, the
		category report and the daily close for WAFY all carry the new code."""
		po = self.approved("PO")
		code = self.approved_category(pricing_rule="Derived", derived_from="PO", default_discount_bp=1500,
		                              allows_package_meal_discount=1)
		plan = self.plan_for(code)
		self.plans[code] = plan
		self.version(code, plan, base_version=po)
		self.assertEqual([n["rate"] for n in self.q(code)["nightly"]], [850.0, 850.0])
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=plan, meal_plan=self.meal, auto_price=1,
		                       status="Checked In", room=make_room(self.prop, self.rt, "471"))
		self.assertEqual({r.entitlement_category for r in res.night_rates}, {code})
		post_room_night(res, CI)
		from kamra.tests.audit_fixtures import guest_folio
		charged = frappe.get_all("Folio Charge", filters={"parent": guest_folio(res.name), "charge_type": "Room"},
		                         pluck="amount")
		self.assertEqual([float(a) for a in charged], [850.0])
		night = frappe.db.get_value("Reservation Night Rate", {"parent": res.name, "stay_date": CI},
		                            ["entitlement_category", "posted_minor", "policy_discount_minor"], as_dict=True)
		self.assertEqual((night.entitlement_category, night.posted_minor, night.policy_discount_minor),
		                 (code, 105000, 15000))  # 850 room + 200 breakfast
		self.assertEqual({r.category: r.nights for r in rv.category_mix(self.prop, CI, CO)}.get(code), 2)
		payload = daily_close(self.prop, CI)
		validate_schema(payload, schema("daily_close"))
		line = next(ln for ln in payload["stay_lines"] if ln["category"] == code)
		self.assertEqual((line["reference_price"], line["price_status"]), (105000, "reference"))

	# 8 ------------------------------------------------------------------------

	def test_where_wafy_approves_the_hotel_proposes_and_the_catalogue_brings_the_code(self):
		write_kv(self.prop, "price_authority", rv.CENTRAL)
		write_kv(self.prop, "central_property_code", "H001")
		clear_cache()
		code = self.propose(abbr="UT", eligibility="UT: retired staff")
		with self.assertRaises(frappe.PermissionError):
			self.as_user(REV, ec.approve_category, code)
		sent = {r["code"]: r for r in ec.proposals_for_wafy()}[code]
		item = schema("rate_catalog")["properties"]["categories"]["items"]
		validate_schema({k: sent[k] for k in item["properties"]}, item)
		self.assertEqual((sent["rule_kind"], sent["active"], sent["kind"]), ("base", False, "entitlement"))
		# WAFY approves it and a new code of its own, and sends them back
		cats = [{"code": code, "name": f"UT {code}", "rule_kind": "base", "rule_parent": None,
		         "rule_bp": None, "active": True},
		        {"code": code + "W", "name": f"UT WAFY {code}", "rule_kind": "derived", "rule_parent": "PO",
		         "rule_bp": -1000, "active": True},
		        {"code": "RPO", "name": "UT clash", "rule_kind": "derived", "rule_parent": "PO",
		         "rule_bp": -3000, "active": True}]
		out = receive(self.prop, "H001", {"categories": cats, "versions": [], "room_type_map": []})
		got = out["categories"]
		self.assertEqual((got["updated"], got["added"], [c["code"] for c in got["conflicts"]]),
		                 ([code], [code + "W"], ["RPO"]))
		row = frappe.db.get_value("Entitlement Category", code + "W",
		                          ["status", "source", "pricing_rule", "derived_from", "default_discount_bp"],
		                          as_dict=True)
		self.assertEqual(tuple(row.values()), ("Approved", "WAFY", "Derived", "PO", 1000))
		self.assertEqual(frappe.db.get_value("Entitlement Category", "RPO", "default_discount_bp"), 2000)
		self.assertEqual(frappe.db.get_value("Entitlement Category", code, "status"), "Approved")
		# WAFY's codes are disabled at a hotel here, never for all hotels
		with self.assertRaises(frappe.ValidationError):
			self.as_user(APP, ec.disable_category, code + "W", "UT")
		self.as_user(APP, ec.set_hotel_status, code + "W", self.prop, "Disabled", "UT: not here")
		self.assertIn("entitlement_category_synced", self.history(code))

	def test_no_list_of_codes_is_kept_anywhere_in_the_program(self):
		"""Every section reads the category list: no code outside the seed data
		and the tests names a category code as a fixed list."""
		import re
		from pathlib import Path
		root = Path(frappe.get_app_path("kamra"))
		codes = re.compile(r"""["'](?:PO|GAF|RPO|CIV|GRP|SPT|TRN)["']""")
		found = []
		for path in list(root.rglob("*.py")) + list((root.parent / "frontend" / "src").rglob("*.ts*")):
			rel = str(path.relative_to(root.parent))
			if "/tests/" in rel or rel.endswith("entitlement_seed.py") or "/patches/" in rel \
					or "node_modules" in rel or "eval_harness" in rel or "localization" in rel:
				continue
			text = path.read_text(encoding="utf-8", errors="ignore")
			found += [f"{rel}: {m.group(0)}" for m in codes.finditer(text)]
		self.assertEqual(found, [])
