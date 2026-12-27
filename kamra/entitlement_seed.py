"""The categories a new site starts with (contract 0.4, 2.1), as data only.

No part of KAMRA decides anything from this list: every screen, booking,
report, audit and message reads the Entitlement Category list on the site,
where a hotel adds, edits, disables and re-enables categories. This list is
only what seed_categories writes into an empty site, and it never changes a
category the site already has. Frappe-free, so the pure tests can read it."""

from __future__ import annotations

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
