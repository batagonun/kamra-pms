"""Teams and groups, and the training teams' contractual holidays
(requirement of 27 Dec 2026).

Built on what the hotel already has, not beside it:

* a team (Team) is the lasting record: its name and code, the body it
  belongs to, the party that contracts it and its price category. One party
  can contract several teams, and the team's name, the party and the
  category are three separate things;
* a team's stay at a hotel is the existing Group Booking, with the team and
  its contract on it, so the group's master bill, its cut-off and every
  group screen keep working;
* each trainee is a guest profile (Guest), reused when the same person comes
  again, with a Team Member record that ties the profile to the team, the
  stay, the room and the dates;
* each room the team uses is one reservation of the group, its trainees on
  the room's occupants, so the room is booked, checked in, cleaned and
  audited as any other room. A room is one room night however many trainees
  sleep in it.

A contract (Group Contract) prices the team: per person per night, per
person per day, per room per night, or as one sum for the period, at prices
by room type and meal plan. The system applies the contract's rule and never
changes it. What the contract does not say (what a holiday exempts, which
night of a holiday is exempt, how holidays come off a lump sum, which days a
per-day price counts) is asked for: the contract cannot be approved without
it, and nothing is assumed.

An approved contractual holiday (Contract Holiday: weekly, official, the
team's own, or an exceptional one) makes the night a contractual night that
is not billed (CNB). The trainee stays, the room stays occupied and keeps its
contract category; the night keeps its original price, the exempt value and
what is due; nothing is billed for what is exempt. A weekly day off that is
also an official holiday is exempt once. A night already on the bill is never
changed by a holiday approved later."""

from __future__ import annotations

import json
import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, flt, getdate, now_datetime

from kamra.authz import require_perm
from kamra.crs import assert_property_access
from kamra.entitlement_engine import minor
from kamra.savings import log_action

APPROVERS = {"Hotel Admin", "System Manager"}
ACTIVE = ("Expected", "In House")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
PER_NIGHT = ("Per person per night", "Per room per night")
CONTRACT_LINES = ("Room", "Meal Plan", "Rate Adjustment", "Discount", "Extra Guests")


def _load(data) -> dict:
	if isinstance(data, str):
		data = json.loads(data or "{}")
	return frappe._dict(data or {})


def _approver(prepared_by: str | None) -> None:
	user = frappe.session.user
	if user != "Administrator" and not (APPROVERS & set(frappe.get_roles(user))):
		frappe.throw(_("Approving needs a Hotel Admin."), frappe.PermissionError)
	if prepared_by and prepared_by == user:
		frappe.throw(_("The person who prepared it does not approve it."), frappe.PermissionError)


def _stay(stay: str):
	gb = frappe.get_doc("Group Booking", stay)
	assert_property_access(gb.property)
	return gb


def _member(name: str):
	m = frappe.get_doc("Team Member", name)
	assert_property_access(m.property)
	return m


def _contract_category(code: str) -> None:
	row = frappe.db.get_value("Entitlement Category", code, ["kind", "status"], as_dict=True)
	if not row or row.kind != "Contract":
		frappe.throw(_("{0} is not a contract category. A team is priced by a contract category.")
		             .format(code))
	if row.status != "Approved":
		frappe.throw(_("Category {0} is not approved yet.").format(code))


def contract_priced(res) -> bool:
	"""A room of a team stay whose contract is approved: the contract prices
	it, not the rate plans (price_policy.guard, folio routing)."""
	gb = res.get("group_booking")
	if not gb:
		return False
	c = frappe.db.get_value("Group Booking", gb, "group_contract")
	return bool(c) and frappe.db.get_value("Group Contract", c, "status") in ("Approved", "Ended")


# ---------------------------------------------------------------- teams


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def save_team(data) -> str:
	"""Add a team or change one. The contracting party, the body the team
	belongs to and the price category are kept apart."""
	d = _load(data)
	if not (d.get("team_name") or "").strip():
		frappe.throw(_("Give the team a name."))
	if not d.get("contract_party"):
		frappe.throw(_("Name the contracting party."))
	_contract_category(d.get("category"))
	fields = ("team_name", "team_type", "contract_party", "affiliated_body", "category", "program",
	          "leader_name", "leader_phone", "leader_email", "planned_members", "notes")
	if d.get("name"):
		doc = frappe.get_doc("Team", d.name)
		before = doc.as_dict()
		for f in fields:
			if f in d:
				doc.set(f, d.get(f))
		doc.save(ignore_permissions=True)
		log_action("team_changed", "Team", doc.name, None, rationale=doc.team_name,
		           before_snapshot={f: before.get(f) for f in fields},
		           after_snapshot={f: doc.get(f) for f in fields})
		return doc.name
	code = (d.get("team_code") or "").strip().upper() or \
		"TM-" + frappe.generate_hash(length=6).upper()
	if not re.match(r"^[A-Z0-9][A-Z0-9_-]{1,20}$", code):
		frappe.throw(_("A team code is letters, digits, - and _."))
	doc = frappe.get_doc({"doctype": "Team", "team_code": code, "status": "Active",
	                      **{f: d.get(f) for f in fields}})
	doc.insert(ignore_permissions=True)
	log_action("team_added", "Team", doc.name, None, rationale=doc.team_name,
	           after_snapshot={f: doc.get(f) for f in fields})
	return doc.name


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def set_team_status(team: str, status: str, reason: str) -> dict:
	"""Disable a team or enable it again, with the reason. Its stays,
	members and bills stay as they are and keep reading."""
	if status not in ("Active", "Disabled"):
		frappe.throw(_("Status is Active or Disabled."))
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give the reason."))
	doc = frappe.get_doc("Team", team)
	was = doc.status
	doc.status, doc.status_reason = status, reason.strip()
	doc.save(ignore_permissions=True)
	log_action("team_disabled" if status == "Disabled" else "team_enabled", "Team", team, None,
	           rationale=reason.strip(), before_snapshot={"status": was},
	           after_snapshot={"status": status})
	return {"team": team, "status": status}


@frappe.whitelist()
@require_perm("Group Booking", "read")
def teams(include_disabled: int = 1) -> list:
	filters = {} if cint(include_disabled) else {"status": "Active"}
	rows = frappe.get_all("Team", filters=filters, order_by="team_name asc", fields=[
		"name", "team_code", "team_name", "team_type", "status", "contract_party", "affiliated_body",
		"category", "program", "leader_name", "leader_phone", "planned_members"])
	for r in rows:
		r.party_name = frappe.db.get_value("Corporate Account", r.contract_party, "company_name")
		r.stays = frappe.get_all("Group Booking", filters={"team": r.name}, fields=[
			"name", "property", "check_in_date", "check_out_date", "status", "group_contract"],
			order_by="check_in_date desc")
		allowed = _allowed_properties()
		if allowed is not None:
			r.stays = [s for s in r.stays if s.property in allowed]
	return rows


def _allowed_properties():
	from kamra.authz import restricted_properties
	return restricted_properties()


