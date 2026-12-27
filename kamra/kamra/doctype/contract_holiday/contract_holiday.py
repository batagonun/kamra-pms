from frappe.model.document import Document

from kamra.teams_guard import guard


class ContractHoliday(Document):
	def validate(self):
		guard(self, approved_states=("Approved", "Cancelled"))
