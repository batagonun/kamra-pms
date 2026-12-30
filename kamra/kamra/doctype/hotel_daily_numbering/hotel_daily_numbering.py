import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate, now_datetime

LAST = 999999


class HotelDailyNumbering(Document):
	def validate(self):
		"""Where the hotel's dailies start counting in spec 06.0, section 1:
		one number for one night, and every night after it one more. The
		record is corrected freely until a daily counted from it is approved,
		and is locked from then on."""
		if not str(self.start_no or "").strip().isdigit() or not 1 <= cint(self.start_no) <= LAST:
			frappe.throw(_("The start number is a whole number from 1 to {0}.").format(LAST))
		self.start_no = cint(self.start_no)
		self.start_night = getdate(self.start_night)
		before = self.get_doc_before_save()
		if before and (cint(before.start_no), getdate(before.start_night)) == (self.start_no, self.start_night):
			return
		self.refuse_on_the_official_site()
		self.refuse_if_locked()
		self.after_the_earlier_dailies()
		self.recorded_by, self.recorded_at = frappe.session.user, now_datetime()

	def on_update(self):
		from kamra.hotel_daily import renumber_prepared
		renumber_prepared(self.property)

	def on_trash(self):
		self.refuse_on_the_official_site()
		if frappe.db.exists("Hotel Daily", {"property": self.property, "spec_rev": "06.0"}):
			frappe.throw(_("The start record is locked: dailies were counted from it."))

	def refuse_on_the_official_site(self):
		"""There the start is WAFY's, and only its start file sets it."""
		from kamra.official_site import OFFICIAL, PREPARING, _tests_running, kind
		if not self.flags.via_go_live and not _tests_running() and kind() in (OFFICIAL, PREPARING):
			frappe.throw(_("The start of the real operation comes from WAFY's start file alone."))

	def refuse_if_locked(self):
		if frappe.db.exists("Hotel Daily", {"property": self.property, "spec_rev": "06.0",
		                                    "status": ("in", ("Approved", "Superseded"))}):
			frappe.throw(_("The start record is locked: a daily counted from it was approved."))

	def after_the_earlier_dailies(self):
		"""A hotel that issued dailies before 06 starts after its last number
		and its last night, so no number is ever used twice (06.0, 1.9)."""
		last_no, last_night = frappe.db.sql(
			"""SELECT MAX(daily_no), MAX(business_date) FROM `tabHotel Daily`
			WHERE property = %s AND IFNULL(spec_rev, '') != '06.0'""", self.property)[0]
		if last_no and self.start_no <= cint(last_no):
			frappe.throw(_("The start number comes after {0}, the last number this hotel issued.").format(cint(last_no)))
		if last_night and self.start_night <= getdate(last_night):
			frappe.throw(_("The start night comes after the last night with a daily, {0}.").format(last_night))
		first = frappe.db.sql("""SELECT MIN(business_date) FROM `tabHotel Daily`
			WHERE property = %s AND spec_rev = '06.0'""", self.property)[0][0]
		if first and self.start_night > getdate(first):
			frappe.throw(_("A daily was already taken for {0}, before that start night.").format(first))
