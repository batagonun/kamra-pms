"""The hotel daily of spec 06.0, layout U2 (draft of 29 Dec 2026, approved by
Batagonun as the basis for testing): the number by the business night, the
day-use rooms, the VIP blocks, the supplementary list, both codes, and the
05.2 daily left as it was. Synthetic data only."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_datetime, today
from openpyxl import load_workbook

from kamra import hotel_daily as hd
from kamra import hotel_daily_u as hu
from kamra import hotel_daily_u1 as u1
from kamra import hotel_daily_u2 as u2
from kamra.deposit import REFUND_REASON
from kamra.folio import open_folio
from kamra.golive import DEPOSIT_REF
from kamra.settings import clear_cache, save_settings, write_kv
from kamra.tests.audit_fixtures import ensure_user, make_reservation, make_room
from kamra.tests.test_hotel_daily import NIGHT_AUDITOR
from kamra.tests.test_hotel_daily_u import UnifiedDailyFixtures
from kamra.tests.test_teams_groups import APPROVER

DESK06 = "u2.front@test.local"


def val(d, key):
	return d[key][0] if key in d else None


class U2Fixtures(UnifiedDailyFixtures):
	"""A hotel on 06: its code, its start record and a closed night, yesterday."""

	def setUp(self):
		super().setUp()
		for u in (NIGHT_AUDITOR, APPROVER):
			ensure_user(u, ["Hotel Admin"])
		self.d = add_days(today(), -1)
		write_kv(self.prop, "central_property_code", "TR11")
		write_kv(self.prop, "daily_version", "06")
		clear_cache()

	def start(self, no=1, night=None, prop=None):
		return frappe.get_doc({"doctype": "Hotel Daily Numbering", "property": prop or self.prop, "start_no": no,
		                       "start_night": night or add_days(self.d, -27), "source_ref": "UT-WAFY-1"}).insert()

	def take(self, night=None):
		night = night or self.d
		closed = get_datetime(f"{add_days(night, 1)} 04:00:00")  # after the night's end in every zone used here
		frappe.set_user(NIGHT_AUDITOR)  # nosemgrep: frappe-setuser -- the night auditor's own run
		try:
			with patch.object(hd, "now_datetime", lambda: closed + timedelta(minutes=5)):
				return hd.take_snapshot(self.prop, night, closed_at=closed)
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture

	def approve(self, name):
		"""Approved at noon of the day after, whatever the clock says now."""
		noon = get_datetime(f"{add_days(frappe.db.get_value('Hotel Daily', name, 'business_date'), 1)} 12:00:00")
		with patch.object(hd, "now_datetime", lambda: noon):
			return self.as_user(APPROVER, hd.approve_daily, name)

	def approved(self, night=None):
		name = self.take(night)
		self.approve(name)
		return name

	def vip(self, room, name, position=None, **kw):
		res = self.guest(room, "PO", **kw)
		g = frappe.db.get_value("Reservation", res, "guest")
		frappe.db.set_value("Guest", g, {"vip": 1, "full_name": name, "position": position})
		return res

	def guest(self, room, category, **fields):
		if "guest" not in fields:
			g = frappe.get_doc({"doctype": "Guest", "first_name": f"UT {frappe.generate_hash(length=6)}",
			                    "phone": "+20100" + str(int(hashlib.md5(room.encode()).hexdigest(), 16))[:7]})
			fields["guest"] = g.insert(ignore_permissions=True).name
		return super().guest(room, category, **fields)

	def day_use(self, room, status="Checked In"):
		"""One use of the room; the guest before left it first."""
		frappe.db.set_value("Reservation", {"room": room, "is_day_use": 1, "status": "Checked In"}, "status", "Checked Out")
		return make_reservation(self.prop, self.rt, self.d, self.d, status=status, room=room, is_day_use=1)


# ------------------------------------------------------------ the number

class NumberTestCase(U2Fixtures):
	def test_the_number_is_the_start_plus_the_nights_between(self):
		self.start(1, "2026-12-01")
		self.assertEqual(u2.number_for(self.prop, "2026-12-01"), 1)
		self.assertEqual(u2.number_for(self.prop, "2026-12-28"), 28)

	def test_the_count_goes_on_over_the_year_end_and_a_leap_day(self):
		self.start(100, "2027-12-31")
		self.assertEqual(u2.number_for(self.prop, "2028-01-01"), 101)
		self.assertEqual(u2.number_for(self.prop, "2028-02-29"), 160)
		self.assertEqual(u2.number_for(self.prop, "2028-03-01"), 161)

	def test_a_missing_or_closed_night_keeps_its_number_and_a_late_one_takes_it(self):
		self.start(5, add_days(self.d, -4))
		first = self.take(add_days(self.d, -4))
		last = self.take(self.d)  # three nights with no daily between them
		self.assertEqual([frappe.db.get_value("Hotel Daily", n, "daily_no") for n in (first, last)], [5, 9])
		late = self.take(add_days(self.d, -2))
		self.assertEqual(frappe.db.get_value("Hotel Daily", late, "daily_no"), 7)

	def test_a_night_before_the_start_is_refused(self):
		self.start(1, self.d)
		with self.assertRaisesRegex(frappe.ValidationError, "before the start"):
			u2.number_for(self.prop, add_days(self.d, -1))

	def test_the_last_number_is_999999_and_the_next_night_is_refused(self):
		self.start(999999, "2026-12-01")
		self.assertEqual(u2.number_for(self.prop, "2026-12-01"), 999999)
		with self.assertRaisesRegex(frappe.ValidationError, "999999"):
			u2.number_for(self.prop, "2026-12-02")

	def test_the_start_number_itself_is_a_whole_number_from_1_to_999999(self):
		for bad in (0, -1, 1000000, "1.5", "abc"):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				self.start(bad)

	def test_a_hotel_with_no_start_record_takes_no_06_daily(self):
		with self.assertRaisesRegex(frappe.ValidationError, "start record"):
			self.take()

	def test_a_hotel_with_earlier_dailies_starts_after_its_last_number_and_night(self):
		write_kv(self.prop, "daily_version", "05")
		clear_cache()
		old = self.take(add_days(self.d, -3))
		self.assertEqual(frappe.db.get_value("Hotel Daily", old, "daily_no"), 1)
		write_kv(self.prop, "daily_version", "06")
		clear_cache()
		with self.assertRaisesRegex(frappe.ValidationError, "after 1"):
			self.start(1, self.d)
		with self.assertRaisesRegex(frappe.ValidationError, "after the last night"):
			self.start(2, add_days(self.d, -3))
		self.start(2, self.d)
		self.assertEqual(frappe.db.get_value("Hotel Daily", self.take(), "daily_no"), 2)

	def test_the_start_is_corrected_before_the_first_approval_and_locked_after_it(self):
		rec = self.start(1, self.d)
		name = self.take()
		rec.start_no = 40
		rec.save()
		doc = frappe.get_doc("Hotel Daily", name)
		self.assertEqual((doc.daily_no, doc.number_key), (40, f"{self.prop}|40|1"))
		self.assertEqual(hd._values(doc)["ID.DAILY_NO"][0], 40)
		self.approve(name)
		rec.reload()
		rec.start_no = 41
		with self.assertRaisesRegex(frappe.ValidationError, "locked"):
			rec.save()
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Hotel Daily Numbering", rec.name)

	def test_05_still_counts_from_its_highest_number(self):
		write_kv(self.prop, "daily_version", "05")
		clear_cache()
		a, b = self.take(add_days(self.d, -3)), self.take(self.d)
		self.assertEqual([frappe.db.get_value("Hotel Daily", n, "daily_no") for n in (a, b)], [1, 2])


# ------------------------------------------------------------ switching a hotel on

class SwitchTestCase(U2Fixtures):
	def setUp(self):
		super().setUp()
		write_kv(self.prop, "daily_version", "05")
		clear_cache()

	def switch(self, v="06"):
		return save_settings(self.prop, "pricing_policy", {"daily_version": v})

	def test_no_hotel_is_on_06_unless_it_is_switched_on(self):
		from kamra.settings import SETTINGS, get_setting
		self.assertEqual(SETTINGS["daily_version"][1].default, "04")
		write_kv(self.prop, "daily_version", None)
		clear_cache()
		self.assertNotEqual(get_setting(self.prop, "daily_version"), "06")

	def test_the_switch_needs_the_start_record(self):
		with self.assertRaisesRegex(frappe.ValidationError, "start record"):
			self.switch()
		self.start()
		self.switch()
		from kamra.settings import get_setting
		self.assertEqual(get_setting(self.prop, "daily_version"), "06")

	def test_the_switch_needs_a_hotel_code_the_code_can_carry(self):
		self.start()
		for bad in ("", "H", "H00123", "h001", "ف1"):
			write_kv(self.prop, "central_property_code", bad)
			clear_cache()
			self.assertTrue(u2.readiness(self.prop)["errors"], bad)

	def test_the_switch_needs_every_room_code_acceptable_and_warns_of_codes_alike(self):
		self.start()
		make_room(self.prop, self.rt, "101")
		make_room(self.prop, self.rt, "0101")
		r = u2.readiness(self.prop)
		self.assertEqual(r["errors"], [])
		self.assertIn("0101", " ".join(r["warnings"]))
		small = make_room(self.prop, self.rt, "102a")  # not on 06 yet, so it was taken
		self.assertIn("102a", " ".join(u2.readiness(self.prop)["errors"]))
		with self.assertRaisesRegex(frappe.ValidationError, "102a"):
			self.switch()
		frappe.delete_doc("Room", small, force=True)
		make_room(self.prop, self.rt, "غرفة 5")
		with self.assertRaisesRegex(frappe.ValidationError, "غرفة 5"):
			self.switch()

	def test_the_switch_needs_every_room_type_on_one_of_the_five_rows(self):
		self.start()
		frappe.db.set_value("Room Type", self.rt, "central_code", "STD")
		make_room(self.prop, self.rt, "101")
		frappe.defaults.set_global_default("kamra_wafy_std:STD", "")
		self.assertIn("DBL", " ".join(u2.readiness(self.prop)["errors"]))

	def test_the_switch_looks_again_at_the_numbers_issued_since_the_start_was_recorded(self):
		self.take(add_days(self.d, -3))
		self.start(2, self.d)
		self.take(add_days(self.d, -2))  # still in 05: it took number 2 itself
		self.assertIn("2", " ".join(u2.readiness(self.prop)["errors"]))
		with self.assertRaises(frappe.ValidationError):
			self.switch()

	def test_a_night_before_the_start_stays_in_the_form_before_and_never_reaches_the_start_number(self):
		self.take(add_days(self.d, -4))
		self.start(3, self.d)
		self.switch()
		early = self.take(add_days(self.d, -3))
		self.assertEqual(frappe.db.get_value("Hotel Daily", early, ["daily_no", "spec_rev"]), (2, hd.SPEC_REV))
		self.assertEqual(hd._version_of(frappe.get_doc("Hotel Daily", early)), "05")
		with self.assertRaisesRegex(frappe.ValidationError, "start number"):
			self.take(add_days(self.d, -2))  # its number would be 3, which is the start's
		first = self.take(self.d)
		self.assertEqual(frappe.db.get_value("Hotel Daily", first, ["daily_no", "spec_rev"]), (3, "06.0"))

	def test_a_hotel_that_issued_06_does_not_go_back(self):
		self.start()
		self.switch()
		self.take()
		with self.assertRaisesRegex(frappe.ValidationError, "06"):
			self.switch("05")

	def test_dailies_taken_before_the_switch_stay_in_their_own_form(self):
		old = self.take(add_days(self.d, -2))
		self.approve(old)
		before = u1.files(old)
		self.start(2, add_days(self.d, -1))
		self.switch()
		f = hd.daily_xlsx(old)
		self.assertTrue(f["fname"].startswith("WAFY05_U1_"))
		after = u1.files(old)
		self.assertEqual([before[k] for k in ("hash_p", "hash_d", "qr")], [after[k] for k in ("hash_p", "hash_d", "qr")])


# ------------------------------------------------------------ room codes

class RoomCodeTestCase(U2Fixtures):
	def test_the_codes_the_spec_takes_and_refuses(self):
		"""The same examples WAFY reads, so neither side changes alone."""
		with open(os.path.join(u2.LAYOUT_DIR, "room_codes_06.json"), encoding="utf-8") as f:
			ex = json.load(f)
		for good in ex["accepted"]:
			self.assertIsNone(u2.code_error(good), ascii(good))
		for bad in (*(x["code"] for x in ex["refused"]), None, 101):
			self.assertTrue(u2.code_error(bad), ascii(bad))
		for a, b in ex["warn_together"]:
			self.assertEqual(u2.zeros_twin(a, [b]), b)
		for a, b in ex["different_rooms"]:
			self.assertNotEqual(a, b)

	def test_no_two_codes_the_rule_takes_are_one_to_the_database(self):
		"""The reason for capital letters only: the database compares room
		codes without the case of a letter."""
		taken = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-/"
		same = frappe.db.sql("SELECT COUNT(DISTINCT c) FROM (" + " UNION ALL ".join(
			f"SELECT CONVERT('1{c}' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS c" for c in taken) + ") t")[0][0]
		self.assertEqual(same, len(taken))
		self.assertTrue(frappe.db.sql("SELECT CONVERT('101a' USING utf8mb4) COLLATE utf8mb4_unicode_ci = '101A'")[0][0])

	def test_a_code_refused_is_not_turned_into_another(self):
		for bad in ("101a", "10 1", "١٠١", "101\u200f"):
			with self.assertRaises(frappe.ValidationError, msg=ascii(bad)):
				make_room(self.prop, self.rt, bad)
		self.assertEqual(frappe.get_all("Room", {"property": self.prop}), [])

	def test_zeros_before_a_number_make_another_room_and_are_said(self):
		make_room(self.prop, self.rt, "101")
		frappe.clear_messages()
		make_room(self.prop, self.rt, "0101")
		self.assertIn("0101", frappe.as_json(frappe.get_message_log()))
		self.assertEqual(len(frappe.get_all("Room", {"property": self.prop})), 2)

	def test_a_bad_or_repeated_code_is_refused_when_the_room_is_saved(self):
		with self.assertRaisesRegex(frappe.ValidationError, "code"):
			make_room(self.prop, self.rt, "غرفة 7")
		room = make_room(self.prop, self.rt, "101")
		other = frappe.get_doc("Room", make_room(self.prop, self.rt, "102"))
		other.daily_code = "101"
		with self.assertRaisesRegex(frappe.ValidationError, "101"):
			other.save()
		other.reload()
		other.daily_code = "0101"  # another code: compared letter for letter
		other.save()
		self.assertEqual(u2.room_code(room), "101")
		self.assertEqual(u2.room_code(other.name), "0101")

	def test_a_hotel_of_one_building_needs_no_printed_code(self):
		"""Batagonun, 30 Dec 2026: no hotel has two buildings today. When one
		has, the administration's letter goes before the number (A1204)."""
		r = self.rooms(3, 101)
		self.start()
		self.assertEqual([x for x in frappe.get_all("Room", {"property": self.prop}, pluck="daily_code") if x], [])
		self.assertEqual(u2.readiness(self.prop)["errors"], [])
		self.block(r[0], "Maintenance")
		self.assertEqual(u2.files(self.approved())["printed"]["BX.OOO.1"][0], "101")
		frappe.db.set_value("Room", r[1], "daily_code", "A1204")
		self.assertEqual(u2.readiness(self.prop)["errors"], [])
		self.assertEqual(u2.room_code(r[1]), "A1204")

	def test_a_hotel_not_on_06_keeps_its_room_numbers_free(self):
		write_kv(self.prop, "daily_version", "05")
		clear_cache()
		make_room(self.prop, self.rt, "غرفة 9")

	def test_the_daily_writes_the_printed_code_not_the_number(self):
		self.start()
		r = make_room(self.prop, self.rt, "1204")
		frappe.db.set_value("Room", r, "daily_code", "A1204")
		self.guest(r, "PO", market_segment="Complimentary")
		v = hu.extract(self.prop, self.d, spec="06")
		self.assertEqual(val(v, "SR.COMP"), "A1204")
		self.assertIn("A1204", [c[1] for c in v["__catalog__"][0] if c[0] == "room"])
		self.assertEqual(val(hu.extract(self.prop, self.d), "SR.COMP"), "1204")