@frappe.whitelist()
@require_perm("Group Booking", "read")
def team_history(team: str) -> list:
	return frappe.get_all("Agent Action Log", filters={"reference_doctype": "Team", "reference_name": team},
	                      fields=["action_type", "owner", "creation", "rationale"], order_by="creation asc")


# ------------------------------------------------------------ contracts


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def save_contract(data) -> str:
	"""Prepare a team contract (a draft). It prices nothing until a Hotel
	Admin other than the one who prepared it approves it."""
	d = _load(data)
	assert_property_access(d.get("property"))
	_contract_category(d.get("category"))
	fields = ("property", "contract_party", "category", "valid_from", "valid_to", "decision_ref",
	          "pricing_basis", "day_rule", "gst_rate", "lump_sum_amount", "lump_sum_holiday_rule",
	          "lump_sum_deduction", "exemption_scope", "night_rule")
	if d.get("name"):
		doc = frappe.get_doc("Group Contract", d.name)
		if doc.status != "Draft":
			frappe.throw(_("An approved contract is not changed. Prepare a new one."))
	else:
		doc = frappe.new_doc("Group Contract")
		doc.status = "Draft"
		doc.prepared_by = frappe.session.user
	for f in fields:
		if f in d:
			doc.set(f, d.get(f))
	if "rates" in d:
		doc.set("rates", [])
		for r in d.get("rates") or []:
			doc.append("rates", {"room_type": r.get("room_type"), "meal_plan_code": r.get("meal_plan_code"),
			                     "accommodation_rate": flt(r.get("accommodation_rate")),
			                     "meal_rate": flt(r.get("meal_rate"))})
	if getdate(doc.valid_to) < getdate(doc.valid_from):
		frappe.throw(_("The contract ends before it starts."))
	doc.save(ignore_permissions=True) if not doc.is_new() else doc.insert(ignore_permissions=True)
	if not doc.contract_no:
		doc.db_set("contract_no", doc.name, update_modified=False)
	log_action("group_contract_saved", "Group Contract", doc.name, doc.property,
	           rationale=doc.decision_ref or "", after_snapshot=_contract_snapshot(doc))
	return doc.name


def _contract_snapshot(doc) -> dict:
	return {"pricing_basis": doc.pricing_basis, "exemption_scope": doc.exemption_scope,
	        "night_rule": doc.night_rule, "lump_sum_amount": flt(doc.lump_sum_amount),
	        "lump_sum_holiday_rule": doc.lump_sum_holiday_rule, "day_rule": doc.day_rule,
	        "rates": [{"room_type": r.room_type, "meal_plan_code": r.meal_plan_code,
	                   "accommodation_rate": flt(r.accommodation_rate), "meal_rate": flt(r.meal_rate)}
	                  for r in doc.rates]}


def missing_terms(doc) -> list[str]:
	"""What the contract must say before it can be approved. Nothing here is
	assumed by the system."""
	out = []
	if not doc.exemption_scope:
		out.append(_("what a contractual holiday exempts (accommodation only, or the full package)"))
	if not doc.night_rule:
		out.append(_("which hotel night a holiday exempts"))
	if not (doc.decision_ref or "").strip():
		out.append(_("the contract or decision reference"))
	basis = doc.pricing_basis
	if basis in ("Per person per night", "Per person per day", "Per room per night"):
		if not any(flt(r.accommodation_rate) > 0 or flt(r.meal_rate) > 0 for r in doc.rates):
			out.append(_("the contract prices"))
	if basis == "Per person per day" and not doc.day_rule:
		out.append(_("which days a per-day price counts"))
	if basis == "Lump sum":
		if flt(doc.lump_sum_amount) <= 0:
			out.append(_("the lump sum"))
		if not doc.lump_sum_holiday_rule:
			out.append(_("how holidays come off the lump sum"))
		elif doc.lump_sum_holiday_rule != "No deduction" and flt(doc.lump_sum_deduction) <= 0:
			out.append(_("the deduction for each exempt night"))
	return out


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def approve_contract(name: str) -> dict:
	doc = frappe.get_doc("Group Contract", name)
	assert_property_access(doc.property)
	_approver(doc.prepared_by)
	if doc.status != "Draft":
		frappe.throw(_("Contract {0} is {1}.").format(name, doc.status))
	_contract_category(doc.category)
	gaps = missing_terms(doc)
	if gaps:
		frappe.throw(_("The contract does not say: {0}. Complete it and approve it then.")
		             .format("; ".join(gaps)), title=_("Contract incomplete"))
	doc.status, doc.approved_by, doc.approved_on = "Approved", frappe.session.user, now_datetime()
	doc.save(ignore_permissions=True)
	log_action("group_contract_approved", "Group Contract", name, doc.property,
	           rationale=doc.decision_ref, after_snapshot=_contract_snapshot(doc))
	return {"contract": name, "status": doc.status}


@frappe.whitelist()
@require_perm("Group Booking", "read")
def contracts(property: str | None = None) -> list:
	filters = {}
	if property:
		assert_property_access(property)
		filters["property"] = property
	rows = frappe.get_all("Group Contract", filters=filters, order_by="creation desc", fields=[
		"name", "property", "contract_party", "category", "status", "valid_from", "valid_to",
		"pricing_basis", "exemption_scope", "night_rule", "lump_sum_amount", "decision_ref",
		"prepared_by", "approved_by"])
	allowed = _allowed_properties()
	out = []
	for r in rows:
		if allowed is not None and r.property not in allowed:
			continue
		doc = frappe.get_doc("Group Contract", r.name)
		r.rates = [{"room_type": x.room_type, "accommodation_rate": flt(x.accommodation_rate),
		            "meal_rate": flt(x.meal_rate), "meal_plan_code": x.meal_plan_code} for x in doc.rates]
		r.missing = missing_terms(doc) if doc.status == "Draft" else []
		r.holidays = frappe.get_all("Contract Holiday", filters={"group_contract": r.name}, fields=[
			"name", "kind", "team", "weekdays", "date_from", "date_to", "reason", "decision_ref", "status",
			"prepared_by", "approved_by"], order_by="date_from asc")
		out.append(r)
	return out


