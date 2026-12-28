"""The figures of the unified hotel daily in its approved design (Batagonun,
28 Dec 2026), read from a closed night: each test names the item of the
brief it proves. Synthetic data only."""

from __future__ import annotations

import hashlib
import io
import json

import frappe
from openpyxl import load_workbook
from frappe.utils import add_days, today

from kamra import hotel_daily as hd
from kamra import hotel_daily_u as hu
from kamra import teams
from kamra.settings import clear_cache, write_kv
from kamra.tests.audit_fixtures import ensure_user, make_reservation, make_room, make_room_type
from kamra.tests.test_hotel_daily import NIGHT_AUDITOR, DailyFixtures
from kamra.tests.test_teams_groups import APPROVER, DESK, TeamFixtures


def _val(v, key):
	return v[key][0] if key in v else None


class UnifiedDailyFixtures(TeamFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Room Type", self.rt, "central_code", "DBL")
		frappe.db.set_value("Corporate Account", self.body, "central_code", "ACAD1")
		self.d = today()

	def guest(self, room, category, **fields):
		res = make_reservation(self.prop, self.rt, self.d, add_days(self.d, 2), status="Checked In", room=room,
		                       **fields)
		res.reload()
		for row in res.night_rates:
			row.db_set("entitlement_category", category, update_modified=False)
		return res.name

	def block(self, room, reason):
		frappe.get_doc({"doctype": "Room Block", "property": self.prop, "room": room, "reason": reason,
		                "from_date": add_days(self.d, -1), "to_date": add_days(self.d, 3),
		                "block_status": "Active"}).db_insert()

	def extract(self):
		return hu.extract(self.prop, self.d)


class RoomsAndCategoriesTestCase(UnifiedDailyFixtures):
	# brief items 3 and 4: occupancy by guests apart from house use, every room once
	def test_each_room_is_counted_once_and_house_use_is_not_occupancy(self):
		r = self.rooms(10, 101)
		self.guest(r[0], "PO")
		self.guest(r[1], None, market_segment="House Use")
		self.guest(r[2], None, market_segment="House Use")
		shared = self.guest(r[9], "RPO")  # then moved into 103 beside the house use
		frappe.db.set_value("Reservation", shared, "room", r[2])
		self.block(r[3], "House Use")
		self.block(r[4], "VIP Hold")
		self.block(r[5], "Maintenance")
		frappe.get_doc({"doctype": "Room Night Status", "property": self.prop, "room": r[6],
		                "business_date": self.d, "status": "Out of Service",
		                "night_key": f"{r[6]}|{self.d}"}).db_insert()
		self.guest(r[8], "PO", market_segment="Complimentary")
		v = self.extract()
		got = {k: _val(v, f"RM.{k}.DBL") for k in ("PHY", "OOO", "HU", "OCC", "VAC")}
		self.assertEqual(got, {"PHY": 10, "OOO": 1, "HU": 1, "OCC": 3, "VAC": 2})
		self.assertEqual(_val(v, "RM.BLOCKED_OTHER.DBL"), 3)  # OOS, the empty house-use block, VIP hold
		self.assertEqual(_val(v, "RM.HUB.DBL"), 1)
		self.assertEqual(_val(v, "RM.SOLD.DBL"), 2)
		self.assertEqual(_val(v, "RM.COMP.DBL"), 1)
		self.assertEqual(_val(v, "RM.OCC_ACTUAL.DBL"), 4)
		self.assertEqual(_val(v, "RM.CAP.DBL"), 9)
		self.assertEqual(sum(got[k] for k in ("OOO", "HU", "OCC", "VAC")) + _val(v, "RM.BLOCKED_OTHER.DBL"), 10)
		# the categories hold the guest rooms only, house use left out
		rooms_by_cat = sum(x[0] for k, x in v.items() if k.startswith("CAT.R.DBL."))
		self.assertEqual(rooms_by_cat, got["OCC"])
		# the special rooms by their operating numbers, not the internal names
		self.assertEqual(_val(v, "SR.COMP"), "109")
		self.assertEqual(_val(v, "SR.OOO"), "106")
		self.assertNotIn(r[8], _val(v, "SR.COMP"))
		self.assertEqual(_val(v, "SR.OOO.106.SINCE"), str(add_days(self.d, -1)))
		self.assertIsNone(_val(v, "SR.CNB"))

	def test_a_shared_room_takes_the_category_of_its_largest_party_and_persons_stay_with_their_own(self):
		r = self.rooms(3, 201)
		self.guest(r[0], "PO")  # two adults
		other = self.guest(r[1], "GAF", adults=1)
		frappe.db.set_value("Reservation", other, "room", r[0])
		v = self.extract()
		self.assertEqual(_val(v, "RM.OCC.DBL"), 1)
		self.assertEqual(_val(v, "CAT.R.DBL.PO"), 1)
		self.assertEqual(_val(v, "CAT.R.DBL.GAF"), 0)
		self.assertEqual(_val(v, "CAT.P.DBL.PO"), 2)
		self.assertEqual(_val(v, "CAT.P.DBL.GAF"), 1)
		# adults and children together on the page, each kept apart electronically
		self.assertEqual(_val(v, "CAT.A.DBL.PO"), 2)
		self.assertEqual(_val(v, "CAT.C.DBL.PO"), 0)

	# brief item 9: the standard row comes from the catalogue, never from the code's letters
	def test_a_room_type_is_placed_by_the_catalogue_and_std_is_not_taken_for_sgl(self):
		std = make_room_type(self.prop, "STD", base_price=800, base_occupancy=1, adults_capacity=1)
		frappe.db.set_value("Room Type", std, "central_code", "STD")
		make_room(self.prop, std, "301")
		frappe.defaults.set_global_default("kamra_wafy_std:STD", "")
		v = self.extract()
		self.assertEqual(_val(v, "RM.PHY.SGL"), 0)
		self.assertEqual(_val(v, "RM.PHY.DBL"), 0)
		self.assertEqual(_val(v, "RM.PHY.L:STD"), 1)  # kept, under its own code, on no printed row
		self.assertEqual(_val(v, "ID.UNMAPPED_TYPES"), "STD")
		self.assertIn("نوع غير مربوط STD: PHY 1 OCC 0", v["__alerts__"][0])
		frappe.defaults.set_global_default("kamra_wafy_std:STD", "DBL")  # what the catalogue says it is
		v = self.extract()
		self.assertEqual(_val(v, "RM.PHY.DBL"), 1)
		self.assertEqual(_val(v, "RM.PHY.SGL"), 0)
		self.assertIsNone(_val(v, "ID.UNMAPPED_TYPES"))
		frappe.defaults.set_global_default("kamra_wafy_std:STD", "")

	# brief item 10: today's arrivals under their own identifier, never added to occupancy
	def test_todays_arrivals_are_the_confirmed_bookings_due_today_kept_apart_from_occupancy(self):
		r = self.rooms(6, 401)
		self.guest(r[0], "PO")  # came today
		make_reservation(self.prop, self.rt, self.d, add_days(self.d, 1), status="Confirmed")  # still due
		make_reservation(self.prop, self.rt, add_days(self.d, 1), add_days(self.d, 2), status="Confirmed")  # tomorrow
		ns = make_reservation(self.prop, self.rt, self.d, add_days(self.d, 1), status="Confirmed")
		frappe.db.set_value("Reservation", ns.name, "status", "No Show")  # due, never came: still due today
		gone = make_reservation(self.prop, self.rt, self.d, add_days(self.d, 1), status="Confirmed")
		frappe.db.set_value("Reservation", gone.name, "status", "Cancelled")
		v = self.extract()
		self.assertEqual(_val(v, "RM.ARRIVALS.DBL"), 3)
		self.assertEqual(_val(v, "RM.ARR_PENDING.DBL"), 2)
		self.assertEqual(_val(v, "RM.ARRIVED.DBL"), 1)
		self.assertEqual(_val(v, "RM.OCC.DBL"), 1)
		self.assertFalse([k for k in v if k.startswith(("RM.ARR.", "RM.ADR"))])


class RevenueTestCase(UnifiedDailyFixtures):
	# brief items 6 and 8: the hotel's revenue as its books carry it
	def test_the_printed_totals_match_the_books_and_food_takes_its_service_and_tax_with_it(self):
		r = self.rooms(1, 501)
		res = self.guest(r[0], "PO")
		folio = frappe.db.get_value("Folio", {"reservation": res}, "name")
		adj = frappe.get_doc({"doctype": "Contract Adjustment", "property": self.prop, "amount_minor": 34200,
		                      "posting_date": self.d, "status": "Approved", "nights": "[]",
		                      "reason": "UT earlier night"})
		adj.db_insert()

		def line(kind, amount, tax, link="", desc=""):
			frappe.get_doc({"doctype": "Folio Charge", "parent": folio, "parenttype": "Folio",
			                "parentfield": "charges", "posting_date": self.d, "charge_type": kind,
			                "amount": amount, "gst_amount": tax, "levy_link": link, "description": desc,
			                "reservation": res}).db_insert()

		line("Room", 1000, 140, "L1")
		line("Room Levy", 120, 16.8, "L1")
		line("Food & Beverage", 200, 28, "L2")
		line("Room Levy", 24, 3.36, "L2")
		line("Rate Adjustment", 300, 42, desc=f"contract-adjustment:{adj.name}")
		outlet = frappe.get_doc({"doctype": "POS Outlet", "property": self.prop, "outlet_name": "UT cafe",
		                         "outlet_type": "Restaurant"})
		outlet.db_insert()
		for total, tax, posted in ((114, 14, 0), (50, 6, 1)):  # paid at the outlet; posted to a room
			frappe.get_doc({"doctype": "POS Order", "property": self.prop, "outlet": outlet.name,
			                "status": "Delivered", "order_total": total, "menu_tax": tax,
			                "posted_to_folio": posted, "business_date": self.d}).db_insert()
		v = self.extract()
		books = frappe.db.sql("""SELECT SUM(fc.amount + IFNULL(fc.gst_amount, 0)), SUM(IFNULL(fc.gst_amount, 0))
			FROM `tabFolio Charge` fc JOIN `tabFolio` f ON f.name = fc.parent
			WHERE f.property = %s AND fc.posting_date = %s AND IFNULL(fc.void_reason, '') = ''
			  AND fc.charge_type != 'Opening Balance'""", (self.prop, self.d))[0]
		gross = round((float(books[0]) + 114) * 100)
		self.assertEqual(_val(v, "REV.HOTEL_GROSS"), gross)  # the settlement is in, on its posting day
		self.assertEqual(_val(v, "REC.POSTED_TODAY"), gross)
		self.assertEqual(_val(v, "REV.HOTEL_EX_TAX"), gross - round((float(books[1]) + 14) * 100))
		self.assertEqual(_val(v, "REV.HOTEL_GROSS") - _val(v, "REV.HOTEL_EX_FB"), 36936)  # 255.36 + 114
		# the night's room revenue alone, the base of ADR: no settlement, no service, no tax
		self.assertEqual(_val(v, "REV.STAY_NET"), 100000)
		self.assertEqual(_val(v, "REV.ADJ_PRIOR_POSTED"), 34200)
		self.assertEqual(_val(v, "REV.OUTLET_DIRECT"), 11400)

	def test_a_day_with_no_room_sold_still_carries_its_revenue(self):
		outlet = frappe.get_doc({"doctype": "POS Outlet", "property": self.prop, "outlet_name": "UT bar",
		                         "outlet_type": "Bar"})
		outlet.db_insert()
		frappe.get_doc({"doctype": "POS Order", "property": self.prop, "outlet": outlet.name, "status": "Delivered",
		                "order_total": 228, "menu_tax": 28, "business_date": self.d}).db_insert()
		v = self.extract()
		self.assertEqual(_val(v, "RM.OCC.DBL"), 0)
		self.assertEqual(_val(v, "REV.HOTEL_GROSS"), 22800)
		self.assertEqual(_val(v, "REV.HOTEL_EX_FB"), 0)
		self.assertEqual(_val(v, "REV.STAY_NET"), 0)


class ContractsAndExceptionsTestCase(UnifiedDailyFixtures):
	# brief items 5 and 6: the party by room type, plan and price; the person's price kept
	def test_a_per_person_contract_gives_each_room_its_price_and_never_an_average(self):
		t = self.team()
		c = self.contract(rates=[{"room_type": self.rt, "accommodation_rate": 500, "meal_rate": 100}])
		stay = self.stay(t, c, self.d, add_days(self.d, 3))
		ms = self.members(t, stay, 3, self.d, add_days(self.d, 3))
		rooms = self.rooms(2, 601)
		self.as_user(DESK, teams.assign_room, ms[0], rooms[0])
		self.as_user(DESK, teams.assign_room, ms[1], rooms[0])
		self.as_user(DESK, teams.assign_room, ms[2], rooms[1])
		for m in ms:
			self.as_user(DESK, teams.check_in_member, m)
		v = self.extract()
		self.assertEqual(_val(v, "CT.1.CODE"), "ACAD1")
		self.assertEqual(_val(v, "CT.1.ROOMS.DBL"), 2)
		self.assertEqual(_val(v, "CT.1.PLAN.DBL"), "FB")
		self.assertEqual(_val(v, "CT.1.PRICE.DBL"), "MULTI")  # two prices: no average, no one of them
		self.assertTrue(any("أسعار متعددة" in a for a in v["__alerts__"][0]))
		groups = sorted((_val(v, f"CTR.ACAD1.DBL.{n}.PRICE"), _val(v, f"CTR.ACAD1.DBL.{n}.PERSONS"),
		                 _val(v, f"CTR.ACAD1.DBL.{n}.PER_PERSON")) for n in (1, 2))
		self.assertEqual(groups, [(60000, 1, 60000), (120000, 2, 60000)])
		self.assertEqual(_val(v, "CTR.ACAD1.DBL.1.BASIS"), "PERSON")
		self.assertEqual(_val(v, "CTR.ACAD1.CONTRACT"), frappe.db.get_value("Group Contract", c, "contract_no") or c)
		# one room only: one price, printed
		frappe.db.set_value("Team Member", ms[2], "status", "Cancelled")
		frappe.db.set_value("Reservation", frappe.db.get_value("Team Member", ms[2], "reservation"),
		                    "status", "Cancelled")
		v = self.extract()
		self.assertEqual(_val(v, "CT.1.PRICE.DBL"), 120000)

	# brief items 7 and 11: each exception from its approved record, none dropped past six
	def test_every_exception_is_kept_with_its_decision_and_the_seventh_is_not_cut(self):
		boss = ensure_user("hdu.boss@test.local", ["Hotel Admin"])
		frappe.db.set_value("User", boss, {"first_name": "UT", "last_name": "Manager", "full_name": "UT Manager"})
		rooms = self.rooms(7, 701)
		for i, room in enumerate(rooms):
			res = self.guest(room, "CIV")
			px = frappe.get_doc({"doctype": "Price Exception", "property": self.prop, "kind": "Stay price",
			                     "reservation": res, "stay_from": self.d, "stay_to": add_days(self.d, 2),
			                     "category": "CIV", "price_minor": 80000, "reason": "UT", "status": "Approved",
			                     "decision_ref": f"UT-DEC-{i}", "requested_by": DESK, "approved_by": boss})
			px.db_insert()
			frappe.db.set_value("Reservation", res, "price_exception", px.name)
			nr = frappe.db.get_value("Reservation Night Rate", {"parent": res, "stay_date": self.d}, "name")
			frappe.db.set_value("Reservation Night Rate", nr, {"reference_minor": 100000, "approved_minor": 80000})
		v = self.extract()
		self.assertEqual(len([k for k in v if k.startswith("PX.") and k.endswith(".ROOM")]), 7)
		self.assertEqual([_val(v, f"PX.{n}.ROOM") for n in range(1, 8)], [str(701 + i) for i in range(7)])
		self.assertEqual(_val(v, "PX.1.PCT"), 20.0)
		self.assertEqual(_val(v, "PX.1.AMOUNT"), 20000)
		self.assertEqual(_val(v, "PX.1.APPROVER"), "UT Manager")
		self.assertEqual(_val(v, "PX.1.TYPE"), "DBL")
		self.assertEqual(_val(v, "PX.1.DECISION_REF"), "UT-DEC-0")
		self.assertEqual(_val(v, "PX.7.KAMRA_ID") is not None, True)  # the seventh is kept, in the detail
		self.assertEqual(_val(v, "ID.OVERFLOW"), "CT:0;PX:1")
		self.assertTrue(any("استثناءات غير مطبوعة: 1" in a for a in v["__alerts__"][0]))
		# no guest's name or ID anywhere in the night's figures
		text = frappe.as_json(v)
		for name in frappe.get_all("Reservation", filters={"property": self.prop}, pluck="guest_name"):
			if name:
				self.assertNotIn(name, text)


class SnapshotKeepsTheFiguresTestCase(DailyFixtures):
	# brief items 1, 2 and 13: the close's snapshot, approval by another and the L1 daily kept as it was
	def test_the_figures_are_taken_at_the_close_and_kept_through_approval(self):
		name = self.snapshot()
		before = hd._unified_of(frappe.get_doc("Hotel Daily", name))
		self.assertNotIn("error", before)
		self.assertIn("RM.PHY.DBL", before["values"])
		make_reservation(self.prop, self.rt, self.ci, add_days(self.ci, 1), status="Confirmed")  # after the close
		self.as_user(APPROVER, hd.approve_daily, name)
		doc = frappe.get_doc("Hotel Daily", name)
		self.assertEqual(hd._unified_of(doc), before)
		self.assertEqual(doc.hash, hd.fingerprint(hd._values(doc)))  # the L1 fingerprint is untouched
		self.assertNotIn("__unified__", hd._values(doc))


class UnifiedDailyFilesTestCase(DailyFixtures):
	"""Brief of 28 Dec 2026, item 14 and the design's own terms: the Excel
	and the PDF come from KAMRA itself, one A4 page, every field in its place,
	the same figures whichever file is read."""

	def approved(self):
		name = self.snapshot()
		self.as_user(APPROVER, hd.approve_daily, name)
		write_kv(self.prop, "daily_version", "05")
		clear_cache()
		return name

	def test_the_workbook_and_the_pdf_carry_the_same_daily_with_matching_fingerprints(self):
		import re

		from kamra import hotel_daily_u1 as u1
		name = self.approved()
		f = u1.files(name)
		self.assertEqual(len(re.findall(rb"/Type\s*/Page[^s]", f["pdf"])), 1)  # one A4 page
		back = u1.read_xlsx(f["xlsx"])
		for fid, (val, kind) in f["printed"].items():
			self.assertEqual(u1.canonical(back["printed"][fid][0], kind), u1.canonical(val, kind), fid)
		self.assertEqual(back["ids"]["ID.HASH_P"], f["hash_p"])
		self.assertEqual(back["ids"]["ID.HASH_D"], f["hash_d"])
		ids = {k: (v, "code") for k, v in back["ids"].items()}
		self.assertEqual(u1.hash_p({**back["printed"], **ids}), f["hash_p"])
		self.assertEqual(u1.hash_d({**back["printed"], **{k: x[:2] for k, x in back["detail"].items()}}, ids),
		                 f["hash_d"])
		# spec 05.2, 14.1(3) read on its own, from the workbook alone, as WAFY reads it:
		# every field of _map that is not derived, every line of _detail, every _id key
		# but the two fingerprints (WAFY's test of 28 Dec found the hotel's name missing)
		wb = load_workbook(io.BytesIO(f["xlsx"]), data_only=True)
		ws = wb["اليومية"]
		pairs = {}
		for fid, cell, kind, derived in wb["_map"].iter_rows(min_row=2, values_only=True):
			if derived == "no":
				val = ws[cell].value
				val = "MULTI" if val == "متعدد" else round(float(val) * 100) if kind == "money" and val is not None else val
				pairs[fid] = u1.canonical(val, kind)
		for fid, val, kind, _printed in wb["_detail"].iter_rows(min_row=2, values_only=True):
			pairs[fid] = u1.canonical(val, kind)
		for key, val in wb["_id"].iter_rows(min_row=2, values_only=True):
			if key not in ("ID.HASH_P", "ID.HASH_D"):
				pairs[key] = None if val in (None, "") else str(val)
		self.assertIn("ID.HOTEL_NAME", pairs)
		self.assertEqual(hashlib.sha256(json.dumps(pairs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
		                                .encode()).hexdigest(), f["hash_d"])
		# every figure of the snapshot has a place: a printed cell or a detail line
		snap = hd._unified_of(frappe.get_doc("Hotel Daily", name))["values"]
		for k in snap:
			self.assertTrue(k in f["printed"] or k in f["detail"] or k in f["ids"], k)
		# the grey totals are the sums of the cells above them
		self.assertEqual({k: v for k, v in u1.totals(f["printed"]).items()},
		                 {k: f["printed"][k] for k in u1.totals(f["printed"])})
		# spec 05.2, 15.2: version 3 at level M, 52 characters for a four-letter hotel code
		self.assertRegex(f["qr"], r"^W5\.U1\.H0UT\.\d{6}\.\d{6}\.R0\.[0-9A-F]{24}$")
		self.assertEqual(f["qr"][-24:], f["hash_p"][:24].upper())
		self.assertEqual({k: f["ids"][k][0] for k in ("ID.SPEC_REV", "ID.DU_BASIS", "ID.ADJ_BASIS")},
		                 {"ID.SPEC_REV": "05.2", "ID.DU_BASIS": "POSTED", "ID.ADJ_BASIS": "POSTING"})
		long_code = {**f["ids"], "ID.HOTEL": ("H0UTLONGCODE12", "code")}
		self.assertIsNone(u1.qr_payload({}, long_code))  # more than 61: no code at all, never a bigger one
		self.assertEqual(f["printed"]["AP.APPROVED_BY"][0], frappe.db.get_value("User", APPROVER, "full_name"))
		# no trainee's name or ID number in any sheet of the workbook
		wb = load_workbook(io.BytesIO(f["xlsx"]))
		text = " ".join(str(c) for ws in wb for row in ws.iter_rows(values_only=True) for c in row if c is not None)
		for x in self.m:
			md = frappe.db.get_value("Team Member", x, ["full_name", "id_number"], as_dict=True)
			self.assertNotIn(md.full_name, text)
			self.assertNotIn(md.id_number, text)
		# the hotel on 05 downloads U1, never 04 for the same day
		self.assertTrue(u1.uses_u1(self.prop))
		self.assertTrue(u1.fname(frappe.get_doc("Hotel Daily", name), "xlsx").startswith("WAFY05_U1_H0UT_"))

	def test_a_correction_of_a_u1_figure_is_a_new_revision_and_the_approved_one_stays(self):
		name = self.approved()
		before = hd._unified_of(frappe.get_doc("Hotel Daily", name))["values"]["REV.EXTRAS"][0]
		fix = self.as_user(NIGHT_AUDITOR, hd.request_correction, name, {"REV.EXTRAS": int(before) + 5000},
		                   "UT laundry posted after the close", "UT-DEC-9")
		self.assertEqual(hd._unified_of(frappe.get_doc("Hotel Daily", fix))["values"]["REV.EXTRAS"][0],
		                 int(before) + 5000)
		self.assertEqual(hd._unified_of(frappe.get_doc("Hotel Daily", name))["values"]["REV.EXTRAS"][0], before)

	def test_a_u1_daily_that_does_not_add_up_is_not_approved(self):
		from kamra import hotel_daily_u1 as u1
		good = {"RM.PHY.DBL": (5, "int"), "RM.OCC.DBL": (2, "int"), "RM.VAC.DBL": (3, "int"),
		        "CAT.R.DBL.PO": (2, "int"), "REV.HOTEL_GROSS": (1000, "money"), "REV.HOTEL_EX_TAX": (900, "money"),
		        "REV.HOTEL_EX_FB": (800, "money"), "REC.POSTED_TODAY": (1000, "money")}
		self.assertEqual(u1.checks(good), [])
		bad = dict(good, **{"RM.VAC.DBL": (4, "int"), "REV.HOTEL_EX_FB": (1200, "money"),
		                    "REC.POSTED_TODAY": (1300, "money")})
		self.assertEqual(len(u1.checks(bad)), 3)
		self.assertEqual(u1.checks(dict(good, **{"REV.ADJ_PRIOR_POSTED": (300, "money"), "REC.POSTED_TODAY": (1300, "money")}),
		                           "SERVICE"), [])