# ------------------------------------------------------------ day use and VIP

class DayUseTestCase(U2Fixtures):
	def test_a_room_used_twice_is_one_room_with_two_uses(self):
		r = self.rooms(3, 101)
		for room in (r[0], r[0], r[1]):
			self.day_use(room)
		self.day_use(r[2], status="Cancelled")
		v = hu.extract(self.prop, self.d, spec="06")
		self.assertEqual(val(v, "RM.DU_ROOMS"), 2)
		self.assertEqual(val(v, "RM.DU_USES"), 3)
		self.assertEqual(val(v, "SR.DU"), "101, 102")
		self.assertEqual((val(v, "SR.DU.101.USES"), val(v, "SR.DU.102.USES")), (2, 1))
		self.assertEqual(val(hu.extract(self.prop, self.d), "RM.DU_ROOMS"), 3)  # 05.2 counts the uses, as before

	def test_what_was_collected_is_printed_and_what_was_posted_is_kept_apart(self):
		self.start()
		r = self.rooms(1, 101)
		res = self.day_use(r[0])
		from kamra.tests.hotel_daily_samples import _day_use_charge
		_day_use_charge(res, self.d, amount=600, tax=14)
		folio = frappe.get_doc("Folio", frappe.db.get_value("Folio", {"reservation": res.name}))
		row = folio.append("payments", {"posting_date": self.d, "amount": 500, "mode": "Cash",
		                                "payment_kind": "Payment"})
		row.db_insert()
		name = self.approved()
		f = u2.files(name)
		self.assertEqual(f["printed"]["PAY.DU"][0], 50000)
		self.assertEqual(f["detail"]["REV.DU_POSTED"][0], 68400)
		self.assertEqual(f["ids"]["ID.DU_BASIS"][0], "COLLECTED")
		self.assertNotIn("REV.DU_PRINTED", {**f["printed"], **f["detail"]})
		self.assertEqual(u2.shown(50000, "money"), "500.00")
		self.assertEqual(u2.shown(123456789, "money"), "1,234,567.89")

	def paid(self, res, amount, kind="Payment", mode="Cash", **kw):
		folio = frappe.get_doc("Folio", frappe.db.get_value("Folio", {"reservation": res.name})
		                       or open_folio(res))
		row = folio.append("payments", {"posting_date": self.d, "amount": amount, "mode": mode,
		                                "payment_kind": kind, **kw})
		row.db_insert()
		return row

	def money(self, spec="06"):
		v = hu.extract(self.prop, self.d, spec=spec)
		return val(v, "PAY.DU"), val(v, "PAY.DAY")

	def test_money_given_back_is_taken_off_what_was_collected(self):
		res = self.day_use(self.rooms(1, 101)[0])
		paid = self.paid(res, 500)
		self.paid(res, -200, "Refund", refund_of=paid.name)
		self.assertEqual(self.money(), (30000, 30000))
		self.assertEqual(self.money("05"), (30000, 30000))

	def test_a_bill_moved_to_a_company_is_not_money_collected(self):
		res = self.day_use(self.rooms(1, 101)[0])
		self.paid(res, 500)
		self.paid(res, -200, "Refund")
		self.paid(res, 600, mode="Company Credit")
		self.assertEqual(self.money(), (30000, 30000))

	def test_deposits_held_and_deposits_brought_over_are_not_money_collected(self):
		res = self.day_use(self.rooms(1, 101)[0])
		held = self.paid(res, 1000, "Security Deposit")
		self.paid(res, -400, "Refund", refund_of=held.name)
		self.paid(res, -300, "Refund", deposit_reservation=res.name)
		self.paid(res, -300, "Refund", reference=f"{REFUND_REASON} UT-1")
		self.paid(res, 250, "Advance", reference=DEPOSIT_REF + res.name)
		self.assertEqual(self.money(), (0, 0))
		self.paid(res, 500)
		self.assertEqual(self.money(), (50000, 50000))

	def test_a_day_that_gave_back_more_than_it_took_is_below_zero(self):
		res = self.day_use(self.rooms(1, 101)[0])
		self.paid(res, -200, "Refund")
		self.assertEqual(self.money(), (-20000, -20000))
		self.assertEqual(u2.shown(-20000, "money"), "-200.00")

	def test_a_night_guest_is_in_the_day_and_not_in_day_use(self):
		r = self.rooms(2, 101)
		self.paid(self.day_use(r[0]), 500)
		guest = frappe.get_doc("Reservation", self.guest(r[1], "PO"))
		self.paid(guest, 900)
		self.paid(guest, -100, "Refund")
		self.assertEqual(self.money(), (50000, 130000))

	def test_no_day_use_is_a_zero_in_the_first_box_and_the_others_stay_empty(self):
		self.start()
		self.rooms(1, 101)
		f = u2.files(self.approved())
		self.assertEqual([f["printed"][f"BX.DU.{i}"][0] for i in range(1, 6)], ["0", None, None, None, None])
		self.assertEqual([f["printed"][f"BX.OOO.{i}"][0] for i in (1, 2)], ["0", None])
		self.assertEqual(f["printed"]["RM.DU_ROOMS"][0], 0)
		self.assertIsNone(f["annex_pdf"])

	def test_one_room_in_two_states_is_in_both_lists_and_counted_once_at_night(self):
		self.start()
		r = self.rooms(2, 101)
		self.day_use(r[0], status="Checked Out")  # used in the day, then a free room at night
		self.guest(r[0], "PO", market_segment="Complimentary")
		f = u2.files(self.approved())
		self.assertEqual((f["printed"]["BX.DU.1"][0], f["printed"]["BX.COMP.1"][0]), ("101", "101"))
		self.assertEqual(f["printed"]["RM.OCC.DBL"][0], 1)


