# Copyright (c) 2026, HeyKoala and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class PriceException(Document):
	"""A documented, approved exception to the entitlement pricing policy for
	one stay (kamra.price_policy): asked for by one person, approved or
	rejected by another through the endpoints."""

	def before_insert(self):
		self.status = "Requested"
		self.requested_by = frappe.session.user
		self.requested_on = frappe.utils.now_datetime()
		for f in ("approved_by", "approved_on", "rejected_reason"):
			self.set(f, None)

	def validate(self):
		if str(self.stay_to) < str(self.stay_from):
			frappe.throw(_("The last night is before the first."))
		if int(self.price_minor or 0) < 0:
			frappe.throw(_("A price is not negative."))
		if not (self.reason or "").strip() or not (self.decision_ref or "").strip():
			frappe.throw(_("An exception needs its reason and its decision number."))
		before = None if self.is_new() else self.get_doc_before_save()
		if before and not self.flags.get("exception_step"):
			guarded = ("status", "approved_by", "approved_on", "rejected_reason", "requested_by")
			if before.status != "Requested":
				guarded = tuple(df.fieldname for df in self.meta.fields if df.fieldname)
			changed = [f for f in guarded if str(self.get(f) or "") != str(before.get(f) or "")]
			if changed:
				frappe.throw(_("{0} changes only through the exception's own steps.")
				             .format(", ".join(changed)))

	def on_trash(self):
		if self.status != "Requested":
			frappe.throw(_("An approved, rejected or used exception stays on record."))
