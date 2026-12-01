"""ETA (Egyptian e-invoicing): the document and its canonical text, bills
turned into lines and buyers, and the send / read-back / cancel flow
against a mocked Tax Authority. Nothing leaves the machine."""

import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from kamra import eta, hooks
from kamra.eta import client, document, signer
from kamra.eta.client import ETAError
from kamra.localization import egypt

ISSUER = {"rin": "100200300", "name": "فندق النخيل التجريبي", "branch_id": "0",
          "governate": "Cairo", "region_city": "Nasr City", "street": "Abbas El Akkad",
          "building_number": "12", "postal_code": "11371"}


def _settings(**kw):
	base = dict(name="ETA-P", property="P", enabled=1, environment="Preprod",
	            rin="100200300", issuer_name="فندق النخيل التجريبي", activity_code="5510",
	            branch_id="0", governate="Cairo", region_city="Nasr City",
	            street="Abbas El Akkad", building_number="12", postal_code="11371",
	            client_id="test-client", signer_mode=signer.UNSIGNED, signer_url=None,
	            item_codes=json.dumps({"Room": "EG-100200300-ROOM",
	                                   "Food & Beverage": "EG-100200300-FNB"}),
	            default_item_code="EG-100200300-MISC", b2c_id_threshold=50000)
	base.update(kw)
	s = frappe._dict(base)
	s.get = lambda k, d=None: base.get(k, d)
	s.get_password = lambda field, raise_exception=True: {
		"client_secret": "test-secret", "signer_token": "sig-key"}.get(field)
	return s


def _charge(name, charge_type, amount, rate=14, reversal_of=None):
	return frappe._dict(name=name, charge_type=charge_type, amount=amount,
	                    gst_rate=rate, reversal_of=reversal_of)


def _folio(*charges, **kw):
	f = frappe._dict(name="F-1", property="P", invoice_number="INV-1",
	                 reservation="R-1", folio_type="Guest", charges=list(charges))
	f.update(kw)
	return f


class TestDocument(unittest.TestCase):
	def test_line_math_and_item_type(self):
		ln = document.line("إقامة - Room", "EG-100200300-ROOM", Decimal("3000"), 14)
		self.assertEqual(ln["itemType"], "EGS")
		self.assertEqual(ln["salesTotal"], 3000)
		self.assertEqual(ln["taxableItems"][0],
		                 {"taxType": "T1", "amount": 420, "subType": "V009", "rate": 14})
		self.assertEqual(ln["total"], 3420)
		self.assertEqual(document.line("x", "6281000000017", 10, 14)["itemType"], "GS1")
		# half a piastre rounds up, never float noise
		self.assertEqual(document.line("x", "C", Decimal("100.05"), 14)["taxableItems"][0]["amount"], 14.01)

	def test_totals_come_from_the_lines(self):
		doc = document.build(
			issuer=ISSUER, receiver={"type": "P", "name": "Guest"}, internal_id="INV-1",
			issued_utc="2026-12-01T10:00:00Z", activity_code="5510",
			lines=[document.line("a", "A", 3000, 14), document.line("b", "B", 360, 14),
			       document.line("c", "C", 100, 0)])
		self.assertEqual(doc["totalSalesAmount"], 3460)
		self.assertEqual(doc["taxTotals"], [{"taxType": "T1", "amount": 470.4}])
		self.assertEqual(doc["totalAmount"], 3930.4)
		self.assertEqual(doc["documentType"], "I")
		self.assertEqual(doc["issuer"]["address"]["country"], "EG")
		self.assertNotIn("references", doc)
		cn = document.build(issuer=ISSUER, receiver={}, internal_id="CN-INV-1",
		                    issued_utc="2026-12-01T10:00:00Z", activity_code="5510",
		                    lines=[document.line("a", "A", 1, 14)], doc_type="C",
		                    references=["UUID-1"])
		self.assertEqual((cn["documentType"], cn["references"]), ("C", ["UUID-1"]))

	def test_canonical_text(self):
		value = {"issuer": {"type": "B", "id": "100200300"},
		         "invoiceLines": [{"quantity": 1, "description": 'a "b"'},
		                          {"quantity": 2.5, "description": "c"}],
		         "signatures": [{"value": "ignored"}]}
		self.assertEqual(
			document.serialize(value),
			'"ISSUER""TYPE""B""ID""100200300"'
			'"INVOICELINES"'
			'"INVOICELINES""QUANTITY""1""DESCRIPTION""a \\"b\\""'
			'"INVOICELINES""QUANTITY""2.5""DESCRIPTION""c"')