class VipTestCase(U2Fixtures):
	def setUp(self):
		super().setUp()
		self.start()
		ensure_user(DESK06, ["Front Desk", "Night Auditor"])

	def test_only_residents_of_the_night_are_listed_and_never_counted_twice(self):
		r = self.rooms(4, 101)
		self.vip(r[1], "UT Second", "UT Judge")
		self.vip(r[0], "UT First", "UT General")
		gone = self.vip(r[2], "UT Gone")
		frappe.db.set_value("Reservation", gone, "status", "Cancelled")
		du = self.day_use(r[3])
		frappe.db.set_value("Guest", du.guest, "vip", 1)
		v = hu.extract(self.prop, self.d, spec="06")
		self.assertEqual(v["__vip__"][0], [{"ROOM": "101", "NAME": "UT First", "POSITION": "UT General"},
		                                   {"ROOM": "102", "NAME": "UT Second", "POSITION": "UT Judge"}])
		self.assertEqual(val(v, "RM.OCC.DBL"), 2)
		frappe.db.set_value("Guest", du.guest, "vip", 0)

	def test_no_name_in_the_snapshot_nor_the_log(self):
		r = self.rooms(1, 101)
		self.vip(r[0], "UT Secret Name", "UT Secret Post")
		name = self.approved()
		doc = frappe.get_doc("Hotel Daily", name)
		self.assertEqual(json.loads(doc.vip_list)[0]["NAME"], "UT Secret Name")
		self.assertNotIn("UT Secret", doc.snapshot)
		log = frappe.get_all("Agent Action Log", filters={"reference_name": name}, fields=["*"])
		self.assertNotIn("UT Secret", frappe.as_json(log))
		for user in (DESK06, "Administrator"):
			frappe.set_user(user)  # nosemgrep: frappe-setuser -- what each may read
			got = frappe.get_doc("Hotel Daily", name)
			got.apply_fieldlevel_read_permissions()
			if user == DESK06:
				self.assertFalse(got.get("vip_list"))
				rows = frappe.get_list("Hotel Daily", filters={"name": name}, fields=["*"])
				self.assertNotIn("UT Secret", frappe.as_json(rows))
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture

	def test_without_the_permission_the_page_shows_the_count_only(self):
		r = self.rooms(2, 101)
		self.vip(r[0], "UT Secret Name", "UT Secret Post")
		self.vip(r[1], "UT Other Name")
		name = self.approved()
		full = self.as_user(APPROVER, u2.files, name)
		self.assertIn("UT Secret Name", full["html"])
		self.assertRegex(full["qr"], r"\.[0-9A-F]{24}$")
		plain = self.as_user(DESK06, u2.files, name)
		for x in ("UT Secret", "UT Other"):
			self.assertNotIn(x, plain["html"])
		self.assertIn("العدد: 2", plain["html"])
		self.assertIsNone(plain["printed"]["VIP.1.ROOM"][0])
		self.assertEqual(plain["qr"], full["qr"][:-25])  # the hotel, the night and the number only
		self.assertIsNone(plain["xlsx"])
		self.as_user(DESK06, hd.daily_pdf, name)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(DESK06, hd.daily_xlsx, name)
		self.assertTrue(self.as_user(APPROVER, hd.daily_xlsx, name)["content"])

	def test_only_the_roles_that_approve_the_daily_have_the_permission(self):
		"""Batagonun, 30 Dec 2026: the VIPs are printed on the daily that goes to
		the higher management. So who approves it issues it whole; no other role."""
		self.assertEqual(set(frappe.get_all("DocPerm", filters={"parent": "Hotel Daily", "view_vip": 1}, pluck="role")),
		                 hd.APPROVERS)
		self.assertTrue(frappe.db.exists("Permission Type", {"doc_type": "Hotel Daily", "perm_type": "view_vip"}))

	def test_the_approver_issues_the_whole_daily_in_every_form(self):
		r = self.rooms(1, 101)
		self.vip(r[0], "UT Secret Name", "UT Secret Post")
		name = self.approved()
		f = self.as_user(APPROVER, u2.files, name)
		for want in ("UT Secret Name", "UT Secret Post"):
			self.assertIn(want, f["html"])
		self.assertEqual([f["printed"][f"VIP.1.{k}"][0] for k in ("ROOM", "NAME", "POSITION")],
		                 ["101", "UT Secret Name", "UT Secret Post"])
		got = self.as_user(APPROVER, hd.daily_xlsx, name)
		ws = load_workbook(io.BytesIO(base64.b64decode(got["content"])))["اليومية الفندقية"]
		self.assertIn("UT Secret Name", [c.value for row in ws.iter_rows() for c in row])
		self.assertTrue(f["pdf"].startswith(b"%PDF"))
		self.assertNotIn("UT Secret", f["qr"])

	def test_the_fifth_vip_goes_to_the_detail_and_never_to_the_supplementary_list(self):
		r = self.rooms(6, 101)
		for i in range(5):
			self.vip(r[i], f"UT Vip {i + 1}", "UT Post")
		f = u2.files(self.approved())
		self.assertEqual([f["printed"][f"VIP.{i}.ROOM"][0] for i in range(1, 5)], ["101", "102", "103", "104"])
		self.assertEqual((f["detail"]["VIP.5.ROOM"][0], f["detail"]["VIP.5.NAME"][0]), ("105", "UT Vip 5"))
		self.assertEqual(f["detail"]["VIP.COUNT"][0], 5)
		self.assertIn("كبار زوار غير مطبوعين: 1", f["printed"]["NOTES"][0])
		self.assertIsNone(f["annex_pdf"])

	def test_the_names_are_in_no_fingerprint_and_the_room_is(self):
		r = self.rooms(2, 101)
		self.vip(r[0], "UT Before", "UT Post")
		name = self.approved()
		a = u2.files(name)
		doc = frappe.get_doc("Hotel Daily", name)
		row = json.loads(doc.vip_list)
		row[0].update(NAME="UT After", POSITION="UT Other")
		frappe.db.set_value("Hotel Daily", name, "vip_list", json.dumps(row))
		b = u2.files(name)
		self.assertEqual((a["hash_p"], a["hash_d"]), (b["hash_p"], b["hash_d"]))
		row[0]["ROOM"] = "102"
		frappe.db.set_value("Hotel Daily", name, "vip_list", json.dumps(row))
		self.assertNotEqual(u2.files(name)["hash_p"], a["hash_p"])
		self.assertNotIn("101", a["qr"])

	def test_an_erased_guest_loses_the_position_too(self):
		from kamra.privacy import erase_guest
		r = self.rooms(1, 101)
		res = self.vip(r[0], "UT Erased Vip", "UT Post")
		g = frappe.db.get_value("Reservation", res, "guest")
		erase_guest(g)
		self.assertFalse(frappe.db.get_value("Guest", g, "position"))

	def test_nothing_in_the_program_deletes_vip_names_of_a_daily(self):
		"""The deletion stays off until the management approves the period."""
		name = self.approved()
		doc = frappe.get_doc("Hotel Daily", name)
		doc.vip_list = "[]"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)


