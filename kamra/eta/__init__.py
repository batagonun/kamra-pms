"""Egyptian Tax Authority (ETA) e-invoicing for Egyptian properties.

Each settled guest bill becomes an ETA invoice document; a cancelled bill
is answered with a credit note that references it. A document is built
and stored first (ETA Document, status Pending), then signed and sent in
the background, and its status is read back until the Tax Authority calls
it Valid or Invalid. Nothing here can stop the desk from closing a bill:
a failure is recorded on the document and retried.

The core never imports this module directly: the Egypt localization pack
calls it from its invoice hooks. Off until ETA Settings is enabled, and it
talks to the Tax Authority's preprod system unless set to Production.

Out of scope: the ETA e-receipt system for restaurant (POS) receipts.
"""

import base64
import io
import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import now_datetime

from kamra.eta import client, document, signer
from kamra.eta.client import ETAError

SETTINGS = "ETA Settings"
RECORD = "ETA Document"
MAX_ATTEMPTS = 5
# lines that only adjust what was charged: they reduce a positive line at the
# same rate, an ETA invoice line can not be negative
REDUCING_TYPES = ("Discount", "Allowance")
LABELS_AR = {
	"Room": "إقامة", "Room Levy": "رسوم خدمة الإقامة", "Meal Plan": "وجبات الإقامة",
	"Food & Beverage": "مأكولات ومشروبات", "Minibar": "ميني بار", "Laundry": "مغسلة",
	"Spa": "سبا", "Taxi": "انتقالات", "Early Check-in": "وصول مبكر",
	"Late Checkout": "مغادرة متأخرة", "Extra Guests": "أفراد إضافيون", "Misc": "متنوعات",
}


# ── settings ─────────────────────────────────────────────────────────────

def settings_for(property: str):
	"""The property's ETA settings, created disabled from the property
	record the first time they are needed."""
	name = frappe.db.get_value(SETTINGS, {"property": property})
	if name:
		return frappe.get_doc(SETTINGS, name)
	p = frappe.get_cached_doc("Property", property)
	doc = frappe.get_doc({
		"doctype": SETTINGS, "property": property, "enabled": 0,
		"environment": "Preprod",
		"issuer_name": p.get("legal_name") or p.property_name,
		"rin": p.get("gstin"), "region_city": p.get("city"),
		"governate": p.get("state"), "street": p.get("address_line"),
		"postal_code": p.get("pincode"),
	})
	doc.insert(ignore_permissions=True)
	return doc


def item_codes(s) -> dict:
	try:
		codes = json.loads(s.item_codes or "{}")
	except ValueError:
		codes = {}
	return {str(k): str(v).strip() for k, v in codes.items() if str(v).strip()}


def readiness(s) -> list[str]:
	"""What is still missing before invoices can be sent - shown in Settings."""
	missing = []
	rin = (s.rin or "").strip()
	if not (rin.isdigit() and len(rin) == 9):
		missing.append(_("Tax registration number (9 digits)"))
	for field, label in (("issuer_name", _("Registered name")),
	                     ("activity_code", _("Activity code")),
	                     ("governate", _("Governorate")),
	                     ("region_city", _("Region / city")),
	                     ("street", _("Street")),
	                     ("building_number", _("Building number")),
	                     ("client_id", _("Client ID"))):
		if not (s.get(field) or "").strip():
			missing.append(label)
	if not s.get_password("client_secret", raise_exception=False):
		missing.append(_("Client secret"))
	if s.signer_mode != signer.UNSIGNED and not (s.signer_url or "").strip():
		missing.append(_("Signing service URL"))
	if s.signer_mode == signer.UNSIGNED and s.environment == "Production":
		missing.append(_("A signing service (production invoices must be signed)"))
	if not (item_codes(s) or (s.default_item_code or "").strip()):
		missing.append(_("Item codes"))
	return missing


