# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class RoomNightStatus(Document):
	"""History: written once by the night audit, never changed afterwards."""

	def before_naming(self):
		self.night_key = f"{self.room}:{self.business_date}"

	def validate(self):
		if not self.is_new():
			frappe.throw(_("A closed night's room status is history and cannot be changed."))

	def on_trash(self):
		frappe.throw(_("A closed night's room status is history and cannot be deleted."))