# ------------------------------------------------------------ the supplementary list

class AnnexTestCase(U2Fixtures):
	def setUp(self):
		super().setUp()
		self.start(1, "2026-12-01") if str(self.d) >= "2026-12-01" else self.start()

	def lists(self, **k):
		return {x: k.get(x, []) for x in u2.LISTS}

	def test_seven_out_of_order_rooms_leave_one_to_the_list(self):
		r = self.rooms(8, 101)
		for room in r[:7]:
			self.block(room, "Maintenance")
		f = u2.files(self.approved())
		self.assertEqual(f["ids"]["ID.UNPRINTED"][0], 1)
		self.assertRegex(f["qr"], r"\.R0\.X1\.[0-9A-F]{24}$")
		self.assertTrue(f["printed"]["NOTES"][0].startswith("• أرقام غير مطبوعة: 1"))
		self.assertEqual(f["lists"]["OOO"], [str(n) for n in range(101, 108)])  # whole, the printed ones too
		self.assertRegex(f["annex_qr"], r"^W6\.K2\.TR11\.\d{6}\.\d{6}\.R0\.N7\.[0-9A-F]{24}$")
		self.assertEqual(f["annex_qr"].split(".")[2:6], f["qr"].split(".")[2:6])  # the same night and revision
		self.assertTrue(f["annex_pdf"].startswith(b"%PDF"))
		self.assertEqual(len(re.findall(rb"/Type\s*/Page[^s]", f["pdf"])), 1)

	def test_a_code_longer_than_five_goes_to_the_list_whole(self):
		long_ = make_room(self.prop, self.rt, "TOWER-1204")
		short = make_room(self.prop, self.rt, "102")
		for room in (long_, short):
			self.guest(room, "PO", market_segment="Complimentary")
		f = u2.files(self.approved())
		self.assertEqual([f["printed"][f"BX.COMP.{i}"][0] for i in (1, 2)], ["102", None])
		self.assertEqual(f["lists"]["COMP"], ["102", "TOWER-1204"])
		self.assertEqual(f["ids"]["ID.UNPRINTED"][0], 1)

	def test_more_than_99_numbers_are_all_there_and_400_is_the_most(self):
		full = [f"{n}" for n in range(1, 401)]
		pages = u2.annex_pages(self.lists(OOO=full, DU=[("9", 99)]))
		seen = [c for p in pages for row in p for c in [row["OOO"]] if c]
		self.assertEqual(seen, full)
		self.assertGreater(len(pages), 3)
		self.assertEqual(u2.list_errors(self.lists(OOO=full)), [])
		self.assertTrue(u2.list_errors(self.lists(OOO=full + ["401"])))

	def test_the_faults_a_list_is_refused_for(self):
		self.assertEqual(u2.list_errors(self.lists(OOO=["101", "0101", "101A"], DU=[("101", 1)])), [])
		for bad in ({"OOO": ["101", "101"]}, {"COMP": ["10 1"]}, {"CNB": ["١٠١"]}, {"DU": [("101", 0)]},
		            {"DU": [("101", 100)]}, {"DU": [("101", 1.5)]}, {"DU": [("101", 1), ("101", 2)]}):
			self.assertTrue(u2.list_errors(self.lists(**bad)), bad)

	def test_every_page_of_the_list_repeats_the_head_the_count_and_its_number(self):
		full = [f"{n}" for n in range(1, 121)]
		ids = {"ID.HOTEL": ("TR11", "code"), "ID.BUSINESS_DATE": ("2026-12-28", "date"), "ID.DAILY_NO": ("000028", "code"),
		       "ID.REVISION": (0, "int"), "ID.UNPRINTED": (114, "int")}
		h = u2.annex_html(self.lists(OOO=full), ids, "فندق تجربة", None)
		n = len(u2.annex_pages(self.lists(OOO=full)))
		self.assertGreater(n, 1)
		self.assertEqual(h.count("كشف أرقام الغرف"), n)
		self.assertEqual(h.count("2026/000028"), n)
		for i in range(1, n + 1):
			self.assertIn(f"صفحة {i} من {n}", h)

	def test_the_list_fingerprint_changes_with_a_number_its_order_and_its_uses(self):
		ids = {"ID.HOTEL": ("TR11", "code"), "ID.BUSINESS_DATE": ("2026-12-28", "date"),
		       "ID.DAILY_NO": ("000028", "code"), "ID.REVISION": (0, "int")}
		base = u2.hash_k(self.lists(OOO=["101", "102"], DU=[("5", 1)]), ids)
		for other in (self.lists(OOO=["102", "101"], DU=[("5", 1)]), self.lists(OOO=["101", "102"], DU=[("5", 2)]),
		              self.lists(COMP=["101", "102"], DU=[("5", 1)]), self.lists(OOO=["0101", "102"], DU=[("5", 1)])):
			self.assertNotEqual(u2.hash_k(other, ids), base)

	def test_the_workbook_carries_the_list_whole(self):
		r = self.rooms(130, 1001)
		for room in r[:120]:
			self.block(room, "Maintenance")
		for _i in range(3):
			self.day_use(r[125])
		f = u2.files(self.approved())
		wb = load_workbook(io.BytesIO(f["xlsx"]))
		ws = wb["كشف أرقام الغرف"]
		self.assertEqual([ws.cell(9 + i, 2).value for i in range(120)], [str(1001 + i) for i in range(120)])
		self.assertEqual((ws["E9"].value, ws["F9"].value), ("1126", 3))
		self.assertEqual(ws.print_title_rows, "$1:$8")
		self.assertEqual(f["ids"]["ID.UNPRINTED"][0], 114)
		self.assertEqual(ws.sheet_state, "visible")


