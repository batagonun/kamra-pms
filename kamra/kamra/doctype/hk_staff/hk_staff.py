# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

from kamra.hk_layout import same_property


class HKStaff(Document):
	def validate(self):
		self.full_name = (self.full_name or "").strip()
		same_property(self, ("grade", "HK Grade"), ("usual_shift", "HK Shift"))
		if self.user:
			clash = frappe.db.get_value("HK Staff", {"property": self.property, "user": self.user,
			                                         "name": ("!=", self.name)}, "full_name")
			if clash:
				frappe.throw(_("Login {0} is already used by {1}.").format(self.user, clash))
		if self.start_date and self.end_date and getdate(self.end_date) < getdate(self.start_date):
			frappe.throw(_("The leaving date is before the start date."))
		if self.end_date and getdate(self.end_date) <= getdate():
			self.active = 0
		if (self.credit_quota or 0) < 0:
			frappe.throw(_("Credits can't be negative."))
