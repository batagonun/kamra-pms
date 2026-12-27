"""What the generic interfaces (the desk form, /api/resource, data import)
may not do to a team's contract, holiday, trainee or settlement: approve it,
change it once approved, or move a trainee. Those steps go through
kamra.teams, which checks the approver, the hotel and the category, logs the
step and sets doc.flags.via_teams. The permission rules already keep every
role but the System Manager to reading; this holds the line for the System
Manager and for code that skips the permission check (review of 27 Dec 2026,
point 2.4)."""

from __future__ import annotations

import frappe
from frappe import _

# fields that only an approval step sets
APPROVAL = ("status", "approved_by", "approved_on")


def _changed(doc, fields) -> list[str]:
	before = doc.get_doc_before_save()
	if not before:
		return []
	return [f for f in fields if str(before.get(f) or "") != str(doc.get(f) or "")]


def guard(doc, *, approved_states=("Approved",), protected_tables=(), extra=()) -> None:
	if doc.flags.get("via_teams"):
		return
	if doc.is_new():
		if (doc.get("status") or "Draft") != "Draft" or doc.get("approved_by"):
			frappe.throw(_("{0} is created as a draft and approved by its own step.").format(_(doc.doctype)),
			             title=_("Approval needed"))
		doc.prepared_by = frappe.session.user if doc.meta.has_field("prepared_by") else None
		return
	before = doc.get_doc_before_save()
	if before and before.get("status") in approved_states:
		frappe.throw(_("{0} {1} is {2}. It is not changed here; prepare a new one or settle it.")
		             .format(_(doc.doctype), doc.name, before.get("status")), title=_("Approved"))
	moved = _changed(doc, (*APPROVAL, "prepared_by", *extra))
	if moved:
		frappe.throw(_("{0}: {1} change only through the approval step.")
		             .format(_(doc.doctype), ", ".join(moved)), title=_("Approval needed"))
	for table in protected_tables:
		if before and [r.as_dict(no_default_fields=True) for r in before.get(table) or []] != \
				[r.as_dict(no_default_fields=True) for r in doc.get(table) or []]:
			frappe.throw(_("{0}: {1} change only through the team screens.").format(_(doc.doctype), table))
