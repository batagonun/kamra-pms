"""The Egyptian Tax Authority's invoice document (v1.0) and the canonical
serialization its signature is computed over.

Kept free of database access so it can be checked line by line in tests.
"""

import json
from decimal import ROUND_HALF_UP, Decimal

VERSION = "1.0"
# VAT: tax type T1, sub-type V009 (general items at the standard rate)
VAT_TYPE, VAT_SUBTYPE = "T1", "V009"


def money(value, places: str = "0.01") -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def num(value: Decimal):
	"""A JSON number with no float noise (5 decimals at most, as ETA allows)."""
	q = Decimal(str(value)).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP).normalize()
	return int(q) if q == q.to_integral_value() else float(q)


def address(a: dict) -> dict:
	return {
		"branchID": str(a.get("branch_id") or "0"),
		"country": a.get("country") or "EG",
		"governate": a.get("governate") or "",
		"regionCity": a.get("region_city") or "",
		"street": a.get("street") or "",
		"buildingNumber": str(a.get("building_number") or ""),
		"postalCode": str(a.get("postal_code") or ""),
		"floor": "",
		"room": "",
		"landmark": "",
		"additionalInformation": "",
	}


def line(description: str, item_code: str, net, rate, currency: str = "EGP") -> dict:
	"""One invoice line, quantity 1: hotel lines already say the nights or
	covers in their description."""
	net = money(net)
	rate = Decimal(str(rate or 0))
	tax = money(net * rate / 100)
	return {
		"description": description[:500],
		"itemType": "GS1" if item_code.isdigit() else "EGS",
		"itemCode": item_code,
		"unitType": "EA",
		"quantity": 1,
		"internalCode": "",
		"salesTotal": num(net),
		"total": num(net + tax),
		"valueDifference": 0,
		"totalTaxableFees": 0,
		"netTotal": num(net),
		"itemsDiscount": 0,
		"unitValue": {"currencySold": currency, "amountEGP": num(net)},
		"discount": {"rate": 0, "amount": 0},
		"taxableItems": [{"taxType": VAT_TYPE, "amount": num(tax),
		                  "subType": VAT_SUBTYPE, "rate": num(rate)}],
	}


def build(*, issuer: dict, receiver: dict, internal_id: str, issued_utc: str,
          activity_code: str, lines: list[dict], doc_type: str = "I",
          references: list[str] | None = None) -> dict:
	"""The full document, totals worked from its lines."""
	sales = sum((Decimal(str(x["salesTotal"])) for x in lines), Decimal(0))
	tax = sum((Decimal(str(t["amount"])) for x in lines for t in x["taxableItems"]),
	          Decimal(0))
	doc = {
		"issuer": {"address": address(issuer), "type": "B",
		           "id": issuer.get("rin") or "", "name": issuer.get("name") or ""},
		"receiver": {"address": address(receiver.get("address") or {}),
		             "type": receiver.get("type") or "P",
		             "id": receiver.get("id") or "",
		             "name": receiver.get("name") or ""},
		"documentType": doc_type,
		"documentTypeVersion": VERSION,
		"dateTimeIssued": issued_utc,
		"taxpayerActivityCode": activity_code or "",
		"internalID": internal_id,
		"invoiceLines": lines,
		"totalDiscountAmount": 0,
		"totalSalesAmount": num(sales),
		"netAmount": num(sales),
		"taxTotals": [{"taxType": VAT_TYPE, "amount": num(tax)}],
		"totalAmount": num(sales + tax),
		"extraDiscountAmount": 0,
		"totalItemsDiscountAmount": 0,
	}
	if references:
		doc["references"] = list(references)
	return doc


def _scalar(value) -> str:
	if isinstance(value, str):
		text = value
	elif isinstance(value, bool):
		text = "true" if value else "false"
	elif value is None:
		text = ""
	else:
		# a number reads exactly as it is written in the JSON sent
		text = json.dumps(value)
	return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def serialize(value, _key: str | None = None) -> str:
	"""ETA canonical form: every key upper-cased and quoted before its value,
	every value quoted, an array's key repeated before each element. The
	signatures are left out - they sign this text."""
	if not isinstance(value, (dict, list)):
		return _scalar(value)
	out = []
	for key, item in value.items():
		if key == "signatures":
			continue
		name = '"' + key.upper() + '"'
		if isinstance(item, list):
			out.append(name)
			for element in item:
				out.append(name + serialize(element))
		else:
			out.append(name + serialize(item))
	return "".join(out)
