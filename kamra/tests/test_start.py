"""Go Live (kamra.start): the start file and its signature, the button, the
training site beside it, and undoing a start. WAFY is played here by a key of
its own; the example both programs read is in start_file_06.json."""

from __future__ import annotations

import base64
import json
import os
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_to_date, get_datetime, now_datetime, today

from kamra import official_site as site
from kamra import signed_file, start
from kamra.settings import clear_cache, write_kv
from kamra.tests.audit_fixtures import (
	PROP_A,
	PROP_B,
	AuditTestCase,
	ensure_user,
	make_guest,
	make_property,
	make_reservation,
	make_room,
	make_room_type,
)

GM, IT = "ut-start-gm@example.com", "ut-start-it@example.com"
WORD = "UT-only-9Kq!word"
WAFY = signed_file.new_key()


class StartCase(AuditTestCase):
	def setUp(self):
		super().setUp()
		from frappe.utils.password import update_password
		frappe.flags.site_kind_in_tests = True
		self.addCleanup(frappe.flags.pop, "site_kind_in_tests", None)
		self.addCleanup(frappe.set_user, "Administrator")
		ensure_user(GM, ["Hotel Admin"])
		ensure_user(IT, ["System Manager"])
		for u in (GM, IT):
			update_password(u, WORD)
			frappe.cache.delete_value(f"kamra_go_live_tries:{u}")
		make_property(PROP_A)
		self.rt = make_room_type(PROP_A, "DBL")
		frappe.db.set_value("Room Type", self.rt, "central_code", "DBL")
		self.rooms = [make_room(PROP_A, self.rt, n) for n in ("101", "102", "1204")]
		write_kv(PROP_A, "central_property_code", "TR11")
		clear_cache()
		site.set_fields(kind=site.PREPARING, setup_property=PROP_A, training_site="no-such-site", wafy_code=None, start_no=None,
		                opening_choice="None", opening_totals=None, start_file=None, start_sha256=None, opened_at=None, certificate=None)
		frappe.set_user(IT)
		self.pair = start.exchange_codes(signed_file.code_of(WAFY).lower().replace("-", " "))

	def content(self, **change) -> dict:
		rooms = change.pop("rooms", None) or start.directory(PROP_A)
		c = {"start": "GL-0001", "hotel": "TR11", "hotel_name": "فندق تجربة", "start_night": today(), "first_number": "000001",
		     "spec": "06.0", "layout": "U2", "decided_by": "admin", "decided_at": "2026-12-30T08:00:00Z", "trial_nights": 9,
		     "rooms": rooms, "rooms_count": len(rooms), "rooms_sha256": start.directory_hash(rooms), "night_close": "03:00",
		     "send_due": "10:00", "issued_at": "2026-12-30T08:00:00Z"}
		return {**c, **change}

	def file(self, key=WAFY, **change) -> str:
		return signed_file.sign(start.START_FILE, self.content(**change), key)

	def press(self, file=None, word=WORD):
		return start.go_live(self.file() if file is None else file, word)

	def refused(self, words, call, *args, kind=frappe.ValidationError):
		with self.assertRaisesRegex(kind, words):
			call(*args)
		self.assertNotEqual(site.kind(), site.OFFICIAL)