# ------------------------------------------------------------ the files

class FilesTestCase(U2Fixtures):
	def setUp(self):
		super().setUp()
		self.start()

	def test_the_layout_and_the_template_agree(self):
		lay = u1.layout("U2")
		wb = load_workbook(os.path.join(u1.LAYOUT_DIR, "U2.xlsx"))
		ws = wb[lay["sheet"]]
		merged = {str(m) for m in ws.merged_cells.ranges}
		seen = set()
		for x in lay["static"] + lay["fields"]:
			if ":" in x["xlsx"]:
				self.assertIn(x["xlsx"], merged)
			self.assertNotIn(x["xlsx"], seen)
			seen.add(x["xlsx"])
		for s in lay["static"]:
			self.assertEqual(ws[s["xlsx"].split(":")[0]].value, s["text"])
		ids = [f["id"] for f in lay["fields"]]
		self.assertEqual(len(ids), len(set(ids)))
		self.assertEqual(sum(1 for f in lay["fields"] if not f["derived"] and f["type"] in u1.HASH_TYPES
		                     and not f["id"].startswith("ID.")), 227)  # the count of the spec, section 7
		self.assertEqual((ws.print_area, ws.page_setup.paperSize, ws.page_setup.orientation),
		                 ("'اليومية الفندقية'!$A$1:$CE$46", "9", "landscape") if isinstance(ws.page_setup.paperSize, str)
		                 else ("'اليومية الفندقية'!$A$1:$CE$46", 9, "landscape"))

	def test_the_workbook_gives_back_what_was_printed_and_the_fingerprints_are_worked_out_from_it(self):
		r = self.rooms(4, 101)
		self.guest(r[0], "PO")
		self.vip(r[1], "UT Vip", "UT Post")
		self.guest(r[2], "RPO", market_segment="Complimentary")
		f = u2.files(self.approved())
		wb = load_workbook(io.BytesIO(f["xlsx"]), data_only=True)
		ws = wb["اليومية الفندقية"]
		self.assertRegex(ws["BF4"].value, r"^\d{4}/000028$")
		self.assertEqual(str(ws["AT4"].value)[:10], str(self.d))
		self.assertEqual(ws["AT4"].number_format, "dd/mm/yyyy")
		self.assertEqual(ws["G39"].value, "103")
		self.assertIsNone(ws["B1"].value)  # the trial label is off unless asked for
		self.assertEqual(len(ws._images), 2)  # the logo and the code
		# as a reader of the file does it, from the sheets alone
		ids = {k: None if v is None else str(v) for k, v in wb["_id"].iter_rows(min_row=2, values_only=True)}
		self.assertEqual(ids["ID.DAILY_NO"], "000028")
		p, every = {}, {}
		for fid, cell, kind, derived in wb["_map"].iter_rows(min_row=2, values_only=True):
			if derived == "yes":
				continue
			x = ws[cell].value
			if x is not None:
				x = str(round(x * 100)) if kind == "money" and x != "متعدد" else "MULTI" if x == "متعدد" else \
					str(x)[:10] if kind == "date" else f"{float(x):.2f}".rstrip("0").rstrip(".") if kind == "pct" else str(x)
			every[fid] = x
			if kind in ("int", "money", "code", "date", "rooms", "pct"):
				p[fid] = x
		for k in ("ID.LAYOUT", "ID.DAILY_NO", "ID.HOTEL", "ID.BUSINESS_DATE", "ID.REVISION", "ID.UNPRINTED"):
			p[k] = ids[k]

		def sha(o):
			return hashlib.sha256(json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
			                      .encode()).hexdigest()
		self.assertEqual(sha(p), f["hash_p"])
		self.assertEqual(ids["ID.HASH_P"], f["hash_p"])
		for fid, x, _k, _p in wb["_detail"].iter_rows(min_row=2, values_only=True):
			every[fid] = x
		every.update({k: x for k, x in ids.items() if not k.startswith("ID.HASH_")})
		every = {k: x for k, x in every.items() if not re.fullmatch(r"VIP\.\d+\.(NAME|POSITION)", k)}
		self.assertEqual(sha(every), f["hash_d"])
		self.assertEqual(f["qr"][-24:], f["hash_p"][:24].upper())
		self.assertRegex(f["qr"], r"^W6\.U2\.TR11\.\d{6}\.000028\.R0\.[0-9A-F]{24}$")

	def test_the_longest_text_fits_the_code_and_nothing_longer_is_drawn(self):
		ids = {"ID.HOTEL": ("AB123", "code"), "ID.BUSINESS_DATE": ("2026-12-28", "date"),
		       "ID.DAILY_NO": ("999999", "code"), "ID.REVISION": (99, "int"), "ID.UNPRINTED": (1600, "int"),
		       "ID.HASH_P": ("a" * 64, "code")}
		text = u2.qr_payload(ids, "1")
		self.assertLessEqual(len(text), 61)
		self.assertIn("X1600", text)
		self.assertIsNone(u2.qr_payload({**ids, "ID.HOTEL": ("AB1234567", "code")}, "1"))

	def test_one_setting_leaves_the_identity_only_or_no_code(self):
		self.rooms(1, 101)
		name = self.approved()
		full = u2.files(name)["qr"]
		for mode, want in (("id", full[:-25]), ("0", None)):
			frappe.defaults.set_global_default("kamra_daily_qr", mode)
			try:
				self.assertEqual(u2.files(name)["qr"], want)
			finally:
				frappe.defaults.set_global_default("kamra_daily_qr", "1")

	def test_the_trial_label_is_printed_when_asked_for(self):
		self.rooms(1, 101)
		name = self.approved()
		self.assertNotIn("رمز QR تجريبي", u2.files(name)["html"])
		frappe.defaults.set_global_default("kamra_daily_trial", "1")
		try:
			f = u2.files(name)
		finally:
			frappe.defaults.set_global_default("kamra_daily_trial", "0")
		self.assertIn("رمز QR تجريبي", f["html"])
		self.assertEqual(load_workbook(io.BytesIO(f["xlsx"])).worksheets[0]["B1"].value, "رمز QR تجريبي")

	def test_the_endpoints_give_the_page_the_list_and_the_picture(self):
		r = self.rooms(8, 101)
		for room in r[:7]:
			self.block(room, "Maintenance")
		name = self.approved()
		pdf = hd.daily_pdf(name)
		self.assertEqual(pdf["fname"], f"WAFY06_U2_TR11_{self.d}_r0.pdf")
		self.assertEqual(pdf["annex"]["fname"], f"WAFY06_U2_TR11_{self.d}_r0_annex.pdf")
		self.assertTrue(hd.daily_xlsx(name)["fname"].endswith("_r0.xlsx"))
		self.assertEqual(len(hd.daily_png(name)), 1 + len(u2.annex_pages(u2.files(name)["lists"])))
		self.assertEqual(len(hd.daily_print(name)["pages"]), 2)


