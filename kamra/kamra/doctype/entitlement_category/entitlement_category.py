# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class EntitlementCategory(Document):
	"""A code of the shared dictionary (contract 2.1). Add, edit and disable
	from the list; a code in use is disabled, never deleted."""

	def before_naming(self):
		self.code = (self.code or "").strip().upper()

	def validate(self):
		self.code = (self.code or "").strip().upper()
		if not self.is_new() and self.has_value_changed("code"):
			frappe.throw(_("A category's code never changes. Add a new category instead."))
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

	def on_trash(self):
		if in_use(self.name):
			frappe.throw(_("Category {0} is in use: disable it instead. It stays valid in history.")
			             .format(self.name))


def in_use(code: str) -> bool:
	return bool(frappe.db.exists("Rate Plan Version", {"category": code})
	            or frappe.db.exists("Reservation Night Rate", {"entitlement_category": code})
	            or frappe.db.exists("Entitlement Category", {"derived_from": code}))
