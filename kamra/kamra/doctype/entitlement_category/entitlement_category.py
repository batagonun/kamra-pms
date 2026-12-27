# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

# the contract's pattern for a category code (rate_catalog 0.4, categories.code)
CODE = re.compile(r"^[A-Z][A-Z0-9_]{1,15}$")
# what a category's status changes through: the steps in
# kamra.entitlement_categories, never a plain save
_STEP_FIELDS = ("status", "source", "approved_by", "approved_on", "status_reason")
# what decides a price: fixed once a category is in use (make a new one)
_PRICING_FIELDS = ("kind", "pricing_rule", "derived_from", "default_discount_bp")


class EntitlementCategory(Document):
	"""A code of the shared dictionary (contract 2.1). Add, edit, disable and
	re-enable from the categories screen; a code in use is disabled, never
	deleted. Every change is written to the audit log."""

	def before_naming(self):
		self.code = (self.code or "").strip().upper()

	def before_insert(self):
		if not (self.flags.seeding or self.flags.from_central):
			# a new category starts proposed: a second person approves it
			# (or WAFY does, where it approves the prices)
			self.status = "Proposed"
			self.source = "Local"
			self.approved_by = self.approved_on = None
		self.proposed_by = self.proposed_by or frappe.session.user
		self.proposed_on = self.proposed_on or now_datetime()

	def validate(self):
		self.code = (self.code or "").strip().upper()
		if not CODE.match(self.code):
			frappe.throw(_("A category code is 2 to 16 capital letters, digits or _, starting "
			               "with a letter (as WAFY reads it)."))
		self.category_name = (self.category_name or "").strip()
		if not self.category_name:
			frappe.throw(_("A category needs its name."))
		twin = frappe.db.sql("""SELECT name FROM `tabEntitlement Category`
			WHERE LOWER(category_name) = LOWER(%s) AND name != %s LIMIT 1""",
			(self.category_name, self.name or ""))
		if twin:
			frappe.throw(_("Category {0} already has the name {1}.").format(twin[0][0], self.category_name))
		before = None if self.is_new() else self.get_doc_before_save()
		if before:
			self._check_change(before)
		self._check_rule()
		self._check_links()

	def _check_change(self, before):
		if self.has_value_changed("code"):
			frappe.throw(_("A category's code never changes. Add a new category instead."))
		if not (self.flags.category_step or self.flags.from_central):
			moved = [f for f in _STEP_FIELDS if str(self.get(f) or "") != str(before.get(f) or "")]
			if moved:
				frappe.throw(_("{0} changes only through the category's steps (approve, disable, "
				               "enable).").format(", ".join(moved)))
			if before.source == "WAFY":
				changed = [f for f in ("category_name", "abbr", "eligibility", *_PRICING_FIELDS)
				           if str(self.get(f) or "") != str(before.get(f) or "")]
				if changed:
					frappe.throw(_("Category {0} comes from WAFY: {1} changes there, and reaches "
					               "this hotel with the next catalogue.").format(self.name, ", ".join(changed)))
		if not self.flags.from_central:
			changed = [f for f in _PRICING_FIELDS if str(self.get(f) or "") != str(before.get(f) or "")]
			if changed and in_use(self.name):
				frappe.throw(_("Category {0} is in use: {1} decides its prices and stays as it is. "
				               "Add a new category instead.").format(self.name, ", ".join(changed)))

	def _check_rule(self):
		if (self.kind == "Contract") != (self.pricing_rule == "Contract"):
			frappe.throw(_("A contract category is priced by its contract, and only a contract "
			               "category is."))
		if self.pricing_rule == "Derived":
			if not self.derived_from:
				frappe.throw(_("A derived category needs the category it derives from."))
			if self.derived_from == self.name:
				frappe.throw(_("A category cannot derive from itself."))
			seen, parent = {self.name}, self.derived_from
			while parent:
				if parent in seen:
					frappe.throw(_("These categories derive from each other in a loop."))
				seen.add(parent)
				parent = frappe.db.get_value("Entitlement Category", parent, "derived_from")
			bp = int(self.default_discount_bp or 0)
			if not 0 <= bp < 10000:
				frappe.throw(_("The discount is in basis points, from 0 to 9999."))
		else:
			self.derived_from = None
			self.default_discount_bp = 0
		if (self.allows_package_meal_discount or self.allows_extras_discount) and not (
				self.pricing_rule == "Derived" and int(self.default_discount_bp or 0)):
			frappe.throw(_("Only a derived category with a discount can extend it to the package "
			               "meals or the extras."))

	def _check_links(self):
		seen = set()
		for row in self.properties:
			if row.property in seen:
				frappe.throw(_("Hotel {0} is listed twice.").format(row.property))
			seen.add(row.property)
		if self.contract_parties and self.kind != "Contract":
			frappe.throw(_("Only a contract category is linked to contract parties."))
		if len({r.rate_plan for r in self.rate_plans}) != len(self.rate_plans):
			frappe.throw(_("A rate plan is listed twice."))
		if len({r.contract_party for r in self.contract_parties}) != len(self.contract_parties):
			frappe.throw(_("A contract party is listed twice."))

	def after_insert(self):
		_audit("entitlement_category_added", self, None)

	def on_update(self):
		if self.flags.in_insert:
			return
		before = self.get_doc_before_save()
		if before and self.flags.category_step:
			return  # the step writes its own entry, with its reason
		if before:
			_audit("entitlement_category_edited", self, before)

	def on_trash(self):
		# the audit log keeps the category's story after it is deleted
		self.ignore_linked_doctypes = ("Agent Action Log",)
		if in_use(self.name):
			frappe.throw(_("Category {0} is in use: disable it instead. It stays valid in history.")
			             .format(self.name))
		_audit("entitlement_category_deleted", self, self)


def snapshot(doc) -> dict:
	keep = ("code", "category_name", "abbr", "kind", "pricing_rule", "derived_from",
	        "default_discount_bp", "status", "source", "eligibility", "requires_proof",
	        "allows_package_meal_discount", "allows_extras_discount", "sort_order")
	out = {k: doc.get(k) for k in keep}
	out["properties"] = [{"property": r.property, "status": r.status} for r in doc.get("properties") or []]
	out["rate_plans"] = [r.rate_plan for r in doc.get("rate_plans") or []]
	out["contract_parties"] = [r.contract_party for r in doc.get("contract_parties") or []]
	return out


def _audit(action: str, doc, before, property: str | None = None, reason: str = ""):
	from kamra.savings import log_action
	after = snapshot(doc) if action != "entitlement_category_deleted" else None
	was = snapshot(before) if before is not None else None
	if was is not None and after is not None:
		diff = {k: [was[k], after[k]] for k in after if was.get(k) != after.get(k)}
		if not diff:
			return
		reason = reason or ", ".join(sorted(diff))
	log_action(action, "Entitlement Category", doc.name, property=property, rationale=reason,
	           before_snapshot=was, after_snapshot=after)


def in_use(code: str) -> bool:
	return bool(frappe.db.exists("Rate Plan Version", {"category": code})
	            or frappe.db.exists("Reservation Night Rate", {"entitlement_category": code})
	            or frappe.db.exists("Price Exception", {"category": code})
	            or frappe.db.exists("Entitlement Category", {"derived_from": code}))
