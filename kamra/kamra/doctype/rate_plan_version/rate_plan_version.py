# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

# what an Approved or Retired version can still change: nothing but the
# retirement itself (status, valid_to shortened, retired_by)
_FROZEN_OK = {"status", "valid_to", "retired_by", "modified", "modified_by", "notes"}


class RatePlanVersion(Document):
	"""One version of a rate plan's policy, prepared, reviewed and approved
	by three different people (kamra.rate_versions). Approved is final: a
	change is a new version."""

	def before_insert(self):
		self.status = "Draft"
		if self.flags.get("from_central"):
			self.status = "Received"  # kamra.rate_versions.receive_central
		else:
			for f in ("prepared_by", "prepared_on", "reviewed_by", "reviewed_on",
			          "approved_by", "approved_on", "content_hash", "retired_by",
			          "price_book", "price_book_hash", "central_ref", "central_approval",
			          "received_on", "exception_reason"):
				self.set(f, None)
			self.price_source = "Local"
		last = frappe.db.sql(
			"SELECT MAX(version_no) FROM `tabRate Plan Version` WHERE rate_plan = %s",
			self.rate_plan)[0][0] or 0
		self.version_no = int(last) + 1

	def validate(self):
		before = None if self.is_new() else self.get_doc_before_save()
		self._steps_only_through_the_endpoints(before)
		self._check_category()
		if before and before.status in ("Approved", "Retired"):
			self._only_retirement(before)
			return
		if before and before.status == "Reviewed" and self.status == "Draft" \
				and not self.flags.get("sent_back"):
			frappe.throw(_("A reviewed version goes back to draft only through Send back."))
		from kamra.rate_versions import _CONTENT
		edited = before and any(str(self.get(f) or "") != str(before.get(f) or "")
		                        for f in _CONTENT if f != "version_no")
		if edited and before.status in ("Reviewed", "Proposed", "Received"):
			frappe.throw(_("A {0} version is not edited: send it back first.")
			             .format(_(before.status).lower()))
		if edited and before.prepared_by and self.prepared_by == before.prepared_by:
			# what was sent for review changed: it is sent again
			self.prepared_by = self.prepared_on = None
		self._check_plan()
		self._check_derivation()
		self._check_contract()
		self._check_flags()
		if self.valid_to and str(self.valid_to) < str(self.valid_from):
			frappe.throw(_("Valid To is before Valid From."))

	def _steps_only_through_the_endpoints(self, before):
		"""Status, the three people, the hash and the retirement change only
		through kamra.rate_versions (prepare, review, approve, retire), which
		check who may and that they are three different people. A plain save,
		from the form or REST, cannot approve or retire a version."""
		if self.flags.get("version_step") or not before:
			return
		guarded = ("status", "prepared_by", "prepared_on", "reviewed_by", "reviewed_on",
		           "approved_by", "approved_on", "content_hash", "retired_by", "valid_to",
		           "price_book", "price_book_hash", "price_source", "central_ref",
		           "central_approval", "received_on", "exception_reason")
		changed = [f for f in guarded if str(self.get(f) or "") != str(before.get(f) or "")]
		if before.status == "Draft":
			changed = [f for f in changed if f != "valid_to"]  # a draft's dates are its own
		if changed:
			frappe.throw(_("{0} changes only through the version steps (send for review, "
			               "review, approve, retire).").format(", ".join(changed)))

	def _check_category(self):
		"""The category's own rules, from the shared list: a disabled or proposed
		category gets no new or approved version; a contract category needs
		its party (kamra.entitlement_pricing reads the kind too)."""
		cat = frappe.db.get_value("Entitlement Category", self.category,
		                          ["status", "kind"], as_dict=True)
		if not cat:
			frappe.throw(_("Unknown category {0}.").format(self.category))
		if cat.status != "Approved" and self.status in ("Reviewed", "Proposed", "Approved"):
			frappe.throw(_("Category {0} is {1}: it is approved in the category list before "
			               "a price version of it is.").format(self.category, _(cat.status)))
		from kamra.entitlement_categories import available, check_links
		if self.status in ("Reviewed", "Proposed", "Approved"):
			ok, why = available(self.category, self.property)
			if not ok:
				frappe.throw(why)
		check_links(self.category, self.rate_plan, self.contract_party)

	def _only_retirement(self, before):
		changed = {df.fieldname for df in self.meta.fields
		           if df.fieldname and str(self.get(df.fieldname) or "") != str(before.get(df.fieldname) or "")}
		if changed - _FROZEN_OK:
			frappe.throw(_("An approved version cannot be changed ({0}). Make a new version.")
			             .format(", ".join(sorted(changed - _FROZEN_OK))))
		if before.status == "Retired" and self.status != "Retired":
			frappe.throw(_("A retired version stays retired."))
		if self.status not in ("Approved", "Retired"):
			frappe.throw(_("An approved version cannot go back to draft or review."))
		if before.valid_to and (not self.valid_to or str(self.valid_to) > str(before.valid_to)):
			frappe.throw(_("An approved version can be shortened, not lengthened."))

	def _check_plan(self):
		prop = frappe.db.get_value("Rate Plan", self.rate_plan, "property")
		if prop != self.property:
			frappe.throw(_("Rate plan {0} belongs to another hotel.").format(self.rate_plan))

	def _check_derivation(self):
		cat = frappe.get_cached_doc("Entitlement Category", self.category)
		if cat.pricing_rule == "Derived":
			if not self.base_version:
				frappe.throw(_("{0} derives from {1}: choose the approved {1} version.")
				             .format(self.category, cat.derived_from))
			base = frappe.db.get_value(
				"Rate Plan Version", self.base_version,
				["property", "category", "meal_plan_code", "usage", "status",
				 "valid_from", "valid_to"], as_dict=True)
			if not base:
				frappe.throw(_("Base version {0} not found.").format(self.base_version))
			if base.property != self.property:
				frappe.throw(_("A plan cannot derive from another hotel's plan."))
			if base.category != cat.derived_from:
				frappe.throw(_("{0} derives from {1}, not from {2}.")
				             .format(self.category, cat.derived_from, base.category))
			if base.meal_plan_code != self.meal_plan_code or base.usage != self.usage:
				frappe.throw(_("The base version is for another meal plan or usage."))
			# a version received from WAFY may name its base received with it
			ok = ("Approved", "Received") if self.status == "Received" else ("Approved",)
			if base.status not in ok:
				frappe.throw(_("A plan derives only from an approved version."))
			# no derived price without a base price: the version lies inside its base's dates
			if str(self.valid_from) < str(base.valid_from) or (base.valid_to and (
					not self.valid_to or str(self.valid_to) > str(base.valid_to))):
				frappe.throw(_("The version runs outside its base version's dates ({0} to {1}).")
				             .format(base.valid_from, base.valid_to or _("open")))
			if self.is_new() and not int(self.discount_bp or 0):
				self.discount_bp = cat.default_discount_bp
			# the category sets the discount (GAF 0, RPO 20%): a version does not change it
			if int(self.discount_bp or 0) != int(cat.default_discount_bp or 0):
				frappe.throw(_("{0} takes {1}% off by the category list; a version cannot set another discount.")
				             .format(self.category, int(cat.default_discount_bp or 0) / 100))
		else:
			if self.base_version:
				frappe.throw(_("{0} has its own prices: it takes no base version.")
				             .format(self.category))
			if int(self.discount_bp or 0):
				frappe.throw(_("Only a derived plan carries a discount."))
		if not 0 <= int(self.discount_bp or 0) < 10000:
			frappe.throw(_("The discount is in basis points, from 0 to 9999."))

	def _check_contract(self):
		kind = frappe.db.get_value("Entitlement Category", self.category, "kind")
		if kind == "Contract":
			if not self.contract_party:
				frappe.throw(_("A contract plan needs its contract party."))
			if not (self.contract_from and self.contract_to):
				frappe.throw(_("A contract plan needs the contract's dates."))
		elif self.contract_party:
			frappe.throw(_("Only a contract category takes a contract party."))

	def _check_flags(self):
		allows = frappe.db.get_value("Entitlement Category", self.category,
		                             ["allows_package_meal_discount", "allows_extras_discount"], as_dict=True) or {}
		if self.status == "Received":
			allows = {"allows_package_meal_discount": 1, "allows_extras_discount": 1}  # WAFY decided
		if self.discount_package_meals and not allows.get("allows_package_meal_discount"):
			frappe.throw(_("Category {0} does not extend its discount to the package meals (category list).")
			             .format(self.category))
		if self.discount_extras and not allows.get("allows_extras_discount"):
			frappe.throw(_("Category {0} does not extend its discount to the extras (category list).")
			             .format(self.category))
		if (self.discount_package_meals or self.discount_extras) and not (self.decision_ref or "").strip():
			frappe.throw(_("Discounting the package meals or the extras needs the decision number."))
		if (self.discount_package_meals or self.discount_extras) and not int(self.discount_bp or 0):
			frappe.throw(_("Only a plan with a discount can extend it to meals or extras."))

	def on_trash(self):
		if self.status != "Draft" or self.approved_by:
			frappe.throw(_("Only a draft that was never approved can be deleted. Retire this one."))
		if frappe.db.exists("Rate Plan Version", {"base_version": self.name}) or \
				frappe.db.exists("Reservation Night Rate", {"rate_plan_version": self.name}):
			frappe.throw(_("This version is in use. Retire it instead."))
