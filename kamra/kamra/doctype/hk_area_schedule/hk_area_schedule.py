# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from kamra.hk_layout import same_property


class HKAreaSchedule(Document):
	def validate(self):
		self.task_name = (self.task_name or "").strip()
		same_property(self, ("area", "HK Area"), ("shift", "HK Shift"))
		if self.frequency == "Weekly" and not self.weekday:
			frappe.throw(_("Choose the day of the week."))
		if self.frequency == "Monthly" and not (1 <= int(self.day_of_month or 0) <= 28):
			frappe.throw(_("The day of the month is 1 to 28, so it falls in every month."))
		if self.frequency != "Weekly":
			self.weekday = None
		if self.frequency != "Monthly":
			self.day_of_month = 0
		if self.frequency == "Every shift":
			self.shift = None
		if (self.standard_minutes or 0) < 0:
			frappe.throw(_("Minutes can't be negative."))