# ------------------------------------------------------------ values and approval

class ValuesTestCase(IntegrationTestCase):
	def test_a_count_is_whole_and_never_rounded_or_cut(self):
		self.assertEqual(u2.canonical(0, "int"), "0")
		self.assertEqual(u2.canonical(9999, "int"), "9999")
		self.assertIsNone(u2.canonical(None, "int"))
		for bad in (1.5, -1, 10000, "3.0", "x", True):
			with self.assertRaises(ValueError, msg=bad):
				u2.canonical(bad, "int", "RM.PHY.DBL")

	def test_unknown_and_zero_have_different_fingerprints(self):
		base = {f["id"]: (None, f["type"]) for f in u1.layout("U2")["fields"]}
		zero = dict(base, **{"RM.DU_ROOMS": (0, "int")})
		box = dict(base, **{"BX.DU.1": ("0", "rooms")})
		self.assertEqual(len({u2.hash_p(x) for x in (base, zero, box)}), 3)

	def test_codes_that_look_alike_have_different_fingerprints(self):
		base = {f["id"]: (None, f["type"]) for f in u1.layout("U2")["fields"]}
		self.assertEqual(len({u2.hash_p(dict(base, **{"BX.OOO.1": (c, "rooms")}))
		                      for c in ("101", "0101", "101A", "101a")}), 4)


