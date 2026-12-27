"""Receiving the prices WAFY publishes (phase 3 review, section 1; contract
0.4, rate_catalog). Where a hotel's prices are approved centrally
(Settings, Pricing policy: Central (WAFY)), the hotel proposes a version
(kamra.rate_versions.propose), WAFY reviews, approves and publishes it, and
the hotel receives the catalogue here and activates what it received.

Receiving checks the message before reading any amount: the envelope
(contract version, amount unit), the full JSON Schema of the envelope and
of the catalogue, and the catalogue rules beyond the schema (E11, E12,
published only). Each version for this hotel then lands as Received, with
its prices frozen in a price book made from the catalogue the way WAFY's
engine reads it (kamra.price_book.from_catalog), and WAFY's approval kept
with it. Nothing is overwritten: a version already received with other
content, a plan or party with no KAMRA code, or a version whose dates
clash with an approved one comes back as a conflict for an authorised
person to look at. A received version sells nothing until a local
approver activates it (activate), which checks the overlap again.

This is built and tested on synthetic catalogues only. It is not wired to
any delivery from WAFY: the integration waits on the joint approval of the
contract and of the operation."""

from __future__ import annotations

import json
import os

import frappe
from frappe import _
from frappe.utils import now_datetime

from kamra.authz import require_perm

SCHEMAS = os.path.join(os.path.dirname(__file__), "integration_contract_0_4")


def schema(name: str) -> dict:
	with open(os.path.join(SCHEMAS, f"{name}.schema.json"), encoding="utf-8") as f:
		return json.load(f)


def central_ref(property_code: str, plan: str, version: int) -> str:
	return f"{property_code}/{plan}/{int(version)}"


def check_message(msg: dict) -> dict:
	"""The envelope and the catalogue, before anything is read. Returns the
	payload; raises kamra.wafy_exchange.ExchangeRejected with the code."""
	from kamra.wafy_exchange import check_catalog, check_envelope, validate_schema
	check_envelope(msg)
	validate_schema(msg, schema("envelope"))
	payload = msg.get("payload") or {}
	validate_schema(payload, schema("rate_catalog"))
	check_catalog(payload)
	return payload


@frappe.whitelist(methods=["POST"])
@require_perm("Rate Plan Version", "approve_versions")
def receive_catalog(property: str, message) -> dict:
	from kamra.crs import assert_property_access
	from kamra.rate_versions import CENTRAL, authority
	from kamra.settings import get_setting
	from kamra.wafy_exchange import ExchangeRejected
	assert_property_access(property)
	if authority(property) != CENTRAL:
		frappe.throw(_("This hotel approves its own prices: there is no WAFY catalogue to receive."))
	code = (get_setting(property, "central_property_code") or "").strip()
	if not code:
		frappe.throw(_("Set this hotel's code in WAFY first (Settings, Pricing policy)."))
	msg = json.loads(message) if isinstance(message, str) else message
	try:
		payload = check_message(msg)
	except ExchangeRejected as e:
		return {"rejected": e.code, "reason": str(e), "received": [], "conflicts": []}
	return receive(property, code, payload)


def _keep_labels(payload: dict, code: str) -> None:
	"""WAFY's label for each room type, category and party (spec 04.5): the
	one source of the names printed on the hotel daily, kept as received
	(NFC, trimmed). A catalogue that carries none leaves the old ones."""
	import unicodedata
	def keep(kind, key, label):
		if key and label and str(label).strip():
			frappe.defaults.set_global_default(f"kamra_wafy_label:{kind}:{key}",
			                                   unicodedata.normalize("NFC", str(label)).strip())
	for m in payload.get("room_type_map") or []:
		if m.get("property_code") == code:
			keep("TYPE", m.get("wafy"), m.get("label"))
	for c in payload.get("categories") or []:
		keep("CAT", c.get("code"), c.get("label"))
	for a in payload.get("accounts") or []:
		keep("ACCT", a.get("code"), a.get("label"))


def wafy_label(kind: str, code: str) -> str | None:
	return frappe.defaults.get_global_default(f"kamra_wafy_label:{kind}:{code}")


