"""The independent review of e19dea1 (27 Dec 2026, evening): its mandatory
acceptance tests and the findings it raised, written before the fixes. Each
test names the point of the review it proves. Synthetic data only.

The numbers in the test names follow the review's list of mandatory
acceptance tests (1 to 12). Tests 9 to 11 (the hotel daily for the central
office) are in test_hotel_daily."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, today

from kamra import teams
from kamra.tests.audit_fixtures import ensure_user, make_room, make_room_type
from kamra.tests.test_teams_groups import APPROVER, CI, DESK, PREP, TeamFixtures


def _rows(res_name):
	return {str(r.stay_date): r for r in frappe.get_doc("Reservation", res_name).night_rates}


class TraineeHistoryTestCase(TeamFixtures):
	def _in_house(self, n, nights=3, rates=None, scope="Full package", start=701):
		ci = today()
		t = self.team()
		c = self.contract(scope=scope, rates=rates or [{"room_type": self.rt, "accommodation_rate": 500,
		                                                "meal_rate": 0}])
		stay = self.stay(t, c, ci, add_days(ci, nights))
		m = self.members(t, stay, n, ci, add_days(ci, nights))
		rooms = self.rooms(2, start)
		for x in m:
			self.as_user(DESK, teams.assign_room, x, rooms[0])
			self.as_user(DESK, teams.check_in_member, x)
		return ci, stay, m, rooms

	# acceptance 1: three nights at 500, moved after the second night: 1,500 due
	def test_01_a_trainee_moved_after_the_second_night_is_due_three_nights(self):
		from kamra.folio import post_room_night
		ci, stay, m, rooms = self._in_house(1)
		old = frappe.db.get_value("Team Member", m[0], "reservation")
		res = frappe.get_doc("Reservation", old)
		post_room_night(res, ci)
		post_room_night(res, add_days(ci, 1))
		frappe.db.set_value("Property", self.prop, "business_date", add_days(ci, 2))  # two audits ran
		self.as_user(DESK, teams.move_member, m[0], rooms[1])
		mine = teams.member_billing(m[0])
		self.assertEqual((mine["nights"], mine["due_minor"]), (3, 150_000))
		self.assertEqual([(s["room"], s["date_from"], s["date_to"]) for s in mine["segments"]],
		                 [(rooms[0], ci, add_days(ci, 2)), (rooms[1], add_days(ci, 2), add_days(ci, 3))])
		b = teams.contract_billing(stay)
		self.assertEqual((b["billed_member_nights"], b["due_minor"]), (3, 150_000))
		self.assertEqual(b["room_nights"], 3)

	# acceptance 1, the nights not yet on the bill: the roommate's move keeps them
	def test_01b_a_move_keeps_the_earlier_unposted_nights_of_the_old_room(self):
		ci, stay, m, rooms = self._in_house(2)
		old = frappe.db.get_value("Team Member", m[0], "reservation")
		frappe.db.set_value("Property", self.prop, "business_date", add_days(ci, 2))
		self.as_user(DESK, teams.move_member, m[0], rooms[1])
		rows = _rows(old)
		self.assertEqual((rows[ci].members, float(rows[ci].rate)), (2, 1000.0))
		self.assertEqual((rows[add_days(ci, 1)].members, float(rows[add_days(ci, 1)].rate)), (2, 1000.0))
		self.assertEqual(rows[add_days(ci, 2)].members, 1)
		new = frappe.db.get_value("Team Member", m[0], "reservation")
		self.assertEqual(sorted(_rows(new)), [add_days(ci, 2)])
		self.assertEqual(teams.contract_billing(stay)["due_minor"], 2 * 3 * 50_000)
		hist = frappe.get_doc("Team Member", m[0]).room_history
		self.assertEqual(len(hist), 2)
		# the link from the trainee to the team, the contract, the party and the hotel stays whole
		link = teams.member_billing(m[0])
		gb = frappe.get_doc("Group Booking", stay)
		self.assertEqual((link["team"], link["contract"], link["contract_party"], link["property"]),
		                 (gb.team, gb.group_contract, gb.company, self.prop))

	# acceptance 3: a trainee expected is not counted as present
	def test_03_an_expected_trainee_is_not_counted_as_present(self):
		ci = today()
		t = self.team()
		stay = self.stay(t, self.contract(), ci, add_days(ci, 3))
		m = self.members(t, stay, 4, ci, add_days(ci, 3))
		self.room_up(m, self.rooms(2, 731))
		self.as_user(DESK, teams.check_in_member, m[0])
		r = teams.team_report(stay, ci)
		self.assertEqual((r["contracted_members"], r["listed_members"], r["expected_members"],
		                  r["present_members"]), (20, 4, 3, 1))
		self.assertEqual(r["actual_members"], 1)
		self.assertEqual((r["persons_in_house"], r["persons_billed_basis"]), (1, 4))
		ov = teams.teams_overview(self.prop, ci)["in_house"][0]
		self.assertEqual((ov["in_house"], ov["persons_tonight"]), (1, 4))


	# Batagonun, 27 Dec 2026: a trainee's bill opens on arrival; not arrived, no bill; late, from arrival
	def test_03c_the_night_audit_does_not_bill_a_trainee_who_did_not_come(self):
		from kamra.folio import run_night_audit
		ci = today()
		t = self.team()
		stay = self.stay(t, self.contract(), ci, add_days(ci, 2))
		m = self.members(t, stay, 2, ci, add_days(ci, 2))
		room = self.rooms(1, 751)[0]
		for x in m:
			self.as_user(DESK, teams.assign_room, x, room)
		self.as_user(DESK, teams.check_in_member, m[0])
		res = frappe.db.get_value("Team Member", m[0], "reservation")
		self.assertEqual(_rows(res)[ci].members, 2)  # before the close, the second may still come
		frappe.set_user("Administrator")
		from unittest.mock import patch
		with patch.object(frappe.db, "commit"):  # the audit commits; the test's data must roll back
			run_night_audit(self.prop, ci)
		posted = frappe.db.sql("""SELECT SUM(fc.amount) FROM `tabFolio Charge` fc JOIN `tabFolio` f ON f.name = fc.parent
			WHERE COALESCE(NULLIF(fc.reservation, ''), f.reservation) = %s AND fc.charge_type = 'Room' AND fc.posting_date = %s
			AND IFNULL(fc.void_reason, '') = ''""", (res, ci))[0][0]
		self.assertEqual(float(posted or 0), 500.0)  # one trainee, not two

	def test_03b_a_trainee_is_billed_from_arrival(self):
		ci = today()
		t = self.team()
		stay = self.stay(t, self.contract(), ci, add_days(ci, 4))
		m = self.members(t, stay, 3, ci, add_days(ci, 4))
		self.room_up(m, self.rooms(2, 741))
		self.as_user(DESK, teams.check_in_member, m[0])
		self.assertTrue(frappe.db.get_value("Team Member", m[0], "personal_folio"))  # opened on arrival
		with self.assertRaises(frappe.ValidationError):  # no bill for one who has not arrived
			teams.member_folio(m[2])
		frappe.db.set_value("Property", self.prop, "business_date", add_days(ci, 2))
		self.as_user(DESK, teams.check_in_member, m[1])  # two days late
		self.assertEqual(str(frappe.db.get_value("Team Member", m[1], "arrival_date")), add_days(ci, 2))
		b = teams.contract_billing(stay)
		# m0 four nights, m1 two (from arrival), m2 only the two nights still to come
		self.assertEqual(b["billed_member_nights"], 4 + 2 + 2)
		self.assertEqual((teams.member_billing(m[1])["nights"], teams.member_billing(m[2])["nights"]), (2, 2))
		room = frappe.db.get_value("Team Member", m[0], "reservation")
		self.assertEqual([_rows(room)[n].members for n in (ci, add_days(ci, 1), add_days(ci, 2))], [1, 1, 2])


class ContractPricingTestCase(TeamFixtures):
	# Batagonun, 27 Dec 2026: a training team's contract prices the person in
	# the room, by room type, and by how many share the room where it says so
	def test_13_a_trainee_is_priced_by_the_persons_listed_in_the_room(self):
		ci = today()
		t = self.team()
		c = self.contract(rates=[{"room_type": self.rt, "occupancy": 2, "accommodation_rate": 400, "meal_rate": 0},
		                         {"room_type": self.rt, "occupancy": 1, "accommodation_rate": 600, "meal_rate": 0}])
		stay = self.stay(t, c, ci, add_days(ci, 2))
		m = self.members(t, stay, 2, ci, add_days(ci, 2))
		room = self.rooms(1, 741)[0]
		for x in m:
			self.as_user(DESK, teams.assign_room, x, room)
		self.as_user(DESK, teams.check_in_member, m[0])
		res = frappe.db.get_value("Team Member", m[0], "reservation")
		frappe.db.set_value("Property", self.prop, "business_date", add_days(ci, 1))  # the first night closed
		teams._sync(res)
		rows = _rows(res)
		# two listed, one came: the one present pays the two-person price, the absent one nothing
		self.assertEqual((rows[ci].members, float(rows[ci].rate)), (1, 400.0))
		# tonight the second is still expected: two at the two-person price
		self.assertEqual((rows[add_days(ci, 1)].members, float(rows[add_days(ci, 1)].rate)), (2, 800.0))
		self.assertEqual(teams.member_billing(m[0])["due_minor"], 2 * 40_000)
		self.assertEqual(teams.contract_billing(stay)["due_minor"], 120_000)

	def test_13b_two_prices_for_the_same_type_and_persons_are_refused(self):
		name = self.as_user(PREP, teams.save_contract, {
			"property": self.prop, "contract_party": self.body, "category": "TRN",
			"valid_from": "2026-12-01", "valid_to": "2027-12-31", "pricing_basis": "Per person per night",
			"exemption_scope": "Full package", "night_rule": "Night starting on the holiday",
			"decision_ref": "UT-CT-2", "rates": [
				{"room_type": self.rt, "occupancy": 2, "accommodation_rate": 400, "meal_rate": 0},
				{"room_type": self.rt, "occupancy": 2, "accommodation_rate": 450, "meal_rate": 0}]})
		with self.assertRaises(frappe.ValidationError):
			self.as_user(APPROVER, teams.approve_contract, name)

	# acceptance 4: no contract price for the room type, no price at all
	def test_04_no_contract_price_for_the_room_type_is_refused(self):
		sgl = make_room_type(self.prop, "SGL", base_price=800, base_occupancy=1, adults_capacity=1)
		t = self.team()
		stay = self.stay(t, self.contract())  # a price for DBL only
		m = self.members(t, stay, 1)
		room = make_room(self.prop, sgl, "751")
		with self.assertRaises(frappe.ValidationError):
			self.as_user(DESK, teams.assign_room, m[0], room)
		self.assertFalse(frappe.db.get_value("Team Member", m[0], "reservation"))
		# a price the contract gives for every room type is the contract's own term
		t2 = self.team("UT All types")
		c2 = self.contract(rates=[{"room_type": None, "accommodation_rate": 450, "meal_rate": 0}])
		stay2 = self.stay(t2, c2)
		m2 = self.members(t2, stay2, 1)
		self.as_user(DESK, teams.assign_room, m2[0], make_room(self.prop, sgl, "752"))
		self.assertEqual(teams.member_billing(m2[0])["due_minor"], 30 * 45_000)

	# acceptance 5: a category disabled at the hotel is refused on every team path
	def test_05_a_category_disabled_at_the_hotel_is_refused_on_every_path(self):
		from kamra.entitlement_categories import set_hotel_status
		t = self.team()
		c = self.contract()
		stay = self.stay(t, c)
		m = self.members(t, stay, 1)
		draft = self.as_user(PREP, teams.save_contract, {
			"property": self.prop, "contract_party": self.body, "category": "TRN",
			"valid_from": "2026-12-01", "valid_to": "2027-12-31", "pricing_basis": "Per person per night",
			"exemption_scope": "Full package", "night_rule": "Night starting on the holiday",
			"decision_ref": "UT-CT-5", "rates": [{"room_type": self.rt, "accommodation_rate": 500}]})
		set_hotel_status("TRN", self.prop, "Disabled", "UT: stopped at this hotel")
		try:
			with self.assertRaises(frappe.ValidationError):
				self.stay(self.team("UT another"), c)
			with self.assertRaises(frappe.ValidationError):
				self.as_user(DESK, teams.assign_room, m[0], self.rooms(1, 761)[0])
			with self.assertRaises(frappe.ValidationError):
				self.as_user(APPROVER, teams.approve_contract, draft)
		finally:
			set_hotel_status("TRN", self.prop, "Active")

	# acceptance 7: 20 trainees, 30 nights, 500, six exempt nights: 240,000 due
	def test_07_the_required_example_is_due_240000(self):
		t = self.team()
		c = self.contract(scope="Accommodation only")
		self.holiday(c, kind="Weekly", weekdays="Friday", date_from=CI, date_to="2027-04-30")
		self.holiday(c, kind="Official", date_from="2027-04-25", date_to="2027-04-25")
		stay = self.stay(t, c)
		self.room_up(self.members(t, stay, 20), self.rooms(10, 771))
		b = teams.contract_billing(stay)
		self.assertEqual((b["reference_minor"], b["exempt_minor"], b["due_minor"]),
		                 (30_000_000, 6_000_000, 24_000_000))
		self.assertEqual(b["contract_value_minor"], 30_000_000)
		self.assertEqual(b["adjustments_minor"], 0)


class HolidayAdjustmentTestCase(TeamFixtures):
	# acceptance 2: a holiday approved after the night was posted
	def test_02_a_holiday_approved_late_is_settled_by_an_approved_adjustment(self):
		from kamra.folio import post_room_night
		ci = today()
		t = self.team()
		c = self.contract()
		stay = self.stay(t, c, ci, add_days(ci, 3))
		m = self.members(t, stay, 1, ci, add_days(ci, 3))
		self.room_up(m, self.rooms(1, 801))
		self.as_user(DESK, teams.check_in_member, m[0])
		res = frappe.get_doc("Reservation", frappe.db.get_value("Team Member", m[0], "reservation"))
		post_room_night(res, ci)
		self.holiday(c, kind="Exceptional", date_from=ci, date_to=ci, reason="UT late decision")
		row = _rows(res.name)[ci]
		self.assertEqual((row.billing_status, float(row.rate), row.posted_minor), ("Billable", 500.0, 50_000))
		b = teams.contract_billing(stay)
		self.assertEqual((b["posted_minor"], b["late_exempt_minor"], b["adjustments_minor"]), (50_000, 50_000, 0))
		req = self.as_user(PREP, teams.request_contract_adjustment, stay, "UT: holiday approved after posting")
		with self.assertRaises(frappe.PermissionError):  # who asked does not approve
			self.as_user(PREP, teams.approve_contract_adjustment, req)
		self.as_user(APPROVER, teams.approve_contract_adjustment, req)
		b = teams.contract_billing(stay)
		self.assertEqual((b["late_exempt_minor"], b["adjustments_minor"]), (0, -50_000))
		self.assertEqual(_rows(res.name)[ci].posted_minor, 50_000)  # the night as it was billed
		with self.assertRaises(frappe.ValidationError):  # nothing left to settle
			self.as_user(PREP, teams.request_contract_adjustment, stay, "UT again")


class DailyFiguresTestCase(TeamFixtures):
	# acceptance 6: package accommodation 500 and meals 100 are 600, not 700
	def test_06_package_meals_are_counted_once(self):
		from kamra.folio import post_room_night
		from kamra.reports import _day_stats
		from kamra.wafy_daily_close import revenue
		ci = today()
		t = self.team()
		c = self.contract(scope="Accommodation only",
		                  rates=[{"room_type": self.rt, "accommodation_rate": 500, "meal_rate": 100}])
		stay = self.stay(t, c, ci, add_days(ci, 2))
		m = self.members(t, stay, 1, ci, add_days(ci, 2))
		self.room_up(m, self.rooms(1, 811))
		self.as_user(DESK, teams.check_in_member, m[0])
		post_room_night(frappe.get_doc("Reservation", frappe.db.get_value("Team Member", m[0], "reservation")), ci)
		r = revenue(self.prop, ci, [], 0)
		# the package's meals once, in meals and not in the extras; the contract's
		# price includes the tax, so the meals' net and their tax make the 100
		self.assertEqual((r["room_net"], r["extras_net"]), (50_000, 0))
		self.assertEqual(r["meals_net"] + r["tax"], 10_000)
		self.assertEqual(r["room_net"] + r["meals_net"] + r["extras_net"] + r["du_net"] + r["tax"], 60_000)
		day = _day_stats(self.prop, ci, 1)
		self.assertAlmostEqual(day["total_revenue"], (r["room_net"] + r["meals_net"]) / 100, places=2)
		self.assertAlmostEqual(day["fnb_revenue"], r["meals_net"] / 100, places=2)

	# acceptance 8: a whole day of contractual nights not billed, without room revenue
	def test_08_a_full_cnb_day_is_accepted_and_shown(self):
		from kamra.central_catalog import schema
		from kamra.folio import post_room_night
		from kamra.reports import _day_stats
		from kamra.wafy_daily_close import daily_close
		from kamra.wafy_exchange import validate_schema
		ci = today()
		t = self.team()
		c = self.contract()
		self.holiday(c, kind="Exceptional", date_from=ci, date_to=ci, reason="UT whole day off")
		stay = self.stay(t, c, ci, add_days(ci, 2))
		m = self.members(t, stay, 2, ci, add_days(ci, 2))
		self.room_up(m, self.rooms(1, 821))
		for x in m:
			self.as_user(DESK, teams.check_in_member, x)
		post_room_night(frappe.get_doc("Reservation", frappe.db.get_value("Team Member", m[0], "reservation")), ci)
		day = _day_stats(self.prop, ci, 1)
		self.assertEqual((day["rooms_occupied"], day["rooms_sold"], day["cnb_rooms"], day["room_revenue"],
		                  day["adr"], day["occupancy_pct"], day["paid_occupancy_pct"]),
		                 (1, 0, 1, 0.0, 0, 100.0, 0.0))
		payload = daily_close(self.prop, ci)
		validate_schema(payload, schema("daily_close"))
		codes = {e["code"]: e["count"] for e in payload["exceptions"]}
		self.assertEqual(codes.get("CNB_NIGHT"), 1)
		self.assertNotIn("UNVERSIONED_NIGHT", codes)
		self.assertEqual(payload["revenue"]["room_net"], 0)

	# the review's 2.2: a room under two holds is held once, a house-use block in use is occupancy
	def test_a_room_under_two_holds_is_taken_from_sale_once(self):
		from kamra.reports import _day_stats
		ci = today()
		rooms = self.rooms(3, 831)
		frappe.db.set_value("Room", rooms[0], "service_status", "Out of Service")
		for room, reason in ((rooms[0], "VIP Hold"), (rooms[1], "VIP Hold"), (rooms[1], "House Use")):
			frappe.get_doc({"doctype": "Room Block", "property": self.prop, "room": room, "reason": reason,
			                "from_date": ci, "to_date": add_days(ci, 2), "block_status": "Active"}).db_insert()
		day = _day_stats(self.prop, ci, 3)
		self.assertEqual(day["rooms_held_from_sale"], 2)
		self.assertEqual(day["rooms_for_sale"], 1)
		self.assertEqual(day["out_of_service_rooms"] + day["vip_hold_rooms"] + day["house_use_block_rooms"], 2)


class ProtectionTestCase(TeamFixtures):
	# the review's 2.4: contracts, holidays and trainees are changed only through their approvals
	def test_contracts_and_holidays_are_not_changed_through_the_generic_interface(self):
		c = self.contract()
		frappe.set_user(PREP)  # nosemgrep: frappe-setuser -- the step's own person
		try:
			with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
				frappe.get_doc({"doctype": "Group Contract", "property": self.prop, "contract_party": self.body,
				                "category": "TRN", "valid_from": "2026-12-01", "valid_to": "2027-12-31",
				                "pricing_basis": "Per person per night", "status": "Approved",
				                "approved_by": PREP, "exemption_scope": "Full package",
				                "night_rule": "Night starting on the holiday", "decision_ref": "UT-X",
				                "rates": [{"room_type": self.rt, "accommodation_rate": 1}]}).insert()
			doc = frappe.get_doc("Group Contract", c)
			doc.rates[0].accommodation_rate = 1
			with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
				doc.save()
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		# not even with the permission check skipped: the controller holds the line
		doc = frappe.get_doc("Group Contract", c)
		doc.rates[0].accommodation_rate = 1
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		h = self.as_user(PREP, teams.save_holiday, {"group_contract": c, "kind": "Official",
		                 "date_from": CI, "date_to": CI, "decision_ref": "UT-H-X"})
		hd = frappe.get_doc("Contract Holiday", h)
		hd.status, hd.approved_by = "Approved", PREP
		with self.assertRaises(frappe.ValidationError):
			hd.save(ignore_permissions=True)
		draft = frappe.get_doc({"doctype": "Group Contract", "property": self.prop, "contract_party": self.body,
		                        "category": "TRN", "valid_from": "2026-12-01", "valid_to": "2027-12-31",
		                        "pricing_basis": "Per person per night", "status": "Approved",
		                        "decision_ref": "UT-Y", "rates": [{"room_type": self.rt, "accommodation_rate": 1}]})
		with self.assertRaises(frappe.ValidationError):
			draft.insert(ignore_permissions=True)

	def test_trainee_identity_is_kept_from_readers_and_exports(self):
		t = self.team()
		stay = self.stay(t, self.contract())
		m = self.members(t, stay, 1)
		reader = ensure_user("ir.finance@test.local", ["Finance"])
		frappe.set_user(reader)  # nosemgrep: frappe-setuser -- the step's own person
		try:
			self.assertFalse(frappe.has_permission("Team Member", "export"))
			self.assertFalse(frappe.has_permission("Team Member", "write"))
			doc = frappe.get_doc("Team Member", m[0])
			doc.apply_fieldlevel_read_permissions()
			self.assertFalse(doc.get("id_number"))
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
		frappe.set_user(DESK)  # nosemgrep: frappe-setuser -- the desk sees the ID to check a trainee in
		try:
			doc = frappe.get_doc("Team Member", m[0])
			doc.apply_fieldlevel_read_permissions()
			self.assertTrue(doc.get("id_number"))
			self.assertFalse(frappe.has_permission("Team Member", "write"))
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture
