"""Teams and groups, with the training teams' contractual holidays
(requirement of 27 Dec 2026). Acceptance tests, written before the module:
each names the point of the requirement it proves. Synthetic data only.

The team is its own record; its stay at a hotel is the existing Group
Booking, its people are guest profiles, and each room is a reservation of
the group with its members as the room's occupants. A contract prices the
team per person per night or per day, per room per night, or as one sum;
an approved holiday makes a night contractual and not billable (CNB): the
stay and the occupancy stay, the bill does not."""

from __future__ import annotations

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from kamra import teams
from kamra.entitlement_categories import seed_categories
from kamra.tests.audit_fixtures import ensure_user, make_property, make_room, make_room_type

PREP, APPROVER, DESK = "tg.prep@test.local", "tg.approve@test.local", "tg.desk@test.local"
CI = "2027-04-01"  # a Thursday
CO = "2027-05-01"  # 30 nights
FRIDAYS = ["2027-04-02", "2027-04-09", "2027-04-16", "2027-04-23", "2027-04-30"]
SINAI = "2027-04-25"  # an official holiday, a Sunday


class TeamFixtures(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- test fixture
		seed_categories()
		# the training teams' category, approved for these tests (the seed has it proposed)
		frappe.db.set_value("Entitlement Category", "TRN", "status", "Approved")
		ensure_user(PREP, ["Revenue Manager", "Front Desk"])
		ensure_user(APPROVER, ["Hotel Admin"])
		ensure_user(DESK, ["Front Desk"])
		self.prop = make_property("UT TG " + frappe.generate_hash(length=6))
		self.rt = make_room_type(self.prop, "DBL", base_price=1000, base_occupancy=2, adults_capacity=2)
		self.meal = frappe.get_doc({"doctype": "Meal Plan", "property": self.prop, "code": "AP",
		                            "label": "Full board", "price_per_adult": 300}).insert(ignore_permissions=True).name
		self.body = frappe.get_doc({"doctype": "Corporate Account", "credit_allowed": 1,
		                            "company_name": f"UT Academy {frappe.generate_hash(length=4)}"}
		                           ).insert(ignore_permissions=True).name

	def tearDown(self):
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- test fixture teardown

	def as_user(self, user, fn, *a, **kw):
		frappe.set_user(user)  # nosemgrep: frappe-setuser -- the step's own person
		try:
			return fn(*a, **kw)
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture

	def team(self, name="UT Signals course", **kw):
		return self.as_user(PREP, teams.save_team, {"team_name": name, "team_type": "Training team",
		                    "contract_party": self.body, "category": "TRN", "program": "UT basic course",
		                    "leader_name": "UT Leader", "leader_phone": "+201000000000",
		                    "planned_members": 20, **kw})

	def contract(self, basis="Per person per night", scope="Full package", **kw):
		rates = kw.pop("rates", [{"room_type": self.rt, "accommodation_rate": 500, "meal_rate": 0}])
		name = self.as_user(PREP, teams.save_contract, {
			"property": self.prop, "contract_party": self.body, "category": "TRN",
			"valid_from": "2026-12-01", "valid_to": "2027-12-31", "pricing_basis": basis,
			"exemption_scope": scope, "night_rule": "Night starting on the holiday",
			"decision_ref": "UT-CT-1", "rates": rates, **kw})
		self.as_user(APPROVER, teams.approve_contract, name)
		return name

	def holiday(self, contract, **kw):
		name = self.as_user(PREP, teams.save_holiday, {"group_contract": contract, "decision_ref": "UT-H-1", **kw})
		self.as_user(APPROVER, teams.approve_holiday, name)
		return name

	def stay(self, team, contract, ci=CI, co=CO):
		return self.as_user(PREP, teams.open_team_stay, team, self.prop, contract, ci, co)

	def members(self, team, stay, n, ci=CI, co=CO):
		rows = [{"full_name": f"UT Trainee {i:02d}", "id_type": "National ID",
		         "id_number": f"2990101{i:07d}", "employee_no": f"T{i:03d}",
		         "arrival_date": ci, "departure_date": co} for i in range(1, n + 1)]
		out = self.as_user(PREP, teams.import_members, team, stay, rows)
		return out["added"]

	def rooms(self, n, start=101):
		return [make_room(self.prop, self.rt, str(start + i)) for i in range(n)]

	def room_up(self, members, rooms, per_room=2):
		for i, m in enumerate(members):
			self.as_user(DESK, teams.assign_room, m, rooms[i // per_room])


class TeamsAndMembersTestCase(TeamFixtures):
	# acceptance 4: several teams of one contracting body
	def test_one_body_contracts_several_teams_apart_from_their_category(self):
		a = self.team("UT Signals course")
		b = self.team("UT Medics course", category="TRN")
		c = self.team("UT Football squad", team_type="Sports team", category="SPT")
		rows = {t: frappe.db.get_value("Team", t, ["contract_party", "category", "team_name"], as_dict=True)
		        for t in (a, b, c)}
		self.assertEqual({r.contract_party for r in rows.values()}, {self.body})
		self.assertEqual(rows[c].category, "SPT")
		self.assertEqual(len({a, b, c}), 3)
		with self.assertRaises(frappe.ValidationError):  # a category that is no contract category
			self.team("UT wrong", category="PO")
		self.as_user(APPROVER, teams.set_team_status, a, "Disabled", "UT: course ended")
		with self.assertRaises(frappe.ValidationError):  # a disabled team takes no new stay
			self.stay(a, self.contract())
		self.as_user(APPROVER, teams.set_team_status, a, "Active", "UT: next intake")
		self.assertIn("team_disabled", [r.action_type for r in teams.team_history(a)])

	# acceptance 5: the list of trainees from Excel, checked
	def test_a_trainee_list_is_imported_with_duplicates_and_gaps_reported(self):
		t = self.team()
		stay = self.stay(t, self.contract())
		rows = [{"full_name": "UT Ali Hassan", "id_type": "National ID", "id_number": "29901011234567",
		         "arrival_date": CI, "departure_date": CO},
		        {"full_name": "UT Ali Hassan", "id_type": "National ID", "id_number": "29901011234567",
		         "arrival_date": CI, "departure_date": CO},
		        {"full_name": "", "id_number": "29901011234568"},
		        {"full_name": "UT Omar Said", "id_type": "National ID", "id_number": "29901011234569",
		         "arrival_date": add_days(CI, 2), "departure_date": CO}]
		out = self.as_user(PREP, teams.import_members, t, stay, rows)
		self.assertEqual((len(out["added"]), len(out["duplicates"]), len(out["missing"])), (2, 1, 1))
		again = self.as_user(PREP, teams.import_members, t, stay, rows[:1])  # already on the team
		self.assertEqual((len(again["added"]), len(again["duplicates"])), (0, 1))
		guest = frappe.db.get_value("Team Member", out["added"][0], "guest")
		self.assertEqual(frappe.db.get_value("Guest", guest, "id_number"), "29901011234567")
		# the same person later on another team reuses the guest profile
		other = self.stay(self.team("UT Second course"), self.contract())
		again = self.as_user(PREP, teams.import_members, frappe.db.get_value("Group Booking", other, "team"),
		                     other, rows[:1])
		self.assertEqual(frappe.db.get_value("Team Member", again["added"][0], "guest"), guest)

	# acceptance 6, 7 and 8: rooms shared, different dates, moves and swaps
	def test_trainees_share_rooms_arrive_and_leave_apart_and_move(self):
		CI = today()  # they arrive today
		t = self.team()
		stay = self.stay(t, self.contract(), CI, add_days(CI, 5))
		m = self.members(t, stay, 3, CI, add_days(CI, 5))
		r1, r2 = self.rooms(2)
		self.as_user(DESK, teams.assign_room, m[0], r1)
		self.as_user(DESK, teams.assign_room, m[1], r1)
		with self.assertRaises(frappe.ValidationError):  # a third in a room for two
			self.as_user(DESK, teams.assign_room, m[2], r1)
		frappe.db.set_value("Room", r2, "service_status", "Out of Order")
		with self.assertRaises(frappe.ValidationError):  # a room out of order takes nobody
			self.as_user(DESK, teams.assign_room, m[2], r2)
		frappe.db.set_value("Room", r2, "service_status", "In Service")
		self.as_user(DESK, teams.assign_room, m[2], r2)
		res1 = frappe.db.get_value("Team Member", m[0], "reservation")
		self.assertEqual(res1, frappe.db.get_value("Team Member", m[1], "reservation"))
		self.assertEqual(frappe.db.get_value("Reservation", res1, "adults"), 2)
		# one trainee in, the other later
		self.as_user(DESK, teams.check_in_member, m[0])
		self.assertEqual(frappe.db.get_value("Reservation", res1, "status"), "Checked In")
		self.assertEqual(frappe.db.get_value("Team Member", m[1], "status"), "Expected")
		self.as_user(DESK, teams.check_in_member, m[1])
		# one leaves early, the other extends inside the stay
		self.as_user(DESK, teams.set_member_dates, m[0], CI, add_days(CI, 3))
		self.as_user(DESK, teams.check_out_member, m[0])
		self.assertEqual(frappe.db.get_value("Team Member", m[0], "status"), "Departed")
		self.assertEqual(frappe.db.get_value("Reservation", res1, "status"), "Checked In")
		# a move to the other room and a swap of one trainee for another
		self.as_user(DESK, teams.move_member, m[1], r2)
		self.assertEqual(frappe.db.get_value("Team Member", m[1], "room"), r2)
		new = self.as_user(PREP, teams.replace_member, m[2], {"full_name": "UT Replacement",
		                   "id_type": "National ID", "id_number": "29901019999999"})
		self.assertEqual(frappe.db.get_value("Team Member", m[2], "status"), "Replaced")
		self.assertEqual(frappe.db.get_value("Team Member", new, "room"), r2)
		board = teams.rooming(stay)
		self.assertEqual({r["room"]: len(r["members"]) for r in board["rooms"]}.get(r2), 2)
		lists = teams.team_lists(stay, CI)
		self.assertEqual([x.name for x in lists["departed"]], [m[0]])
		# the first room has nobody left in it: it checked out, its bill with the group
		self.assertEqual(frappe.db.get_value("Reservation", res1, "status"), "Checked Out")

	# acceptance 16: who may manage teams, and hotels kept apart
	def test_only_a_hotels_own_users_manage_its_team_stays(self):
		t = self.team()
		stay = self.stay(t, self.contract())
		other = make_property("UT TG other " + frappe.generate_hash(length=6))
		local = ensure_user("tg.local@test.local", ["Front Desk"])
		frappe.get_doc({"doctype": "User Permission", "user": local, "allow": "Property",
		                "for_value": other}).insert(ignore_permissions=True)
		m = self.members(t, stay, 1)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(local, teams.check_in_member, m[0])
		with self.assertRaises(frappe.PermissionError):
			self.as_user(local, teams.rooming, stay)
		reader = ensure_user("tg.reader@test.local", ["Housekeeping"])
		with self.assertRaises(frappe.PermissionError):
			self.as_user(reader, teams.save_team, {"team_name": "UT nope", "team_type": "Training team",
			                                      "contract_party": self.body, "category": "TRN"})


class TeamBillingTestCase(TeamFixtures):
	def twenty_for_thirty(self, scope="Full package", basis="Per person per night", **kw):
		t = self.team()
		c = self.contract(basis=basis, scope=scope, **kw)
		self.holiday(c, kind="Weekly", weekdays="Friday", date_from=CI, date_to=add_days(CO, -1))
		self.holiday(c, kind="Official", date_from=SINAI, date_to=SINAI, reason="Sinai Liberation Day")
		stay = self.stay(t, c)
		m = self.members(t, stay, 20)
		self.room_up(m, self.rooms(10))
		return t, c, stay, m

	# the mandatory example: 20 trainees, 30 nights, 500 a person a night, 6 nights exempt
	def test_the_required_example_twenty_trainees_thirty_nights(self):
		_t, _c, stay, _m = self.twenty_for_thirty()
		b = teams.contract_billing(stay)
		self.assertEqual((b["member_nights"], b["billed_member_nights"], b["exempt_member_nights"]),
		                 (600, 480, 120))
		self.assertEqual((b["reference_minor"], b["exempt_minor"], b["due_minor"]),
		                 (30_000_000, 6_000_000, 24_000_000))
		self.assertEqual((b["room_nights"], b["exempt_room_nights"]), (300, 60))
		self.assertEqual(sorted(b["exempt_dates"]), sorted([*FRIDAYS, SINAI]))

	# acceptance 11: weekly, official and overlapping holidays counted once
	def test_a_holiday_on_a_weekly_day_off_is_exempted_once(self):
		t = self.team()
		c = self.contract()
		self.holiday(c, kind="Weekly", weekdays="Friday", date_from=CI, date_to=add_days(CO, -1))
		self.holiday(c, kind="Official", date_from="2027-04-09", date_to="2027-04-09", reason="UT on a Friday")
		self.holiday(c, kind="Team", team=t, date_from="2027-04-12", date_to="2027-04-13", reason="UT team leave")
		draft = self.as_user(PREP, teams.save_holiday, {"group_contract": c, "kind": "Exceptional",
		                     "date_from": "2027-04-20", "date_to": "2027-04-20", "decision_ref": "UT-H-9"})
		stay = self.stay(t, c)
		m = self.members(t, stay, 2)
		self.room_up(m, self.rooms(1))
		b = teams.contract_billing(stay)
		# 5 Fridays + 2 team days; the Friday holiday once; the unapproved day not at all
		self.assertEqual(b["exempt_member_nights"], 2 * 7)
		self.assertNotIn("2027-04-20", b["exempt_dates"])
		self.as_user(APPROVER, teams.approve_holiday, draft)
		self.assertIn("2027-04-20", teams.contract_billing(stay)["exempt_dates"])

	# acceptance 12: accommodation only, or the whole package
	def test_the_exemption_scope_decides_whether_the_meals_are_billed(self):
		rates = [{"room_type": None, "accommodation_rate": 400, "meal_rate": 100}]
		for scope, due in (("Accommodation only", 2 * 5 * 400 + 2 * 6 * 100), ("Full package", 2 * 5 * 500)):
			t = self.team(f"UT {scope}")
			c = self.contract(scope=scope, rates=[dict(r, room_type=self.rt) for r in rates])
			self.holiday(c, kind="Official", date_from="2027-04-03", date_to="2027-04-03")
			stay = self.stay(t, c, CI, add_days(CI, 6))
			m = self.members(t, stay, 2, CI, add_days(CI, 6))
			self.room_up(m, self.rooms(1, 201 if scope == "Full package" else 301))
			self.assertEqual(teams.contract_billing(stay)["due_minor"], due * 100, scope)

	def test_no_scope_no_night_rule_and_no_lump_sum_rule_means_no_bill(self):
		t = self.team()
		c = self.as_user(PREP, teams.save_contract, {
			"property": self.prop, "contract_party": self.body, "category": "TRN",
			"valid_from": "2026-12-01", "valid_to": "2027-12-31", "pricing_basis": "Per person per night",
			"decision_ref": "UT-CT-2", "rates": [{"room_type": self.rt, "accommodation_rate": 500}]})
		with self.assertRaises(frappe.ValidationError):  # nothing assumed: complete it first
			self.as_user(APPROVER, teams.approve_contract, c)
		lump = self.as_user(PREP, teams.save_contract, {
			"property": self.prop, "contract_party": self.body, "category": "TRN",
			"valid_from": "2026-12-01", "valid_to": "2027-12-31", "pricing_basis": "Lump sum",
			"lump_sum_amount": 250000, "exemption_scope": "Full package",
			"night_rule": "Night starting on the holiday", "decision_ref": "UT-CT-3"})
		with self.assertRaises(frappe.ValidationError):  # how holidays come off a lump sum
			self.as_user(APPROVER, teams.approve_contract, lump)
		with self.assertRaises(frappe.PermissionError):  # the one who prepared it does not approve it
			self.as_user(PREP, teams.approve_contract, c)
		self.assertTrue(t)

	# acceptance 9: per person, per room, per team
	def test_per_person_per_day_per_room_and_lump_sum(self):
		starts = iter((401, 421, 441))

		def billed(basis, **kw):
			t = self.team(f"UT {basis}")
			c = self.contract(basis=basis, **kw)
			self.holiday(c, kind="Official", date_from="2027-04-03", date_to="2027-04-03")
			stay = self.stay(t, c, CI, add_days(CI, 4))
			m = self.members(t, stay, 3, CI, add_days(CI, 4))
			self.room_up(m, self.rooms(2, next(starts)))
			return teams.contract_billing(stay)
		per_room = billed("Per room per night", no_show_rule="Billed as listed",
		                  rates=[{"room_type": self.rt, "accommodation_rate": 900}])
		self.assertEqual((per_room["room_nights"], per_room["due_minor"]), (8, 6 * 90_000))
		per_day = billed("Per person per day", day_rule="Every day present, arrival and departure days both",
		                 rates=[{"room_type": self.rt, "accommodation_rate": 300}])
		self.assertEqual(per_day["due_minor"], 3 * (5 - 1) * 30_000)  # 5 days present, 1 exempt
		lump = billed("Lump sum", lump_sum_amount=60_000, lump_sum_holiday_rule="Fixed deduction per exempt night",
		              lump_sum_deduction=10_000, rates=[])
		self.assertEqual(lump["due_minor"], 5_000_000)

	# acceptance 13, 10, 14 and 15: occupancy kept, one bill, the audit, no double revenue
	def test_an_exempt_night_stays_occupied_and_posts_no_revenue_twice(self):
		from kamra.folio import post_room_night
		from kamra.reports import _day_stats
		CI = today()  # in house today
		t = self.team()
		c = self.contract(rates=[{"room_type": self.rt, "accommodation_rate": 400, "meal_rate": 100}],
		                  scope="Accommodation only")
		self.holiday(c, kind="Official", date_from=add_days(CI, 1), date_to=add_days(CI, 1))
		stay = self.stay(t, c, CI, add_days(CI, 3))
		m = self.members(t, stay, 2, CI, add_days(CI, 3))
		self.room_up(m, self.rooms(1, 501))
		for x in m:
			self.as_user(DESK, teams.check_in_member, x)
		res = frappe.get_doc("Reservation", frappe.db.get_value("Team Member", m[0], "reservation"))
		for d in (CI, add_days(CI, 1), add_days(CI, 2)):
			post_room_night(res, d)
			post_room_night(res, d)  # twice: posted once
		night = {str(r.stay_date): r for r in frappe.get_doc("Reservation", res.name).night_rates}
		self.assertEqual((night[add_days(CI, 1)].billing_status, night[add_days(CI, 1)].rate,
		                  night[add_days(CI, 1)].exempt_minor), ("CNB", 0, 80_000))
		group = frappe.db.get_value("Folio", {"group_booking": stay}, "name") or teams.group_folio(stay)
		charges = frappe.get_all("Folio Charge", filters={"parent": group},
		                         fields=["charge_type", "amount", "gst_amount", "posting_date"])
		# the contract's prices include service and tax (Batagonun, 27 Dec 2026): what the
		# bill charges for each line, its tax included, is the contract's price
		room = sum(float(x.amount) + float(x.gst_amount or 0) for x in charges if x.charge_type == "Room")
		meals = sum(float(x.amount) + float(x.gst_amount or 0) for x in charges if x.charge_type == "Meal Plan")
		self.assertEqual((round(room, 2), round(meals, 2)), (2 * 2 * 400.0, 3 * 2 * 100.0))
		# nothing of the contract on the trainees' own bills
		own = teams.member_folio(m[0])
		self.assertFalse(frappe.get_all("Folio Charge", filters={"parent": own}))
		from kamra.api import add_folio_charge
		add_folio_charge(own, "Food & Beverage", "UT coffee", 50, posting_date=CI)
		self.assertTrue(frappe.get_all("Folio Charge", filters={"parent": own}))
		self.assertEqual(teams.contract_billing(stay)["posted_minor"], (2 * 2 * 400 + 3 * 2 * 100) * 100)
		day = _day_stats(self.prop, add_days(CI, 1), 1)
		self.assertEqual((day["rooms_occupied"], day["rooms_sold"], day["cnb_rooms"]), (1, 0, 1))
		first = _day_stats(self.prop, CI, 1)
		self.assertEqual((first["rooms_sold"], first["cnb_rooms"]), (1, 0))

	# acceptance 17: what was billed stays as it was
	def test_a_holiday_approved_later_changes_no_night_already_posted(self):
		from kamra.folio import post_room_night
		CI = today()  # in house today
		t = self.team()
		c = self.contract()
		stay = self.stay(t, c, CI, add_days(CI, 3))
		m = self.members(t, stay, 1, CI, add_days(CI, 3))
		self.room_up(m, self.rooms(1, 601))
		self.as_user(DESK, teams.check_in_member, m[0])
		res = frappe.get_doc("Reservation", frappe.db.get_value("Team Member", m[0], "reservation"))
		post_room_night(res, CI)
		self.holiday(c, kind="Exceptional", date_from=CI, date_to=add_days(CI, 1))
		night = {str(r.stay_date): r for r in frappe.get_doc("Reservation", res.name).night_rates}
		self.assertEqual((night[str(CI)].billing_status, float(night[str(CI)].rate)), ("Billable", 500.0))
		gb = frappe.get_doc("Group Booking", stay)
		seen = {"exempt": sorted(teams.exempt_nights(frappe.get_doc("Group Contract", c), gb.team, CI, add_days(CI, 3))),
		        "rows": {k: (v.billing_status, float(v.rate), v.posted_minor, v.members) for k, v in night.items()},
		        "members": teams._room_members(res.name)}
		self.assertEqual(night[add_days(CI, 1)].billing_status, "CNB", seen)
		# the posted layer holds what the bill took, and a check-in's projection writes none
		self.assertEqual((night[str(CI)].posted_minor, night[add_days(CI, 2)].posted_minor), (50_000, 0), seen)

	# acceptance 7 and the reports
	def test_the_team_reports(self):
		_t, _c, stay, _m = self.twenty_for_thirty()
		r = teams.team_report(stay, add_days(CI, 1))
		self.assertEqual((r["planned_members"], r["listed_members"], r["rooms"]), (20, 20, 10))
		# nobody has arrived yet: listed and expected, none actually present (review of 27 Dec, test 3)
		self.assertEqual((r["expected_members"], r["actual_members"], r["present_members"]), (20, 0, 0))
		self.assertEqual(r["meals_due"]["members"], 20)
		self.assertEqual(r["contract"]["due_minor"], 24_000_000)
		self.assertEqual(len(r["rooming"]), 10)
