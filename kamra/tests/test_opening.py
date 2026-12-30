"""The opening statement (kamra.opening): what is entered before Go Live from
the hotel's own papers, its totals against the statement's, and the first
night's daily with it."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, today

from kamra import golive, migrate, opening, start
from kamra import official_site as site
from kamra import site_tables as st
from kamra.tests.audit_fixtures import PROP_A
from kamra.tests.test_start import GM, IT, WORD, StartCase

T = today()


def csv(*rows) -> str:
	return "\n".join(",".join(f'"{c}"' for c in r) for r in rows)


class OpeningCase(StartCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		site.set_fields(opening_choice=None)
		from kamra.entitlement_categories import seed_categories
		seed_categories()
		frappe.db.set_value("Property", PROP_A, "business_date", T)
		frappe.db.set_value("Property", PROP_A, "rates_include_tax", 1)
		for dt, row in (("Meal Plan", {"property": PROP_A, "code": "CP", "label": "BB", "price_per_adult": 50}),
		                ("Vendor", {"property": PROP_A, "vendor_name": "UT Linen"}),
		                ("Cashier Terminal", {"property": PROP_A, "terminal_name": "UT Front"})):
			frappe.get_doc({"doctype": dt, **row}).insert(ignore_permissions=True)
		if not frappe.db.exists("Corporate Account", "UT Opening Co"):
			frappe.get_doc({"doctype": "Corporate Account", "company_name": "UT Opening Co",
			                "credit_allowed": 1}).insert(ignore_permissions=True)

	BOOKINGS = (
		("Reservation No", "Guest Name", "Room Type", "Room", "Check In", "Check Out", "Adults", "Total Amount",
		 "Status", "Guest Category", "Meal Plan", "Company"),
		("OLD-1", "UT House", "DBL", "101", add_days(T, -2), add_days(T, 2), 2, 4000, "In house", "PO", "BB", ""),
		("OLD-2", "UT Coming", "DBL", "", add_days(T, 3), add_days(T, 5), 1, 1000, "Confirmed", "CIV", "RO", "UT Opening Co"),
	)
	BALANCES = (
		("Type", "Reservation No", "Company", "Invoice No", "Invoice Date", "Amount", "Mode", "Till"),
		("In-house", "OLD-1", "", "", "", "350.25", "", ""),
		("Deposit", "OLD-2", "", "", "", "200", "Cash", ""),
		("Security deposit", "OLD-1", "", "", "", "500", "Cash", ""),
		("City ledger", "", "UT Opening Co", "INV-7", add_days(T, -40), "1500.50", "", ""),
		("Cash float", "", "", "", "", "3000", "", "UT Front"),
		("Supplier bill", "", "UT Linen", "L-9", add_days(T, -10), "820", "", ""),
	)
	TOTALS = {"booking": {"count": 1}, "in_house": {"count": 1, "total": "350.25"}, "deposit": {"count": 1, "total": 200},
	          "security": {"count": 1, "total": 500}, "ar": {"count": 1, "total": 1500.5},
	          "float": {"count": 1, "total": 3000}, "vendor": {"count": 1, "total": 820}}

	def enter(self, bookings=None, balances=None):
		a = migrate.run_import(PROP_A, csv(*(bookings or self.BOOKINGS)))
		b = golive.run_opening(PROP_A, csv(*(balances or self.BALANCES)))
		return a, b

	def settle(self, choice="Statement", totals=None):
		frappe.set_user(IT)
		return opening.settle(choice, json.dumps(self.TOTALS if totals is None else totals) if choice == "Statement" else None)

	def stay(self, no):
		return frappe.get_doc("Reservation", {"idempotency_key": f"import:{no}"})


class TestTheStatement(OpeningCase):
	def test_it_is_entered_once_however_often_the_files_are(self):
		a, b = self.enter()
		self.assertEqual((a["created"], a["errors"], b["errors"]), (2, [], []))
		self.assertEqual(b["posted"], {"in_house": 1, "ar": 1, "deposit": 1, "security": 1, "float": 1, "vendor": 1})
		before = opening.entered(PROP_A)
		a, b = self.enter()
		self.assertEqual((a["created"], a["already_imported"], b["already_posted"]), (0, 2, 6))
		self.assertEqual(sum(b["posted"].values()), 0)
		self.assertEqual(opening.entered(PROP_A), before)
		r = golive.reconcile(PROP_A, opening_csv=csv(*self.BALANCES), bookings_csv=csv(*self.BOOKINGS))
		self.assertTrue(r["ready"], r["blockers"])

	def test_matching_totals_open_the_hotel_with_no_other_approval(self):
		self.enter()
		self.assertEqual(self.settle()["gaps"], [])
		self.press()
		self.assertEqual(site.kind(), site.OFFICIAL)
		doc = frappe.get_doc(site.DOCTYPE)
		self.assertEqual((doc.opening_choice, doc.opening_by, json.loads(doc.opening_totals)["ar"]),
		                 ("Statement", IT, {"count": 1, "total": 1500.5}))
		log = frappe.get_all("Agent Action Log", filters={"action_type": "go_live", "property": PROP_A}, pluck="rationale",
		                     order_by="creation desc", limit=1)[0]
		self.assertIn("in_house 1/350.25", log)

	def test_one_piaster_keeps_it_shut_and_is_shown(self):
		self.enter()
		self.settle(totals={**self.TOTALS, "in_house": {"count": 1, "total": 350.26}})
		self.refused("350.26 and KAMRA's 350.25", self.press)
		self.assertIn("350.26", " ".join(start.look(self.file())["problems"]))

	def test_a_row_left_out_keeps_it_shut(self):
		self.enter(balances=self.BALANCES[:-1])
		self.settle()
		self.refused("Supplier bills: the statement has 1 and KAMRA 0", self.press)

	def test_a_guest_in_house_needs_a_balance_even_at_zero(self):
		self.enter(balances=(self.BALANCES[0], *self.BALANCES[2:]))
		self.settle(totals={**self.TOTALS, "in_house": {"count": 1, "total": 0}})
		self.refused("UT House is in house and has no opening balance", self.press)

	def test_a_hotel_with_nothing_says_so(self):
		frappe.set_user(IT)
		self.refused("not settled", self.press)
		self.assertEqual(self.settle("None")["gaps"], [])
		self.press()
		self.assertEqual(site.kind(), site.OFFICIAL)

	def test_nothing_is_not_said_over_something(self):
		self.enter()
		self.assertTrue(any("Deposits on bookings" in g for g in self.settle("None")["gaps"]))
		self.refused("you chose no opening balances", self.press)

	def test_only_a_system_manager_settles_it(self):
		frappe.set_user(GM)
		with self.assertRaises(frappe.PermissionError):
			opening.settle("None")
		with self.assertRaises(frappe.PermissionError):
			opening.start_over(WORD)

	def test_totals_are_numbers(self):
		for bad in ({"ar": {"count": "x"}}, {"ar": {"count": 1, "total": "nan"}}, {"ar": {"count": -1}}):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				self.settle(totals=bad)
		with self.assertRaisesRegex(frappe.ValidationError, "statement is empty"):
			self.settle(totals={})

	def test_a_live_stay_needs_its_category_and_the_price_it_was_sold_at(self):
		head, house, coming = self.BOOKINGS
		out = migrate.run_import(PROP_A, csv(head, (*house[:7], "", *house[8:9], "", "XX", "No Such Co"), coming))
		self.assertEqual(out["created"], 1)
		error = out["errors"][0]["error"]
		for words in ("no guest category", "no total amount", "no meal plan 'XX'", "unknown company"):
			self.assertIn(words, error)

	def test_bad_rows_say_why(self):
		self.enter()
		head = self.BALANCES[0]
		out = golive.preview_opening(PROP_A, csv(
			head, ("Cash float", "", "", "", "", "10", "", "No Till"), ("Supplier bill", "", "Nobody", "", "", "5", "", ""),
			("Security deposit", "OLD-1", "", "", "", "-5", "Cash", ""), ("Loan", "", "", "", "", "5", "", "")))
		text = " | ".join(i["error"] for i in out["issues"])
		for words in ("unknown till", "unknown supplier", "no bill number", "no bill date", "must be positive", "unknown type"):
			self.assertIn(words, text)


class TestWhenItIsEntered(OpeningCase):
	def test_after_go_live_there_is_no_opening(self):
		self.settle("None")
		self.press()
		frappe.set_user("Administrator")
		for call in (lambda: migrate.run_import(PROP_A, csv(*self.BOOKINGS)),
		             lambda: golive.run_opening(PROP_A, csv(*self.BALANCES))):
			with self.assertRaisesRegex(frappe.ValidationError, "before Go Live"):
				call()
		frappe.set_user(IT)
		with self.assertRaisesRegex(frappe.ValidationError, "being prepared"):
			opening.settle("None")
		with self.assertRaisesRegex(frappe.ValidationError, "being prepared"):
			opening.start_over(WORD)

	def test_the_way_in_shuts_behind_the_files(self):
		self.enter()
		self.assertFalse(frappe.flags.opening_entry)
		with self.assertRaisesRegex(frappe.ValidationError, "has not started yet"):
			frappe.get_doc({"doctype": "Guest", "first_name": "UT Later"}).insert(ignore_permissions=True)

	def test_a_wrong_statement_is_entered_again(self):
		self.enter()
		self.settle()
		mine = {"Reservation", "Folio", "Vendor Bill", "City Ledger Entry", "Security Deposit", "Folio Ledger Entry"}
		with patch.object(st, "OPERATION", mine):
			with self.assertRaisesRegex(frappe.ValidationError, "password is wrong"):
				opening.start_over("no")
			left = opening.start_over(WORD)
		self.assertEqual({c: r["count"] for c, r in left["entered"].items() if c != "float"},
		                 {"booking": 0, "in_house": 0, "deposit": 0, "security": 0, "ar": 0, "vendor": 0})
		self.assertEqual(left["choice"], "")
		self.assertTrue(frappe.db.exists("Room", {"property": PROP_A}))
		frappe.set_user("Administrator")
		_a, b = self.enter()
		self.assertEqual(b["errors"], [])
		self.assertEqual(self.settle()["gaps"], [])


class TestTheFirstDay(OpeningCase):
	def open(self):
		self.enter()
		self.settle()
		self.press()
		frappe.set_user("Administrator")

	def test_a_guest_in_house_is_in_the_first_night_and_no_arrival(self):
		self.open()
		from kamra.hotel_daily_u import extract
		v = {k: x[0] for k, x in extract(PROP_A, T, spec="06").items() if not k.startswith("__")}
		self.assertEqual((v["RM.OCC.DBL"], v["CAT.R.DBL.PO"], v["CAT.P.DBL.PO"]), (1, 1, 2))
		self.assertEqual((v["CAT.R.DBL.NOCAT"] if "CAT.R.DBL.NOCAT" in v else 0, v["RM.ARRIVALS.DBL"]), (0, 0))

	def test_what_was_opened_is_neither_revenue_nor_money_of_the_day(self):
		self.open()
		from kamra.cashier import collections
		from kamra.hotel_daily_u import money_in
		from kamra.hotel_daily_u import extract
		self.assertEqual(money_in(PROP_A, T), (0, 0))
		self.assertEqual(flt(collections(PROP_A, T, T)["grand_total"]), 0)
		v = {k: x[0] for k, x in extract(PROP_A, T, spec="06").items() if not k.startswith("__")}
		self.assertEqual({k: x for k, x in v.items() if k.startswith(("REV.", "PAY.")) and x and not k.startswith("REV.BASIS")}, {})
		folio = frappe.get_doc("Folio", {"reservation": self.stay("OLD-1").name, "folio_type": "Guest"})
		self.assertEqual([(c.charge_type, flt(c.amount)) for c in folio.charges], [("Opening Balance", 350.25)])

	def test_the_refundable_deposit_can_be_given_back(self):
		self.open()
		dep = frappe.get_doc("Security Deposit", {"reservation": self.stay("OLD-1").name})
		self.assertEqual((dep.status, flt(dep.balance)), ("Held", 500))

	def test_the_first_shift_opens_on_the_float(self):
		self.open()
		self.assertEqual(flt(frappe.db.get_value("Cashier Terminal", {"property": PROP_A, "terminal_name": "UT Front"},
		                                         "default_float")), 3000)

	def test_the_nights_keep_the_price_they_were_sold_at_and_food_apart(self):
		self.enter()
		res = self.stay("OLD-1")
		self.assertEqual(len(res.night_rates), 4)
		row = res.night_rates[2]
		self.assertEqual((row.entitlement_category, row.price_status), ("PO", "opening"))
		self.assertGreater(flt(row.meal_amount), 0)
		paid = sum(flt(r.rate) * (1 + flt(r.gst_rate) / 100) for r in res.night_rates)
		self.assertAlmostEqual(paid, 4000 - 4 * 2 * 50, 1)
		self.assertEqual(self.stay("OLD-2").company, "UT Opening Co")

	def test_the_pricing_policy_does_not_refuse_what_was_sold_before(self):
		from kamra.settings import clear_cache, write_kv
		write_kv(PROP_A, "entitlement_policy_from", add_days(T, -30))
		clear_cache()
		a, _b = self.enter()
		self.assertEqual(a["errors"], [])
		res = self.stay("OLD-1")
		with opening.entry(PROP_A):
			res.save(ignore_permissions=True)
		self.assertEqual({r.price_status for r in res.night_rates}, {"opening"})

	def test_the_first_night_is_billed_at_that_price(self):
		self.open()
		from kamra.folio import post_room_night
		post_room_night(self.stay("OLD-1"), T)
		from kamra.hotel_daily_u import extract
		v = {k: x[0] for k, x in extract(PROP_A, T, spec="06").items() if not k.startswith("__")}
		# 4,000 for four nights with breakfast for two at 50 each
		self.assertEqual((v["REV.HOTEL_GROSS"], v["REV.HOTEL_EX_FB"]), (100000, 90000))

	def test_a_stay_nobody_pays_for_is_counted_as_what_it_is(self):
		head, house, coming = self.BOOKINGS
		rows = ((*head, "Stay Kind"), (*house, ""), (*coming, ""),
		        ("OLD-3", "UT Comp", "DBL", "102", add_days(T, -1), add_days(T, 1), 1, "", "In house", "PO", "BB", "", "COMP"),
		        ("OLD-4", "UT House Use", "DBL", "1204", add_days(T, -1), add_days(T, 1), 1, "", "In house", "", "", "", "HU"))
		balances = (*self.BALANCES, *(("In-house", no, "", "", "", "0", "", "") for no in ("OLD-3", "OLD-4")))
		out = migrate.preview_import(PROP_A, csv(rows[0], (*rows[3][:7], 500, *rows[3][8:12], "COMP"), (*rows[4][:12], "FREE")))
		self.assertIn("has no price", out["issues"][0]["error"])
		self.assertIn("unknown stay kind", out["issues"][1]["error"])
		a, b = self.enter(rows, balances)
		self.assertEqual((a["errors"], b["errors"]), ([], []))
		self.settle(totals={**self.TOTALS, "in_house": {"count": 3, "total": 350.25}})
		self.press()
		frappe.set_user("Administrator")
		from kamra.folio import post_room_night
		from kamra.hotel_daily_u import extract
		for no in ("OLD-3", "OLD-4"):
			post_room_night(self.stay(no), T)
		v = {k: x[0] for k, x in extract(PROP_A, T, spec="06").items() if not k.startswith("__")}
		self.assertEqual((v["RM.OCC.DBL"], v["RM.HU.DBL"], v["RM.COMP.DBL"], v["REV.HOTEL_GROSS"]), (2, 1, 1, 0))
