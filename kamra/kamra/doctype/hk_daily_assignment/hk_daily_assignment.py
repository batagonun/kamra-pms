# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class HKDailyAssignment(Document):
	def validate(self):
		from kamra.hk_assignment import validate_daily
		validate_daily(self)
