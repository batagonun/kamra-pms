"""Phase 2 baseline: proof tests for eight known issues (entitlement-pricing work).

Each test states the behaviour the organisation requires. On the baseline
(develop c5243e4) every test here is expected to FAIL: the failure is the
proof that the issue exists. They are not wired into CI; the phase 2
baseline workflow runs them on their own and records the result. Once a
fix lands, the matching test must pass and stay in the suite.

Nothing here changes application code.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate

from kamra import api, folio as folio_mod, ledger, receivables, reports
from kamra.settings import clear_cache
from kamra.tests.audit_fixtures import (
	PROP_A,
	TODAY,
	AuditTestCase,
	d,
	make_guest,
	make_property,
	make_reservation,
	make_room,
	make_room_type,
)

UT_COMPANY = "UT Phase2 Corp"


class KnownIssuesAuditTestCase(AuditTestCase):
	properties = (PROP_A,)

	def setUp(self):
		super().setUp()
		self.at(TODAY, "kamra.folio", "kamra.business_date", "kamra.ledger")
		make_property(PROP_A, business_date=TODAY)
		frappe.db.delete("Property Setting", {"property": PROP_A})
		clear_cache(PROP_A)
		self.rt = make_room_type(PROP_A, "STD", base_price=1000)
		self.room1 = make_room(PROP_A, self.rt, "101")
		self.room2 = make_room(PROP_A, self.rt, "102")

	def tearDown(self):
		super().tearDown()
		clear_cache(PROP_A)

	# issue 1 ---------------------------------------------------------------
	def test_issue1_manual_night_audit_locks_the_property_row(self):
		"""Two night audits started together must not both post: the run has
		to take a row lock (Property or Night Audit Run) before it posts.
		Today only the 15-minute scheduler takes one (folio.py ~2623)."""
		seen = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			seen.append(str(query))
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=spy):
			folio_mod.run_night_audit(PROP_A, mode="manual")
		locked = [q for q in seen if "FOR UPDATE" in q.upper()
		          and ("tabProperty" in q or "tabNight Audit Run" in q)]
		self.assertTrue(locked, "a manual night audit takes no row lock")

	# issue 2 ---------------------------------------------------------------
	def test_issue2_credit_note_reverses_its_tax(self):
		"""A credit note against a taxed invoice must carry the tax it takes
		back. Today tax_amount is always 0 (ledger.py ~1941)."""
		if not frappe.db.exists("Corporate Account", UT_COMPANY):
			frappe.get_doc({"doctype": "Corporate Account", "company_name": UT_COMPANY,
			                "credit_allowed": 1}).insert(ignore_permissions=True)
		else:
			frappe.db.set_value("Corporate Account", UT_COMPANY, "credit_allowed", 1)
		account = ledger._ar_account(PROP_A, UT_COMPANY)
		frappe.db.set_value("City Ledger Account", account,
		                    {"credit_limit": 0, "credit_days": 0, "use_default_credit_days": 1})
		out = receivables.create_ar_invoice(account, [{
			"charge_type": "Misc", "description": "UT hall", "amount": 1000,
			"gst_rate": 18}])
		ledger.issue_credit_note(out["folio"], 300, "UT partial refund")
		cn = frappe.get_all("Credit Note", filters={"folio": out["folio"]},
		                    fields=["amount", "tax_amount"])
		self.assertEqual(len(cn), 1)
		self.assertGreater(flt(cn[0].tax_amount), 0,
		                   "the credit note takes back no tax")

	# issue 3 ---------------------------------------------------------------
	def test_issue3_no_show_is_not_a_room_sold(self):
		"""A no-show never slept: its charge is revenue of its own, not a room
		night. Today "keep the first night" posts a Room line and the day's
		rooms_sold counts it (folio.py ~2166, reports.py ~35)."""
		from kamra import night_audit
		res = make_reservation(PROP_A, self.rt, TODAY, d(2), room=self.room1)
		night_audit.eod_mark_no_show(res.name, reason="UT", nights="keep_first")
		stats = reports._day_stats(PROP_A, TODAY, 2)
		self.assertEqual(stats["rooms_sold"], 0, "a no-show is counted as a room sold")

	# issue 4 ---------------------------------------------------------------
	def test_issue4_day_use_is_not_a_room_night(self):
		"""A day use is not an overnight stay: it must not count in rooms
		sold. Today it posts a Room line and counts (folio.py ~1390)."""
		res = make_reservation(PROP_A, self.rt, TODAY, TODAY, status="Checked In",
		                       room=self.room1, is_day_use=1)
		folio_mod.post_remaining_nights(frappe.get_doc("Reservation", res.name))
		stats = reports._day_stats(PROP_A, TODAY, 2)
		self.assertEqual(stats["rooms_sold"], 0, "a day use is counted as a room night sold")

	# issue 5 ---------------------------------------------------------------
	def test_issue5_complimentary_is_not_a_paid_room(self):
		"""A complimentary or house-use stay is occupied but not sold: it must
		stay out of paid rooms and ADR. Today market_segment carries no logic
		and the stay counts as sold (reports.py ~31-36)."""
		comp = make_reservation(PROP_A, self.rt, d(-1), d(2), status="Checked In",
		                        room=self.room1, market_segment="Complimentary")
		paid = make_reservation(PROP_A, self.rt, d(-1), d(2), status="Checked In",
		                        room=self.room2)
		for r in (comp, paid):
			folio_mod.post_room_night(frappe.get_doc("Reservation", r.name), TODAY)
		stats = reports._day_stats(PROP_A, TODAY, 2)
		self.assertEqual(stats["rooms_sold"], 1, "a complimentary stay is counted as sold")

	# issue 6 ---------------------------------------------------------------
	def test_issue6_out_of_order_keeps_its_history(self):
		"""A closed night keeps the rooms that were out of order on it. Today
		a past date reads only Maintenance room blocks, so a room marked Out
		of Order is forgotten once the date closes (reports.py ~17-28)."""
		frappe.db.set_value("Room", self.room1, "housekeeping_status", "Out of Order")
		frappe.db.set_value("Property", PROP_A, "business_date", d(1))  # TODAY closed
		clear_cache(PROP_A)
		frappe.clear_document_cache("Property", PROP_A)
		stats = reports._day_stats(PROP_A, TODAY, 2)
		self.assertEqual(stats["available_rooms"], 1,
		                 "the out-of-order room is back in the closed night's inventory")


class KnownIssuesBookingTestCase(IntegrationTestCase):
	"""Booking-side issues, through the desk's own calls (real dates)."""

	def setUp(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- test fixture
		frappe.local.lang = "en"
		self.ci = str(add_days(nowdate(), 5))
		self.prop = frappe.get_doc({"doctype": "Property",
			"property_name": "UT PHASE2 " + frappe.generate_hash(length=8)}
		).insert(ignore_permissions=True).name
		self.rt = frappe.get_doc({"doctype": "Room Type", "property": self.prop,
			"room_type_code": "STD", "room_type_name": "STD", "base_price": 3000,
			"tax_percent": 10, "adults_capacity": 2}).insert(ignore_permissions=True).name
		for n in ("101", "102"):
			frappe.get_doc({"doctype": "Room", "property": self.prop, "room_type": self.rt,
			                "room_number": n, "housekeeping_status": "Clean"}
			               ).insert(ignore_permissions=True)

	def day(self, n):
		return str(add_days(self.ci, n))

	def rates(self, res):
		doc = frappe.get_doc("Reservation", res)
		return [flt(n.rate, 2) for n in sorted(doc.night_rates, key=lambda n: str(n.stay_date))]

	# issue 7 ---------------------------------------------------------------
	def test_issue7_extending_a_stay_keeps_the_booked_nights(self):
		"""Adding a night prices only the new night; the nights already booked
		keep their locked rate. Today every uncharged night is re-quoted at
		the rate card of the day of the change (api.py ~8921-9217)."""
		res = api.create_booking(self.prop, self.rt, self.ci, self.day(3), "UT Extend",
		                         adults=2)["reservation"]
		booked = self.rates(res)
		frappe.db.set_value("Room Type", self.rt, "base_price", 4000)
		frappe.clear_document_cache("Room Type", self.rt)
		api.amend_stay(res, self.ci, self.day(4), confirm_price=1)
		after = self.rates(res)
		self.assertEqual(after[:3], booked, "booked nights were re-priced by the change")

	# issue 8 ---------------------------------------------------------------
	def test_issue8_booking_does_not_overwrite_the_guest_profile_category(self):
		"""A category given for one booking belongs to that booking. Today
		create_booking writes it over the guest profile (api.py ~10161)."""
		guest = make_guest("UT Category", guest_category="VIP", vip=1)
		api.create_booking(self.prop, self.rt, self.ci, self.day(2), "UT Category",
		                   adults=2, guest=guest, guest_category="Corporate")
		self.assertEqual(frappe.db.get_value("Guest", guest, "guest_category"), "VIP",
		                 "the booking rewrote the guest profile's category")
