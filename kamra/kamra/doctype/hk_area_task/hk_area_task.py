# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from kamra.hk_layout import same_property


class HKAreaTask(Document):
	def validate(self):
		same_property(self, ("area", "HK Area"), ("shift", "HK Shift"), ("staff", "HK Staff"))
		if not self.section or not self.area_name:
			a = frappe.db.get_value("HK Area", self.area, ["area_name", "section"], as_dict=True) or {}
			self.area_name = self.area_name or a.get("area_name")
			self.section = self.section or a.get("section")
		if not self.frequency:
			self.frequency = "Extra"
		if (self.actual_minutes or 0) < 0 or (self.standard_minutes or 0) < 0:
			frappe.throw(_("Minutes can't be negative."))
