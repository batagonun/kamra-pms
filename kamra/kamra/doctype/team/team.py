import frappe
from frappe import _
from frappe.model.document import Document


class Team(Document):
	def validate(self):
		"""A team is enabled or disabled through its own step, with a reason,
		so the change is in the team's history."""
		if self.flags.get("via_teams") or self.is_new():
			return
		before = self.get_doc_before_save()
		if before and before.status != self.status:
			frappe.throw(_("A team is enabled or disabled from the team screens, with the reason."))