def _issuer(s) -> dict:
	return {"rin": (s.rin or "").strip(), "name": s.issuer_name,
	        "branch_id": s.branch_id, "governate": s.governate,
	        "region_city": s.region_city, "street": s.street,
	        "building_number": s.building_number, "postal_code": s.postal_code}


# ── lines and buyer from a folio ─────────────────────────────────────────

def folio_lines(folio, s) -> list[dict]:
	"""The bill as ETA lines: one per charge type and VAT rate, voided lines
	and their reversals left out, discounts and allowances taken off the
	lines they reduce."""
	from kamra.folio import voided_rows
	voided = voided_rows(folio)
	gone = set(voided) | set(voided.values())
	positive = defaultdict(Decimal)
	reducing = defaultdict(Decimal)
	for c in folio.charges:
		if c.name in gone:
			continue
		amount = Decimal(str(c.amount or 0))
		rate = Decimal(str(c.gst_rate or 0))
		if c.charge_type in REDUCING_TYPES or amount < 0:
			reducing[rate] += amount
		elif amount:
			positive[(c.charge_type, rate)] += amount
	for rate, cut in reducing.items():
		for key in sorted((k for k in positive if k[1] == rate),
		                  key=lambda k: -positive[k]):
			take = min(positive[key], -cut)
			positive[key] -= take
			cut += take
			if not cut:
				break
		if cut:
			raise ETAError(f"Reductions at {rate:g}% exceed the charges they "
			               "reduce - issue a credit note instead.")
	codes = item_codes(s)
	lines = []
	for (charge_type, rate), net in positive.items():
		if not net:
			continue
		code = codes.get(charge_type) or (s.default_item_code or "").strip()
		if not code:
			raise ETAError(f"No ETA item code for '{charge_type}'.")
		label = LABELS_AR.get(charge_type)
		description = f"{label} - {charge_type}" if label else charge_type
		lines.append(document.line(description, code, net, rate))
	if not lines:
		raise ETAError("Nothing to invoice on this bill.")
	return lines


def folio_receiver(folio) -> dict:
	"""A company with a tax number is a business buyer (type B); a guest is a
	person (P) or, by nationality, a foreigner (F)."""
	res = frappe.db.get_value(
		"Reservation", folio.reservation, ["guest", "guest_name", "company"],
		as_dict=True) or {}
	company = res.get("company")
	if folio.folio_type == "Group" and folio.get("group_booking"):
		company = frappe.db.get_value("Group Booking", folio.group_booking,
		                              "company") or company
	if company:
		c = frappe.db.get_value("Corporate Account", company,
		                        ["company_name", "gstin"], as_dict=True) or {}
		if (c.get("gstin") or "").strip():
			return {"type": "B", "id": c.gstin.strip(), "name": c.company_name}
	guest = frappe.db.get_value(
		"Guest", res.get("guest"), ["full_name", "nationality", "id_type", "id_number"],
		as_dict=True) if res.get("guest") else None
	guest = guest or {}
	foreign = (guest.get("nationality") or "Egyptian").strip().casefold() not in (
		"egyptian", "egypt", "مصري", "مصر")
	return {"type": "F" if foreign else "P",
	        "id": (guest.get("id_number") or "").strip(),
	        "name": guest.get("full_name") or res.get("guest_name") or folio.get("guest_name") or ""}


# ── creating, signing, sending ───────────────────────────────────────────

