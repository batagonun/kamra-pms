"""Phase 3: the eight critical issues proven in phase 2, and their fixes.

Each issue first had a test that failed on the baseline (develop c5243e4,
runs 52005647595 and 52013723937: 8 of 8 failed). The fixes on
feat/entitlement-pricing make them pass; these tests stay in the suite.
Beyond the original proof, each issue now has tests of the behaviour
itself: a simulated race for the night audit, exact credit-note tax by
rate, house use apart from complimentary, the price of the nights a date
change adds, and the category a booking carries.

Synthetic data only.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate

from kamra import api, ledger, receivables, reports
from kamra import folio as folio_mod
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

UT_COMPANY = "UT Phase3 Corp"


class CriticalAuditTestCase(AuditTestCase):
	properties = (PROP_A,)

	def setUp(self):
		super().setUp()
		self.at(TODAY, "kamra.folio", "kamra.business_date", "kamra.ledger")
		make_property(PROP_A, business_date=TODAY)
		frappe.db.delete("Property Setting", {"property": PROP_A})
		frappe.db.delete("Room Night Status", {"property": PROP_A})
		clear_cache(PROP_A)
		self.rt = make_room_type(PROP_A, "STD", base_price=1000)
		self.room1 = make_room(PROP_A, self.rt, "101")
		self.room2 = make_room(PROP_A, self.rt, "102")

	def tearDown(self):
		super().tearDown()
		clear_cache(PROP_A)

	def room_lines(self, reservation, date):
		return frappe.db.sql(
			"""SELECT COUNT(*) FROM `tabFolio Charge` fc JOIN `tabFolio` f ON fc.parent = f.name
			   WHERE COALESCE(NULLIF(fc.reservation, ''), f.reservation) = %s
			     AND fc.charge_type = 'Room' AND fc.posting_date = %s""",
			(reservation, date))[0][0]

	# issue 1: night audit concurrency -------------------------------------
	def test_issue1_manual_night_audit_locks_the_property_row(self):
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

	def test_issue1_a_second_audit_that_waited_posts_nothing(self):
		"""Two audits started together: the second waits for the property
		lock. Here the first one runs and commits while the second waits
		(inside the lock call); the second must then answer already_ran and
		post no night twice, not close the next date."""
		stay = make_reservation(PROP_A, self.rt, d(-1), d(2), status="Checked In",
		                        room=self.room1)
		real = frappe.db.sql
		state = {"other_ran": False}

		def lock_after_the_other_run(query, *args, **kwargs):
			q = str(query)
			if (not state["other_ran"] and "FOR UPDATE" in q.upper()
			        and "tabProperty" in q):
				state["other_ran"] = True
				folio_mod.run_night_audit(PROP_A)  # the run that got the lock first
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=lock_after_the_other_run):
			second = folio_mod.run_night_audit(PROP_A)
		self.assertTrue(state["other_ran"])
		self.assertTrue(second.get("already_ran"), second)
		self.assertEqual(self.room_lines(stay.name, TODAY), 1, "a night was posted twice")
		self.assertEqual(frappe.db.count("Night Audit Run",
		                 {"property": PROP_A, "business_date": TODAY, "status": ("!=", "Draft")}), 1)
		self.assertEqual(str(frappe.db.get_value("Property", PROP_A, "business_date")), d(1),
		                 "the waiting run closed the next date too")

	# issue 2: credit note tax ---------------------------------------------
	def ar_invoice(self, lines):
		if not frappe.db.exists("Corporate Account", UT_COMPANY):
			frappe.get_doc({"doctype": "Corporate Account", "company_name": UT_COMPANY,
			                "credit_allowed": 1}).insert(ignore_permissions=True)
		else:
			frappe.db.set_value("Corporate Account", UT_COMPANY, "credit_allowed", 1)
		account = ledger._ar_account(PROP_A, UT_COMPANY)
		frappe.db.set_value("City Ledger Account", account,
		                    {"credit_limit": 0, "credit_days": 0, "use_default_credit_days": 1})
		return receivables.create_ar_invoice(account, [
			{"charge_type": "Misc", "description": f"UT line {i}", "amount": amount,
			 "gst_rate": rate} for i, (amount, rate) in enumerate(lines)])

	def credit(self, folio, amount):
		ledger.issue_credit_note(folio, amount, "UT credit")
		return frappe.get_all("Credit Note", filters={"folio": folio},
		                      fields=["amount", "tax_amount"], order_by="creation desc")[0]

	def test_issue2_credit_note_reverses_its_tax(self):
		out = self.ar_invoice([(1000, 18)])
		cn = self.credit(out["folio"], 300)
		self.assertGreater(flt(cn.tax_amount), 0, "the credit note takes back no tax")

	def test_issue2_credit_note_tax_is_exact(self):
		"""300 back on a bill of 1,000 + 18% (1,180): the tax in it is
		300 - 300 / 1.18 = 45.76, to the piaster."""
		out = self.ar_invoice([(1000, 18)])
		cn = self.credit(out["folio"], 300)
		self.assertEqual(flt(cn.amount, 2), 300.0)
		self.assertEqual(flt(cn.tax_amount, 2), 45.76)

	def test_issue2_a_reversed_rate_takes_nothing_back(self):
		"""Independent review, item 12: a room at 14% reversed in full leaves
		only the 0% items, so the credit note takes back no 14% tax."""
		from decimal import Decimal
		doc = frappe._dict(charges=[
			frappe._dict(charge_type="Room", amount=1000, gst_rate=14),
			frappe._dict(charge_type="Room", amount=-1000, gst_rate=14),
			frappe._dict(charge_type="Food & Beverage", amount=500, gst_rate=0)])
		self.assertEqual(ledger.credit_note_split(doc, 100, 2),
		                 [(Decimal(0), Decimal("100.00"), Decimal("100.00"))])

	def test_issue2_full_credit_takes_back_the_whole_tax(self):
		out = self.ar_invoice([(1000, 18)])
		cn = self.credit(out["folio"], 1180)
		self.assertEqual(flt(cn.tax_amount, 2), 180.0)

	def test_issue2_mixed_rates_split_by_their_share(self):
		"""1,000 at 18% and 500 untaxed (1,680 in all): 580 back is 407.38
		of the taxed part (tax 62.14) and 172.62 untaxed."""
		out = self.ar_invoice([(1000, 18), (500, 0)])
		cn = self.credit(out["folio"], 580)
		self.assertEqual(flt(cn.tax_amount, 2), 62.14)

	def test_issue2_split_adds_up_exactly(self):
		doc = frappe._dict(charges=[
			frappe._dict(charge_type="Misc", amount=333.33, gst_rate=14),
			frappe._dict(charge_type="Misc", amount=111.11, gst_rate=5),
			frappe._dict(charge_type="Misc", amount=77.77, gst_rate=0)])
		parts = ledger.credit_note_split(doc, 199.99, 2)
		self.assertEqual(sum(g for _r, g, _n in parts), ledger.Decimal("199.99"))

	# issue 3: no-show -------------------------------------------------------
	def test_issue3_no_show_is_not_a_room_sold(self):
		from kamra import night_audit
		res = make_reservation(PROP_A, self.rt, TODAY, d(2), room=self.room1)
		night_audit.eod_mark_no_show(res.name, reason="UT", nights="keep_first")
		stats = reports._day_stats(PROP_A, TODAY, 2)
		self.assertEqual(stats["rooms_sold"], 0, "a no-show is counted as a room sold")
		self.assertEqual(stats["no_show_rooms"], 1)
		self.assertEqual(stats["room_revenue"], 0)
		self.assertGreater(stats["other_room_revenue"], 0, "the kept night's money is lost")

	# issue 4: day use -------------------------------------------------------
	def test_issue4_day_use_is_not_a_room_night(self):
		res = make_reservation(PROP_A, self.rt, TODAY, TODAY, status="Checked In",
		                       room=self.room1, is_day_use=1)
		folio_mod.post_remaining_nights(frappe.get_doc("Reservation", res.name))
		stats = reports._day_stats(PROP_A, TODAY, 2)
		self.assertEqual(stats["rooms_sold"], 0, "a day use is counted as a room night sold")
		self.assertEqual(stats["day_use_rooms"], 1)
		self.assertEqual(stats["rooms_occupied"], 0, "a day use is counted as an overnight room")

	# issue 5: complimentary and house use ----------------------------------
	def stays(self, *segments):
		out = []
		rooms = [self.room1, self.room2, make_room(PROP_A, self.rt, "103")]
		for seg, room in zip(segments, rooms, strict=False):
			r = make_reservation(PROP_A, self.rt, d(-1), d(2), status="Checked In",
			                     room=room, market_segment=seg)
			folio_mod.post_room_night(frappe.get_doc("Reservation", r.name), TODAY)
			out.append(r)
		return out

	def test_issue5_complimentary_is_not_a_paid_room(self):
		self.stays("Complimentary", None)
		stats = reports._day_stats(PROP_A, TODAY, 2)
		self.assertEqual(stats["rooms_sold"], 1, "a complimentary stay is counted as sold")
		self.assertEqual(stats["comp_rooms"], 1)

	def test_issue5_house_use_is_its_own_count(self):
		"""House use is counted apart from complimentary: both occupy a room,
		neither is sold, and neither is counted as the other."""
		self.stays("House Use", "Complimentary", None)
		stats = reports._day_stats(PROP_A, TODAY, 3)
		self.assertEqual((stats["rooms_sold"], stats["comp_rooms"], stats["house_use_rooms"]),
		                 (1, 1, 1))
		self.assertEqual(stats["rooms_occupied"], 3)
		self.assertEqual(stats["adr"], round(stats["room_revenue"] / 1, 0),
		                 "ADR counts the complimentary or house-use room")

	# issue 6: out-of-order history -----------------------------------------
	def test_issue6_out_of_order_keeps_its_history(self):
		"""A room out of order when the night audit closes the date stays out
		of that night's inventory after it is fixed."""
		frappe.db.set_value("Room", self.room1, "housekeeping_status", "Out of Order")
		folio_mod.run_night_audit(PROP_A)
		frappe.db.set_value("Room", self.room1, "housekeeping_status", "Clean")
		clear_cache(PROP_A)
		frappe.clear_document_cache("Property", PROP_A)
		stats = reports._day_stats(PROP_A, TODAY, 2)
		self.assertEqual(stats["available_rooms"], 1,
		                 "the out-of-order room is back in the closed night's inventory")

	def test_issue6_the_history_cannot_be_changed(self):
		frappe.db.set_value("Room", self.room1, "housekeeping_status", "Out of Order")
		folio_mod.run_night_audit(PROP_A)
		name = frappe.db.get_value("Room Night Status",
		                           {"property": PROP_A, "business_date": TODAY})
		self.assertTrue(name)
		doc = frappe.get_doc("Room Night Status", name)
		doc.status = "Out of Service"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			doc.delete(ignore_permissions=True)


