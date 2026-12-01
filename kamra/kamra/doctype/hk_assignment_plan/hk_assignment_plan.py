# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class HKAssignmentPlan(Document):
	def validate(self):
		from kamra.hk_assignment import validate_plan
		validate_plan(self)

	def on_trash(self):
		if self.status != "Draft":
			frappe.throw(_("Only a draft plan can be deleted. End an approved plan instead."))
