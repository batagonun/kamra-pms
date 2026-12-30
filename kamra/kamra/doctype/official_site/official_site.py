import frappe
from frappe import _
from frappe.model.document import Document


class OfficialSite(Document):
	def validate(self):
		"""The kind of the site changes only through kamra.official_site."""
		if not self.flags.get("via_official_site"):
			frappe.throw(_("The kind of a site changes only through its own go-live steps."))
