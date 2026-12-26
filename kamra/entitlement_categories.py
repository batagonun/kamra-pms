"""The shared dictionary of guest categories (contract 0.4, 2.1).

seed_categories adds the codes a site does not have yet and changes none it
has: a hotel's edits (names, order, status) stay. TRN starts Proposed and
cannot be sold until the organisation approves it; FOR is historic (no
tariff of its own; nationality is its own field)."""

from __future__ import annotations

import frappe

CATEGORIES = (
	# code, Arabic name, kind, pricing rule, derived from, discount bp, status
	("PO", "عضو ض.ش", "Entitlement", "Base", None, 0, "Approved"),
	("GAF", "لواء ق.م", "Entitlement", "Derived", "PO", 0, "Approved"),
	("RPO", "عضو ض.ش.م", "Entitlement", "Derived", "PO", 2000, "Approved"),
	("CIV", "مدني", "Entitlement", "Independent", None, 0, "Approved"),
	("GRP", "مجموعات", "Contract", "Contract", None, 0, "Approved"),
	("TA", "شركات سياحة", "Contract", "Contract", None, 0, "Approved"),
	("SPT", "فرق رياضية", "Contract", "Contract", None, 0, "Approved"),
	("TRN", "فرق تدريبية", "Contract", "Contract", None, 0, "Proposed"),
	("FOR", "أجانب (كود تاريخي)", "Historic", "None", None, 0, "Disabled"),
)


def seed_categories() -> int:
	made = 0
	for i, (code, name, kind, rule, parent, bp, status) in enumerate(CATEGORIES, start=1):
		if frappe.db.exists("Entitlement Category", code):
			continue
		frappe.get_doc({"doctype": "Entitlement Category", "code": code, "category_name": name,
		                "kind": kind, "pricing_rule": rule, "derived_from": parent,
		                "default_discount_bp": bp, "status": status,
		                "sort_order": i}).insert(ignore_permissions=True)
		made += 1
	return made