class ApprovalTestCase(U2Fixtures):
	def setUp(self):
		super().setUp()
		self.start()

	def test_a_night_that_is_not_over_is_not_approved(self):
		self.rooms(1, 101)
		with patch.object(hd, "now_datetime", lambda: get_datetime(f"{today()} 12:00:00")):
			name = hd.take_snapshot(self.prop, today(), closed_at=f"{today()} 11:00:00")
			with self.assertRaisesRegex(frappe.ValidationError, "not over"):
				self.as_user(APPROVER, hd.approve_daily, name)

	def test_a_close_before_the_end_of_the_night_is_said_and_never_taken_for_proof(self):
		self.rooms(1, 101)
		frappe.set_user(NIGHT_AUDITOR)  # nosemgrep: frappe-setuser -- the night auditor's own run
		name = hd.take_snapshot(self.prop, self.d, closed_at=f"{self.d} 12:00:00")
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		out = self.approve(name)
		self.assertIn("closed before the night ended", " ".join(out["warnings"]))
		good = self.approve(self.take(add_days(self.d, -1)))
		self.assertEqual(good["warnings"], [])

	def test_the_closing_words_are_printed_on_a_closed_and_approved_night_only(self):
		"""Batagonun, 30 Dec 2026, on the words the central office looks for."""
		self.rooms(1, 101)
		words = "أُقفلت الليلة والبيانات نهائية"
		notes = lambda n: u2.daily(frappe.get_doc("Hotel Daily", n))["values"]["NOTES"][0] or ""
		name = self.take()
		self.assertNotIn(words, notes(name))  # prepared, not approved: still a draft
		self.approve(name)
		self.assertEqual(notes(name), f"• {words}")
		f = u2.files(name)
		self.assertIn(words, f["html"])
		ws = load_workbook(io.BytesIO(f["xlsx"]))["اليومية الفندقية"]
		self.assertIn(words, ws["C42"].value)

	def test_the_closing_words_are_left_out_when_the_audit_closed_before_the_night_ended(self):
		self.rooms(1, 101)
		frappe.set_user(NIGHT_AUDITOR)  # nosemgrep: frappe-setuser -- the night auditor's own run
		name = hd.take_snapshot(self.prop, self.d, closed_at=f"{self.d} 12:00:00")
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		self.approve(name)
		self.assertNotIn(u2.CLOSED, u2.files(name)["html"])

	def test_the_closing_words_follow_the_unprinted_count_and_need_both_times(self):
		doc = frappe._dict(status="Approved", business_date="2026-12-28", closed_at="2026-12-29 04:00:00",
		                   approved_at="2026-12-29 12:00:00")
		self.assertTrue(u2.night_closed(doc))
		for bad in ({"status": "Prepared"}, {"status": "Rejected"}, {"closed_at": None}, {"approved_at": None},
		            {"closed_at": "2026-12-28 20:00:00"}, {"approved_at": "2026-12-29 03:59:00"}):
			self.assertFalse(u2.night_closed(frappe._dict(doc, **bad)), bad)
		self.assertTrue(u2.night_closed(frappe._dict(doc, status="Superseded")))  # an issued copy stays as it went out
		r = self.rooms(7, 201)
		for room in r:
			self.block(room, "Maintenance")
		name = self.approved()
		self.assertEqual(u2.files(name)["printed"]["NOTES"][0], f"• أرقام غير مطبوعة: 1 • {u2.CLOSED}")

	def test_a_list_over_400_stops_the_approval_and_loses_nothing(self):
		self.rooms(1, 101)
		name = self.take()
		doc = frappe.get_doc("Hotel Daily", name)
		s = json.loads(doc.snapshot)
		s["__unified__"]["values"]["SR.DU"] = [", ".join(str(n) for n in range(1, 402)), "rooms"]
		for n in range(1, 402):
			s["__unified__"]["values"][f"SR.DU.{n}.USES"] = [1, "int"]
		frappe.db.set_value("Hotel Daily", name, "snapshot", json.dumps(s))
		with self.assertRaisesRegex(frappe.ValidationError, "400"):
			self.approve(name)


