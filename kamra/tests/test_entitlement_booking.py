"""The booking engine under approved rate plan versions (phase 3, step 3-3).

A plan with an approved version is governed: each night is priced by the
version that covers it; RPO takes 20% off the accommodation only, unless
its version, with a decision number, also takes it off the package meals
or the extra bed and child; a night no approved version covers is refused;
a contract plan sells only to its party; a plan with no approved version
prices exactly as before. Each night keeps its price snapshot in piasters.
Synthetic data only."""

from __future__ import annotations

import frappe
from frappe.tests import IntegrationTestCase

from kamra import rate_versions as rv
from kamra.entitlement_categories import seed_categories
from kamra.pricing import quote
from kamra.tests.audit_fixtures import ensure_user, make_property, make_reservation, make_room_type

PREP, REV, APP = "eb.prep@test.local", "eb.review@test.local", "eb.approve@test.local"
CI, CO = "2027-03-01", "2027-03-03"


class EntitlementFixtures(IntegrationTestCase):
	"""A hotel with PO, RPO, TA and an older plan; no tests of its own."""

	def setUp(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- test fixture
		seed_categories()
		ensure_user(PREP, ["Revenue Manager"])
		ensure_user(REV, ["Finance"])
		ensure_user(APP, ["Hotel Admin"])
		self.prop = make_property("UT EB " + frappe.generate_hash(length=6))
		self.rt = make_room_type(self.prop, "DBL", base_price=1000, base_occupancy=2,
		                         extra_adult_price=300, adults_capacity=3)
		self.meal = frappe.get_doc({"doctype": "Meal Plan", "property": self.prop,
		                            "code": "CP", "label": "Breakfast",
		                            "price_per_adult": 100}).insert(ignore_permissions=True).name
		self.plans = {c: frappe.get_doc({
			"doctype": "Rate Plan", "property": self.prop, "rate_plan_name": f"{c} BB",
			"code": f"{c}-BB", "modifier_type": "Percent", "modifier_value": 0,
		}).insert(ignore_permissions=True).name for c in ("PO", "RPO", "TA", "OLD")}

	def tearDown(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- test fixture teardown

	def approved(self, cat, **kw):
		doc = frappe.get_doc({"doctype": "Rate Plan Version", "property": self.prop,
		                      "rate_plan": self.plans[cat], "category": cat,
		                      "meal_plan_code": "BB", "usage": "STAY",
		                      "valid_from": "2027-01-01", "valid_to": "2027-12-31", **kw}
		                     ).insert(ignore_permissions=True)
		for user, step in ((PREP, rv.submit_for_review), (REV, rv.review), (APP, rv.approve)):
			frappe.set_user(user)  # nosemgrep: frappe-setuser -- the step's own person
			step(doc.name)
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		return doc.name

	def po_and_rpo(self, **rpo):
		po = self.approved("PO")
		self.approved("RPO", base_version=po, discount_bp=2000, **rpo)
		return po

	def q(self, plan, adults=2, **kw):
		return quote(self.prop, self.rt, CI, CO, adults=adults, meal_plan=self.meal,
		             rate_plan=self.plans[plan], check_restrictions=False, **kw)


class EntitlementBookingTestCase(EntitlementFixtures):
	def test_po_prices_from_its_own_plan_with_a_snapshot(self):
		self.po_and_rpo()
		q = self.q("PO")
		self.assertEqual([n["rate"] for n in q["nightly"]], [1000.0, 1000.0])
		snap = q["nightly"][0]["entitlement"]
		self.assertEqual((snap["entitlement_category"], snap["reference_minor"],
		                  snap["agreed_minor"], snap["discount_minor"]),
		                 ("PO", 120000, 120000, 0))  # room 1,000 + breakfast 200

	def test_rpo_takes_20_percent_off_the_accommodation_only(self):
		self.po_and_rpo()
		q = self.q("RPO")
		self.assertEqual([n["rate"] for n in q["nightly"]], [800.0, 800.0])
		self.assertEqual(q["meal_total"], 400.0)  # breakfast at its full price
		snap = q["nightly"][0]["entitlement"]
		# the review of 27 Dec: the reference is what RPO is due, so its own
		# 20% is the policy layer and no deviation
		self.assertEqual((snap["entitlement_category"], snap["price_scope"], snap["base_minor"],
		                  snap["policy_discount_minor"], snap["reference_minor"],
		                  snap["exception_discount_minor"], snap["price_status"]),
		                 ("RPO", "ACC", 120000, 20000, 100000, 0, "reference"))

	def test_acc_pkg_takes_it_off_the_package_meals_too(self):
		self.po_and_rpo(discount_package_meals=1, decision_ref="QR-12/2027")
		q = self.q("RPO")
		self.assertEqual([n["rate"] for n in q["nightly"]], [800.0, 800.0])
		self.assertEqual(q["meal_total"], 320.0)
		self.assertEqual(q["nightly"][0]["entitlement"]["price_scope"], "ACC_PKG")

	def test_the_extra_bed_keeps_its_price_unless_the_version_says(self):
		self.po_and_rpo()
		self.assertEqual(self.q("RPO", adults=3)["nightly"][0]["rate"], 1100.0)  # 800 + 300

	def test_the_extra_bed_discount_needs_its_decision(self):
		po = self.approved("PO")
		self.approved("RPO", base_version=po, discount_bp=2000, discount_extras=1,
		              decision_ref="QR-13/2027")
		self.assertEqual(self.q("RPO", adults=3)["nightly"][0]["rate"], 1040.0)  # 800 + 240

	def test_a_night_without_an_approved_version_is_refused(self):
		self.po_and_rpo()
		with self.assertRaises(frappe.ValidationError):
			quote(self.prop, self.rt, "2027-12-31", "2028-01-02", rate_plan=self.plans["RPO"],
			      check_restrictions=False)

	def test_a_contract_plan_sells_to_its_party_only(self):
		nile = self._account("Nile Tours")
		self.approved("TA", contract_party=nile,
		              contract_from="2027-01-01", contract_to="2027-12-31")
		q = self.q("TA", company=nile)
		self.assertEqual(q["nightly"][0]["entitlement"]["entitlement_category"], "TA")
		with self.assertRaises(frappe.ValidationError):
			self.q("TA")
		other = self._account("Other Agency")
		with self.assertRaises(frappe.ValidationError):
			self.q("TA", company=other)

	def test_a_plan_without_versions_prices_as_before(self):
		self.po_and_rpo()
		q = self.q("OLD")
		self.assertEqual([n["rate"] for n in q["nightly"]], [1000.0, 1000.0])
		self.assertNotIn("entitlement", q["nightly"][0])

	def test_a_governed_plan_cannot_carry_its_own_modifier(self):
		self.po_and_rpo()
		frappe.db.set_value("Rate Plan", self.plans["RPO"], "modifier_value", -10)
		with self.assertRaises(frappe.ValidationError):
			self.q("RPO")

	def test_the_booking_keeps_each_nights_snapshot(self):
		po = self.po_and_rpo()
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       meal_plan=self.meal, auto_price=1)
		rows = sorted(res.night_rates, key=lambda r: str(r.stay_date))
		self.assertEqual([float(r.rate) for r in rows], [800.0, 800.0])
		r = rows[0]
		self.assertEqual((r.entitlement_category, r.price_scope, r.base_minor, r.reference_minor,
		                  r.agreed_minor, r.discount_minor, r.price_status),
		                 ("RPO", "ACC", 120000, 100000, 100000, 20000, "reference"))
		self.assertTrue(r.rate_plan_version)
		self.assertEqual(frappe.db.get_value("Rate Plan Version", r.rate_plan_version,
		                                     "base_version"), po)
		# a retired version does not reprice a booking already made
		rv.retire(po, reason="UT")
		res.reload()
		res.save(ignore_permissions=True)
		self.assertEqual([float(x.rate) for x in sorted(res.night_rates, key=lambda x: str(x.stay_date))],
		                 [800.0, 800.0])

	def test_a_plan_whose_version_ends_is_reported(self):
		po = self.approved("PO", valid_to="2027-03-31")
		gaps = rv.coverage_gaps(self.prop, days=60, today="2027-03-01")
		self.assertEqual([(g["first_uncovered_night"], g["ended_version"]) for g in gaps],
		                 [("2027-04-01", po)])
		self.approved("PO", valid_from="2027-04-01", valid_to="2027-12-31")
		self.assertEqual(rv.coverage_gaps(self.prop, days=60, today="2027-03-01"), [])

	def test_nights_add_up_by_category(self):
		self.po_and_rpo()
		make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                 meal_plan=self.meal, auto_price=1)
		make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["PO"],
		                 meal_plan=self.meal, auto_price=1)
		mix = {r.category: r for r in rv.category_mix(self.prop, CI, CO)}
		self.assertEqual((mix["RPO"].nights, mix["RPO"].discount_minor), (2, 40000))
		self.assertEqual((mix["PO"].nights, mix["PO"].agreed_minor), (2, 240000))

	def test_every_door_quotes_the_same_governed_price(self):
		"""The desk, the channel push and the engine read one price; a night no
		approved version covers is never pushed to a channel."""
		self.po_and_rpo()
		from kamra import api
		from kamra.channel_ari import _plan_night_rate
		desk = api.get_quote(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"])
		self.assertEqual([n["rate"] for n in desk["nightly"]], [800.0, 800.0])
		self.assertEqual(float(_plan_night_rate(self.prop, self.rt, self.plans["RPO"], CI)), 800.0)
		self.assertIsNone(_plan_night_rate(self.prop, self.rt, self.plans["RPO"], "2028-01-05"))

	def test_the_folio_posts_the_approved_night(self):
		"""The night the folio bills is the night the version priced: room and
		package meals at their discounted amounts."""
		self.po_and_rpo(discount_package_meals=1, decision_ref="QR-14/2027")
		from kamra.folio import post_room_night
		from kamra.tests.audit_fixtures import guest_folio, make_room
		room = make_room(self.prop, self.rt, "201")
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       meal_plan=self.meal, auto_price=1, status="Checked In",
		                       room=room)
		post_room_night(res, CI)
		lines = frappe.get_all("Folio Charge", filters={"parent": guest_folio(res.name),
		                                                "posting_date": CI},
		                       fields=["charge_type", "amount"])
		got = {r.charge_type: float(r.amount) for r in lines}
		self.assertEqual((got.get("Room"), got.get("Meal Plan")), (800.0, 160.0))

	def test_a_contract_booking_is_saved_for_its_party(self):
		"""Independent review, item 1: the desk's booking carries its company
		into the governed quote."""
		nile = self._account("Nile Tours")
		self.approved("TA", contract_party=nile, contract_from="2027-01-01",
		              contract_to="2027-12-31")
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["TA"],
		                       meal_plan=self.meal, auto_price=1, company=nile)
		self.assertEqual({r.entitlement_category for r in res.night_rates}, {"TA"})

	def test_an_extension_keeps_the_booked_nights_meals_and_snapshot(self):
		"""Independent review, item 5: the nights already booked keep their
		meals and how they were priced; only the added night is priced now."""
		self.po_and_rpo(discount_package_meals=1, decision_ref="QR-21/2027")
		from kamra import api
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       meal_plan=self.meal, auto_price=1)
		booked = {str(r.stay_date): (float(r.meal_amount), r.rate_plan_version, r.agreed_minor)
		          for r in res.night_rates}
		frappe.db.set_value("Meal Plan", self.meal, "price_per_adult", 150)
		api.amend_stay(res.name, CI, "2027-03-04", confirm_price=1)
		res.reload()
		rows = {str(r.stay_date): r for r in res.night_rates}
		for night, (meal, version, agreed) in booked.items():
			self.assertEqual((float(rows[night].meal_amount), rows[night].rate_plan_version,
			                  rows[night].agreed_minor), (meal, version, agreed))
		# the added night is priced from the version's frozen book: the meal
		# price changed after approval does not reach it (review of 27 Dec)
		self.assertEqual(float(rows["2027-03-03"].meal_amount), 160.0)  # 200 less 20%
		self.assertEqual(round(sum(float(r.rate) + float(r.meal_amount) for r in res.night_rates), 2),
		                 round(float(res.amount_before_tax), 2))

	def test_a_stay_booked_before_the_policy_can_still_be_changed(self):
		"""Independent review, item 10: a booking made before the plan's first
		approval is changed on the old prices."""
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       meal_plan=self.meal, auto_price=1)
		frappe.db.set_value("Reservation", res.name, "creation", "2026-01-01 10:00:00")
		self.po_and_rpo()
		from kamra import api
		api.amend_stay(res.name, CI, "2027-03-04", confirm_price=1)
		res.reload()
		self.assertEqual(len(res.night_rates), 3)

	def _account(self, name):
		return frappe.get_doc({"doctype": "Corporate Account",
		                       "company_name": f"UT {name} {frappe.generate_hash(length=4)}"}
		                      ).insert(ignore_permissions=True).name
