"""The hotel daily for the central office (WAFY 04, spec revision 04.2):
acceptance tests 9 and 11 of the independent review of 27 Dec 2026, and the
spec's two computed examples. Synthetic data only."""

from __future__ import annotations

import html
import re

import frappe
from frappe.utils import add_days, today

from kamra import hotel_daily as hd
from kamra import teams
from kamra.settings import clear_cache, write_kv
from kamra.tests.audit_fixtures import ensure_user
from kamra.tests.test_teams_groups import APPROVER, DESK, PREP, TeamFixtures

NIGHT_AUDITOR = "hd.audit@test.local"


class SpecExamplesTestCase(TeamFixtures):
	def test_the_fingerprint_example_of_section_9_1(self):
		reason = "  \u0627\u0655\u0635\u0644\u0627\u062d \u0645\u0635\u0639\u062f "
		v = {"ID.VERSION": ("04", "code"), "ID.SPEC_REV": ("04.1", "code"), "ID.HOTEL": ("H005", "code"),
		     "ID.BUSINESS_DATE": ("2027-06-01", "date"), "ID.DAILY_NO": (57, "int"), "ID.REVISION": (1, "int"),
		     "ID.CATALOG_REV": (3, "int"), "ID.CLOSED_AT": ("2027-06-02T00:45:00Z", "time"),
		     "ID.HOTEL_NAME": ("ignored", "text"), "ID.ISSUED_AT": ("2027-06-02T01:00:00Z", "time"),
		     "RM.PHY.DBL": (20, "int"), "RM.OOO.DBL": (2, "int"), "RM.CAP.DBL": (18, "int"),
		     "RM.OCC.DBL": (9, "int"), "RM.OOS.DBL": (1, "int"), "RM.HUB.DBL": (2, "int"), "RM.VIP.DBL": (1, "int"),
		     "RM.VAC.DBL": (5, "int"), "CAT.R.DBL.PO": (5, "int"), "CAT.R.DBL.TRN": (2, "int"),
		     "CAT.R.DBL.NOCAT": (2, "int"), "USE.R.DBL.TRN.CNB": (2, "int"), "USE.R.DBL.NOCAT.HU": (1, "int"),
		     "USE.R.DBL.NOCAT.COMP": (1, "int"), "REV.STAY_NET": (500000, "minor"), "REV.SERVICE": (None, "minor"),
		     "EX.OOO.DBL.1.ROOMS": (2, "int"), "EX.OOO.DBL.1.SINCE": ("2027-05-30", "date"),
		     "EX.OOO.DBL.1.UNTIL": ("2027-06-05", "date"), "EX.OOO.DBL.1.REASON": (reason, "text")}
		self.assertEqual(hd.fingerprint(v), "6a83150563c525644947d58245f318f07c47e195e6156045dcf819b08c90e273")
		self.assertEqual(hd.fingerprint(v, figures_only=True),
		                 "043c7d6ecb6c7bef03e11552624b217d0353e8ee7436c1a9d46b9208c8088a07")
		self.assertEqual(hd.checks(v), [])

	def test_the_inclusive_split_example_of_section_8_5(self):
		# 1,000.00 with 12% service, then 14% tax on the net and the service
		self.assertEqual(hd.split_inclusive(100_000, 12, 14), {"net": 78_321, "service": 9_399, "tax": 12_280})

	def test_layout_l1_matches_wafys_reference_cell_for_cell(self):
		"""Spec 04.4, 10.2: KAMRA's own generator, run on the example
		catalogue, gives WAFY's reference layout field for field, merge for
		merge, label for label, with the same sheet settings."""
		import json
		import os
		cat = {"types": [("DBL", "مزدوج"), ("TRP", "ثلاثي")],
		       "cats": [("GAF", "ل.ق.م GAF", "other"), ("GRP", "مجموعات GRP", "contract"), ("PO", "ض.ش PO", "other"),
		                ("RPO", "ض.ش.م RPO", "other"), ("TRN", "فرق تدريبية TRN", "contract")],
		       "accounts": [("G07", "مجموعة اختبار"), ("T01", "جهة تدريب اختبار")]}
		for layout, fname in (("L1", "wafy04_l1_reference.json"), ("L2", "wafy04_l2_reference.json")):
			ref = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", fname), encoding="utf-8"))
			mine = hd.layout_l1(cat, layout)
			for key in ("layout", "last_row", "columns", "sheet"):
				self.assertEqual(mine[key], ref[key], f"{layout} {key}")
			for key in ("identity", "fields", "labels", "merges"):
				self.assertEqual(sorted(map(json.dumps, mine[key])), sorted(map(json.dumps, ref[key])),
				                 f"{layout} {key}")


