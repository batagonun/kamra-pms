"""The five management decisions of 28 Dec 2026 on contracts and the
pricing policy (Batagonun: «موافق على الخمسة»). Synthetic data only.

1. A listed room or person of a sports team, group or company that does not
   arrive is billed as the contract says, never by assumption.
2. A channel booking outside the policy is accepted and marked for review
   (test_price_policy.test_a_channel_booking_is_marked_not_refused).
3. A team room leaving early pays no fee unless its contract provides one.
4. A lump sum is posted at the end of each month and on departure.
5. The policy starts on the date the hotel sets after the pilot is approved;
   until then nothing is priced by it (test_price_policy)."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, today

from kamra import teams
from kamra.tests.test_teams_groups import APPROVER, DESK, PREP, TeamFixtures


class ContractTermsTestCase(TeamFixtures):
	def _contract(self, basis, **kw):
		rates = kw.pop("rates", [{"room_type": self.rt, "accommodation_rate": 900, "meal_rate": 0}])
		return self.as_user(PREP, teams.save_contract, {
			"property": self.prop, "contract_party": self.body, "category": "TRN",
			"valid_from": "2026-12-01", "valid_to": "2027-12-31", "pricing_basis": basis,
			"exemption_scope": "Full package", "night_rule": "Night starting on the holiday",
			"decision_ref": "UT-CT-28", "rates": rates, **kw})

	def _half_arrived(self, contract, start):
		"""Four listed for four nights in two rooms; only the first room's two
		arrive, and two nights have closed since."""
		ci = today()
		frappe.db.set_value("Property", self.prop, "business_date", ci)  # each stay starts today
		t = self.team(f"UT terms {start}")
		stay = self.stay(t, contract, ci, add_days(ci, 4))
		m = self.members(t, stay, 4, ci, add_days(ci, 4))
		self.room_up(m, self.rooms(2, start))
		for x in m[:2]:
			self.as_user(DESK, teams.check_in_member, x)
		frappe.db.set_value("Property", self.prop, "business_date", add_days(ci, 2))
		return stay, m

	# decision 1: a per-room contract must say it, and its word is applied
	def test_a_listed_room_that_does_not_arrive_is_billed_as_the_contract_says(self):
		silent = self._contract("Per room per night")
		with self.assertRaises(frappe.ValidationError):
			self.as_user(APPROVER, teams.approve_contract, silent)
		self.assertIn("whether a listed room whose guest does not arrive is billed",
		              teams.missing_terms(frappe.get_doc("Group Contract", silent)))
		due = {}
		for start, rule in ((801, "Not billed"), (821, "Billed as listed")):
			c = self._contract("Per room per night", no_show_rule=rule)
			self.as_user(APPROVER, teams.approve_contract, c)
			stay, _m = self._half_arrived(c, start)
			b = teams.contract_billing(stay)
			due[rule] = (b["room_nights"], b["due_minor"], b["billed_as_listed"])
		# the empty room: its two closed nights only when the contract bills it as listed
		self.assertEqual(due["Not billed"], (4 + 2, 6 * 90_000, 0))
		self.assertEqual(due["Billed as listed"], (4 + 4, 8 * 90_000, 1))

	def test_a_per_person_contract_bills_absent_persons_only_when_it_says_so(self):
		due = {}
		for start, rule in ((841, None), (861, "Billed as listed")):
			c = self._contract("Per person per night", **({"no_show_rule": rule} if rule else {}))
			self.as_user(APPROVER, teams.approve_contract, c)
			stay, _m = self._half_arrived(c, start)
			due[rule] = teams.contract_billing(stay)["billed_member_nights"]
		# silent (a training team): billed from arrival only (Batagonun, 27 Dec)
		self.assertEqual(due[None], 2 * 4 + 2 * 2)
		self.assertEqual(due["Billed as listed"], 4 * 4)

	def test_the_hotels_no_show_fee_is_not_added_to_a_contract_room(self):
		from kamra import no_show
		c = self._contract("Per room per night", no_show_rule="Billed as listed")
		self.as_user(APPROVER, teams.approve_contract, c)
		stay, m = self._half_arrived(c, 881)
		res = frappe.get_doc("Reservation", frappe.db.get_value("Team Member", m[3], "reservation"))
		out = no_show.fee_decision(res, frappe._dict(charge="First Night", waive_ota=1))
		self.assertEqual((out.outcome, out.fee, out.reason), ("no_show", "none", "billed by its contract"))

	# decision 3: no early-departure fee unless the contract provides one
	def test_a_team_room_leaving_early_pays_only_what_its_contract_says(self):
		from kamra.checkout import early_departure_plan
		plans = {}
		for start, fee in ((901, None), (921, "One Night")):
			c = self._contract("Per person per night", **({"early_departure_fee": fee} if fee else {}))
			self.as_user(APPROVER, teams.approve_contract, c)
			ci = today()
			t = self.team(f"UT early {start}")
			stay = self.stay(t, c, ci, add_days(ci, 4))
			m = self.members(t, stay, 1, ci, add_days(ci, 4))
			self.room_up(m, self.rooms(1, start))
			self.as_user(DESK, teams.check_in_member, m[0])
			res = frappe.get_doc("Reservation", frappe.db.get_value("Team Member", m[0], "reservation"))
			plan = early_departure_plan(res)
			plans[fee] = (plan["policy"], plan["policy_from"])
		self.assertEqual(plans[None], ("None", "contract"))
		self.assertEqual(plans["One Night"], ("One Night", "contract"))

	# decision 4: a lump sum is posted at month end and on departure
	def test_a_lump_sum_is_posted_at_month_end_and_on_departure(self):
		ci, co = "2027-04-27", "2027-05-03"  # six nights across the end of April
		c = self._contract("Lump sum", lump_sum_amount=60_000, lump_sum_holiday_rule="No deduction", rates=[])
		self.as_user(APPROVER, teams.approve_contract, c)
		t = self.team("UT lump")
		stay = self.stay(t, c, ci, co)
		self.room_up(self.members(t, stay, 2, ci, co), self.rooms(1, 941))
		self.assertEqual(teams.lump_sum_postings(self.prop, "2027-04-28"), [])  # an ordinary night
		end = teams.lump_sum_postings(self.prop, "2027-04-30")
		self.assertEqual([(x["group_booking"], x["posted_minor"], x["when"]) for x in end],
		                 [(stay, 4_000_000, "month end")])  # four of six nights
		rows = frappe.db.sql("""SELECT f.name, f.folio_type, f.group_booking, f.status, c.charge_type, c.amount,
			c.gst_amount, c.void_reason FROM `tabFolio Charge` c JOIN `tabFolio` f ON f.name = c.parent
			WHERE c.reservation IN (SELECT name FROM `tabReservation` WHERE group_booking = %s)""", stay, as_dict=True)
		self.assertEqual(teams.contract_billing(stay)["net_posted_minor"], 4_000_000, rows)
		before = teams.contract_billing(stay)
		again = teams.lump_sum_postings(self.prop, "2027-04-30")
		self.assertEqual(again, [], (before, teams.contract_billing(stay), rows))  # not twice
		out = teams.lump_sum_postings(self.prop, "2027-05-02")  # the last night
		self.assertEqual([(x["posted_minor"], x["when"]) for x in out], [(2_000_000, "departure")])
		b = teams.contract_billing(stay)
		self.assertEqual((b["due_minor"], b["net_posted_minor"]), (6_000_000, 6_000_000))
