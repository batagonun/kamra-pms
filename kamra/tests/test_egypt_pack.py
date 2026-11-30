"""Egypt defaults, Arabic amount in words and the F&B service charge; no
database writes."""

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import frappe

from kamra import hooks, localization
from kamra.localization import egypt, words_ar


class TestEgyptPack(unittest.TestCase):
	def test_hooks_map_egypt_to_its_pack(self):
		self.assertEqual(hooks.kamra_localization["Egypt"], "kamra.localization.egypt")

	def test_regional_defaults(self):
		self.assertEqual(egypt.DEFAULT_CURRENCY, "EGP")
		self.assertEqual(egypt.DEFAULT_VAT, Decimal("14"))
		self.assertEqual(ZoneInfo(egypt.DEFAULT_TIMEZONE).key, "Africa/Cairo")
		self.assertEqual(egypt.DEFAULT_NATIONALITY, "Egyptian")
		self.assertEqual(egypt.HOME_COUNTRY_ISO3, "EGY")
		self.assertNotIn("EGP", egypt.FX_CURRENCIES)
		self.assertIn("PDPC", egypt.PRIVACY_AUTHORITY)
		self.assertEqual(egypt.ROOM_LEVY_LABEL, "Service charge")
		self.assertTrue(egypt.FNB_SERVICE_CHARGE)
		self.assertEqual(localization.id_types(egypt)[0], "National ID")
		self.assertEqual(localization.payment_modes(egypt), ["Cash", "Card", "Bank Transfer"])
		self.assertEqual(localization.cash_denominations(egypt),
		                 [200, 100, 50, 20, 10, 5, 1, 0.5, 0.25])
		self.assertEqual(localization.invoice_title(egypt), "Tax Invoice")

	def test_room_vat_is_fourteen_unless_the_room_type_says_otherwise(self):
		for doc in (None, {}, {"tax_percent": None}, {"tax_percent": 0}):
			with self.subTest(doc=doc):
				self.assertEqual(egypt.calculate_room_tax("P", doc, 2000), Decimal("14"))
		self.assertEqual(egypt.calculate_room_tax("P", {"tax_percent": 5}, 2000), Decimal("5"))

	def test_fourteen_percent_is_an_allowed_manual_rate(self):
		self.assertEqual(egypt.tax_rate_options("P"), [0, 14])
		from kamra.api import _check_charge_amount_and_tax
		with patch("kamra.localization.pack_for", return_value=egypt):
			_check_charge_amount_and_tax("P", 100, 14)
			with self.assertRaisesRegex(frappe.ValidationError, "15% is not allowed"):
				_check_charge_amount_and_tax("P", 100, 15)

	def test_fnb_rate_falls_back_to_fourteen(self):
		with patch("kamra.localization.egypt.frappe.get_all", return_value=[None, 0]):
			self.assertEqual(egypt.fnb_tax_rate("P"), 14.0)

	def test_invoice_and_locale(self):
		prop = frappe._dict(name="P", currency="EGP", city="Cairo")
		ctx = egypt.invoice_context(prop)
		self.assertIsNone(ctx["service_code"])
		self.assertEqual(ctx["split"], [("vat", Decimal("1"))])
		self.assertEqual(ctx["place_of_supply"], "Cairo")
		loc = egypt.locale(prop)
		# the Currency master's EGP symbol reads "£ or ج.م"
		self.assertEqual(loc["currency_symbol"], "EGP ")
		self.assertEqual(loc["tax_rates"], [0, 14])

	def test_amount_in_words_follows_the_desk_language(self):
		prop = frappe._dict(name="P", currency="EGP")
		with patch.object(frappe.local, "lang", "ar", create=True):
			self.assertEqual(
				localization.amount_in_words(egypt, prop, Decimal("5054.76")),
				"فقط خمسة آلاف وأربعة وخمسون جنيهًا مصريًا وستة وسبعون قرشًا لا غير")
		with patch.object(frappe.local, "lang", "en", create=True):
			self.assertEqual(localization.amount_in_words(egypt, prop, 1500),
			                 "Egyptian Pounds One Thousand Five Hundred Only")