class TestTheFile(StartCase):
	def test_a_file_from_another_program_is_refused(self):
		self.refused("not signed by the WAFY", self.press, self.file(key=signed_file.new_key()))

	def test_a_file_without_a_signature_is_refused(self):
		f = json.loads(self.file())
		for gone in ("signature", "key", "sha256"):
			self.refused("not a start file", self.press, json.dumps({k: v for k, v in f.items() if k != gone}))
		self.refused("not whole", self.press, json.dumps({**f, "signature": ""}))

	def test_a_new_date_with_a_new_sound_fingerprint_is_refused(self):
		"""Anybody can work out a fingerprint again; nobody the signature."""
		f = json.loads(self.file())
		other = json.loads(self.file(start_night=add_days(today(), -1)))
		self.refused("changed after WAFY signed", self.press,
		             json.dumps({**f, "content": other["content"], "sha256": other["sha256"]}))

	def test_another_key_put_in_the_file_is_refused(self):
		mine = json.loads(self.file(key=signed_file.new_key(), start_night=add_days(today(), -1)))
		self.refused("not signed by the WAFY", self.press, json.dumps(mine))
		self.refused("changed after WAFY signed", self.press, json.dumps({**mine, "key": json.loads(self.file())["key"]}))

	def test_what_is_not_a_file_is_refused(self):
		for x in ("", "{}", "[]", "x" * 50, self.file().replace("WAFY-START-1", "WAFY-START-2")):
			self.refused("not a start file", self.press, x)

	def test_a_signed_file_that_lacks_what_a_start_needs_is_refused(self):
		for bad in ({"start": "GL-1"}, {"first_number": "1"}, {"first_number": "000000"}, {"rooms_count": 2},
		            {"rooms_sha256": "0" * 64}, {"start_night": "01/02/2027"}, {"hotel": None}):
			self.refused("does not hold what a start needs", self.press, self.file(**bad))

	def test_the_short_codes(self):
		self.assertRegex(self.pair["kamra_code"], r"^([0-9A-HJKMNP-TV-Z]{4}-){3}[0-9A-HJKMNP-TV-Z]{4}$")
		self.assertEqual(self.pair["wafy_code"], signed_file.code_of(WAFY))
		for bad in ("", "ABCD", "IIII-IIII-IIII-IIII", self.pair["kamra_code"]):
			self.assertRaises(frappe.ValidationError, start.exchange_codes, bad)

	def test_no_file_is_read_before_the_codes_are_exchanged(self):
		site.set_fields(wafy_code=None)
		self.refused("short code", self.press)

	def test_the_example_both_programs_read(self):
		from kamra.hotel_daily_u2 import LAYOUT_DIR
		with open(os.path.join(LAYOUT_DIR, "start_file_06.json"), encoding="utf-8") as f:
			ex = json.load(f)
		for k in ("start_file", "certificate"):
			x = ex[k]
			self.assertEqual(signed_file.short_code(base64.b64decode(json.loads(x["file"])["key"])), x["code"])
			content, digest = signed_file.read(x["file"], x["format"], x["code"])
			self.assertEqual((content, digest), (x["content"], x["sha256"]))
		self.assertEqual(start.directory_hash(ex["directory"]["rooms"]), ex["directory"]["sha256"])
		self.assertEqual(start.directory_hash(list(reversed(ex["directory"]["rooms"]))), ex["directory"]["sha256"])
		for bad in ex["refused"]:
			with self.assertRaises(signed_file.NotSound, msg=bad["why"]):
				signed_file.read(bad["file"], ex["start_file"]["format"], ex["start_file"]["code"])


class TestTheButton(StartCase):
	def test_it_starts_the_hotel_on_the_night_and_number_of_the_file(self):
		out = self.press()
		self.assertFalse(out["already"])
		self.assertEqual(site.kind(), site.OFFICIAL)
		doc = frappe.get_doc(site.DOCTYPE)
		self.assertEqual((doc.start_no, str(doc.start_night), doc.first_number, doc.opened_by, doc.trial_nights),
		                 ("GL-0001", today(), "000001", IT, 9))
		self.assertEqual(str(frappe.db.get_value("Property", PROP_A, "business_date")), today())
		self.assertEqual(frappe.db.get_value("Hotel Daily Numbering", PROP_A, ["start_no", "source_ref"]), (1, "GL-0001"))
		self.assertTrue(frappe.db.exists("Agent Action Log", {"action_type": "go_live", "property": PROP_A}))
		self.assertFalse(start.state()["can_press"])

	def test_only_the_system_manager_presses_it_and_the_attempt_is_kept(self):
		file = self.file()
		frappe.set_user(GM)
		for call, args in ((start.go_live, (file, WORD)), (start.look, (file,)), (start.cancel_start, ("a reason", WORD)),
		                   (start.exchange_codes, (signed_file.code_of(WAFY),)), (start.state, ()), (start.certificate, ()),
		                   (start.try_training_again, ())):
			self.refused("system manager", call, *args, kind=frappe.PermissionError)
		self.assertEqual(frappe.db.count("Agent Action Log", {"action_type": "go_live_refused",
		                                                      "rationale": ("like", f"%{GM}")}), 7)

	def test_the_password_is_ones_own_and_five_wrong_ones_wait(self):
		for _n in range(start.TRIES):
			self.refused("password is wrong", self.press, None, "not it")
		self.refused("ten minutes", self.press)
		frappe.cache.delete_value(f"kamra_go_live_tries:{IT}")
		self.press()

	def test_a_second_press_changes_nothing_and_another_file_is_refused(self):
		file = self.file()
		self.press(file)
		at = frappe.db.get_single_value(site.DOCTYPE, "opened_at")
		self.assertTrue(self.press(file)["already"])
		self.assertTrue(start.look(file)["already"])
		self.assertEqual(frappe.db.get_single_value(site.DOCTYPE, "opened_at"), at)
		for other in (self.file(start="GL-0002"), self.file(start_night=add_days(today(), -1))):
			with self.assertRaisesRegex(frappe.ValidationError, "already started with GL-0001"):
				self.press(other)
			self.assertTrue(start.look(other)["problems"])

	def test_a_room_that_differs_stops_it_and_is_named(self):
		ours = start.directory(PROP_A)
		for rooms, words in ((ours[:-1], "room 1204 is here and not in WAFY"), ([*ours, ["1305", "DBL"]], "room 1305 is in WAFY"),
		                     ([["101", "STE"], *ours[1:]], "room 101 is of type DBL here and STE")):
			self.assertIn(words, " ".join(start.look(self.file(rooms=rooms))["problems"]))
			self.refused(words, self.press, self.file(rooms=rooms))

	def test_it_waits_for_its_day_and_takes_a_late_press(self):
		self.refused("that day has not come", self.press, self.file(start_night=add_days(today(), 2)))
		self.press(self.file(start_night=add_days(today(), -1)))
		self.assertEqual(str(frappe.db.get_value("Property", PROP_A, "business_date")), add_days(today(), -1))

	def test_another_hotel_or_another_form_stops_it(self):
		self.refused("for the hotel TR22", self.press, self.file(hotel="TR22"))
		self.refused("06.1", self.press, self.file(spec="06.1"))

	def test_no_other_kind_of_site_starts(self):
		for k in (site.TRAINING, site.ARCHIVE, site.CANCELLED):
			site.set_fields(kind=k)
			self.refused("official site, once its setup is there", self.press)

	def test_a_stop_half_way_leaves_the_site_as_it_was(self):
		frappe.db.savepoint("half")
		with patch("kamra.savings.log_action", side_effect=RuntimeError("the power went")):
			self.assertRaises(RuntimeError, self.press)
		frappe.db.rollback(save_point="half")
		frappe.clear_document_cache(site.DOCTYPE, site.DOCTYPE)
		self.assertEqual(site.kind(), site.PREPARING)
		self.assertFalse(frappe.db.exists("Hotel Daily Numbering", PROP_A))
		self.press()

	def test_the_start_record_is_nobodys_to_change(self):
		self.press()
		rec = frappe.get_doc("Hotel Daily Numbering", PROP_A)
		rec.start_no = 5
		self.assertRaises(frappe.ValidationError, rec.save, ignore_permissions=True)
		self.assertRaises(frappe.ValidationError, frappe.delete_doc, "Hotel Daily Numbering", PROP_A, ignore_permissions=True)