class CriticalBookingTestCase(IntegrationTestCase):
	"""Booking-side issues, through the desk's own calls (real dates)."""

	def setUp(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- test fixture
		frappe.local.lang = "en"
		self.ci = str(add_days(nowdate(), 5))
		self.prop = frappe.get_doc({"doctype": "Property",
			"property_name": "UT PHASE3 " + frappe.generate_hash(length=8)}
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

	def booked_then_card_up(self, nights=3):
		res = api.create_booking(self.prop, self.rt, self.ci, self.day(nights), "UT Dates",
		                         adults=2)["reservation"]
		frappe.db.set_value("Room Type", self.rt, "base_price", 4000)
		frappe.clear_document_cache("Room Type", self.rt)
		return res

	# issue 7: re-pricing on a date change ----------------------------------
	def test_issue7_extending_a_stay_keeps_the_booked_nights(self):
		res = self.booked_then_card_up()
		api.amend_stay(res, self.ci, self.day(4), confirm_price=1)
		self.assertEqual(self.rates(res)[:3], [3000.0] * 3,
		                 "booked nights were re-priced by the change")

	def test_issue7_the_added_night_takes_todays_rate(self):
		res = self.booked_then_card_up()
		api.amend_stay(res, self.ci, self.day(4), confirm_price=1)
		self.assertEqual(self.rates(res), [3000.0, 3000.0, 3000.0, 4000.0])

	def test_issue7_shortening_keeps_the_nights_left(self):
		res = self.booked_then_card_up()
		api.amend_stay(res, self.ci, self.day(2), confirm_price=1)
		self.assertEqual(self.rates(res), [3000.0, 3000.0])

	def test_issue7_moving_the_dates_prices_only_the_new_night(self):
		res = self.booked_then_card_up()
		api.amend_stay(res, self.day(1), self.day(4), confirm_price=1)
		self.assertEqual(self.rates(res), [3000.0, 3000.0, 4000.0])

	def test_issue7_the_preview_shows_the_same_price(self):
		res = self.booked_then_card_up()
		preview = api.amend_stay_preview(res, self.ci, self.day(4))
		out = api.amend_stay(res, self.ci, self.day(4), confirm_price=1)
		self.assertAlmostEqual(flt(preview["new_amount"]), flt(out["amount_after_tax"]), 2)

	# issue 8: the booking's category --------------------------------------
	def test_issue8_booking_does_not_overwrite_the_guest_profile_category(self):
		guest = make_guest("UT Category", guest_category="VIP", vip=1)
		res = api.create_booking(self.prop, self.rt, self.ci, self.day(2), "UT Category",
		                         adults=2, guest=guest, guest_category="Corporate")["reservation"]
		self.assertEqual(frappe.db.get_value("Guest", guest, "guest_category"), "VIP",
		                 "the booking rewrote the guest profile's category")
		self.assertEqual(frappe.db.get_value("Reservation", res, "guest_category"), "Corporate",
		                 "the booking lost its own category")

	def test_issue8_a_new_profile_takes_the_category(self):
		res = api.create_booking(self.prop, self.rt, self.ci, self.day(2),
		                         "UT New Category " + frappe.generate_hash(length=6),
		                         adults=2, guest_category="Corporate")["reservation"]
		guest = frappe.db.get_value("Reservation", res, "guest")
		self.assertEqual(frappe.db.get_value("Guest", guest, "guest_category"), "Corporate")