class DailyFixtures(TeamFixtures):
	def setUp(self):
		super().setUp()
		ensure_user(NIGHT_AUDITOR, ["Hotel Admin"])
		write_kv(self.prop, "central_property_code", "H0UT")
		clear_cache()
		frappe.db.set_value("Room Type", self.rt, "central_code", "DBL")
		frappe.db.set_value("Corporate Account", self.body, "central_code", "ACAD1")
		self.ci = today()
		t = self.team()
		c = self.contract(scope="Accommodation only",
		                  rates=[{"room_type": self.rt, "accommodation_rate": 500, "meal_rate": 100}])
		self.holiday(c, kind="Exceptional", date_from=add_days(self.ci, 1), date_to=add_days(self.ci, 1))
		self.stay_name = self.stay(t, c, self.ci, add_days(self.ci, 3))
		self.m = self.members(t, self.stay_name, 3, self.ci, add_days(self.ci, 3))
		rooms = self.rooms(4, 901)
		self.room_up(self.m, rooms)
		for x in self.m[:2]:
			self.as_user(DESK, teams.check_in_member, x)
		frappe.db.set_value("Room", rooms[3], "service_status", "Out of Service")
		from kamra.folio import post_room_night
		post_room_night(frappe.get_doc("Reservation", frappe.db.get_value("Team Member", self.m[0], "reservation")),
		                self.ci)

	def snapshot(self):
		frappe.set_user(PREP)  # nosemgrep: frappe-setuser -- the night auditor's own run
		try:
			return hd.take_snapshot(self.prop, self.ci)
		finally:
			frappe.set_user("Administrator")  # nosemgrep: frappe-setuser -- fixture


