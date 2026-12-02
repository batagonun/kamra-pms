# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class HKGrade(Document):
	def validate(self):
		self.grade_code = (self.grade_code or "").strip().upper()
		if not 1 <= int(self.level or 0) <= 9:
			frappe.throw(_("The level runs from 1 (head of department) to 9."))
		if (self.credit_quota or 0) < 0 or (self.room_quota or 0) < 0:
			frappe.throw(_("Quotas can't be negative."))

	def on_trash(self):
		if frappe.db.exists("HK Staff", {"grade": self.name}):
			frappe.throw(_("Staff still hold grade {0}. Disable it instead.").format(self.grade_name))