class TestArabicWords(unittest.TestCase):
	def test_numbers(self):
		cases = {
			0: "صفر", 7: "سبعة", 11: "أحد عشر", 12: "اثنا عشر", 21: "واحد وعشرون",
			100: "مائة", 205: "مائتان وخمسة", 1000: "ألف", 2000: "ألفان",
			3000: "ثلاثة آلاف", 11000: "أحد عشر ألف",
			1_250_000: "مليون ومائتان وخمسون ألف",
		}
		for n, words in cases.items():
			with self.subTest(n=n):
				self.assertEqual(words_ar.number_in_words(n), words)

	def test_the_counted_noun_takes_its_form(self):
		cases = {
			1: "فقط جنيه مصري واحد لا غير",
			2: "فقط جنيهان مصريان لا غير",
			5: "فقط خمسة جنيهات مصرية لا غير",
			15: "فقط خمسة عشر جنيهًا مصريًا لا غير",
			300: "فقط ثلاثمائة جنيه مصري لا غير",
			Decimal("0.50"): "فقط خمسون قرشًا لا غير",
			Decimal("12.01"): "فقط اثنا عشر جنيهًا مصريًا وقرش واحد لا غير",
			0: "فقط صفر جنيه مصري لا غير",
		}
		for amount, words in cases.items():
			with self.subTest(amount=amount):
				self.assertEqual(words_ar.amount_in_words(amount, "EGP"), words)

	def test_rounds_to_whole_piastres(self):
		self.assertEqual(words_ar.amount_in_words(Decimal("9.999"), "EGP"),
		                 "فقط عشرة جنيهات مصرية لا غير")


class _Doc(SimpleNamespace):
	def append(self, field, row):
		row = SimpleNamespace(name=f"row{len(self.charges) + 1}", **row)
		row.as_dict = lambda r=row: vars(r)
		self.charges.append(row)

	def save(self):
		self.saved += 1


def _charge(**kw):
	base = dict(name="row1", charge_type="Food & Beverage", amount=1000.0,
	            gst_rate=14.0, posting_date="2026-12-01", transaction_code="2000",
	            reservation="RES-1", description="Dinner", is_alcohol=0)
	return SimpleNamespace(**{**base, **kw})


class TestFnbServiceCharge(unittest.TestCase):
	def _sc(self, property_doc, pack=egypt, charge_type="Food & Beverage"):
		with patch("kamra.localization.pack_for", return_value=pack), \
		     patch("kamra.localization.frappe.get_cached_doc", return_value=property_doc):
			return localization.fnb_service_charge("P", charge_type)

	def test_only_egypt_food_and_minibar_with_a_percent(self):
		prop = frappe._dict(room_levy_percent=12, room_levy_label="Service charge")
		self.assertEqual(self._sc(prop), ("Service charge", 12.0))
		self.assertEqual(self._sc(prop, charge_type="Minibar"), ("Service charge", 12.0))
		self.assertIsNone(self._sc(prop, charge_type="Laundry"))
		self.assertIsNone(self._sc(frappe._dict(room_levy_percent=0)))
		from kamra.localization import uae
		self.assertIsNone(self._sc(prop, pack=uae))

	def test_service_line_follows_the_charge_and_is_taxed_alike(self):
		from kamra import api
		charge = _charge()
		doc = _Doc(property="P", charges=[charge], saved=0)
		with patch("kamra.localization.fnb_service_charge", return_value=("Service charge", 12.0)), \
		     patch("kamra.folio._recalculate"), \
		     patch("kamra.ledger.record_charge_ledger") as ledger:
			api._post_fnb_service_charge(doc, charge)
		self.assertEqual(len(doc.charges), 2)
		line = doc.charges[1]
		self.assertEqual(line.amount, 120.0)
		self.assertEqual(line.gst_rate, 14.0)
		self.assertEqual(line.charge_type, "Food & Beverage")
		self.assertEqual(line.idempotency_key, "svc:row1")
		self.assertTrue(line.description.startswith("Service charge 12% - Dinner"))
		self.assertEqual(doc.saved, 1)
		ledger.assert_called_once()

	def test_no_line_without_a_service_charge(self):
		from kamra import api
		charge = _charge(charge_type="Laundry")
		doc = _Doc(property="P", charges=[charge], saved=0)
		with patch("kamra.localization.fnb_service_charge", return_value=None):
			api._post_fnb_service_charge(doc, charge)
		self.assertEqual(len(doc.charges), 1)
		self.assertEqual(doc.saved, 0)