def receive(property: str, code: str, payload: dict) -> dict:
	"""The catalogue's versions for this hotel, as Received versions."""
	from kamra.price_book import CatalogRefused, book_hash, canonical, from_catalog
	room_map = {}
	if payload.get("catalog_version") not in (None, ""):
		# the catalogue's version the hotel daily names (WAFY 04, ID.CATALOG_REV)
		frappe.defaults.set_global_default(f"kamra_catalog_rev:{property}", str(payload["catalog_version"]))
	_keep_labels(payload, code)
	for m in payload.get("room_type_map") or []:
		if m["property_code"] != code:
			continue
		rt = frappe.db.get_value("Room Type", {"property": property, "room_type_code": m["kamra"]}, "name")
		if rt:
			room_map[m["wafy"]] = rt
			# the hotel daily (WAFY 04) sends the room type under WAFY's code
			if frappe.db.get_value("Room Type", rt, "central_code") != m["wafy"]:
				frappe.db.set_value("Room Type", rt, "central_code", m["wafy"], update_modified=False)
	# the categories first: a version names one, and WAFY approves them
	from kamra.entitlement_categories import sync_categories
	categories = sync_categories(payload.get("categories") or [])
	clash = {c["code"] for c in categories["conflicts"]}
	received, conflicts, same = [], [], []
	ours = [v for v in payload.get("versions") or [] if v["property_code"] == code]
	for v in [v for v in ours if v["category"] in clash]:
		conflicts.append({"version": f"{v['plan']} v{v['version']}",
		                  "reason": _("Category {0} has another pricing rule here than in WAFY.")
		                  .format(v["category"])})
	ours = [v for v in ours if v["category"] not in clash]
	# bases first, so a derived version finds its received base
	for v in sorted(ours, key=lambda v: v["kind"] == "derived"):
		ref = central_ref(code, v["plan"], v["version"])
		where = f"{v['plan']} v{v['version']}"
		plan = frappe.db.get_value("Rate Plan", {"property": property, "central_code": v["plan"]}, "name")
		if not plan:
			conflicts.append({"version": where, "reason": _("No rate plan here carries WAFY code {0}.")
			                  .format(v["plan"])})
			continue
		party = None
		if v.get("account"):
			party = frappe.db.get_value("Corporate Account", {"central_code": v["account"]}, "name")
			if not party:
				conflicts.append({"version": where, "reason": _("No contract party here carries WAFY code {0}.")
				                  .format(v["account"])})
				continue
		base = None
		if v["kind"] == "derived":
			p = v.get("parent") or {}
			base = frappe.db.get_value("Rate Plan Version",
			                           {"central_ref": central_ref(code, p.get("plan"), p.get("version"))}, "name")
			if not base:
				conflicts.append({"version": where, "reason": _("Its base version was not received.")})
				continue
		book = None
		if v["kind"] != "derived":
			try:
				book = canonical(from_catalog(v, payload, room_map))
			except CatalogRefused as e:
				conflicts.append({"version": where, "reason": f"{e.code}: {e}"})
				continue
		approval = canonical(v["approval"])
		existing = frappe.db.get_value("Rate Plan Version", {"central_ref": ref},
		                               ["name", "price_book_hash", "central_approval"], as_dict=True)
		if existing:
			if (existing.price_book_hash or None) == (book_hash(book) if book else None) \
					and existing.central_approval == approval:
				same.append(existing.name)
			else:
				conflicts.append({"version": where, "existing": existing.name,
				                  "reason": _("Already received with other content: nothing is overwritten.")})
			continue
		doc = frappe.get_doc({
			"doctype": "Rate Plan Version", "property": property, "rate_plan": plan,
			"category": v["category"], "meal_plan_code": v["meal_plan"], "usage": v["usage"],
			"valid_from": v["valid_from"], "valid_to": v.get("valid_to"),
			"base_version": base,
			"discount_bp": -int((v.get("parent") or {}).get("derive_bp") or 0) if base else 0,
			"discount_package_meals": int(bool(v.get("discount_package_meals"))),
			"discount_extras": int(bool(v.get("discount_extras"))),
			"decision_ref": v.get("decision_ref"), "contract_party": party,
			"contract_from": v["valid_from"] if party else None,
			"contract_to": v.get("valid_to") if party else None,
			"price_source": "WAFY", "central_ref": ref, "central_approval": approval,
			"received_on": now_datetime(), "price_book": book,
			"price_book_hash": book_hash(book) if book else None,
		})
		doc.flags.from_central = True
		doc.flags.version_step = True
		try:
			doc.insert(ignore_permissions=True)  # the endpoint's permission is the gate
		except frappe.ValidationError as e:
			frappe.clear_messages()
			conflicts.append({"version": where, "reason": str(e)})
			continue
		received.append(doc.name)
	return {"rejected": None, "received": received, "already_received": same, "conflicts": conflicts,
	        "categories": categories}


@frappe.whitelist(methods=["POST"])
@require_perm("Rate Plan Version", "approve_versions", scope={"version": "Rate Plan Version"})
def activate(version: str) -> dict:
	"""A received version starts selling: a local approver checks it and
	activates it. The overlap with an approved version is checked here,
	so a received version never quietly replaces one."""
	from kamra.rate_versions import _approve, _doc
	doc = _doc(version)
	if doc.status != "Received":
		frappe.throw(_("Only a received version is activated."))
	if doc.base_version and frappe.db.get_value("Rate Plan Version", doc.base_version, "status") != "Approved":
		frappe.throw(_("Activate its base version {0} first.").format(doc.base_version))
	_approve(doc, "WAFY")
	return {"version": doc.name, "status": doc.status, "content_hash": doc.content_hash}
