# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from kamra.hk_layout import same_property


class HKArea(Document):
	def validate(self):
		self.area_name = (self.area_name or "").strip()
		same_property(self, ("building", "HK Building"), ("floor", "Floor"), ("section", "HK Section"))
		if self.section and frappe.db.get_value("HK Section", self.section, "section_type") != "Areas":
			frappe.throw(_("Section {0} is for rooms. Put the area in an areas section.").format(self.section))
		if bool(self.linked_doctype) != bool(self.linked_name):
			if not self.linked_name:
				self.linked_doctype = None
			else:
				frappe.throw(_("Choose what the area is linked to."))
		if self.linked_doctype:
			if frappe.db.get_value(self.linked_doctype, self.linked_name, "property") != self.property:
				frappe.throw(_("{0} {1} belongs to another property.").format(
					_(self.linked_doctype), self.linked_name))
		if (self.area_sqm or 0) < 0 or (self.standard_minutes or 0) < 0:
			frappe.throw(_("Area and minutes can't be negative."))
