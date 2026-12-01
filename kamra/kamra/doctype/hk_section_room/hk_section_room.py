# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from kamra.hk_layout import same_property


class HKSectionRoom(Document):
	def validate(self):
		same_property(self, ("section", "HK Section"), ("room", "Room"))
		if frappe.db.get_value("HK Section", self.section, "section_type") != "Rooms":
			frappe.throw(_("Section {0} is for areas, not rooms.").format(self.section))
