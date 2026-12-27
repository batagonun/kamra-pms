"""The pricing policy after the review of 27 Dec 2026 (phase 3): prices
frozen with each version and its hash; the layers from the base price to
what was posted; no way around the policy once it applies (an agreed rate,
a typed price, a plan with no version, a complimentary stay), save an
approved exception; channels marked, not refused; WAFY as the authority
where the hotel's settings say so, with a proposal, a received catalogue
and a local activation. Synthetic data only."""

from __future__ import annotations

import copy
import json

import frappe

from kamra import rate_versions as rv
from kamra.central_catalog import activate, receive
from kamra.price_policy import PolicyRefused, approve_exception, reject_exception, request_exception
from kamra.settings import clear_cache, write_kv
from kamra.tests.audit_fixtures import ensure_user, make_reservation, make_room
from kamra.tests.test_entitlement_booking import APP, CI, CO, PREP, REV, EntitlementFixtures

FIN = "pp.finance@test.local"
DESK = "pp.desk@test.local"

APPROVAL = {"prepared_by": "rm", "prepared_at": "2026-12-01T08:00:00Z",
            "reviewed_by": "fin", "reviewed_at": "2026-12-01T09:00:00Z",
            "approved_by": "gm", "approved_at": "2026-12-01T10:00:00Z",
            "published_by": "pricing", "published_at": "2026-12-01T11:00:00Z"}


def catalog(rt_code="DBL"):
	"""WAFY's own engine test setup (tests/testhost/EngineTest.cs): PO-BB at
	1,200 for two, 1,600 in the summer season and 1,300 at the weekend
	(Thursday and Friday), 333.33 for one, breakfast 150 an adult and 75 a
	child, a child at 0; RPO-BB derived at -20%."""
	return {
		"catalog_version": "UT-2027",
		"categories": [
			{"code": "PO", "name": "PO", "rule_kind": "base", "active": True},
			{"code": "RPO", "name": "RPO", "rule_kind": "derived", "rule_parent": "PO",
			 "rule_bp": -2000, "active": True}],
		"seasons": [
			{"code": "SUMMER", "property_code": "H001", "date_from": "2027-07-01",
			 "date_to": "2027-08-31", "weekdays": None, "priority": 10},
			{"code": "WEEKEND", "property_code": "H001", "date_from": "2027-01-01",
			 "date_to": "2027-12-31", "weekdays": "45", "priority": 5}],
		"versions": [
			{"plan": "PO-BB", "property_code": "H001", "category": "PO", "account": None,
			 "meal_plan": "BB", "kind": "base", "basis": "room", "version": 1, "status": "published",
			 "valid_from": "2027-01-01", "valid_to": "2027-12-31", "parent": None, "usage": "STAY",
			 "amounts": [
				 {"room_type": "DBL", "occupancy": 1, "season": None, "accommodation_amount": 33333},
				 {"room_type": "DBL", "occupancy": 2, "season": None, "accommodation_amount": 120000},
				 {"room_type": "DBL", "occupancy": 2, "season": "SUMMER", "accommodation_amount": 160000},
				 {"room_type": "DBL", "occupancy": 2, "season": "WEEKEND", "accommodation_amount": 130000}],
			 "meals": [{"meal_plan": "BB", "age_band": "adult", "amount": 15000},
			           {"meal_plan": "BB", "age_band": "child", "amount": 7500}],
			 "extras": [{"kind": "extra_bed", "room_type": None, "amount": 30000},
			            {"kind": "child", "room_type": None, "amount": 0}],
			 "approval": APPROVAL},
			{"plan": "RPO-BB", "property_code": "H001", "category": "RPO", "account": None,
			 "meal_plan": "BB", "kind": "derived", "basis": "room", "version": 1, "status": "published",
			 "valid_from": "2027-01-01", "valid_to": "2027-06-30", "usage": "STAY",
			 "parent": {"plan": "PO-BB", "version": 1, "derive_bp": -2000},
			 "approval": APPROVAL}],
		"room_type_map": [{"property_code": "H001", "wafy": "DBL", "kamra": rt_code}],
	}


