"""Rate plan versions under the organisation's rules (phase 3, step 3).

Prepared, reviewed and approved by three different people; an approved
version is frozen and never goes back to draft; derived plans hang on an
approved base version of the same hotel, meal plan and usage; approved
versions of one scope never overlap; the discount on package meals or
extras needs a decision number; retiring a base retires what derives from
it; a used category or version is disabled or retired, never deleted.
Synthetic data only."""

from __future__ import annotations

import frappe
from frappe.tests import IntegrationTestCase

from kamra import rate_versions as rv
from kamra.entitlement_categories import seed_categories
from kamra.tests.audit_fixtures import ensure_user

PREP, REV, APP = "rpv.prep@test.local", "rpv.review@test.local", "rpv.approve@test.local"


class RatePlanVersionTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- test fixture
		seed_categories()
		ensure_user(PREP, ["Revenue Manager"])
		ensure_user(REV, ["Finance"])
		ensure_user(APP, ["Hotel Admin"])
		self.a = self.hotel("A")
		self.b = self.hotel("B")

	def tearDown(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- test fixture teardown

	def hotel(self, tag):
		prop = frappe.get_doc({"doctype": "Property",
		                       "property_name": f"UT RPV {tag} " + frappe.generate_hash(length=6)}
		                      ).insert(ignore_permissions=True).name
		# a room type, so each base version has prices to freeze (kamra.price_book)
		from kamra.tests.audit_fixtures import make_room_type
		make_room_type(prop, "DBL", base_price=1000, base_occupancy=2)
		plans = {}
		for code in ("PO", "GAF", "RPO", "TA"):
			plans[code] = frappe.get_doc({"doctype": "Rate Plan", "property": prop,
			                              "rate_plan_name": f"{code}-BB", "code": f"{code}-BB",
			                              "modifier_type": "Percent", "modifier_value": 0}
			                             ).insert(ignore_permissions=True).name
		return frappe._dict(name=prop, plans=plans)

	def version(self, hotel, cat, **kw):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		doc = frappe.get_doc({"doctype": "Rate Plan Version", "property": hotel.name,
		                      "rate_plan": hotel.plans[cat], "category": cat,
		                      "meal_plan_code": "BB", "usage": "STAY",
		                      "valid_from": "2027-01-01", "valid_to": "2027-12-31", **kw})
		return doc.insert(ignore_permissions=True)

	def as_user(self, user):
		frappe.set_user(user)  # nosemgrep: frappe-setuser -- the step's own person

	def approved(self, hotel, cat, **kw):
		doc = self.version(hotel, cat, **kw)
		self.as_user(PREP)
		rv.submit_for_review(doc.name)
		self.as_user(REV)
		rv.review(doc.name)
		self.as_user(APP)
		rv.approve(doc.name)
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		return frappe.get_doc("Rate Plan Version", doc.name)

	# the dictionary -----------------------------------------------------
	def test_the_shared_categories_are_seeded(self):
		rpo = frappe.get_doc("Entitlement Category", "RPO")
		self.assertEqual((rpo.pricing_rule, rpo.derived_from, rpo.default_discount_bp),
		                 ("Derived", "PO", 2000))
		self.assertEqual(frappe.db.get_value("Entitlement Category", "TRN", "status"), "Proposed")
		self.assertEqual(frappe.db.get_value("Entitlement Category", "FOR", "kind"), "Historic")

	def test_a_category_in_use_is_disabled_not_deleted(self):
		self.version(self.a, "PO")
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Entitlement Category", "PO", ignore_permissions=True)
		new = frappe.get_doc({"doctype": "Entitlement Category", "code": "ut1",
		                      "category_name": "UT", "kind": "Entitlement",
		                      "pricing_rule": "Independent"}).insert(ignore_permissions=True)
		self.assertEqual(new.name, "UT1")
		frappe.delete_doc("Entitlement Category", "UT1", ignore_permissions=True)
		self.assertFalse(frappe.db.exists("Entitlement Category", "UT1"))

	# three people --------------------------------------------------------
	def test_three_different_people_approve_a_version(self):
		doc = self.version(self.a, "PO")
		self.as_user(PREP)
		rv.submit_for_review(doc.name)
		with self.assertRaises(frappe.PermissionError):
			rv.review(doc.name)  # the preparer cannot review
		self.as_user(REV)
		rv.review(doc.name)
		with self.assertRaises(frappe.PermissionError):
			rv.approve(doc.name)  # Finance holds no approve permission by default
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		ensure_user(REV, ["Finance", "Hotel Admin"])
		self.as_user(REV)
		with self.assertRaises(frappe.PermissionError):
			rv.approve(doc.name)  # holds it now, but reviewed it
		self.as_user(APP)
		out = rv.approve(doc.name)
		self.assertEqual(out["status"], "Approved")
		doc.reload()
		self.assertEqual((doc.prepared_by, doc.reviewed_by, doc.approved_by), (PREP, REV, APP))
		self.assertEqual(doc.content_hash, rv.content_hash(doc))

	def test_an_approved_version_is_frozen(self):
		doc = self.approved(self.a, "PO")
		doc.discount_bp = 100
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		doc.reload()
		doc.status = "Draft"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Rate Plan Version", doc.name, ignore_permissions=True)

	def test_a_reviewed_version_is_sent_back_not_edited(self):
		doc = self.version(self.a, "PO")
		self.as_user(PREP)
		rv.submit_for_review(doc.name)
		self.as_user(REV)
		rv.review(doc.name)
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		doc.reload()
		doc.valid_to = "2027-06-30"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		self.as_user(REV)
		rv.send_back(doc.name, "dates")
		self.assertEqual(frappe.db.get_value("Rate Plan Version", doc.name, "status"), "Draft")

	# derivation ------------------------------------------------------------
	def test_rpo_derives_from_an_approved_po_of_the_same_hotel(self):
		draft_po = self.version(self.a, "PO")
		with self.assertRaises(frappe.ValidationError):
			self.version(self.a, "RPO", base_version=draft_po.name)  # not approved
		po_b = self.approved(self.b, "PO")
		with self.assertRaises(frappe.ValidationError):
			self.version(self.a, "RPO", base_version=po_b.name)  # another hotel
		po_a = self.approved(self.a, "PO", valid_from="2028-01-01", valid_to="2028-12-31")
		with self.assertRaises(frappe.ValidationError):
			self.version(self.a, "RPO", base_version=po_a.name)  # outside the base's dates
		rpo = self.version(self.a, "RPO", base_version=po_a.name,
		                   valid_from="2028-01-01", valid_to="2028-12-31")
		self.assertEqual(rpo.discount_bp, 2000)
		with self.assertRaises(frappe.ValidationError):
			self.version(self.a, "RPO", base_version=po_a.name, discount_bp=1500,
			             valid_from="2028-01-01", valid_to="2028-12-31")  # the category sets 20%
		with self.assertRaises(frappe.ValidationError):
			self.version(self.a, "RPO")  # no base

	def test_the_extra_discounts_need_a_decision_number(self):
		po = self.approved(self.a, "PO")
		for flag in ("discount_package_meals", "discount_extras"):
			with self.assertRaises(frappe.ValidationError):
				self.version(self.a, "RPO", base_version=po.name, **{flag: 1})
			ok = self.version(self.a, "RPO", base_version=po.name, decision_ref="UT-1/2027",
			                  **{flag: 1})
			self.assertTrue(ok.get(flag))
		with self.assertRaises(frappe.ValidationError):
			self.version(self.a, "GAF", base_version=po.name, discount_extras=1,
			             decision_ref="UT-2")  # GAF has no discount to extend

	def test_a_plain_save_cannot_approve_or_retire(self):
		doc = self.version(self.a, "PO")
		doc.status = "Approved"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		approved = self.approved(self.a, "PO", valid_from="2029-01-01", valid_to="2029-12-31")
		approved.status = "Retired"
		with self.assertRaises(frappe.ValidationError):
			approved.save(ignore_permissions=True)

	def test_a_proposed_category_is_not_approved(self):
		party = frappe.get_doc({"doctype": "Corporate Account",
		                        "company_name": "UT Training " + frappe.generate_hash(length=4)}
		                       ).insert(ignore_permissions=True).name
		draft = self.version(self.a, "TA", category="TRN", contract_party=party,
		                     contract_from="2027-01-01", contract_to="2027-12-31")
		self.as_user(PREP)
		rv.submit_for_review(draft.name)
		self.as_user(REV)
		with self.assertRaises(frappe.ValidationError):
			rv.review(draft.name)  # TRN is proposed in the category list

	def test_approved_versions_of_one_scope_do_not_overlap(self):
		self.approved(self.a, "PO")
		with self.assertRaises(frappe.ValidationError):
			self.approved(self.a, "PO", valid_from="2027-06-01", valid_to="2028-05-31")
		self.approved(self.a, "PO", valid_from="2028-01-01", valid_to=None)

	def test_retiring_a_base_retires_what_derives_from_it(self):
		po = self.approved(self.a, "PO")
		rpo = self.approved(self.a, "RPO", base_version=po.name)
		gaf = self.approved(self.a, "GAF", base_version=po.name)
		self.as_user(APP)
		rv.retire(po.name, valid_to="2027-06-30", reason="UT shortened")
		for name in (po.name, rpo.name, gaf.name):
			self.assertEqual(str(frappe.db.get_value("Rate Plan Version", name, "valid_to")),
			                 "2027-06-30")
		rv.retire(po.name, reason="UT retired")
		for name in (po.name, rpo.name, gaf.name):
			self.assertEqual(frappe.db.get_value("Rate Plan Version", name, "status"), "Retired")

	def test_a_contract_plan_needs_its_party_and_dates(self):
		with self.assertRaises(frappe.ValidationError):
			self.version(self.a, "TA")
		with self.assertRaises(frappe.ValidationError):
			self.version(self.a, "PO", contract_party="X")