def _utc_now() -> str:
	return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def create(property: str, internal_id: str, lines: list[dict], receiver: dict, *,
           source_doctype: str, source_name: str, doc_type: str = "Invoice",
           references: list[str] | None = None):
	"""Store one document (Pending) and queue it for sending. Idempotent per
	(property, number, type): closing a bill twice sends it once."""
	existing = frappe.db.get_value(RECORD, {
		"property": property, "internal_id": internal_id, "document_type": doc_type})
	if existing:
		return frappe.get_doc(RECORD, existing)
	s = settings_for(property)
	if not s.enabled:
		return None
	doc = document.build(
		issuer=_issuer(s), receiver=receiver, internal_id=internal_id,
		issued_utc=_utc_now(), activity_code=s.activity_code, lines=lines,
		doc_type="C" if doc_type == "Credit Note" else "I", references=references)
	error = _buyer_id_error(s, receiver, doc)
	rec = frappe.get_doc({
		"doctype": RECORD, "property": property, "document_type": doc_type,
		"internal_id": internal_id, "references": ",".join(references or []),
		"source_doctype": source_doctype, "source_name": source_name,
		"issued_on": now_datetime(), "environment": s.environment,
		"status": "Failed" if error else "Pending", "error": error,
		"currency": "EGP", "net_amount": float(doc["netAmount"]),
		"tax_total": float(doc["taxTotals"][0]["amount"]),
		"total_amount": float(doc["totalAmount"]),
		"document": json.dumps(doc, ensure_ascii=False, indent=1),
	}).insert(ignore_permissions=True)
	if not error:
		frappe.enqueue("kamra.eta.submit_record", name=rec.name, queue="short",
		               enqueue_after_commit=True)
	return rec


def _buyer_id_error(s, receiver: dict, doc: dict) -> str | None:
	"""A person buying for the threshold or more must be identified."""
	threshold = Decimal(str(s.b2c_id_threshold or 0))
	if receiver.get("type") in ("P", "F") and threshold and not receiver.get("id") \
			and Decimal(str(doc["totalAmount"])) >= threshold:
		return f"The buyer's ID number is required for an invoice of {threshold:,.0f} or more."
	return None


def _fail(rec, error: str, response=None):
	rec.db_set({"status": "Failed", "error": str(error)[:1000],
	            "eta_response": json.dumps(response, ensure_ascii=False) if response else rec.eta_response},
	           update_modified=False)


def submit_record(name: str):
	"""Sign and send one stored document; record what the Tax Authority says."""
	rec = frappe.get_doc(RECORD, name)
	if rec.status not in ("Pending", "Failed"):
		return rec
	s = settings_for(rec.property)
	rec.db_set("attempts", int(rec.attempts or 0) + 1, update_modified=False)
	doc = json.loads(rec.document)
	doc.pop("signatures", None)
	try:
		signature = signer.sign(s, document.serialize(doc))
		if signature:
			doc["signatures"] = [{"signatureType": "I", "value": signature}]
		status, body = client.submit(s, [doc])
	except (ETAError, OSError) as e:
		_fail(rec, e)
		return rec
	accepted = next((d for d in body.get("acceptedDocuments") or []
	                 if d.get("internalId") == rec.internal_id), None)
	rejected = next((d for d in body.get("rejectedDocuments") or []
	                 if d.get("internalId") == rec.internal_id), None)
	if accepted:
		rec.db_set({
			"status": "Submitted", "uuid": accepted.get("uuid"),
			"long_id": accepted.get("longId"), "submission_id": body.get("submissionId"),
			"public_url": client.public_url(s, accepted.get("uuid"), accepted.get("longId")),
			"error": None, "eta_response": json.dumps(body, ensure_ascii=False),
		}, update_modified=False)
	elif rejected:
		rec.db_set({"status": "Rejected", "error": _error_text(rejected.get("error")),
		            "eta_response": json.dumps(body, ensure_ascii=False)}, update_modified=False)
	else:
		_fail(rec, f"Unexpected ETA answer ({status})", body)
	return rec


def _error_text(err) -> str:
	if not err:
		return "Rejected"
	parts = [err.get("message") or err.get("code") or ""]
	for d in err.get("details") or []:
		parts.append(f"{d.get('target') or d.get('propertyPath') or ''}: {d.get('message') or ''}")
	return "; ".join(p for p in parts if p)[:1000]