class TestFolioLines(unittest.TestCase):
	def _lines(self, folio, s=None):
		return eta.folio_lines(folio, s or _settings())

	def test_groups_by_type_and_rate_and_drops_voided_pairs(self):
		folio = _folio(_charge("c1", "Room", 1500), _charge("c2", "Room", 1500),
		               _charge("c3", "Food & Beverage", 1000),
		               _charge("c4", "Food & Beverage", 120),
		               _charge("c5", "Minibar", 200),
		               _charge("c6", "Minibar", -200, reversal_of="c5"))
		lines = self._lines(folio)
		self.assertEqual([(x["itemCode"], x["salesTotal"]) for x in lines],
		                 [("EG-100200300-ROOM", 3000), ("EG-100200300-FNB", 1120)])
		self.assertEqual(lines[0]["description"], "إقامة - Room")

	def test_discount_comes_off_the_largest_line_at_its_rate(self):
		folio = _folio(_charge("c1", "Room", 3000), _charge("c2", "Food & Beverage", 500),
		               _charge("c3", "Discount", -600))
		self.assertEqual([x["salesTotal"] for x in self._lines(folio)], [2400, 500])

	def test_a_reduction_bigger_than_the_bill_is_refused(self):
		folio = _folio(_charge("c1", "Room", 100), _charge("c2", "Allowance", -150))
		with self.assertRaisesRegex(ETAError, "credit note"):
			self._lines(folio)

	def test_missing_item_code(self):
		folio = _folio(_charge("c1", "Spa", 100))
		self.assertEqual(self._lines(folio)[0]["itemCode"], "EG-100200300-MISC")
		with self.assertRaisesRegex(ETAError, "No ETA item code for 'Spa'"):
			self._lines(folio, _settings(default_item_code=""))


class TestReceiver(unittest.TestCase):
	def _receiver(self, res, company=None, guest=None):
		def get_value(doctype, name, fields, as_dict=False):
			return {"Reservation": res, "Corporate Account": company, "Guest": guest}[doctype]
		with patch("kamra.eta.frappe.db.get_value", side_effect=get_value):
			return eta.folio_receiver(_folio())

	def test_company_with_tax_number_is_a_business(self):
		r = self._receiver(frappe._dict(guest="G", company="ACME"),
		                   company=frappe._dict(company_name="ACME Travel", gstin="200300400"))
		self.assertEqual(r, {"type": "B", "id": "200300400", "name": "ACME Travel"})

	def test_guests_by_nationality(self):
		eg = self._receiver(frappe._dict(guest="G"), guest=frappe._dict(
			full_name="أحمد", nationality="Egyptian", id_number="29001010101010"))
		self.assertEqual((eg["type"], eg["id"]), ("P", "29001010101010"))
		fr = self._receiver(frappe._dict(guest="G"), guest=frappe._dict(
			full_name="Jean", nationality="French", id_number="P123"))
		self.assertEqual(fr["type"], "F")

	def test_buyer_id_threshold(self):
		big = {"totalAmount": 57000}
		self.assertIn("50,000", eta._buyer_id_error(_settings(), {"type": "P", "id": ""}, big))
		self.assertIsNone(eta._buyer_id_error(_settings(), {"type": "P", "id": "1"}, big))
		self.assertIsNone(eta._buyer_id_error(_settings(), {"type": "B", "id": ""}, big))
		self.assertIsNone(eta._buyer_id_error(_settings(), {"type": "F", "id": ""},
		                                      {"totalAmount": 4000}))