# ------------------------------------------------------------- holidays


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def save_holiday(data) -> str:
	d = _load(data)
	c = frappe.db.get_value("Group Contract", d.get("group_contract"), ["property", "status"], as_dict=True)
	if not c:
		frappe.throw(_("Choose the contract."))
	assert_property_access(c.property)
	kind = d.get("kind")
	if kind not in ("Weekly", "Official", "Team", "Exceptional"):
		frappe.throw(_("A holiday is Weekly, Official, Team or Exceptional."))
	days = [x.strip().capitalize() for x in (d.get("weekdays") or "").split(",") if x.strip()]
	if kind == "Weekly" and (not days or any(x not in WEEKDAYS for x in days)):
		frappe.throw(_("Name the weekly day(s) off: {0}.").format(", ".join(WEEKDAYS)))
	if kind == "Team" and not d.get("team"):
		frappe.throw(_("A team holiday names its team."))
	if not d.get("date_from") or not d.get("date_to") or getdate(d.date_to) < getdate(d.date_from):
		frappe.throw(_("Give the dates the exemption starts and ends."))
	if len((d.get("decision_ref") or "").strip()) < 3:
		frappe.throw(_("Give the approval decision."))
	doc = frappe.get_doc({"doctype": "Contract Holiday", "group_contract": d.group_contract,
	                      "property": c.property, "team": d.get("team"), "kind": kind,
	                      "weekdays": ", ".join(days), "date_from": d.date_from, "date_to": d.date_to,
	                      "reason": d.get("reason"), "decision_ref": d.decision_ref.strip(),
	                      "status": "Draft", "prepared_by": frappe.session.user})
	doc.insert(ignore_permissions=True)
	log_action("contract_holiday_added", "Contract Holiday", doc.name, c.property,
	           rationale=f"{kind} {d.date_from}..{d.date_to} {d.get('reason') or ''}".strip())
	return doc.name


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def approve_holiday(name: str) -> dict:
	doc = frappe.get_doc("Contract Holiday", name)
	assert_property_access(doc.property)
	_approver(doc.prepared_by)
	if doc.status != "Draft":
		frappe.throw(_("Holiday {0} is {1}.").format(name, doc.status))
	doc.status, doc.approved_by, doc.approved_on = "Approved", frappe.session.user, now_datetime()
	doc.save(ignore_permissions=True)
	log_action("contract_holiday_approved", "Contract Holiday", name, doc.property,
	           rationale=doc.decision_ref)
	_reprice_contract(doc.group_contract)
	return {"holiday": name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def cancel_holiday(name: str, reason: str) -> dict:
	doc = frappe.get_doc("Contract Holiday", name)
	assert_property_access(doc.property)
	_approver(None)
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give the reason."))
	doc.status = "Cancelled"
	doc.save(ignore_permissions=True)
	log_action("contract_holiday_cancelled", "Contract Holiday", name, doc.property, rationale=reason)
	_reprice_contract(doc.group_contract)
	return {"holiday": name, "status": doc.status}


def holiday_dates(contract: str, team: str | None, start, end) -> set[str]:
	"""The approved holiday dates of the contract from start to end (both
	included). A set: a weekly day off that is also an official holiday is
	one date, exempt once."""
	out: set[str] = set()
	for h in frappe.get_all("Contract Holiday", filters={"group_contract": contract, "status": "Approved"},
	                        fields=["kind", "team", "weekdays", "date_from", "date_to"]):
		if h.team and h.team != team:
			continue
		days = {x.strip() for x in (h.weekdays or "").split(",") if x.strip()}
		first, last = max(getdate(h.date_from), getdate(start)), min(getdate(h.date_to), getdate(end))
		d = first
		while d <= last:
			if h.kind != "Weekly" or WEEKDAYS[d.weekday()] in days:
				out.add(str(d))
			d = getdate(add_days(d, 1))
	return out


def exempt_nights(contract_doc, team, start, end) -> set[str]:
	"""Hotel nights (each named by the date it starts) the contract exempts.
	The contract says which night a holiday exempts: the night that starts on
	it, or the night that ends on it."""
	dates = holiday_dates(contract_doc.name, team, add_days(start, -1), add_days(end, 1))
	if contract_doc.night_rule == "Night ending on the holiday":
		dates = {str(add_days(d, -1)) for d in dates}
	return {d for d in dates if getdate(start) <= getdate(d) < getdate(end)}


# ---------------------------------------------------------------- stays


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def open_team_stay(team: str, property: str, group_contract: str, check_in_date: str,
                   check_out_date: str) -> str:
	"""A team's stay at a hotel: a Group Booking that carries the team and its
	approved contract. Rooms are added as trainees are put in them."""
	assert_property_access(property)
	t = frappe.get_doc("Team", team)
	if t.status != "Active":
		frappe.throw(_("Team {0} is disabled. Enable it before it stays again.").format(t.team_name))
	c = frappe.get_doc("Group Contract", group_contract)
	if c.status != "Approved":
		frappe.throw(_("Contract {0} is not approved.").format(group_contract))
	if c.property != property or c.contract_party != t.contract_party or c.category != t.category:
		frappe.throw(_("The contract is for another hotel, party or category than this team."))
	if getdate(check_in_date) < getdate(c.valid_from) or getdate(check_out_date) > getdate(add_days(c.valid_to, 1)):
		frappe.throw(_("The stay is outside the contract's dates."))
	if date_diff(check_out_date, check_in_date) < 1:
		frappe.throw(_("The stay needs at least one night."))
	gb = frappe.get_doc({"doctype": "Group Booking", "property": property, "group_name": t.team_name,
	                     "company": t.contract_party, "group_type": t.team_type,
	                     "check_in_date": check_in_date, "check_out_date": check_out_date,
	                     "status": "Confirmed", "team": team, "group_contract": group_contract,
	                     "planned_members": t.planned_members})
	gb.insert(ignore_permissions=True)
	log_action("team_stay_opened", "Group Booking", gb.name, property,
	           rationale=f"{t.team_name} {check_in_date}..{check_out_date} {group_contract}")
	return gb.name


def _norm_id(v) -> str:
	return re.sub(r"\s+", "", str(v or "")).upper()


def _guest_for(row) -> str:
	idn = _norm_id(row.get("id_number"))
	if idn:
		g = frappe.db.get_value("Guest", {"id_number": idn}, "name")
		if g:
			return g
	parts = (row.get("full_name") or "").strip().split(" ", 1)
	return frappe.get_doc({"doctype": "Guest", "first_name": parts[0],
	                       "last_name": parts[1] if len(parts) > 1 else "",
	                       "id_type": row.get("id_type"), "id_number": idn or None,
	                       "phone": row.get("phone")}).insert(ignore_permissions=True).name


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def import_members(team: str, group_booking: str, rows) -> dict:
	"""Add trainees from a list (an Excel sheet read into rows). Each row
	needs a full name and an ID number; arrival and departure default to the
	stay's. Rows repeated in the list or already on the team's stay come back
	as duplicates; rows with a gap come back as missing, and neither is
	added. The same person on a later stay keeps one guest profile."""
	gb = _stay(group_booking)
	if gb.team != team:
		frappe.throw(_("This stay is not the team's."))
	if isinstance(rows, str):
		rows = json.loads(rows)
	have = {_norm_id(x.id_number): x.name for x in frappe.get_all(
		"Team Member", filters={"group_booking": group_booking, "status": ("not in", ("Cancelled", "Replaced"))},
		fields=["name", "id_number"]) if x.id_number}
	t = frappe.get_doc("Team", team)
	added, dupes, missing, seen = [], [], [], set()
	for i, raw in enumerate(rows, start=1):
		row = frappe._dict(raw)
		gaps = [f for f in ("full_name", "id_number") if not (str(row.get(f) or "")).strip()]
		arr = row.get("arrival_date") or gb.check_in_date
		dep = row.get("departure_date") or gb.check_out_date
		if not gaps and (getdate(arr) < getdate(gb.check_in_date) or getdate(dep) > getdate(gb.check_out_date)
		                 or getdate(dep) <= getdate(arr)):
			gaps.append("dates")
		if gaps:
			missing.append({"row": i, "full_name": row.get("full_name"), "fields": gaps})
			continue
		idn = _norm_id(row.id_number)
		if idn in have or idn in seen:
			dupes.append({"row": i, "full_name": row.full_name, "id_number": idn,
			              "member": have.get(idn)})
			continue
		seen.add(idn)
		m = frappe.get_doc({"doctype": "Team Member", "team": team, "group_booking": group_booking,
		                    "property": gb.property, "guest": _guest_for(row),
		                    "full_name": row.full_name.strip(), "id_type": row.get("id_type"),
		                    "id_number": idn, "employee_no": row.get("employee_no"),
		                    "affiliation": row.get("affiliation") or t.affiliated_body,
		                    "program": row.get("program") or t.program,
		                    "arrival_date": arr, "departure_date": dep, "status": "Expected"})
		m.insert(ignore_permissions=True)
		added.append(m.name)
	log_action("team_members_imported", "Group Booking", group_booking, gb.property,
	           rationale=f"{len(added)} added, {len(dupes)} duplicates, {len(missing)} with gaps")
	return {"added": added, "duplicates": dupes, "missing": missing}


_XLSX_COLUMNS = ("full_name", "id_type", "id_number", "employee_no", "affiliation", "program",
                 "arrival_date", "departure_date", "phone")


@frappe.whitelist()
@require_perm("Group Booking", "manage_group")
def member_template():
	"""The trainees' sheet, with its columns, to fill in and import."""
	import base64
	from io import BytesIO

	from openpyxl import Workbook
	wb = Workbook()
	ws = wb.active
	ws.title = "Trainees"
	ws.append(list(_XLSX_COLUMNS))
	buf = BytesIO()
	wb.save(buf)
	return {"filename": "team-members.xlsx", "content": base64.b64encode(buf.getvalue()).decode()}


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def import_members_sheet(team: str, group_booking: str, content: str) -> dict:
	"""import_members from the sheet (base64 .xlsx, columns as member_template)."""
	import base64
	from io import BytesIO

	from openpyxl import load_workbook
	ws = load_workbook(BytesIO(base64.b64decode(content)), read_only=True, data_only=True).active
	it = ws.iter_rows(values_only=True)
	head = [str(h or "").strip().lower() for h in next(it, [])]
	rows = []
	for values in it:
		if not any(values):
			continue
		row = {h: v for h, v in zip(head, values, strict=False) if h in _XLSX_COLUMNS}
		for k in ("arrival_date", "departure_date"):
			if row.get(k):
				row[k] = str(getdate(row[k]))
		rows.append(row)
	return import_members(team, group_booking, rows)


# -------------------------------------------------------------- rooming


def _counts(m, night) -> bool:
	"""Does the trainee count on this night? A replaced trainee who never
	arrived does not; a cancelled one never does."""
	if m.status == "Cancelled" or (m.status == "Replaced" and not m.arrived_at):
		return False
	start = getdate(m.arrival_date)
	if m.get("moved_on"):
		start = max(start, getdate(m.moved_on))
	return start <= getdate(night) < getdate(m.departure_date)


def _room_members(reservation: str) -> list:
	return frappe.get_all("Team Member", filters={"reservation": reservation}, fields=[
		"name", "full_name", "status", "arrival_date", "departure_date", "arrived_at", "moved_on",
		"guest", "id_type", "id_number"])


def _nights(start, end):
	d = getdate(start)
	while d < getdate(end):
		yield str(d)
		d = getdate(add_days(d, 1))


def _capacity(room: str) -> int:
	rt = frappe.db.get_value("Room", room, "room_type")
	return cint(frappe.db.get_value("Room Type", rt, "adults_capacity")) or 1


def _check_room(m, room: str, ignore: str | None = None) -> None:
	r = frappe.db.get_value("Room", room, ["property", "service_status", "housekeeping_status",
	                                       "room_number"], as_dict=True)
	if not r or r.property != m.property:
		frappe.throw(_("Room {0} is not at this hotel.").format(room))
	if r.service_status != "In Service" or r.housekeeping_status == "Out of Order":
		frappe.throw(_("Room {0} is out of service and takes no trainee.").format(r.room_number))
	res = frappe.db.get_value("Reservation", {"group_booking": m.group_booking, "room": room,
	                                          "status": ("in", ("Confirmed", "Checked In"))}, "name")
	others = [x for x in (_room_members(res) if res else []) if x.name not in (m.name, ignore)]
	cap = _capacity(room)
	start = max(getdate(m.arrival_date), getdate(m.get("moved_on") or m.arrival_date))
	for night in _nights(start, m.departure_date):
		if sum(1 for x in others if _counts(x, night)) + 1 > cap:
			frappe.throw(_("Room {0} sleeps {1}; it is full on {2}.").format(r.room_number, cap, night),
			             title=_("Room full"))


def _rate_row(contract, room_type: str | None):
	rows = contract.rates or []
	for r in rows:
		if r.room_type and r.room_type == room_type:
			return r
	for r in rows:
		if not r.room_type:
			return r
	return rows[0] if rows else frappe._dict(accommodation_rate=0, meal_rate=0)


def _meal_plan(contract, property: str) -> str | None:
	if not any(flt(r.meal_rate) > 0 for r in contract.rates or []):
		return None
	code = next((r.meal_plan_code for r in contract.rates if r.meal_plan_code), None)
	filters = {"property": property, "disabled": 0}
	if code:
		filters["code"] = code
	return frappe.db.get_value("Meal Plan", filters, "name", order_by="is_default desc")


def _night_rows(res, gb, contract, members) -> list[dict]:
	"""The contract's price for each night of the room: what the night is
	worth by the contract (reference), what the holiday exempts and what is
	due. A contractual holiday makes the night CNB: occupied, not billed."""
	from kamra.folio import _charge_posted
	exempt = exempt_nights(contract, gb.team, res.check_in_date, res.check_out_date)
	rate = _rate_row(contract, res.room_type)
	acc, meal = flt(rate.accommodation_rate), flt(rate.meal_rate)
	full = contract.exemption_scope == "Full package"
	old = {str(r.stay_date): r for r in res.get("night_rates") or []}
	rows = []
	for night in _nights(res.check_in_date, res.check_out_date):
		# on the bill already: the night's Room line is the record (posted_minor
		# carries the expected posting before the audit, so it is not)
		if not res.is_new() and night in old and _charge_posted(res.name, "Room", night):
			rows.append(old[night].as_dict())  # on the bill: as it was
			continue
		n = sum(1 for m in members if _counts(m, night))
		cnb = night in exempt and n > 0
		basis = contract.pricing_basis
		if basis == "Per room per night":
			room_ref, meals_ref = (acc if n else 0), meal * n
		elif basis == "Lump sum":
			room_ref = meals_ref = 0
		else:  # per person per night or per day: each night is a person-night
			room_ref, meals_ref = acc * n, meal * n
		room_due = 0 if cnb else room_ref
		meals_due = 0 if (cnb and full) else meals_ref
		rows.append({
			"stay_date": night, "rate": room_due, "meal_amount": meals_due,
			"gst_rate": flt(contract.gst_rate), "members": n,
			"billing_status": "CNB" if cnb else "Billable",
			"entitlement_category": contract.category, "price_scope": f"Contract {contract.name}",
			"reference_minor": minor(room_ref + meals_ref),
			"exempt_minor": minor((room_ref - room_due) + (meals_ref - meals_due)),
			"agreed_minor": minor(room_due + meals_due), "approved_minor": minor(room_due + meals_due),
			"price_status": "contract"})
	return rows


def _sync(reservation: str) -> None:
	"""Put the room's trainees, its dates, its party and the contract's
	nightly prices on the room's booking."""
	res = frappe.get_doc("Reservation", reservation)
	gb = frappe.get_doc("Group Booking", res.group_booking)
	contract = frappe.get_doc("Group Contract", gb.group_contract)
	members = [m for m in _room_members(reservation) if m.status != "Cancelled"
	           and not (m.status == "Replaced" and not m.arrived_at)]
	if not members:
		if res.status == "Confirmed":
			res.status = "Cancelled"
			res.cancellation_reason = "Change of plans"
			res.cancellation_note = _("No trainee in this room any more.")
			res.flags.ignore_permissions = True
			res.save()
		return
	starts = [max(getdate(m.arrival_date), getdate(m.moved_on or m.arrival_date)) for m in members]
	if res.status == "Confirmed":
		res.check_in_date = min(starts)
	# a room never has fewer than one night (Reservation.validate_dates)
	res.check_out_date = max(max(getdate(m.departure_date) for m in members),
	                         getdate(add_days(res.check_in_date, 1)))
	peak = max((sum(1 for m in members if _counts(m, n))
	            for n in _nights(res.check_in_date, res.check_out_date)), default=1)
	res.adults = max(peak, 1)
	res.meal_plan = _meal_plan(contract, res.property)
	res.auto_price = 0
	rows = _night_rows(res, gb, contract, members)
	res.set("night_rates", rows)
	base = sum(flt(r["rate"]) + flt(r["meal_amount"]) for r in rows)
	tax = round(base * flt(contract.gst_rate) / 100, 2)
	res.amount_before_tax, res.tax_amount, res.amount_after_tax = base, tax, base + tax
	have = {o.team_member: o for o in res.get("occupants") or [] if o.get("team_member")}
	keep = [o for o in res.get("occupants") or [] if not o.get("team_member")]
	for m in members:
		o = have.get(m.name) or frappe._dict()
		keep.append({"full_name": m.full_name, "guest": m.guest, "team_member": m.name,
		             "id_type": m.id_type, "id_number": m.id_number,
		             "arrived_at": o.get("arrived_at"), "left_at": o.get("left_at")})
	res.set("occupants", keep)
	res.flags.ignore_permissions = True
	res.flags.team_priced = True
	res.save()


def _new_room_booking(m, room: str) -> str:
	gb = frappe.get_doc("Group Booking", m.group_booking)
	start = max(getdate(m.arrival_date), getdate(m.get("moved_on") or m.arrival_date))
	res = frappe.get_doc({
		"doctype": "Reservation", "property": m.property, "guest": m.guest, "guest_name": m.full_name,
		"room_type": frappe.db.get_value("Room", room, "room_type"), "room": room,
		"check_in_date": str(start), "check_out_date": str(m.departure_date), "adults": 1, "children": 0,
		"status": "Confirmed", "source": "Manual", "booking_type": "Group", "market_segment": "Group",
		"group_booking": gb.name, "company": gb.company, "auto_price": 0,
		"guest_category": "Corporate",
	})
	res.flags.ignore_permissions = True
	res.flags.team_priced = True
	res.insert()
	return res.name


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def assign_room(member: str, room: str) -> dict:
	"""Put a trainee in a room. Several trainees share a room up to what it
	sleeps; a room out of service takes nobody. The room is one booking of
	the team's stay however many trainees sleep in it."""
	m = _member(member)
	if m.status not in ACTIVE:
		frappe.throw(_("{0} is {1}.").format(m.full_name, m.status))
	if m.reservation and m.room == room:
		return {"member": member, "reservation": m.reservation}
	if m.reservation:
		return move_member(member, room)
	_check_room(m, room)
	res = frappe.db.get_value("Reservation", {"group_booking": m.group_booking, "room": room,
	                                          "status": ("in", ("Confirmed", "Checked In"))}, "name")
	if not res:
		res = _new_room_booking(m, room)
	frappe.db.set_value("Team Member", member, {"reservation": res, "room": room})
	_sync(res)
	log_action("team_member_roomed", "Team Member", member, m.property,
	           rationale=f"{m.full_name} -> {frappe.db.get_value('Room', room, 'room_number')}")
	return {"member": member, "reservation": res}


def _business_date(property: str) -> str:
	from kamra.business_date import get_business_date
	return get_business_date(property)


@frappe.whitelist(methods=["POST"])
@require_perm("Reservation", "check_in_out")
def check_in_member(member: str) -> dict:
	"""One trainee arrives. The first to arrive checks the room in; the
	others arrive on their own dates."""
	m = _member(member)
	if m.status != "Expected":
		frappe.throw(_("{0} is {1}.").format(m.full_name, m.status))
	if not m.reservation:
		frappe.throw(_("Put {0} in a room first.").format(m.full_name))
	bd = _business_date(m.property)
	if getdate(m.arrival_date) > getdate(bd):
		frappe.throw(_("{0} is due on {1}. Change the arrival date first.").format(m.full_name, m.arrival_date))
	if frappe.db.get_value("Reservation", m.reservation, "status") == "Confirmed":
		from kamra.api import check_in
		check_in(m.reservation)
	at = now_datetime()
	frappe.db.set_value("Team Member", member, {"status": "In House", "arrived_at": at})
	occ = frappe.db.get_value("Stay Occupant", {"parent": m.reservation, "team_member": member}, "name")
	if occ:
		frappe.db.set_value("Stay Occupant", occ, "arrived_at", at, update_modified=False)
	log_action("team_member_arrived", "Team Member", member, m.property, rationale=m.full_name)
	return {"member": member, "status": "In House"}


@frappe.whitelist(methods=["POST"])
@require_perm("Reservation", "check_in_out")
def check_out_member(member: str) -> dict:
	"""One trainee leaves. Leaving before the planned date ends the
	trainee's nights today. The room checks out with its last trainee."""
	m = _member(member)
	if m.status != "In House":
		frappe.throw(_("{0} is {1}.").format(m.full_name, m.status))
	bd = getdate(_business_date(m.property))
	early = bd < getdate(m.departure_date)
	values = {"status": "Departed", "left_at": now_datetime()}
	if early:
		values["departure_date"] = str(max(bd, getdate(m.arrival_date)))
	frappe.db.set_value("Team Member", member, values)
	occ = frappe.db.get_value("Stay Occupant", {"parent": m.reservation, "team_member": member}, "name")
	if occ:
		frappe.db.set_value("Stay Occupant", occ, "left_at", values["left_at"], update_modified=False)
	still = frappe.db.count("Team Member", {"reservation": m.reservation, "status": ("in", ACTIVE)})
	if early:
		_sync(m.reservation)
	if not still:
		_close_room(m.reservation)
	log_action("team_member_departed", "Team Member", member, m.property,
	           rationale=m.full_name + (" (early)" if early else ""))
	return {"member": member, "status": "Departed", "early": early}


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def set_member_dates(member: str, arrival_date: str, departure_date: str) -> dict:
	"""Move a trainee's dates: a later arrival, an early departure or an
	extension inside the team's stay (the stay is extended inside the
	contract's dates when needed)."""
	m = _member(member)
	if m.status not in ACTIVE:
		frappe.throw(_("{0} is {1}.").format(m.full_name, m.status))
	if getdate(departure_date) <= getdate(arrival_date):
		frappe.throw(_("Departure is after arrival."))
	if m.status == "In House" and str(getdate(arrival_date)) != str(getdate(m.arrival_date)):
		frappe.throw(_("{0} has arrived; the arrival date stays.").format(m.full_name))
	gb = frappe.get_doc("Group Booking", m.group_booking)
	c = frappe.get_doc("Group Contract", gb.group_contract)
	if getdate(departure_date) > getdate(add_days(c.valid_to, 1)) or getdate(arrival_date) < getdate(c.valid_from):
		frappe.throw(_("Those dates are outside the contract."))
	if getdate(departure_date) > getdate(gb.check_out_date):
		gb.check_out_date = departure_date
		gb.save(ignore_permissions=True)
	if getdate(arrival_date) < getdate(gb.check_in_date):
		frappe.throw(_("The team's stay starts on {0}.").format(gb.check_in_date))
	before = {"arrival_date": str(m.arrival_date), "departure_date": str(m.departure_date)}
	m.arrival_date, m.departure_date = arrival_date, departure_date
	if m.room:
		_check_room(m, m.room)
	frappe.db.set_value("Team Member", member, {"arrival_date": arrival_date, "departure_date": departure_date})
	if m.reservation:
		_sync(m.reservation)
	log_action("team_member_dates", "Team Member", member, m.property, rationale=m.full_name,
	           before_snapshot=before, after_snapshot={"arrival_date": arrival_date,
	                                                  "departure_date": departure_date})
	return {"member": member}


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def move_member(member: str, room: str) -> dict:
	"""Move a trainee to another room. A trainee in house moves from today:
	the nights already billed stay with the old room."""
	m = _member(member)
	if m.status not in ACTIVE:
		frappe.throw(_("{0} is {1}.").format(m.full_name, m.status))
	old_res, old_room = m.reservation, m.room
	if m.status == "In House":
		m.moved_on = _business_date(m.property)
	_check_room(m, room)
	res = frappe.db.get_value("Reservation", {"group_booking": m.group_booking, "room": room,
	                                          "status": ("in", ("Confirmed", "Checked In"))}, "name")
	if not res:
		res = _new_room_booking(m, room)
	frappe.db.set_value("Team Member", member, {"reservation": res, "room": room,
	                                            "moved_on": m.get("moved_on")})
	_sync(res)
	if old_res:
		occ = frappe.db.get_value("Stay Occupant", {"parent": old_res, "team_member": member}, "name")
		if occ and m.status == "In House":
			frappe.db.set_value("Stay Occupant", occ, "left_at", now_datetime(), update_modified=False)
		_sync(old_res)
	if m.status == "In House" and frappe.db.get_value("Reservation", res, "status") == "Confirmed":
		from kamra.api import check_in
		check_in(res)
	if old_res and frappe.db.get_value("Reservation", old_res, "status") == "Checked In" and not \
			frappe.db.count("Team Member", {"reservation": old_res, "status": ("in", ACTIVE)}):
		_close_room(old_res)
	log_action("team_member_moved", "Team Member", member, m.property,
	           rationale=f"{m.full_name}: {old_room} -> {room}")
	return {"member": member, "reservation": res}


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def replace_member(member: str, data) -> str:
	"""Swap a trainee for another. The new trainee takes the room from the
	day of the swap (or the planned arrival, before it)."""
	m = _member(member)
	if m.status not in ACTIVE:
		frappe.throw(_("{0} is {1}.").format(m.full_name, m.status))
	d = _load(data)
	if not (d.get("full_name") or "").strip() or not _norm_id(d.get("id_number")):
		frappe.throw(_("The new trainee needs a full name and an ID number."))
	bd = getdate(_business_date(m.property))
	start = max(getdate(m.arrival_date), bd) if m.status == "In House" else getdate(m.arrival_date)
	if m.status == "In House":
		frappe.db.set_value("Team Member", member, {"departure_date": str(start), "left_at": now_datetime()})
	frappe.db.set_value("Team Member", member, "status", "Replaced")
	if _norm_id(d.id_number) in {_norm_id(x) for x in frappe.get_all(
			"Team Member", filters={"group_booking": m.group_booking, "status": ("in", ACTIVE)},
			pluck="id_number")}:
		frappe.throw(_("{0} is already on this stay.").format(d.full_name))
	new = frappe.get_doc({"doctype": "Team Member", "team": m.team, "group_booking": m.group_booking,
	                      "property": m.property, "guest": _guest_for(d), "full_name": d.full_name.strip(),
	                      "id_type": d.get("id_type"), "id_number": _norm_id(d.id_number),
	                      "employee_no": d.get("employee_no"), "affiliation": m.affiliation,
	                      "program": m.program, "arrival_date": str(start),
	                      "departure_date": str(m.departure_date), "status": "Expected",
	                      "reservation": m.reservation, "room": m.room, "replaces": member})
	new.insert(ignore_permissions=True)
	frappe.db.set_value("Team Member", member, "replaced_by", new.name)
	if m.reservation:
		_sync(m.reservation)
	log_action("team_member_replaced", "Team Member", member, m.property,
	           rationale=f"{m.full_name} -> {new.full_name}")
	return new.name


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def cancel_member(member: str, reason: str) -> dict:
	m = _member(member)
	if m.status != "Expected":
		frappe.throw(_("Only a trainee who has not arrived is cancelled."))
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give the reason."))
	frappe.db.set_value("Team Member", member, {"status": "Cancelled", "notes": reason.strip()})
	if m.reservation:
		_sync(m.reservation)
	log_action("team_member_cancelled", "Team Member", member, m.property, rationale=reason)
	return {"member": member, "status": "Cancelled"}


def _close_room(reservation: str) -> None:
	"""The room's last trainee has left: the room checks out. The contract
	decides the price, so no early-departure charge applies: the stay ends
	today (never below one night) and the nights the trainees slept are what
	is billed."""
	res = frappe.get_doc("Reservation", reservation)
	if res.status != "Checked In":
		return
	from frappe.utils import nowdate
	out = max(getdate(_business_date(res.property)), getdate(nowdate()),
	          getdate(add_days(res.check_in_date, 1)))
	if getdate(res.check_out_date) > out:
		for m in _room_members(reservation):
			if getdate(m.departure_date) > out and m.status not in ACTIVE:
				frappe.db.set_value("Team Member", m.name, "departure_date", str(out))
		_sync(reservation)
		res = frappe.get_doc("Reservation", reservation)
		if getdate(res.check_out_date) > out:
			res.check_out_date = str(out)
			res.set("night_rates", [r for r in res.night_rates if getdate(r.stay_date) < out])
			res.flags.ignore_permissions = True
			res.flags.team_priced = True
			res.save()
	from kamra.api import check_out
	check_out(reservation)


def _reprice_contract(contract: str) -> None:
	for gb in frappe.get_all("Group Booking", filters={"group_contract": contract,
	                                                   "status": ("!=", "Cancelled")}, pluck="name"):
		for res in frappe.get_all("Reservation", filters={"group_booking": gb,
		                                                  "status": ("in", ("Confirmed", "Checked In"))},
		                          pluck="name"):
			_sync(res)


@frappe.whitelist()
@require_perm("Group Booking", "read")
def rooming(group_booking: str) -> dict:
	"""The rooming board: each room with its trainees, and who has no room."""
	gb = _stay(group_booking)
	rooms = []
	for res in frappe.get_all("Reservation", filters={"group_booking": group_booking,
	                                                  "status": ("not in", ("Cancelled", "No Show"))},
	                          fields=["name", "room", "room_type", "status", "check_in_date", "check_out_date",
	                                  "adults"], order_by="room asc"):
		ms = [x for x in _room_members(res.name) if x.status in ACTIVE]
		rooms.append({"reservation": res.name, "room": res.room, "status": res.status,
		              "room_number": frappe.db.get_value("Room", res.room, "room_number"),
		              "room_type": res.room_type, "capacity": _capacity(res.room) if res.room else 0,
		              "check_in_date": str(res.check_in_date), "check_out_date": str(res.check_out_date),
		              "members": [{"name": x.name, "full_name": x.full_name, "status": x.status,
		                           "arrival_date": str(x.arrival_date), "departure_date": str(x.departure_date)}
		                          for x in ms]})
	unroomed = frappe.get_all("Team Member", filters={"group_booking": group_booking, "status": ("in", ACTIVE),
	                                                  "reservation": ("is", "not set")},
	                          fields=["name", "full_name", "arrival_date", "departure_date", "status"])
	free = frappe.get_all("Room", filters={"property": gb.property, "service_status": "In Service"},
	                      fields=["name", "room_number", "room_type"], order_by="room_number asc")
	return {"group_booking": group_booking, "rooms": rooms, "unroomed": unroomed,
	        "free_rooms": [r for r in free if r.name not in {x["room"] for x in rooms}]}


@frappe.whitelist()
@require_perm("Group Booking", "read")
def team_lists(group_booking: str, date: str | None = None) -> dict:
	"""The day's lists: who arrives, who is in house, who leaves, who left."""
	gb = _stay(group_booking)
	date = str(getdate(date or _business_date(gb.property)))
	ms = frappe.get_all("Team Member", filters={"group_booking": group_booking}, fields=[
		"name", "full_name", "status", "arrival_date", "departure_date", "room", "left_at"])
	for x in ms:
		x.room_number = frappe.db.get_value("Room", x.room, "room_number") if x.room else None
	return {
		"date": date,
		"arriving": [x for x in ms if x.status == "Expected" and str(x.arrival_date) == date],
		"in_house": [x for x in ms if x.status == "In House"],
		"departing": [x for x in ms if x.status in ACTIVE and str(x.departure_date) == date],
		"departed": [x for x in ms if x.status == "Departed" and str(x.departure_date) == date],
		"expected": [x for x in ms if x.status == "Expected"],
	}


@frappe.whitelist()
@require_perm("Group Booking", "read")
def team_members(group_booking: str) -> list:
	_stay(group_booking)
	return frappe.get_all("Team Member", filters={"group_booking": group_booking}, fields=[
		"name", "full_name", "id_type", "id_number", "employee_no", "affiliation", "program",
		"arrival_date", "departure_date", "status", "room", "reservation", "guest", "replaces",
		"replaced_by", "personal_folio"], order_by="full_name asc")


# -------------------------------------------------------------- billing


def group_folio(group_booking: str) -> str:
	from kamra.folio import open_group_folio
	return open_group_folio(group_booking)


@frappe.whitelist(methods=["POST"])
@require_perm("Folio", "bill")
def member_folio(member: str) -> str:
	"""The trainee's own bill: personal purchases go here, never to the
	contracting party."""
	m = _member(member)
	if m.personal_folio and frappe.db.get_value("Folio", m.personal_folio, "status") == "Open":
		return m.personal_folio
	if not m.reservation:
		frappe.throw(_("Put {0} in a room first.").format(m.full_name))
	f = frappe.get_doc({"doctype": "Folio", "property": m.property, "reservation": m.reservation,
	                    "guest": m.guest, "guest_name": m.full_name, "bill_to_name": m.full_name,
	                    "billed_to_guest": 1, "folio_type": "Extra", "status": "Open",
	                    "opened_on": now_datetime()})
	f.insert(ignore_permissions=True)
	frappe.db.set_value("Team Member", member, "personal_folio", f.name)
	return f.name


def _members(group_booking: str) -> list:
	return [x for x in frappe.get_all("Team Member", filters={"group_booking": group_booking}, fields=[
		"name", "full_name", "status", "arrival_date", "departure_date", "arrived_at", "moved_on",
		"reservation", "room"]) if x.status != "Cancelled" and not (x.status == "Replaced" and not x.arrived_at)]


def _posted_minor(group_booking: str) -> int:
	folios = frappe.get_all("Folio", filters={"group_booking": group_booking, "folio_type": "Group"}, pluck="name")
	if not folios:
		return 0
	total = frappe.db.sql("""SELECT COALESCE(SUM(amount), 0) FROM `tabFolio Charge`
		WHERE parent IN %(f)s AND charge_type IN %(t)s""", {"f": folios, "t": CONTRACT_LINES})[0][0]
	return minor(flt(total))


@frappe.whitelist()
@require_perm("Group Booking", "read")
def contract_billing(group_booking: str) -> dict:
	"""What the team's contract comes to for the stay: the person-nights and
	room-nights, what the contract prices them at (reference), what the
	approved holidays exempt, what is due, and what is on the bill so far.
	The occupancy is not reduced by a holiday: the rooms and trainees stay."""
	gb = _stay(group_booking)
	c = frappe.get_doc("Group Contract", gb.group_contract)
	ms = _members(group_booking)
	exempt = exempt_nights(c, gb.team, gb.check_in_date, gb.check_out_date)
	full = c.exemption_scope == "Full package"
	basis = c.pricing_basis
	member_nights = exempt_member_nights = 0
	room_nights = exempt_room_nights = 0
	ref = ex = 0.0
	per_res: dict[str, set] = {}
	for m in ms:
		rt = frappe.db.get_value("Room", m.room, "room_type") if m.room else None
		rate = _rate_row(c, rt)
		acc, meal = flt(rate.accommodation_rate), flt(rate.meal_rate)
		nights = [n for n in _nights(m.arrival_date, m.departure_date) if _counts(m, n)]
		off = [n for n in nights if n in exempt]
		member_nights += len(nights)
		exempt_member_nights += len(off)
		if m.reservation:
			per_res.setdefault(m.reservation, set()).update(nights)
		if basis == "Per person per night":
			ref += len(nights) * (acc + meal)
			ex += len(off) * (acc + (meal if full else 0))
		elif basis == "Per room per night":
			ref += len(nights) * meal
			ex += len(off) * (meal if full else 0)
		elif basis == "Per person per day":
			last = getdate(m.departure_date)
			if c.day_rule == "Every day present, arrival day only":
				days = [str(getdate(n)) for n in nights]
			else:
				days = [str(getdate(add_days(m.arrival_date, i)))
				        for i in range(date_diff(last, m.arrival_date) + 1)]
			holidays = holiday_dates(c.name, gb.team, m.arrival_date, last)
			off_days = [d for d in days if d in holidays]
			ref += len(days) * (acc + meal)
			ex += len(off_days) * (acc + (meal if full else 0))
	for res, nights in per_res.items():
		room_nights += len(nights)
		off_rooms = len([n for n in nights if n in exempt])
		exempt_room_nights += off_rooms
		if basis == "Per room per night":
			rt = frappe.db.get_value("Reservation", res, "room_type")
			acc = flt(_rate_row(c, rt).accommodation_rate)
			ref += len(nights) * acc
			ex += off_rooms * acc
	if basis == "Lump sum":
		ref = flt(c.lump_sum_amount)
		rule = c.lump_sum_holiday_rule
		if rule == "Fixed deduction per exempt night":
			ex = len(exempt) * flt(c.lump_sum_deduction)
		elif rule == "Fixed deduction per exempt person-night":
			ex = exempt_member_nights * flt(c.lump_sum_deduction)
		ex = min(ex, ref)
	reference_minor, exempt_minor = minor(ref), minor(ex)
	return {
		"group_booking": group_booking, "contract": c.name, "pricing_basis": basis,
		"exemption_scope": c.exemption_scope, "night_rule": c.night_rule,
		"members": len(ms), "member_nights": member_nights,
		"billed_member_nights": member_nights - exempt_member_nights,
		"exempt_member_nights": exempt_member_nights,
		"room_nights": room_nights, "exempt_room_nights": exempt_room_nights,
		"reference_minor": reference_minor, "exempt_minor": exempt_minor,
		"due_minor": reference_minor - exempt_minor,
		"posted_minor": _posted_minor(group_booking),
		"exempt_dates": sorted(exempt),
	}


@frappe.whitelist(methods=["POST"])
@require_perm("Folio", "bill")
def post_contract_balance(group_booking: str) -> dict:
	"""Bring the team's bill to what the contract says is due: what the room
	nights did not post (a lump sum, the extra day of a per-day price) goes
	on the group's bill as one line, once. Posting it again posts only a
	difference."""
	gb = _stay(group_booking)
	b = contract_billing(group_booking)
	diff = b["due_minor"] - b["posted_minor"]
	if not diff:
		return {"posted_minor": 0, **b}
	from kamra.api import _post_folio_charge
	folio = group_folio(group_booking)
	_post_folio_charge(folio, "Rate Adjustment",
	                   _("Contract {0}: balance due by the contract").format(b["contract"]),
	                   diff / 100, gst_rate=flt(frappe.db.get_value("Group Contract", b["contract"], "gst_rate")),
	                   posting_date=_business_date(gb.property), rate_is_final=True,
	                   key=f"contract-balance:{group_booking}:{b['due_minor']}")
	frappe.db.set_value("Group Booking", group_booking, "contract_posted_minor",
	                    cint(gb.contract_posted_minor) + diff, update_modified=False)
	log_action("contract_balance_posted", "Group Booking", group_booking, gb.property,
	           rationale=f"{diff / 100:.2f}")
	return {"posted_minor": diff, **contract_billing(group_booking)}


@frappe.whitelist()
@require_perm("Group Booking", "read")
def team_report(group_booking: str, date: str | None = None) -> dict:
	"""One team's stay at a glance: planned and actual trainees, rooms,
	the day's meals due, the rooming and the contract."""
	gb = _stay(group_booking)
	date = str(getdate(date or _business_date(gb.property)))
	ms = _members(group_booking)
	present = [m for m in ms if _counts(m, date)]
	c = frappe.get_doc("Group Contract", gb.group_contract)
	cnb = date in exempt_nights(c, gb.team, date, add_days(date, 1))
	board = rooming(group_booking)
	billing = contract_billing(group_booking)
	folios = frappe.get_all("Folio", filters={"group_booking": group_booking, "folio_type": "Group"},
	                        fields=["name", "grand_total", "payments_total", "balance"])
	return {
		"group_booking": group_booking, "team": gb.team, "date": date,
		"planned_members": cint(gb.planned_members), "actual_members": len(ms),
		"rooms": len(board["rooms"]), "persons_tonight": len(present),
		"rooms_tonight": len({m.reservation for m in present if m.reservation}),
		"meals_due": {"date": date, "members": len(present),
		              "in_package": bool(_meal_plan(c, gb.property)),
		              "billed": not (cnb and c.exemption_scope == "Full package")},
		"contract": billing, "rooming": board["rooms"],
		"collections": {"billed": sum(flt(f.grand_total) for f in folios),
		                "paid": sum(flt(f.payments_total) for f in folios),
		                "balance": sum(flt(f.balance) for f in folios)},
	}


@frappe.whitelist()
@require_perm("Group Booking", "read")
def teams_overview(property: str, date: str | None = None) -> dict:
	"""The hotel's teams on a day: in house and expected, with trainees,
	rooms and what is due."""
	assert_property_access(property)
	date = str(getdate(date or _business_date(property)))
	out = {"date": date, "in_house": [], "expected": [], "totals": {"rooms": 0, "persons": 0}}
	for gb in frappe.get_all("Group Booking", filters={"property": property, "team": ("is", "set"),
	                                                   "status": ("!=", "Cancelled")},
	                         fields=["name", "team", "group_name", "check_in_date", "check_out_date",
	                                 "group_contract", "planned_members"], order_by="check_in_date asc"):
		ms = _members(gb.name)
		present = [m for m in ms if _counts(m, date)]
		row = {"group_booking": gb.name, "team": gb.team, "team_name": gb.group_name,
		       "check_in_date": str(gb.check_in_date), "check_out_date": str(gb.check_out_date),
		       "planned_members": cint(gb.planned_members), "members": len(ms),
		       "persons_tonight": len(present),
		       "rooms_tonight": len({m.reservation for m in present if m.reservation}),
		       "in_house": sum(1 for m in ms if m.status == "In House")}
		if getdate(gb.check_in_date) <= getdate(date) < getdate(gb.check_out_date):
			out["in_house"].append(row)
			out["totals"]["rooms"] += row["rooms_tonight"]
			out["totals"]["persons"] += row["persons_tonight"]
		elif getdate(gb.check_in_date) > getdate(date):
			out["expected"].append(row)
	return out