class TestTheTrainingSite(StartCase):
	def test_it_is_closed_after_the_start_and_what_stopped_that_is_kept(self):
		with patch.object(start, "beside", return_value=True), patch.object(start, "_there") as there:
			self.press()
			self.assertEqual(start.close_training(), "Archived")
			there.assert_called_once_with("no-such-site", start._shut, "GL-0001", PROP_A)
			there.side_effect = frappe.ValidationError("no room on the disk")
			self.assertIn("no room on the disk", start.try_training_again())
		self.assertEqual(site.kind(), site.OFFICIAL)  # the start stands
		self.assertEqual(start.close_training(), "Not on this machine")

	def test_only_a_site_of_this_machine_is_reached(self):
		for name in (None, "", "../other", "a/b", frappe.local.site, "no-such-site"):
			self.assertFalse(start.beside(name), name)

	def test_a_training_site_is_shut_once_and_opened_again_by_the_same_start(self):
		site.set_fields(kind=site.TRAINING)
		others = [p for p in frappe.get_all("Property", {"disabled": 0}, pluck="name") if p != PROP_A]
		frappe.db.set_value("Property", {"name": ("in", others or [""])}, "disabled", 1)
		start._shut("GL-0001", PROP_A)
		self.assertEqual(site.kind(), site.ARCHIVE)
		start._shut("GL-0001", PROP_A)
		start._reopen("GL-0002")
		self.assertEqual(site.kind(), site.ARCHIVE)
		start._reopen("GL-0001")
		self.assertEqual(site.kind(), site.TRAINING)

	def test_a_training_site_of_several_hotels_is_not_shut_for_one(self):
		make_property(PROP_B)
		site.set_fields(kind=site.TRAINING)
		self.assertRaisesRegex(frappe.ValidationError, PROP_B, start._shut, "GL-0001", PROP_A)
		self.assertEqual(site.kind(), site.TRAINING)