class TestReadinessAndSigner(unittest.TestCase):
	def test_ready_settings_miss_nothing(self):
		self.assertEqual(eta.readiness(_settings()), [])

	def test_missing_pieces_are_named(self):
		missing = eta.readiness(_settings(rin="123", building_number="",
		                                  environment="Production"))
		self.assertTrue(any("9 digits" in m for m in missing))
		self.assertIn("Building number", missing)
		self.assertTrue(any("must be signed" in m for m in missing))

	def test_unsigned_only_in_preprod(self):
		self.assertIsNone(signer.sign(_settings(), "x"))
		with self.assertRaisesRegex(ETAError, "must be signed"):
			signer.sign(_settings(environment="Production"), "x")

	def test_signing_service_contract(self):
		s = _settings(signer_mode="Signing service", signer_url="http://signer.local/sign")
		resp = MagicMock(status_code=200)
		resp.json.return_value = {"signature": "MIIB..."}
		with patch("kamra.eta.signer.requests.post", return_value=resp) as post:
			self.assertEqual(signer.sign(s, "abc"), "MIIB...")
		body = post.call_args.kwargs["json"]
		self.assertEqual(body["document"], "abc")
		self.assertEqual(body["sha256"],
		                 "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
		self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer sig-key")


class TestHooksAndPrint(unittest.TestCase):
	def test_egypt_pack_hands_bills_to_eta_but_not_pos(self):
		self.assertTrue(hasattr(egypt, "on_invoice_issued"))
		self.assertTrue(hasattr(egypt, "on_invoice_cancelled"))
		self.assertTrue(hasattr(egypt, "invoice_print_block"))
		self.assertFalse(hasattr(egypt, "on_pos_bill_paid"))
		self.assertIn("kamra.eta.poll_pending", hooks.scheduler_events["cron"]["*/15 * * * *"])

	def test_print_block_only_once_accepted(self):
		rec = frappe._dict(uuid="U1", status="Valid", document_type="Invoice",
		                   public_url="https://preprod.invoicing.eta.gov.eg/print/documents/U1/share/L1")
		with patch("kamra.eta.frappe.db.get_value", return_value=rec):
			block = eta.print_block("Folio", "F-1", "INV-1")
		self.assertEqual((block["authority"], block["uuid"]), ("ETA", "U1"))
		self.assertTrue(block["qr_image"].startswith("data:image/svg+xml;base64,"))
		for status in ("Rejected", "Invalid", "Cancelled"):
			with patch("kamra.eta.frappe.db.get_value", return_value=frappe._dict(rec, status=status)):
				self.assertIsNone(eta.print_block("Folio", "F-1"))


def _resp(code, body):
	r = MagicMock(status_code=code, content=b"x", text=json.dumps(body))
	r.json.return_value = body
	return r


class TestSendFlow(unittest.TestCase):
	"""Real ETA Document rows, rolled back after each test; the Tax Authority
	and the token endpoint are mocks."""

	def setUp(self):
		row = frappe.db.get_value("Folio", {}, ["name", "property"], as_dict=True)
		if not row:
			self.skipTest("needs a Folio")
		self.prop, self.folio = row.property, row.name
		frappe.db.savepoint("eta_test")
		self.s = _settings(property=self.prop, name=f"ETA-{self.prop}")
		self.patches = [
			patch("kamra.eta.settings_for", return_value=self.s),
			patch("kamra.eta.frappe.enqueue"),
			patch("kamra.eta.client.token", return_value="tok"),
		]
		for p in self.patches:
			p.start()

	def tearDown(self):
		for p in self.patches:
			p.stop()
		frappe.db.rollback(save_point="eta_test")

	def _create(self, internal_id="INV-T-1", total=3000, receiver=None, **kw):
		return eta.create(self.prop, internal_id, [document.line("Room", "EG-1", total, 14)],
		                  receiver or {"type": "P", "id": "29001010101010", "name": "Guest"},
		                  source_doctype="Folio", source_name=self.folio, **kw)

	def test_created_pending_once_and_queued(self):
		rec = self._create()
		self.assertEqual((rec.status, rec.total_amount, rec.tax_total), ("Pending", 3420, 420))
		eta.frappe.enqueue.assert_called_once()
		self.assertEqual(self._create().name, rec.name)

	def test_disabled_property_sends_nothing(self):
		self.s.enabled = 0
		self.assertIsNone(self._create())

	def test_big_anonymous_bill_waits_for_an_id(self):
		rec = self._create(total=50000, receiver={"type": "P", "id": "", "name": "Walk-in"})
		self.assertEqual(rec.status, "Failed")
		self.assertIn("ID number", rec.error)
		eta.frappe.enqueue.assert_not_called()

	def test_accepted_then_valid(self):
		rec = self._create()
		answer = {"submissionId": "S1", "rejectedDocuments": [],
		          "acceptedDocuments": [{"uuid": "U1", "longId": "L1", "internalId": "INV-T-1"}]}
		with patch("kamra.eta.client.requests.request", return_value=_resp(202, answer)) as req:
			eta.submit_record(rec.name)
		sent = req.call_args.kwargs["json"]["documents"][0]
		self.assertNotIn("signatures", sent)  # unsigned preprod test mode
		rec.reload()
		self.assertEqual((rec.status, rec.uuid, rec.submission_id), ("Submitted", "U1", "S1"))
		self.assertTrue(rec.public_url.endswith("/print/documents/U1/share/L1"))
		with patch("kamra.eta.client.requests.request",
		           return_value=_resp(200, {"status": "Valid"})):
			eta.refresh_status(rec.name)
		rec.reload()
		self.assertEqual(rec.status, "Valid")

	def test_signed_document_carries_the_signature(self):
		self.s.signer_mode = "Signing service"
		rec = self._create()
		with patch("kamra.eta.signer.sign", return_value="SIG") as sign, \
				patch("kamra.eta.client.requests.request", return_value=_resp(202, {
					"acceptedDocuments": [{"uuid": "U1", "longId": "L1", "internalId": "INV-T-1"}]})) as req:
			eta.submit_record(rec.name)
		self.assertTrue(sign.call_args.args[1].startswith('"ISSUER"'))
		self.assertEqual(req.call_args.kwargs["json"]["documents"][0]["signatures"],
		                 [{"signatureType": "I", "value": "SIG"}])

	def test_rejected_and_invalid_keep_the_reason(self):
		rec = self._create()
		with patch("kamra.eta.client.requests.request", return_value=_resp(202, {
				"rejectedDocuments": [{"internalId": "INV-T-1", "error": {
					"message": "Validation Error", "details": [
						{"target": "receiver.id", "message": "Invalid national ID"}]}}]})):
			eta.submit_record(rec.name)
		rec.reload()
		self.assertEqual(rec.status, "Rejected")
		self.assertIn("Invalid national ID", rec.error)

	def test_outage_is_a_retry_not_a_loss(self):
		rec = self._create()
		with patch("kamra.eta.client.requests.request", return_value=_resp(503, {})):
			eta.submit_record(rec.name)
		rec.reload()
		self.assertEqual((rec.status, rec.attempts), ("Failed", 1))
		frappe.db.set_value("ETA Document", rec.name, "modified", "2026-01-01 00:00:00",
		                    update_modified=False)
		with patch("kamra.eta.submit_record") as again, patch("kamra.eta.frappe.db.commit"):
			eta.poll_pending()
		again.assert_any_call(rec.name)

	def test_cancel(self):
		rec = self._create()
		rec.db_set({"status": "Valid", "uuid": "U1"})
		with patch("kamra.eta.client.requests.request", return_value=_resp(200, {})) as req:
			eta.cancel_document(rec.name, "Wrong guest")
		self.assertEqual(req.call_args.args[0], "PUT")
		self.assertEqual(req.call_args.kwargs["json"], {"status": "cancelled", "reason": "Wrong guest"})
		rec.reload()
		self.assertEqual(rec.status, "Cancelled")

	def test_unsent_invoice_is_stopped_not_credited(self):
		rec = self._create()
		folio = SimpleNamespace(property=self.prop)
		with patch("kamra.eta.frappe.get_doc", return_value=folio):
			self.assertIsNone(eta.credit_note_for_folio(self.folio, "INV-T-1", "guest left"))
		self.assertEqual(frappe.db.get_value("ETA Document", rec.name, "status"), "Cancelled")

	def test_credit_note_references_the_original(self):
		rec = self._create()
		rec.db_set({"status": "Valid", "uuid": "U-ORIG"})
		folio = _folio(_charge("c1", "Room", 3000), property=self.prop, name=self.folio)
		real_get_doc = frappe.get_doc
		with patch("kamra.eta.frappe.get_doc",
		           side_effect=lambda *a, **k: folio if a[0] == "Folio" else real_get_doc(*a, **k)), \
				patch("kamra.eta.folio_receiver", return_value={"type": "P", "id": "1", "name": "G"}):
			eta.credit_note_for_folio(self.folio, "INV-T-1", "guest left")
		cn = frappe.get_doc("ETA Document", {"internal_id": "CN-INV-T-1"})
		self.assertEqual((cn.document_type, cn.references), ("Credit Note", "U-ORIG"))
		doc = json.loads(cn.document)
		self.assertEqual((doc["documentType"], doc["references"]), ("C", ["U-ORIG"]))


class TestClient(unittest.TestCase):
	def test_overrides_point_at_a_test_double(self):
		with patch.dict(frappe.conf, {"eta_url_overrides": {"api": "http://127.0.0.1:9"}}):
			u = client.urls("Preprod")
		self.assertEqual(u["api"], "http://127.0.0.1:9")
		self.assertEqual(u["id"], "https://id.preprod.eta.gov.eg")

	def test_token_is_client_credentials_and_cached(self):
		s = _settings()
		frappe.cache.delete_value(f"kamra:eta_token:{s.name}:{s.environment}")
		with patch("kamra.eta.client.requests.post",
		           return_value=_resp(200, {"access_token": "T", "expires_in": 3600})) as post:
			self.assertEqual(client.token(s), "T")
			self.assertEqual(client.token(s), "T")
		post.assert_called_once()
		self.assertEqual(post.call_args.kwargs["data"]["grant_type"], "client_credentials")
		self.assertEqual(post.call_args.kwargs["data"]["scope"], "InvoicingAPI")
		frappe.cache.delete_value(f"kamra:eta_token:{s.name}:{s.environment}")
