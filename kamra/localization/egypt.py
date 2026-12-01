"""Egypt localization pack.

Hotel stays and hotel food & beverage are standard-rated VAT supplies
(VAT Law 67 of 2016, 14%). The customary hotel service charge (12%) is
not VAT: it is posted as its own line and VAT is charged on it too, so
the bill reads room + service charge + VAT on both.

  - the VAT rate comes from the Room Type's tax percent (default 14)
  - the service charge on rooms is the property's room levy (label
    "Service charge", taxable); its percent is the operator's to set
  - the same service charge is added to food & beverage and minibar
    charges posted to a guest bill (FNB_SERVICE_CHARGE); POS outlets
    keep their own service charge setting
  - the bill is titled "Tax Invoice" and quotes the Tax Registration
    Number; with an Arabic desk the total is spelled in Arabic

Rates are configurable per property. Confirm them with the hotel's tax
adviser before going live. Issued and cancelled bills are handed to the
Egyptian Tax Authority's e-invoicing system (kamra.eta) once ETA Settings
is enabled for the property; restaurant e-receipts are not covered.
"""

from decimal import Decimal

import frappe
from frappe import _

DEFAULT_VAT = Decimal("14")

INVOICE_TITLE = "Tax Invoice"
DEFAULT_CURRENCY = "EGP"
# foreign money guests bring most; Settings, Finance, Exchange rates can change it
FX_CURRENCIES = ["USD", "EUR", "GBP", "SAR", "AED", "KWD", "RUB", "CNY"]
DEFAULT_TIMEZONE = "Africa/Cairo"
# a percent of the room rate, VAT charged on it; the percent is set per property
ROOM_LEVY_LABEL = "Service charge"
# the room levy percent also applies to F&B and minibar lines on a guest bill
FNB_SERVICE_CHARGE = True
DEFAULT_NATIONALITY = "Egyptian"
# a passport or ID card MRZ names the country by this code
HOME_COUNTRY_ISO3 = "EGY"
# named in the guest privacy notice (Personal Data Protection Law 151 of 2020)
PRIVACY_AUTHORITY = "the Personal Data Protection Center (PDPC)"
ID_TYPES = ["National ID", "Passport", "Driving License", "Military ID", "Other"]
ID_TYPE_HINTS = {"National ID": "14-digit Egyptian national number"}
PAYMENT_MODES = ["Cash", "Card", "Bank Transfer"]
# notes and coins the till counts at close, largest first
CASH_DENOMINATIONS = (200, 100, 50, 20, 10, 5, 1, 0.5, 0.25)
# Egypt's tax year is the calendar year
FINANCIAL_YEAR_START = (1, 1)


def calculate_room_tax(property, room_type_doc, nightly_rate) -> Decimal:
	"""Flat VAT - unset means the standard 14%."""
	v = room_type_doc.get("tax_percent") if room_type_doc else None
	return Decimal(str(v)) if v else DEFAULT_VAT


def fnb_tax_rate(property) -> float:
	"""Hotel restaurants are the same standard-rated VAT supply."""
	rates = frappe.get_all(
		"Room Type", filters={"property": property, "disabled": 0},
		pluck="tax_percent", limit=5)
	first = next((r for r in rates if r), None)
	return float(first) if first else float(DEFAULT_VAT)


def tax_rate_options(property) -> list:
	# 0 for exempt or zero-rated lines, 14 the standard rate
	return [0, 14]


def invoice_context(prop_doc) -> dict:
	return {
		"tax_label": _("VAT"),
		"tax_id_label": _("Tax Registration No."),
		"service_code": None,
		"sac": None,
		"place_of_supply": prop_doc.get("city") or prop_doc.get("state"),
		"split": [("vat", Decimal("1"))],
		"footer": _("Tax Invoice - the service charge is shown as its own "
		            "line and VAT is charged on it. "
		            "This is a computer-generated invoice."),
	}


def amount_in_words(prop_doc, amount) -> str:
	"""Arabic words on an Arabic desk, English otherwise."""
	currency = prop_doc.get("currency") or DEFAULT_CURRENCY
	lang = (getattr(frappe.local, "lang", None) or "").lower()
	if lang.startswith("ar"):
		from kamra.localization.words_ar import amount_in_words as spell_ar
		return spell_ar(amount, currency)
	from kamra.localization.words import amount_in_words as spell
	return spell(amount, currency, indian=False)


def locale(prop_doc) -> dict:
	return {
		# Latin code with a trailing space: "EGP 1,500". The Currency master's
		# own symbol for EGP reads "£ or ج.م", which is not a symbol.
		"currency_symbol": "EGP ",
		"locale": "en-EG",
		"currency": prop_doc.get("currency") or "EGP",
		"tax_label": _("VAT"),
		"tax_id_label": _("Tax Registration No."),
		"tax_rates": tax_rate_options(prop_doc.name),
	}


# ── ETA e-invoicing (kamra.eta) ──────────────────────────────────────────
# No on_pos_bill_paid / on_pos_refund here: POS e-receipts are a separate
# ETA system, and pos_outlet checks for the hook by name.

def on_invoice_issued(folio_name: str):
	from kamra import eta
	return eta.issue_for_folio(folio_name)


def on_invoice_cancelled(folio_name: str, invoice_number: str, reason: str):
	from kamra import eta
	return eta.credit_note_for_folio(folio_name, invoice_number, reason)


def invoice_print_block(source_doctype: str, source_name: str,
                        number: str | None = None):
	from kamra import eta
	return eta.print_block(source_doctype, source_name, number)
