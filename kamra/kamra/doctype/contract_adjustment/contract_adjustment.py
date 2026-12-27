from frappe.model.document import Document

from kamra.teams_guard import guard


class ContractAdjustment(Document):
	def validate(self):
		guard(self, approved_states=("Approved", "Rejected"), extra=("amount_minor", "nights", "charge_key"))
