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
		for f in ("prepared_by", "prepared_on", "reviewed_by", "reviewed_on",
		          "approved_by", "approved_on", "content_hash", "retired_by"):
			self.set(f, None)
		last = frappe.db.get_value("Rate Plan Version", {"rate_plan": self.rate_plan},
		                           "max(version_no)") or 0
		self.version_no = int(last) + 1

	def validate(self):
		before = None if self.is_new() else self.get_doc_before_save()
		if before and before.status in ("Approved", "Retired"):
			self._only_retirement(before)
			return
		if before and before.status == "Reviewed" and self.status == "Draft" \
				and not self.flags.get("sent_back"):
			frappe.throw(_("A reviewed version goes back to draft only through Send back."))
		from kamra.rate_versions import _CONTENT
		edited = before and any(str(self.get(f) or "") != str(before.get(f) or "")
		                        for f in _CONTENT if f != "version_no")
		if edited and before.status == "Reviewed":
			frappe.throw(_("A reviewed version is not edited: send it back first."))
		if edited and before.prepared_by and self.prepared_by == before.prepared_by:
			# what was sent for review changed: it is sent again
			self.prepared_by = self.prepared_on = None
		self._check_plan()
		self._check_derivation()
		self._check_contract()
		self._check_flags()
		if self.valid_to and str(self.valid_to) < str(self.valid_from):
			frappe.throw(_("Valid To is before Valid From."))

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
				["property", "category", "meal_plan_code", "usage", "status"], as_dict=True)
			if not base:
				frappe.throw(_("Base version {0} not found.").format(self.base_version))
			if base.property != self.property:
				frappe.throw(_("A plan cannot derive from another hotel's plan."))
			if base.category != cat.derived_from:
				frappe.throw(_("{0} derives from {1}, not from {2}.")
				             .format(self.category, cat.derived_from, base.category))
			if base.meal_plan_code != self.meal_plan_code or base.usage != self.usage:
				frappe.throw(_("The base version is for another meal plan or usage."))
			if base.status != "Approved":
				frappe.throw(_("A plan derives only from an approved version."))
			if self.is_new() and not int(self.discount_bp or 0):
				# the category's discount (RPO 20%); the version's value governs after
				self.discount_bp = cat.default_discount_bp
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