def refresh_status(name: str):
	"""Read one sent document's status back from the Tax Authority."""
	rec = frappe.get_doc(RECORD, name)
	if not rec.uuid:
		return rec
	s = settings_for(rec.property)
	try:
		_code, body = client.document_status(s, rec.uuid)
	except (ETAError, OSError) as e:
		rec.db_set("error", str(e)[:1000], update_modified=False)
		return rec
	status = (body.get("status") or "").capitalize()
	if status in ("Valid", "Invalid", "Cancelled", "Rejected", "Submitted"):
		update = {"status": status, "eta_response": json.dumps(body, ensure_ascii=False)}
		if status == "Invalid":
			update["error"] = _validation_errors(body)
		rec.db_set(update, update_modified=False)
	return rec


def _validation_errors(body: dict) -> str:
	out = []
	for step in (body.get("validationResults") or {}).get("validationSteps") or []:
		if (step.get("status") or "").lower() == "invalid":
			err = step.get("error") or {}
			out.append(f"{step.get('name')}: {err.get('error') or err.get('errorAr') or ''}")
	return "; ".join(out)[:1000] or "Invalid"


def poll_pending():
	"""Scheduler: read back what is waiting on the Tax Authority and retry
	what failed to send."""
	for name in frappe.get_all(RECORD, filters={"status": "Submitted"}, pluck="name", limit=200):
		refresh_status(name)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job: keeps each document's ETA answer even if a later one fails; reviewed as intentional
	cutoff = now_datetime() - timedelta(minutes=5)
	for name in frappe.get_all(RECORD, filters={
			"status": ["in", ["Pending", "Failed"]], "attempts": ["<", MAX_ATTEMPTS],
			"modified": ["<", cutoff], "uuid": ["is", "not set"]}, pluck="name", limit=50):
		rec = frappe.get_doc(RECORD, name)
		if rec.status == "Failed" and (rec.error or "").startswith("The buyer's ID"):
			continue  # waits for the desk to add the ID, not for a retry
		submit_record(name)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job: keeps each document's ETA answer even if a later one fails; reviewed as intentional


def cancel_document(name: str, reason: str):
	"""Ask the Tax Authority to cancel a valid document (allowed for a few
	days after it is issued); later, a credit note is the way back."""
	rec = frappe.get_doc(RECORD, name)
	if not rec.uuid or rec.status not in ("Valid", "Submitted"):
		frappe.throw(_("Only a document the Tax Authority accepted can be cancelled."))
	if not (reason or "").strip():
		frappe.throw(_("A cancellation needs a reason."))
	s = settings_for(rec.property)
	code, body = client.cancel(s, rec.uuid, reason.strip())
	if code in (200, 202, 204):
		rec.db_set({"status": "Cancelled", "error": None,
		            "eta_response": json.dumps(body, ensure_ascii=False)}, update_modified=False)
	else:
		rec.db_set("error", _error_text(body.get("error") if isinstance(body, dict) else None),
		           update_modified=False)
	return rec


def resend(name: str):
	"""Rebuild a failed or rejected document from its bill (the desk may
	have added the buyer's ID or an item code since) and send it now. A
	rejected document was never registered, so its number can go again."""
	rec = frappe.get_doc(RECORD, name)
	if rec.status not in ("Failed", "Rejected") or rec.uuid:
		return rec
	s = settings_for(rec.property)
	if rec.source_doctype == "Folio":
		folio = frappe.get_doc("Folio", rec.source_name)
		try:
			lines = folio_lines(folio, s)
		except ETAError as e:
			_fail(rec, e)
			return rec
		receiver = folio_receiver(folio)
		refs = [r for r in (rec.references or "").split(",") if r]
		doc = document.build(
			issuer=_issuer(s), receiver=receiver, internal_id=rec.internal_id,
			issued_utc=_utc_now(), activity_code=s.activity_code, lines=lines,
			doc_type="C" if rec.document_type == "Credit Note" else "I",
			references=refs or None)
		error = _buyer_id_error(s, receiver, doc)
		if error:
			_fail(rec, error)
			return rec
		rec.db_set({"document": json.dumps(doc, ensure_ascii=False, indent=1),
		            "net_amount": float(doc["netAmount"]),
		            "tax_total": float(doc["taxTotals"][0]["amount"]),
		            "total_amount": float(doc["totalAmount"])}, update_modified=False)
	rec.db_set({"status": "Pending", "error": None, "attempts": 0}, update_modified=False)
	return submit_record(name)


