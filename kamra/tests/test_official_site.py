"""The training site, the official site and the archive (kamra.official_site).

The move between two real databases, with a row in every table, is
kamra.tests.official_site_two_sites. Here the pieces are held one by one."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from kamra import official_site as site
from kamra import site_tables as st
from kamra.tests.audit_fixtures import (
	PROP_A,
	PROP_B,
	TODAY,
	AuditTestCase,
	d,
	ensure_user,
	make_guest,
	make_property,
	make_reservation,
	make_room,
	make_room_type,
)

GM = "ut-official-gm@example.com"
OUTSIDE = "no-such-person@example.com"


class OfficialSiteCase(AuditTestCase):
	def setUp(self):
		super().setUp()
		frappe.flags.site_kind_in_tests = True
		self.addCleanup(frappe.flags.pop, "site_kind_in_tests", None)
		self.addCleanup(frappe.set_user, "Administrator")
		make_property(PROP_A)
		self.rt = make_room_type(PROP_A)
		self.room = make_room(PROP_A, self.rt, "101")

	def be(self, kind: str):
		"""The site as this kind, without the row a real change leaves behind."""
		p = patch.object(site, "kind", return_value=kind)
		p.start()
		self.addCleanup(p.stop)

	def package(self, change=None, rehash: bool = True) -> str:
		p = json.loads(site.export_setup(PROP_A))
		if change:
			change(p)
			if rehash:
				p["hash"] = site.fingerprint(p["setup"])
		return json.dumps(p, ensure_ascii=False)

	def take(self, package: str, new_site: bool = True) -> dict:
		"""import_setup on this same database, inside the test's savepoint."""
		with patch.object(site, "what_is_here", return_value=[] if new_site else ["Reservation"]), \
		     patch.object(site, "set_kind") as marked:
			out = site.import_setup(package)
		marked.assert_called_once()
		self.assertEqual(marked.call_args.args, (site.PREPARING,))
		return out


class TestTables(OfficialSiteCase):
	def test_every_table_is_setup_or_operation(self):
		self.assertEqual(site.unclassified(), [])

	def test_the_lists_do_not_overlap_and_name_real_tables_and_fields(self):
		self.assertFalse(set(st.SETUP) & (st.OPERATION | st.AGAIN))
		self.assertFalse(st.OPERATION & st.AGAIN)
		self.assertLessEqual(st.LOGS, st.OPERATION)
		for dt, rule in {**st.CORE, **st.SETUP}.items():
			columns = set(frappe.db.get_table_columns(dt))
			named = {*rule.get("drop", ()), *rule.get("set", {}), *rule.get("only", {}), *rule.get("not", {})}
			self.assertLessEqual(named, columns, dt)
		for dt in st.OPERATION | st.AGAIN:
			self.assertTrue(frappe.db.exists("DocType", dt), dt)

	def test_a_table_nobody_sorted_stops_the_move_and_is_named(self):
		with patch.object(st, "OPERATION", st.OPERATION - {"Guest"}):
			with self.assertRaisesRegex(frappe.ValidationError, "Guest"):
				site.export_setup(PROP_A)

	def test_a_default_nobody_sorted_stops_the_move(self):
		frappe.defaults.set_global_default("kamra_new_thing", "1")
		with self.assertRaisesRegex(frappe.ValidationError, "kamra_new_thing"):
			site.export_setup(PROP_A)