class PricePolicyTestCase(EntitlementFixtures):
	def setUp(self):
		super().setUp()
		ensure_user(FIN, ["Finance"])
		ensure_user(DESK, ["Front Desk"])

	def tearDown(self):
		for key in ("entitlement_policy_from", "price_authority", "central_property_code",
		            "promotions_on_policy_plans", "promotions_decision_ref"):
			write_kv(self.prop, key, "")
		clear_cache(self.prop)
		super().tearDown()

	def setting(self, key, value):
		write_kv(self.prop, key, value)
		clear_cache(self.prop)

	def as_user(self, user, fn, *a, **kw):
		frappe.set_user(user)  # nosemgrep: frappe-setuser -- the step's own person
		try:
			return fn(*a, **kw)
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture

	# --- prices frozen with the version ------------------------------------

	def test_the_approved_prices_do_not_move_with_the_rate_card(self):
		po = self.po_and_rpo()
		self.assertTrue(frappe.db.get_value("Rate Plan Version", po, "price_book_hash"))
		frappe.db.set_value("Room Type", self.rt, "base_price", 2000)
		self.assertEqual([n["rate"] for n in self.q("PO")["nightly"]], [1000.0, 1000.0])
		self.assertEqual([n["rate"] for n in self.q("RPO")["nightly"]], [800.0, 800.0])

	def test_a_changed_price_book_stops_the_sale(self):
		po = self.po_and_rpo()
		book = json.loads(frappe.db.get_value("Rate Plan Version", po, "price_book"))
		first = next(iter(book["rooms"].values()))["runs"]["2-0"][0]
		first[2] = 1  # one piaster a night
		frappe.db.set_value("Rate Plan Version", po, "price_book", json.dumps(book))
		with self.assertRaises(frappe.ValidationError) as e:
			self.q("RPO")
		self.assertIn("do not match", str(e.exception))

	def test_a_plain_save_cannot_change_the_frozen_prices(self):
		po = self.po_and_rpo()
		doc = frappe.get_doc("Rate Plan Version", po)
		doc.price_book_hash = "0" * 64
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)

	def test_the_version_hash_holds_its_prices_and_its_base(self):
		po = self.po_and_rpo()
		rpo = frappe.db.get_value("Rate Plan Version", {"base_version": po}, "name")
		doc = frappe.get_doc("Rate Plan Version", rpo)
		self.assertEqual(rv.content_hash(doc), doc.content_hash)
		frappe.db.set_value("Rate Plan Version", po, "content_hash", "x" * 64)
		self.assertNotEqual(rv.content_hash(doc), doc.content_hash)

	# --- the layers ---------------------------------------------------------

	def test_an_agreed_rate_is_measured_against_what_the_category_is_due(self):
		self.po_and_rpo()
		night = self.q("RPO", agreed_rate=700)["nightly"][0]["entitlement"]
		self.assertEqual((night["base_minor"], night["policy_discount_minor"], night["reference_minor"],
		                  night["agreed_minor"], night["exception_discount_minor"],
		                  night["price_status"], night["approved_minor"]),
		                 (120000, 20000, 100000, 90000, 10000, "needs_approval", 0))

	def test_the_night_audit_records_what_it_posted(self):
		self.po_and_rpo()
		from kamra.folio import post_room_night
		from kamra.tests.audit_fixtures import make_room
		room = make_room(self.prop, self.rt, "401")
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       meal_plan=self.meal, auto_price=1, status="Checked In", room=room)
		post_room_night(res, CI)
		posted = frappe.db.get_value("Reservation Night Rate",
		                             {"parent": res.name, "stay_date": CI}, "posted_minor")
		self.assertEqual(posted, 100000)  # 800 room + 200 breakfast, before tax

	# --- no way around the policy ------------------------------------------

	def test_before_the_policy_date_nothing_changes(self):
		self.po_and_rpo()
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["OLD"], auto_price=1)
		self.assertTrue(res.name)

	def test_under_the_policy_an_old_plan_or_an_agreed_rate_needs_an_exception(self):
		self.po_and_rpo()
		self.setting("entitlement_policy_from", "2026-01-01")
		with self.assertRaises(PolicyRefused):
			make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["OLD"], auto_price=1)
		with self.assertRaises(PolicyRefused):
			make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
			                 meal_plan=self.meal, auto_price=1, agreed_rate=700)
		with self.assertRaises(PolicyRefused):
			make_reservation(self.prop, self.rt, CI, CO, auto_price=0, amount_before_tax=500)
		# the category's own plan at its price is the policy itself
		ok = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                      meal_plan=self.meal, auto_price=1)
		self.assertEqual({r.price_status for r in ok.night_rates}, {"reference"})

	def test_an_approved_exception_lets_the_price_through_once(self):
		self.po_and_rpo()
		self.setting("entitlement_policy_from", "2026-01-01")
		exc = self.as_user(DESK, request_exception, self.prop, CI, "2027-03-02",
		                   "Long-standing guest, manager's decision", "GM-77/2027")["exception"]
		with self.assertRaises(frappe.PermissionError):
			self.as_user(DESK, approve_exception, exc)  # not who asked
		with self.assertRaises(PolicyRefused):  # requested is not approved
			make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
			                 meal_plan=self.meal, auto_price=1, agreed_rate=700, price_exception=exc)
		self.as_user(FIN, approve_exception, exc)
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       meal_plan=self.meal, auto_price=1, agreed_rate=700, price_exception=exc)
		self.assertEqual({r.price_status for r in res.night_rates}, {"approved_exception"})
		self.assertEqual({r.approved_minor for r in res.night_rates}, {90000})
		self.assertEqual(frappe.db.get_value("Price Exception", exc, ["status", "reservation"]),
		                 ("Used", res.name))
		with self.assertRaises(PolicyRefused):  # used by another booking already
			make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
			                 meal_plan=self.meal, auto_price=1, agreed_rate=700, price_exception=exc)

	def test_an_exception_covers_its_nights_and_kind_only(self):
		self.po_and_rpo()
		self.setting("entitlement_policy_from", "2026-01-01")
		short = self.as_user(DESK, request_exception, self.prop, CI, CI, "One night", "GM-78/2027")["exception"]
		self.as_user(FIN, approve_exception, short)
		with self.assertRaises(PolicyRefused):
			make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["OLD"], auto_price=1,
			                 price_exception=short)
		comp = make_reservation  # a complimentary stay needs a complimentary exception
		with self.assertRaises(PolicyRefused):
			comp(self.prop, self.rt, CI, CO, rate_plan=self.plans["PO"], meal_plan=self.meal,
			     auto_price=1, market_segment="Complimentary")
		free = self.as_user(DESK, request_exception, self.prop, CI, "2027-03-02", "Owner's guest",
		                    "GM-79/2027", kind="Complimentary or house use")["exception"]
		self.as_user(FIN, approve_exception, free)
		ok = comp(self.prop, self.rt, CI, CO, rate_plan=self.plans["PO"], meal_plan=self.meal,
		          auto_price=1, market_segment="Complimentary", price_exception=free)
		self.assertEqual({(r.price_status, r.agreed_minor) for r in ok.night_rates},
		                 {("approved_exception", 0)})

	def test_a_rejected_exception_stays_on_record(self):
		exc = self.as_user(DESK, request_exception, self.prop, CI, CI, "x", "GM-80/2027")["exception"]
		self.as_user(FIN, reject_exception, exc, "Not under the policy")
		doc = frappe.get_doc("Price Exception", exc)
		self.assertEqual(doc.status, "Rejected")
		with self.assertRaises(frappe.ValidationError):
			doc.delete(ignore_permissions=True)

	def test_a_channel_booking_is_marked_not_refused(self):
		self.po_and_rpo()
		self.setting("entitlement_policy_from", "2026-01-01")
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       auto_price=0, amount_before_tax=1500, source="OTA",
		                       night_rates=[{"stay_date": CI, "rate": 750}, {"stay_date": "2027-03-02", "rate": 750}])
		self.assertEqual({r.price_status for r in res.night_rates}, {"needs_approval"})

	def test_no_promotion_on_a_policy_plan_unless_the_settings_allow(self):
		self.po_and_rpo()
		v = frappe.get_doc({"doctype": "Discount Voucher", "property": self.prop,
		                    "voucher_code": "UT" + frappe.generate_hash(length=5).upper(),
		                    "discount_type": "Percent", "value": 10}).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			self.q("RPO", voucher_code=v.voucher_code)
		self.setting("promotions_on_policy_plans", 1)
		with self.assertRaises(frappe.ValidationError):  # switched on without its decision
			self.q("RPO", voucher_code=v.voucher_code)
		self.setting("promotions_decision_ref", "QR-40/2027")
		self.q("RPO", voucher_code=v.voucher_code)

	# --- a category added or disabled ---------------------------------------

	def test_a_new_category_needs_no_code_and_a_disabled_one_stops_selling(self):
		"""A category added to the list (here a derived one at 10%) is priced with
		no code change; disabling it stops new sales at once, while the nights
		already sold keep their category and stay in the reports."""
		code = "UT" + frappe.generate_hash(length=3).upper()
		from kamra import entitlement_categories as ec
		self.as_user(APP, ec.save_category, {"code": code, "category_name": "UT members",
		             "kind": "Entitlement", "pricing_rule": "Derived", "derived_from": "PO",
		             "default_discount_bp": 1000, "new": 1})
		self.as_user(REV, ec.approve_category, code)
		po = self.approved("PO")
		plan = frappe.get_doc({"doctype": "Rate Plan", "property": self.prop, "rate_plan_name": f"{code} BB",
		                       "code": f"{code}-BB", "modifier_type": "Percent", "modifier_value": 0}
		                      ).insert(ignore_permissions=True).name
		self.plans[code] = plan
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		doc = frappe.get_doc({"doctype": "Rate Plan Version", "property": self.prop, "rate_plan": plan,
		                      "category": code, "meal_plan_code": "BB", "usage": "STAY",
		                      "valid_from": "2027-01-01", "valid_to": "2027-12-31", "base_version": po}
		                     ).insert(ignore_permissions=True)
		for user, step in ((PREP, rv.submit_for_review), (REV, rv.review), (APP, rv.approve)):
			self.as_user(user, step, doc.name)
		self.assertEqual([n["rate"] for n in self.q(code)["nightly"]], [900.0, 900.0])
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=plan, meal_plan=self.meal, auto_price=1)
		self.as_user(APP, ec.disable_category, code, "UT: no longer offered")
		with self.assertRaises(frappe.ValidationError):
			self.q(code)
		res.reload()
		res.save(ignore_permissions=True)  # a booking already made keeps its nights
		self.assertEqual({r.entitlement_category for r in res.night_rates}, {code})
		mix = {r.category: r.nights for r in rv.category_mix(self.prop, CI, CO)}
		self.assertEqual(mix.get(code), 2)

	# --- WAFY as the authority ---------------------------------------------

	def _reviewed(self, cat, **kw):
		doc = frappe.get_doc({"doctype": "Rate Plan Version", "property": self.prop,
		                      "rate_plan": self.plans[cat], "category": cat,
		                      "meal_plan_code": "BB", "usage": "STAY",
		                      "valid_from": "2027-01-01", "valid_to": "2027-12-31", **kw}
		                     ).insert(ignore_permissions=True)
		self.as_user(PREP, rv.submit_for_review, doc.name)
		self.as_user(REV, rv.review, doc.name)
		return doc.name

	def test_where_wafy_approves_the_hotel_proposes_or_documents_an_exception(self):
		self.setting("price_authority", "Central (WAFY)")
		name = self._reviewed("PO")
		with self.assertRaises(frappe.PermissionError):
			self.as_user(APP, rv.approve, name)
		out = self.as_user(APP, rv.propose, name)
		self.assertEqual(out["status"], "Proposed")
		self.assertTrue(out["proposal"]["price_book_hash"])
		with self.assertRaises(frappe.ValidationError):  # no decision
			self.as_user(APP, rv.approve_as_exception, name, "", "")
		got = self.as_user(APP, rv.approve_as_exception, name, "GM-81/2027", "Opening offer")
		self.assertEqual((got["status"], got["price_source"]), ("Approved", "Local exception"))

	def test_a_wafy_catalogue_is_received_frozen_and_activated(self):
		self.setting("price_authority", "Central (WAFY)")
		self.setting("central_property_code", "H001")
		frappe.db.set_value("Rate Plan", self.plans["PO"], "central_code", "PO-BB")
		frappe.db.set_value("Rate Plan", self.plans["RPO"], "central_code", "RPO-BB")
		out = receive(self.prop, "H001", catalog())
		self.assertEqual((len(out["received"]), out["conflicts"]), (2, []))
		po, rpo = (frappe.get_doc("Rate Plan Version", n) for n in out["received"])
		self.assertEqual((po.status, po.price_source, rpo.discount_bp), ("Received", "WAFY", 2000))
		# nothing sells under them before activation: the plan has no approved version yet
		self.assertNotIn("entitlement", self.q("RPO")["nightly"][0])
		with self.assertRaises(frappe.ValidationError):  # the base first
			self.as_user(APP, activate, rpo.name)
		self.as_user(APP, activate, po.name)
		self.as_user(APP, activate, rpo.name)
		# Tuesday 5 Jan 2027, two adults: 1,200 room, 300 breakfast; RPO 960 + 300
		q = quote_for(self, "RPO", "2027-01-05", "2027-01-06")
		self.assertEqual(q["nightly"][0]["rate"], 960.0)
		self.assertEqual(q["meal_total"], 300.0)
		# Thursday 7 Jan: the weekend season, 1,300 less 20%
		self.assertEqual(quote_for(self, "PO", "2027-01-07", "2027-01-08")["nightly"][0]["rate"], 1300.0)
		# the same catalogue again changes nothing; changed content is a conflict
		again = receive(self.prop, "H001", catalog())
		self.assertEqual((again["received"], len(again["already_received"])), ([], 2))
		changed = catalog()
		changed["versions"][0]["amounts"][1]["accommodation_amount"] = 125000
		clash = receive(self.prop, "H001", changed)
		self.assertTrue(clash["conflicts"])
		self.assertEqual(frappe.db.get_value("Rate Plan Version", po.name, "price_book_hash"), po.price_book_hash)

	def test_a_catalogue_for_an_unknown_plan_is_a_conflict_not_a_new_plan(self):
		self.setting("price_authority", "Central (WAFY)")
		out = receive(self.prop, "H001", catalog())
		self.assertEqual(out["received"], [])
		self.assertEqual(len(out["conflicts"]), 2)

	def test_a_message_is_checked_before_anything_is_read(self):
		from kamra.central_catalog import check_message
		from kamra.wafy_exchange import ExchangeRejected
		env = {"schema": "wafy.exchange", "schema_version": "1.0", "contract_version": "0.4",
		       "amount_unit": "minor", "message_type": "rate_catalog", "source_system": "WAFY",
		       "source_instance": "HQ", "property_code": "H001", "business_date": "2027-01-01",
		       "export_id": "HQ-20270101-01", "revision": 1, "currency": "EGP",
		       "rate_catalog_version": "UT-2027", "closed_at": "2027-01-01T00:00:00+02:00",
		       "generated_at": "2027-01-01T00:00:00+02:00", "payload": catalog(),
		       "sha256": "0" * 64,
		       "signature": {"alg": "ECDSA-P256-SHA256", "key_id": "UT", "value": "AAAA"}}
		check_message(copy.deepcopy(env))
		bad = copy.deepcopy(env)
		bad["payload"]["versions"][0]["version"] = 0
		with self.assertRaises(ExchangeRejected) as e:
			check_message(bad)
		self.assertEqual(e.exception.code, "E04")
		draft = copy.deepcopy(env)
		draft["payload"]["versions"][0]["approval"]["published_at"] = "2026-12-01T09:30:00Z"
		with self.assertRaises(ExchangeRejected) as e:
			check_message(draft)
		self.assertEqual(e.exception.code, "E12")


	def test_civ_is_priced_on_its_own_without_a_base(self):
		"""CIV is an entitlement category of its own: its version has no
		base, takes no derived discount, and sells at its own approved price."""
		self.plans["CIV"] = frappe.get_doc({
			"doctype": "Rate Plan", "property": self.prop, "rate_plan_name": "CIV BB",
			"code": "CIV-BB", "modifier_type": "Percent", "modifier_value": 0,
		}).insert(ignore_permissions=True).name
		self.approved("CIV")
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["CIV"],
		                       meal_plan=self.meal, auto_price=1)
		nights = res.night_rates
		self.assertTrue(nights)
		self.assertEqual({(r.entitlement_category, r.policy_discount_minor, r.price_status)
		                  for r in nights}, {("CIV", 0, "reference")})
		self.assertEqual({r.base_minor for r in nights}, {r.reference_minor for r in nights})

	def test_a_restaurant_charge_outside_the_package_takes_no_category_discount(self):
		"""An RPO guest's restaurant bill posts at its full price: the 20% is on
		the room (and the package meals where decided), never on the outlets."""
		from kamra.api import add_folio_charge
		from kamra.tests.audit_fixtures import guest_folio
		self.po_and_rpo(discount_package_meals=1, decision_ref="QR-30/2027")
		res = make_reservation(self.prop, self.rt, CI, CO, rate_plan=self.plans["RPO"],
		                       meal_plan=self.meal, auto_price=1, status="Checked In",
		                       room=make_room(self.prop, self.rt, "451"))
		from kamra.folio import open_folio
		folio = guest_folio(res.name) or open_folio(res)
		add_folio_charge(folio, "Food & Beverage", "UT dinner", 350, posting_date=CI,
		                 reservation=res.name)
		got = frappe.get_all("Folio Charge", filters={"parent": folio, "charge_type": "Food & Beverage"},
		                     pluck="amount")
		self.assertEqual([float(a) for a in got], [350.0])


def quote_for(case, plan, ci, co):
	from kamra.pricing import quote
	return quote(case.prop, case.rt, ci, co, adults=2, meal_plan=case.meal,
	             rate_plan=case.plans[plan], check_restrictions=False)
