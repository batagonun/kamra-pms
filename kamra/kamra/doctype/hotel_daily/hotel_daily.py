import frappe
from frappe import _
from frappe.model.document import Document


class HotelDaily(Document):
	def validate(self):
		"""A hotel daily is a fixed snapshot of a closed night (review of 27 Dec
		2026, 4.4). It is written only by kamra.hotel_daily; once approved its
		values never change, and a correction is a new revision."""
		if self.flags.get("via_daily"):
			return
		if self.is_new():
			frappe.throw(_("A hotel daily is taken at the night audit, not typed in."))
		before = self.get_doc_before_save()
		if before and before.status in ("Approved", "Superseded"):
			frappe.throw(_("Daily {0} is {1}. Correct it with a new revision.").format(self.name, before.status))
		if before and any(str(before.get(f) or "") != str(self.get(f) or "") for f in (
				"snapshot", "vip_list", "vip_count", "status", "hash", "hash_n", "approved_by", "revision", "daily_no",
				"business_date")):
			frappe.throw(_("The daily changes only through its own steps."))

	def on_trash(self):
		if not self.flags.get("via_daily"):
			frappe.throw(_("A hotel daily is kept. Correct it with a new revision."))