class TestPackage(OfficialSiteCase):
	def test_no_operation_and_no_other_hotel_in_it(self):
		make_property(PROP_B)
		make_room(PROP_B, make_room_type(PROP_B), "999")
		guest = make_guest("UT Stays Behind")
		make_reservation(PROP_A, self.rt, TODAY, d(2), guest=guest)
		text = self.package()
		p = json.loads(text)
		self.assertFalse(set(p["setup"]["tables"]) & (st.OPERATION | st.AGAIN))
		self.assertNotIn("UT Stays Behind", text)
		self.assertEqual({r["property"] for r in p["setup"]["tables"]["Room"]["rows"]}, {PROP_A})
		self.assertEqual([r["name"] for r in p["setup"]["tables"]["Property"]["rows"]], [PROP_A])

	def test_a_room_moves_without_its_state(self):
		frappe.db.set_value("Room", self.room, {"housekeeping_status": "Dirty", "occupancy_status": "Occupied"})
		a = json.loads(self.package())
		row = next(r for r in a["setup"]["tables"]["Room"]["rows"] if r["name"] == self.room)
		self.assertEqual(row["room_number"], "101")
		self.assertNotIn("housekeeping_status", row)
		frappe.db.set_value("Room", self.room, "housekeeping_status", "Clean")
		self.assertEqual(json.loads(self.package())["hash"], a["hash"])

	def test_only_approved_prices_move(self):
		"""One row for every state of a price version: the approved one alone."""
		from kamra.tests.official_site_two_sites import _row
		states = [o for o in frappe.get_meta("Rate Plan Version").get_field("status").options.split("\n") if o]
		for s in states:
			_row("Rate Plan Version", f"UT-RPV-{s}", PROP_A, 1, {"status": (s,)})
		rows = site._rows("Rate Plan Version", st.SETUP["Rate Plan Version"], PROP_A)
		self.assertEqual([r["name"] for r in rows if r["name"].startswith("UT-RPV")], ["UT-RPV-Approved"])

	def test_no_password_and_no_key(self):
		secret = "UT-NOT-A-REAL-KEY"
		from frappe.utils.password import set_encrypted_password

		from kamra.tests.official_site_two_sites import _row
		for dt in ("ETA Settings", "Payment Gateway Settings", "Phone System", "iCal Feed"):
			_row(dt, f"UT-{dt}", PROP_A, 1, {})
			for f in frappe.get_meta(dt).fields:
				if f.fieldtype == "Password":
					set_encrypted_password(dt, f"UT-{dt}", secret, f.fieldname)
		frappe.db.set_value("Payment Gateway Settings", "UT-Payment Gateway Settings", "key_id", "UT-KEY-ID")
		frappe.db.set_value("iCal Feed", "UT-iCal Feed", "export_token", "UT-TOKEN")
		text = self.package()
		for word in (secret, "UT-KEY-ID", "UT-TOKEN"):
			self.assertNotIn(word, text)

	def test_links_to_the_outside_arrive_switched_off(self):
		from kamra.tests.official_site_two_sites import _row
		for dt in ("ETA Settings", "Payment Gateway Settings", "ZATCA Settings", "Phone System"):
			_row(dt, f"UT-{dt}", PROP_A, 1, {"enabled": (1,)})
		tables = json.loads(self.package())["setup"]["tables"]
		for dt in ("ETA Settings", "Payment Gateway Settings", "ZATCA Settings", "Phone System"):
			row = next(r for r in tables[dt]["rows"] if r["name"] == f"UT-{dt}")
			self.assertEqual(row["enabled"], 0, dt)

	def test_setup_that_points_to_the_operation_stops_the_move(self):
		area = next(f for f in frappe.get_meta("HK Area").fields if f.fieldtype == "Dynamic Link")
		setup = {"tables": {"HK Area": {"children": {}, "rows": [
			{"name": "UT-AREA", area.options: "Reservation", area.fieldname: "RES-1"}]}}}
		self.assertEqual(site.left_behind(setup), [f"HK Area UT-AREA: {area.fieldname} = RES-1"])
		with patch.object(site, "left_behind", return_value=["HK Area UT-AREA"]):
			with self.assertRaisesRegex(frappe.ValidationError, "UT-AREA"):
				site.export_setup(PROP_A)

	def test_only_the_system_manager(self):
		ensure_user(GM, ["Hotel Admin"])
		package = self.package()
		frappe.set_user(GM)
		for call in (lambda: site.export_setup(PROP_A), lambda: site.import_setup(package), site.check_archive):
			self.assertRaises(frappe.PermissionError, call)