class HotelDailyTestCase(DailyFixtures):
	# acceptance 9: the Excel, the PDF, the picture and the print are the close's snapshot
	def test_09_every_output_matches_the_snapshot(self):
		name = self.snapshot()
		self.as_user(APPROVER, hd.approve_daily, name)
		doc = frappe.get_doc("Hotel Daily", name)
		values = hd._values(doc)
		self.assertEqual(hd.checks(values), [])
		self.assertEqual(doc.hash, hd.fingerprint(values))
		# no name, ID number or room number of anyone anywhere in it
		text = frappe.as_json(values)
		for x in self.m:
			md = frappe.db.get_value("Team Member", x, ["full_name", "id_number"], as_dict=True)
			self.assertNotIn(md.full_name, text)
			self.assertNotIn(md.id_number, text)
		self.assertNotIn('"901"', text)
		# the team: three listed, two arrived, one still expected; the closed night is
		# billed for the two who came only (billed from arrival, Batagonun 27 Dec 2026)
		self.assertEqual([values[f"CT.{k}.ACAD1"][0] for k in ("PRESENT", "EXPECTED", "N_BILLED", "N_EXEMPT")],
		                 [2, 1, 2, 0])
		self.assertEqual(values["CAT.R.DBL.TRN"][0], 1)
		# the workbook WAFY imports carries the snapshot field for field
		content = hd.to_xlsx(name)
		book = hd.read_xlsx(content)
		from io import BytesIO

		from openpyxl import load_workbook
		self.assertEqual(len(load_workbook(BytesIO(content))["اليومية"]._images), 1)  # the QR code at N1
		mapped = {k: v for k, v in values.items() if not k.startswith("ID.") or k in hd.IN_HASH}
		self.assertEqual({k: hd.canonical(*v) for k, v in book.items() if k in mapped},
		                 {k: hd.canonical(*v) for k, v in mapped.items()})
		# the printed pages: each numbered cell shows the snapshot's value, every page the fingerprint
		pages = hd.pages(name)
		short = " ".join(doc.hash_n[i:i + 4] for i in range(0, 16, 4))
		seen = {}
		for p in pages:
			self.assertIn(short, p)
			for key, shown in re.findall(r'data-id="([^"]+)">([^<]*)<', p):
				seen[key] = shown
		for key, shown in seen.items():
			if key in values:
				self.assertEqual(shown, html.escape(hd._shown(values, key)), key)
		self.assertTrue({"RM.OCC.DBL", "CAT.R.DBL.TRN", "REV.STAY_NET"} <= set(seen))
		# the printed QR code: version Q1, the identity and both fingerprints
		self.assertEqual(hd.qr_payload(doc), ";".join([
			"WAFY04Q1", "H=H0UT", f"D={self.ci}", f"N={doc.daily_no}", "R=1", "S=04.4",
			f"HN={doc.hash_n}", f"HF={doc.hash}"]))
		self.assertTrue(all("data-qr=" in p for p in pages))
		self.assertEqual(values["ID.DAILY_CODE"][0], f"{self.ci[:4]}/{doc.daily_no:06d}")
		pdf = hd.to_pdf(name)
		self.assertTrue(pdf.startswith(b"%PDF"))
		# the PDF has as many pages as the printed sheets, each numbered n of N
		self.assertEqual(len(re.findall(rb"/Type\s*/Page[^s]", pdf)), len(pages))
		# the fingerprint reads left to right, in the order of ID.HASH_N
		self.assertTrue(all(f'dir="ltr" data-id="ID.HASH_N16">{short}<' in p for p in pages))
		pngs = hd.to_png(name)
		self.assertEqual(len(pngs), len(pages))
		self.assertTrue(all(p.startswith(b"\x89PNG") for p in pngs))

	# acceptance 11: concurrency, permissions, corrections and reissue
	def test_11_one_snapshot_its_approval_corrections_and_reissue(self):
		first = self.snapshot()
		self.assertEqual(self.snapshot(), first)  # the audit run twice: the same daily
		dup = frappe.get_doc({"doctype": "Hotel Daily", "property": self.prop, "business_date": self.ci,
		                      "daily_no": 99, "revision": 1, "status": "Prepared",
		                      "daily_key": f"{self.prop}|{self.ci}|1", "number_key": "x"})
		dup.flags.via_daily = True
		with self.assertRaises((frappe.DuplicateEntryError, frappe.UniqueValidationError)):
			dup.insert(ignore_permissions=True)
		with self.assertRaises(frappe.PermissionError):  # who prepared it does not approve it
			self.as_user(PREP, hd.approve_daily, first)
		with self.assertRaises(frappe.PermissionError):  # nor does the desk
			self.as_user(DESK, hd.approve_daily, first)
		self.as_user(APPROVER, hd.approve_daily, first)
		doc = frappe.get_doc("Hotel Daily", first)
		before = hd._values(doc)
		h1 = doc.hash
		# the approved daily is fixed: not through the generic form, not deleted
		doc.snapshot = "{}"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Hotel Daily", first, ignore_permissions=True)
		# the hotel's state changes after the close: a reissue shows the close, not today
		from kamra.api import add_folio_charge
		add_folio_charge(teams.member_folio(self.m[0]), "Food & Beverage", "UT late coffee", 80, posting_date=self.ci)
		again = hd.read_xlsx(hd.to_xlsx(first))
		self.assertEqual(again["REV.EXTRAS_NET"], before["REV.EXTRAS_NET"])
		self.assertEqual(frappe.db.get_value("Hotel Daily", first, "hash"), h1)
		# a correction is a new revision, approved by someone else; the original stays
		extras = int(before["REV.EXTRAS_NET"][0])
		gross = int(before["REV.GROSS"][0])
		new = self.as_user(PREP, hd.request_correction, first,
		                   {"REV.EXTRAS_NET": extras + 8000, "REV.GROSS": gross + 8000},
		                   "UT: coffee posted after the close", "UT-DEC-7")
		with self.assertRaises(frappe.ValidationError):  # one correction waits at a time
			self.as_user(PREP, hd.request_correction, first, {"REV.EXTRAS_NET": 1}, "UT again", "UT-DEC-8")
		with self.assertRaises(frappe.PermissionError):
			self.as_user(PREP, hd.approve_daily, new)
		self.as_user(APPROVER, hd.approve_daily, new)
		old, cur = frappe.get_doc("Hotel Daily", first), frappe.get_doc("Hotel Daily", new)
		self.assertEqual((old.status, old.superseded_by, old.hash), ("Superseded", new, h1))
		self.assertEqual(hd._values(old)["REV.EXTRAS_NET"], before["REV.EXTRAS_NET"])
		vals = hd._values(cur)
		self.assertEqual((cur.revision, cur.daily_no, vals["ID.REVISION"][0]), (2, old.daily_no, 2))
		self.assertEqual(vals["AP.CORRECTION_FIELDS"][0], "REV.EXTRAS_NET, REV.GROSS")
		self.assertTrue(vals["AP.CORRECTION_REF"][0].startswith("UT-DEC-7"))
		self.assertNotEqual(cur.hash_n, old.hash_n)
		# a correction that does not add up is not approved
		bad = self.as_user(PREP, hd.request_correction, new, {"RM.OCC.DBL": 9}, "UT wrong", "UT-DEC-9")
		with self.assertRaises(frappe.ValidationError):
			self.as_user(APPROVER, hd.approve_daily, bad)
