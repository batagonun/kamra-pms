import frappe
from frappe import _
from frappe.model.document import Document


class TeamMember(Document):
	def validate(self):
		"""A trainee's status, room and room history move only through the team
		screens (kamra.teams), which keep the nights with the room they were
		spent in. The generic form may correct a name or a note."""
		if self.flags.get("via_teams"):
			return
		if self.is_new():
			frappe.throw(_("Trainees are added from the team screens."))
		before = self.get_doc_before_save()
		fields = ("status", "reservation", "room", "group_booking", "team", "property", "arrival_date",
		          "departure_date", "arrived_at", "left_at", "moved_on", "replaces", "replaced_by")
		moved = [f for f in fields if before and str(before.get(f) or "") != str(self.get(f) or "")]
		hist = lambda d: [(r.reservation, r.room, str(r.date_from), str(r.date_to or "")) for r in d.room_history]
		if before and hist(before) != hist(self):
			moved.append("room_history")
		if moved:
			frappe.throw(_("{0} change only through the team screens.").format(", ".join(moved)))