class TestTheNewSite(OfficialSiteCase):
	def test_what_arrives_equals_what_left(self):
		package = self.package()
		frappe.db.set_value("Room", self.room, "room_number", "102")
		out = self.take(package)
		self.assertEqual(frappe.db.get_value("Room", self.room, "room_number"), "101")
		self.assertEqual(site.fingerprint(site.collect(PROP_A)), out["hash"])

	def test_a_value_changed_on_the_way_undoes_the_move(self):
		package, insert = self.package(), site._insert

		def spoil(dt, rows):
			insert(dt, [{**r, "room_number": "110"} for r in rows] if dt == "Room" else rows)
		with patch.object(site, "what_is_here", return_value=[]), patch.object(site, "set_kind") as marked, \
		     patch.object(site, "_insert", spoil):
			with self.assertRaisesRegex(frappe.ValidationError, f"Room {self.room}: room_number"):
				site.import_setup(package)
		marked.assert_not_called()

	def test_a_changed_package_is_refused(self):
		def cheaper(p):
			p["setup"]["tables"]["Room Type"]["rows"][0]["base_price"] = 1
		with self.assertRaisesRegex(frappe.ValidationError, "changed"):
			site.import_setup(self.package(cheaper, rehash=False))

	def test_another_version_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "same version"):
			site.import_setup(self.package(lambda p: p["versions"].update(kamra="0.0.1")))

	def test_something_else_is_refused(self):
		for x in ("[]", "{}", '{"format": "OTHER"}'):
			with self.assertRaisesRegex(frappe.ValidationError, "not a setup package"):
				site.import_setup(x)

	def test_a_site_with_operation_is_refused(self):
		make_reservation(PROP_A, self.rt, TODAY, d(2))
		package = self.package()
		self.be(site.TRAINING)
		self.assertLessEqual({"Property", "Reservation", "Guest"}, set(site.what_is_here()))
		with self.assertRaisesRegex(frappe.ValidationError, "Reservation"):
			site.import_setup(package)

	def test_a_second_import_is_refused_on_every_kind(self):
		package = self.package()
		for k in (site.PREPARING, site.OFFICIAL, site.ARCHIVE):
			with patch.object(site, "kind", return_value=k), self.assertRaisesRegex(frappe.ValidationError, "already"):
				site.import_setup(package)

	def test_a_table_of_the_operation_slipped_in_is_refused(self):
		def slip(p):
			p["setup"]["tables"]["Reservation"] = {"rows": [], "children": {}}
		with self.assertRaisesRegex(frappe.ValidationError, "Reservation does not move"):
			self.take(self.package(slip))

	def test_a_missing_target_is_named(self):
		def lose(p):
			p["setup"]["tables"]["Room Type"]["rows"] = []
		with self.assertRaisesRegex(frappe.ValidationError, "Room.room_type"):
			self.take(self.package(lose))

	def test_a_path_outside_the_files_folder_is_refused(self):
		for url in ("/files/../site_config.json", "/private/files/a/b.png", "/etc/passwd", "/files/"):
			self.assertRaises(frappe.ValidationError, site._file_path, url)

	def test_counters_go_no_lower_than_the_names_that_moved(self):
		name = frappe.get_doc({"doctype": "Season", "property": PROP_A, "season_name": "UT", "start_date": TODAY,
		                       "end_date": d(9), "room_type": self.rt, "rate": 900,
		                       "price": 900}).insert(ignore_permissions=True, ignore_mandatory=True).name
		self.assertGreaterEqual(json.loads(self.package())["setup"]["series"].get("", 0), int(name.split("-")[-1]))

	def test_nothing_is_recorded_before_the_start(self):
		self.be(site.PREPARING)
		with self.assertRaisesRegex(frappe.ValidationError, "has not started"):
			make_guest("UT Too Early")
		opening = frappe.get_doc({"doctype": "Guest", "first_name": "UT Opening"})
		opening.flags.via_opening = True
		opening.insert(ignore_permissions=True)
		make_room(PROP_A, self.rt, "103")  # its setup can still be completed

	def test_the_kind_changes_through_its_own_steps_only(self):
		doc = frappe.get_doc("Official Site")
		doc.kind = site.OFFICIAL
		self.assertRaises(frappe.ValidationError, doc.save, ignore_permissions=True)