class TestUndoing(StartCase):
	def read(self, file):
		return signed_file.read(file, start.CERTIFICATE, self.pair["kamra_code"])[0]

	def opening(self):
		frappe.flags.opening_entry = True
		site.set_fields(opening_choice="Statement", opening_totals=json.dumps({"booking": {"count": 1, "total": None}}))
		try:
			return make_reservation(PROP_A, self.rt, today(), add_days(today(), 2), guest=make_guest("UT Opening"))
		finally:
			frappe.flags.opening_entry = False

	def test_a_site_that_never_operated_is_closed_and_says_so_with_its_signature(self):
		res = self.opening()  # brought in before the start: setup, not operation
		self.press()
		out = start.cancel_start("التاريخ غير مناسب", WORD)
		self.assertTrue(out["cancelled"])
		c = self.read(out["file"])
		self.assertEqual((c["result"], c["start"], c["hotel"], c["first"], c["reason"]),
		                 ("NONE", "GL-0001", "TR11", None, "التاريخ غير مناسب"))
		self.assertEqual(site.kind(), site.CANCELLED)
		self.assertEqual(start.certificate(), out["file"])
		with self.assertRaisesRegex(frappe.ValidationError, "cancelled"):
			make_guest("UT Too Late")
		with self.assertRaisesRegex(frappe.ValidationError, "cancelled"):
			frappe.get_doc("Reservation", res.name).save(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "no start to cancel"):
			start.cancel_start("مرة أخرى", WORD)

	def test_one_booking_stops_it_though_no_daily_ever_came(self):
		self.press()
		res = make_reservation(PROP_A, self.rt, today(), add_days(today(), 1))
		out = start.cancel_start("تغيير التاريخ", WORD)
		self.assertFalse(out["cancelled"])
		self.assertIn(out["first"]["table"], ("Guest", "Reservation"))
		c = self.read(out["file"])
		self.assertEqual(c["result"], "OPERATED")
		self.assertLessEqual(c["first"]["at"], c["checked_at"])
		self.assertEqual(site.kind(), site.OFFICIAL)
		self.assertTrue(frappe.db.exists("Reservation", res.name))

	def test_an_arrival_of_an_opening_booking_is_operation(self):
		res = self.opening()
		self.press()
		self.assertIsNone(start.first_operation(get_datetime(frappe.db.get_single_value(site.DOCTYPE, "opened_at"))))
		frappe.db.set_value("Reservation", res.name, "status", "Checked In")
		self.assertFalse(start.cancel_start("تغيير التاريخ", WORD)["cancelled"])

	def test_what_a_timer_writes_does_not_stop_it(self):
		from kamra import site_tables as st
		self.assertLessEqual(st.BY_ITSELF, st.OPERATION)
		for real in ("Reservation", "Folio", "Cashier Session", "Cashier Transaction", "Night Audit Run", "Night Audit Log",
		             "City Ledger Entry", "Folio Ledger Entry", "POS Order", "Hotel Daily", "Guest"):
			self.assertNotIn(real, st.BY_ITSELF)

	def test_it_needs_a_reason_and_the_password(self):
		self.press()
		with self.assertRaisesRegex(frappe.ValidationError, "Write why"):
			start.cancel_start("  ", WORD)
		with self.assertRaisesRegex(frappe.ValidationError, "password is wrong"):
			start.cancel_start("تغيير التاريخ", "no")

	def test_a_reservation_may_be_saved_on_the_official_site(self):
		self.press()
		self.assertTrue(make_reservation(PROP_A, self.rt, today(), add_days(today(), 1)).name)
		self.assertGreater(add_to_date(now_datetime(), days=1), now_datetime())

	def test_an_operation_that_meets_a_cancellation_gets_plain_words(self):
		self.press()
		real = frappe.db.sql

		def met(query, *a, **k):
			if "LOCK IN SHARE MODE" in str(query):
				raise frappe.QueryDeadlockError(1213, "Deadlock found")
			return real(query, *a, **k)
		with patch.object(frappe.db, "sql", met), patch.object(frappe.db, "rollback"), \
				self.assertRaisesRegex(frappe.ValidationError, "being changed at this moment"):
			make_guest("UT meets a cancellation")


class TestTheWords(AuditTestCase):
	def test_every_message_of_the_screen_is_in_arabic(self):
		import ast
		import csv
		app = frappe.get_app_path("kamra")
		with open(os.path.join(app, "translations", "ar.csv"), encoding="utf-8") as f:
			known = {r[0] for r in csv.reader(f) if r}
		from kamra import opening
		said = {*start.WHY.values(), *opening.LABELS.values()}
		for path in ("start.py", "official_site.py", "opening.py"):
			with open(os.path.join(app, path), encoding="utf-8") as f:
				said |= {n.args[0].value for n in ast.walk(ast.parse(f.read())) if isinstance(n, ast.Call)
				         and getattr(n.func, "id", "") == "_" and isinstance(n.args[0], ast.Constant)}
		self.assertGreater(len(said), 40)
		self.assertEqual(sorted(said - known), [])