class CorrectionTestCase(U2Fixtures):
	def setUp(self):
		super().setUp()
		self.start()
		self.r = self.rooms(9, 101)
		self.block(self.r[0], "Maintenance")
		self.day_use(self.r[4])
		self.vip(self.r[5], "UT Vip", "UT Post")
		self.name = self.approved()

	def fix(self, changes, name=None):
		return self.as_user(NIGHT_AUDITOR, hd.request_correction, name or self.name, changes, "UT reason", "UT-DEC-1")

	def values(self, name):
		return hd._unified_of(frappe.get_doc("Hotel Daily", name))["values"]

	def approve_with(self, name, **kw):
		noon = get_datetime(f"{add_days(self.d, 1)} 13:00:00")
		with patch.object(hd, "now_datetime", lambda: noon):
			return self.as_user(APPROVER, lambda: hd.approve_daily(name, **kw))

	def test_a_day_use_count_that_differs_from_its_list_waits_for_a_reason(self):
		new = self.fix({"RM.DU_ROOMS": 3})
		for bad in ({}, {"du_reason": "COUNT_WRONG"}, {"du_reason": "OTHER"}, {"du_reason": "OTHER", "du_note": " x "},
		            {"du_reason": "LIST_SHORT", "du_note": "x" * 141}):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				self.approve_with(new, **bad)
		self.assertEqual(frappe.db.get_value("Hotel Daily", new, "status"), "Prepared")
		with self.assertRaises(frappe.PermissionError):  # who asked for it is not the reviewer
			self.as_user(NIGHT_AUDITOR, lambda: hd.approve_daily(new, du_reason="LIST_SHORT"))
		self.approve_with(new, du_reason="LIST_SHORT", du_note="UT sheet page 2")
		f = u2.files(new)
		self.assertEqual((f["printed"]["RM.DU_ROOMS"][0], self.values(new)["SR.DU"][0]), (3, "105"))  # both as they came
		self.assertEqual(f["detail"]["AP.DU_REVIEW"][0], "LIST_SHORT")
		notes = f["printed"]["NOTES"][0]
		for word in ("العدد 3 والقائمة 1", "رقم ناقص من الكشف: UT sheet page 2", u1._name(APPROVER),
		             f"{add_days(self.d, 1)}"):
			self.assertIn(word, notes)
			self.assertIn(word, load_workbook(io.BytesIO(f["xlsx"]))["اليومية الفندقية"]["C42"].value)
		log = frappe.get_all("Agent Action Log", filters={"reference_name": new}, pluck="rationale",
		                     order_by="creation desc", limit=1)
		self.assertIn("LIST_SHORT", log[0])

	def test_the_review_does_not_pass_to_the_next_revision(self):
		new = self.fix({"RM.DU_ROOMS": 3})
		self.approve_with(new, du_reason="OTHER", du_note="UT why")
		again = self.fix({"RM.DU_ROOMS": 4}, name=new)
		with self.assertRaisesRegex(frappe.ValidationError, "4"):
			self.approve_with(again)
		right = u2.daily(frappe.get_doc("Hotel Daily", again))["values"]
		self.assertNotIn("AP.DU_REVIEW", right)

	def test_a_count_and_a_list_that_agree_ask_for_nothing(self):
		new = self.fix({"SR.DU": {"105": 1, "106": 1}, "RM.DU_ROOMS": 2})
		self.approve_with(new, du_reason="LIST_SHORT")  # given by mistake: nothing to review, nothing kept
		self.assertNotIn("AP.DU_REVIEW", u2.files(new)["detail"])

	def test_a_wrong_count_is_refused_and_asked_for_again(self):
		wrong = self.fix({"RM.DU_ROOMS": 3})
		with self.assertRaises(frappe.ValidationError):
			self.fix({"RM.DU_ROOMS": 1, "SR.OOO": ["102"]})  # one correction waits at a time
		with self.assertRaises(frappe.PermissionError):
			self.as_user(NIGHT_AUDITOR, hd.reject_correction, wrong, "UT wrong count")
		with self.assertRaises(frappe.ValidationError):
			self.as_user(APPROVER, hd.reject_correction, wrong, " ")
		self.as_user(APPROVER, hd.reject_correction, wrong, "UT wrong count")
		self.assertEqual([frappe.db.get_value("Hotel Daily", n, "status") for n in (wrong, self.name)],
		                 ["Rejected", "Approved"])
		with self.assertRaises(frappe.ValidationError):
			self.approve_with(wrong, du_reason="LIST_SHORT")
		with self.assertRaises(frappe.ValidationError):  # the approved daily is corrected, never refused
			self.as_user(APPROVER, hd.reject_correction, self.name, "UT no")
		new = self.fix({"SR.OOO": ["102"]})
		self.assertEqual(frappe.db.get_value("Hotel Daily", new, "revision"), 2)
		self.approve_with(new)

	def test_a_use_with_no_room_is_counted_and_reviewed(self):
		night = add_days(self.d, -1)
		res = make_reservation(self.prop, self.rt, night, night, status="Checked In", is_day_use=1, room=self.r[8])
		frappe.db.set_value("Reservation", res.name, "room", None)  # the desk needs one: an old or brought-in record
		name = self.take(night)
		noon = get_datetime(f"{self.d} 12:00:00")
		with patch.object(hd, "now_datetime", lambda: noon):
			with self.assertRaisesRegex(frappe.ValidationError, "1 .*0"):
				self.as_user(APPROVER, hd.approve_daily, name)
			self.as_user(APPROVER, lambda: hd.approve_daily(name, du_reason="NO_NUMBER"))
		self.assertIn("غرفة بلا رقم مسجل", u2.files(name)["printed"]["NOTES"][0])

	def test_a_correction_keeps_the_number_and_raises_the_revision(self):
		new = self.fix({"SR.DU": {"105": 2, "106": 1}, "RM.DU_ROOMS": 2})
		a, b = (frappe.get_doc("Hotel Daily", n) for n in (self.name, new))
		self.assertEqual((a.daily_no, a.spec_rev, b.revision), (b.daily_no, b.spec_rev, 2))
		self.assertEqual(b.spec_rev, "06.0")
		self.assertEqual(json.loads(b.vip_list), json.loads(a.vip_list))
		v = self.values(new)
		self.assertEqual((v["SR.DU"][0], v["SR.DU.105.USES"][0], v["SR.DU.106.USES"][0]), ("105, 106", 2, 1))
		self.assertEqual(self.values(self.name)["SR.DU"][0], "105")
		self.approve(new)
		f = u2.files(new)
		self.assertIn(".R1.", f["qr"])
		self.assertEqual(f["detail"]["RM.DU_USES"][0], 3)

	def test_a_room_that_is_not_in_the_directory_is_refused(self):
		for bad in ({"SR.OOO": ["999"]}, {"SR.OOO": ["101", "101"]}, {"SR.DU": {"105": 0}}, {"SR.DU": {"105": 1.5}},
		            {"SR.OOO": "0101"}):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				self.fix(bad)

	def test_a_count_with_a_fraction_is_refused(self):
		for bad in (1.5, "1.5", "x", -1, 10000, "٣"):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				self.fix({"RM.DU_ROOMS": bad})

	def test_the_vip_list_is_corrected_whole_by_who_may_see_it_and_the_log_has_the_count(self):
		change = {"VIP": [{"ROOM": "107", "NAME": "UT New Vip", "POSITION": "UT New Post"}]}
		with patch.object(u2, "may_see_vip", lambda *a: False), self.assertRaises(frappe.PermissionError):
			self.fix(change)
		new = self.fix(change)
		doc = frappe.get_doc("Hotel Daily", new)
		self.assertEqual(json.loads(doc.vip_list)[0]["ROOM"], "107")
		self.assertEqual(doc.correction_fields, "VIP")
		log = frappe.get_all("Agent Action Log", fields=["*"], order_by="creation desc", limit=5)
		self.assertNotIn("UT New", frappe.as_json(log) + (doc.correction_fields or "") + doc.snapshot)

	def test_the_hundredth_revision_is_refused(self):
		frappe.db.set_value("Hotel Daily", self.name, "revision", 100)
		with self.assertRaisesRegex(frappe.ValidationError, "99"):
			self.fix({"RM.DU_ROOMS": 3})
