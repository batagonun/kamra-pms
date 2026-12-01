# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from kamra.hk_layout import SUPERVISOR_MAX_LEVEL, same_property


class HKSupervisionGroup(Document):
	def validate(self):
		same_property(self, ("supervisor", "HK Staff"))
		if self.supervisor:
			grade = frappe.db.get_value("HK Staff", self.supervisor, "grade")
			level = frappe.db.get_value("HK Grade", grade, "level") if grade else None
			if level is None or int(level) > SUPERVISOR_MAX_LEVEL:
				frappe.throw(_("{0} is not at a supervisor grade (level {1} or higher).").format(
					frappe.db.get_value("HK Staff", self.supervisor, "full_name"), SUPERVISOR_MAX_LEVEL))
		before = self.get_doc_before_save()
		if before and before.group_type != self.group_type and \
				frappe.db.exists("HK Section", {"supervision_group": self.name}):
			frappe.throw(_("Move the sections out of group {0} before changing its type.").format(self.group_name))

	def on_trash(self):
		frappe.db.set_value("HK Section", {"supervision_group": self.name}, "supervision_group", None)