# ── hooks the Egypt pack calls ───────────────────────────────────────────

def issue_for_folio(folio_name: str):
	folio = frappe.get_doc("Folio", folio_name)
	if not folio.invoice_number:
		return None
	s = settings_for(folio.property)
	if not s.enabled:
		return None
	try:
		lines = folio_lines(folio, s)
	except ETAError as e:
		return _store_unbuildable(folio, s, folio.invoice_number, "Invoice", str(e))
	return create(folio.property, folio.invoice_number, lines, folio_receiver(folio),
	              source_doctype="Folio", source_name=folio.name)


def credit_note_for_folio(folio_name: str, invoice_number: str, reason: str):
	"""A cancelled bill is reversed by a credit note for the same lines,
	referencing the original's UUID."""
	folio = frappe.get_doc("Folio", folio_name)
	original = frappe.db.get_value(RECORD, {
		"property": folio.property, "internal_id": invoice_number,
		"document_type": "Invoice"}, ["name", "uuid", "status", "property"], as_dict=True)
	if not original:
		return None  # issued before ETA was on - nothing to reverse
	if not original.uuid:
		# never reached the Tax Authority: stop it here, there is nothing to credit
		frappe.db.set_value(RECORD, original.name, {
			"status": "Cancelled", "error": f"Bill cancelled before sending: {reason}"[:1000]},
			update_modified=False)
		return None
	if original.status in ("Rejected", "Invalid", "Cancelled"):
		return None
	s = settings_for(original.property)
	try:
		lines = folio_lines(folio, s)
	except ETAError as e:
		return _store_unbuildable(folio, s, f"CN-{invoice_number}", "Credit Note", str(e))
	return create(original.property, f"CN-{invoice_number}", lines, folio_receiver(folio),
	              source_doctype="Folio", source_name=folio.name, doc_type="Credit Note",
	              references=[original.uuid])


def _store_unbuildable(folio, s, number, doc_type, error):
	"""A bill that can not become an ETA document yet (no item code, say)
	still gets a record, so Finance sees it and it is not forgotten."""
	if frappe.db.exists(RECORD, {"property": folio.property, "internal_id": number,
	                             "document_type": doc_type}):
		return None
	return frappe.get_doc({
		"doctype": RECORD, "property": folio.property, "document_type": doc_type,
		"internal_id": number, "source_doctype": "Folio", "source_name": folio.name,
		"issued_on": now_datetime(), "environment": s.environment,
		"status": "Failed", "error": error, "attempts": MAX_ATTEMPTS,
		"currency": "EGP",
	}).insert(ignore_permissions=True)


# ── what the printed bill shows ──────────────────────────────────────────

def qr_svg_data_uri(payload: str) -> str:
	import pyqrcode
	buf = io.BytesIO()
	pyqrcode.create(payload, error="M", encoding="utf-8").svg(
		buf, scale=3, quiet_zone=2, xmldecl=False, svgns=True)
	return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def print_block(source_doctype: str, source_name: str, number: str | None = None):
	"""The ETA UUID and the QR of the document's public link, once the Tax
	Authority has accepted it."""
	filters = {"source_doctype": source_doctype, "source_name": source_name,
	           "document_type": "Invoice"}
	if number:
		filters["internal_id"] = number
	rec = frappe.db.get_value(RECORD, filters,
	                          ["uuid", "status", "public_url", "document_type"],
	                          as_dict=True, order_by="creation desc")
	if not rec or not rec.uuid or rec.status in ("Rejected", "Invalid", "Cancelled"):
		return None
	return {
		"authority": "ETA", "title": "Tax Invoice", "title_ar": "فاتورة ضريبية",
		"uuid": rec.uuid, "status": rec.status, "public_url": rec.public_url,
		"qr_image": qr_svg_data_uri(rec.public_url) if rec.public_url else None,
	}