class TestNothingLeavesTheTraining(OfficialSiteCase):
	def test_no_call_goes_out(self):
		from kamra import whatsapp
		from kamra.eta import client
		from kamra.webhooks import safe_post
		eta = frappe._dict(name="UT", environment="Production")
		with patch("requests.Session.request") as sent, patch("requests.post") as post, patch("requests.request") as req:
			for k in ("", site.TRAINING, site.PREPARING, site.ARCHIVE):
				with patch.object(site, "kind", return_value=k):
					self.assertRaises(frappe.ValidationError, safe_post, "https://example.com/hook")
					self.assertRaises(client.ETAError, client.token, eta)
					ok, why = whatsapp._post_graph(frappe._dict(), {})
					self.assertFalse(ok)
					self.assertIn("official site", why)
			for m in (sent, post, req):
				m.assert_not_called()

	def test_the_official_site_calls_out(self):
		self.be(site.OFFICIAL)
		self.assertFalse(site.outside_blocked())
		site.refuse_outside("example.com")

	def test_an_email_reaches_only_the_people_who_sign_in(self):
		self.be(site.TRAINING)
		ensure_user(GM, ["Hotel Admin"])
		for to, kept in ((GM, False), (OUTSIDE, True)):
			q = frappe.get_doc({"doctype": "Email Queue", "status": "Not Sent", "message": "x", "sender": GM,
			                    "recipients": [{"recipient": to, "status": "Not Sent"}]}).insert(ignore_permissions=True)
			self.assertEqual(q.status, "Error" if kept else "Not Sent")
			self.assertEqual(q.is_to_be_sent(), not kept)

	def test_an_email_leaves_the_official_site(self):
		self.be(site.OFFICIAL)
		q = frappe.get_doc({"doctype": "Email Queue", "status": "Not Sent", "message": "x", "sender": GM,
		                    "recipients": [{"recipient": OUTSIDE, "status": "Not Sent"}]}).insert(ignore_permissions=True)
		self.assertEqual(q.status, "Not Sent")


class TestTheArchive(OfficialSiteCase):
	def test_only_a_training_site_becomes_one(self):
		for k in ("", site.PREPARING, site.OFFICIAL, site.ARCHIVE):
			with patch.object(site, "kind", return_value=k):
				self.assertRaises(frappe.ValidationError, site.make_archive)

	def test_a_request_opens_a_read_only_transaction(self):
		frappe.local.request = frappe._dict(method="POST")
		self.addCleanup(delattr, frappe.local, "request")
		with patch("frappe.app.setup_read_only_mode") as read_only:
			for k in ("", site.TRAINING, site.PREPARING, site.OFFICIAL):
				with patch.object(site, "kind", return_value=k):
					site.keep_archive_read_only()
			read_only.assert_not_called()
			self.be(site.ARCHIVE)
			site.keep_archive_read_only()
			read_only.assert_called_once()

	def test_jobs(self):
		for k, method, dropped in ((site.ARCHIVE, "frappe.email.queue.flush", True), (site.ARCHIVE, "kamra.x.y", True),
		                           (site.PREPARING, "kamra.x.y", True), (site.PREPARING, "frappe.email.queue.flush", False),
		                           (site.TRAINING, "kamra.x.y", False), (site.OFFICIAL, "kamra.x.y", False)):
			with patch.object(site, "kind", return_value=k):
				if dropped:
					self.assertRaises(site.JobNotForThisSite, site.skip_job, method)
				else:
					site.skip_job(method)

	def test_a_change_outside_the_program_is_found(self):
		site.set_kind(site.ARCHIVE, archive_checks=json.dumps(site._operation_checks()))
		self.assertEqual(site.check_archive(), [])
		frappe.db.sql("UPDATE `tabRoom` SET room_number = '777' WHERE name = %s", self.room)
		self.assertEqual(site.check_archive(), ["Room"])
