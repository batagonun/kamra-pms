# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class HKDailyAssignment(Document):
	def validate(self):
		from kamra.hk_assignment import validate_daily
		validate_daily(self)

	def on_update(self):
		# open area tasks follow a change of person on an areas section
		if self.section and self.has_value_changed("staff") and frappe.db.get_value(
				"HK Section", self.section, "section_type") == "Areas":
			from kamra.hk_areas import refresh_staff
			refresh_staff(self.property, self.work_date, self.section)
