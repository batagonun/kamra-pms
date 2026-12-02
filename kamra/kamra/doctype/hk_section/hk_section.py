# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from kamra.hk_layout import same_property


class HKSection(Document):
	def validate(self):
		self.section_code = (self.section_code or "").strip()
		if not self.section_code:
			frappe.throw(_("Give the section a code, for example 3-A."))
		same_property(self, ("building", "HK Building"), ("floor", "Floor"),
		              ("supervision_group", "HK Supervision Group"), ("default_shift", "HK Shift"))
		if self.supervision_group:
			gtype = frappe.db.get_value("HK Supervision Group", self.supervision_group, "group_type")
			if gtype and gtype != self.section_type:
				frappe.throw(_("Section {0} holds {1} but group {2} supervises {3}.").format(
					self.section_code, _(self.section_type), self.supervision_group, _(gtype)))
		before = self.get_doc_before_save()
		if before and before.section_type != self.section_type:
			other = "HK Section Room" if before.section_type == "Rooms" else "HK Area"
			if frappe.db.exists(other, {"section": self.name}):
				frappe.throw(_("Empty section {0} before changing its type.").format(self.section_code))

	def on_trash(self):
		frappe.db.delete("HK Section Room", {"section": self.name})
		frappe.db.set_value("HK Area", {"section": self.name}, "section", None)
