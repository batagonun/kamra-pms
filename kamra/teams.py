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
CONTRACT_LINES = ("Room", "Meal Plan", "Rate Adjustment", "Discount", "Extra Guests", "Room Levy")


def _write(doc):
	"""Save a team record through its own step: the generic interfaces cannot
	(kamra.teams_guard)."""
	doc.flags.via_teams = True
	doc.flags.ignore_permissions = True
	return doc.insert() if doc.is_new() else doc.save()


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


def _sells_here(code: str, property: str) -> None:
	"""The contract category must be sold at the hotel on every path that
	books a team (review of 27 Dec 2026, 2.3): a category disabled at the
	hotel, or not listed for it, takes no new stay, room or approval."""
	from kamra.entitlement_categories import available
	ok, why = available(code, property)
	if not ok:
		frappe.throw(why, title=_("Category not sold here"))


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
		_write(doc)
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
	_write(doc)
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
	_write(doc)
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
	          "lump_sum_deduction", "exemption_scope", "night_rule", "no_show_rule", "early_departure_fee")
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
			doc.append("rates", {"room_type": r.get("room_type"), "occupancy": cint(r.get("occupancy")) or None,
			                     "meal_plan_code": r.get("meal_plan_code"),
			                     "accommodation_rate": flt(r.get("accommodation_rate")),
			                     "meal_rate": flt(r.get("meal_rate"))})
	if getdate(doc.valid_to) < getdate(doc.valid_from):
		frappe.throw(_("The contract ends before it starts."))
	_write(doc)
	if not doc.contract_no:
		doc.db_set("contract_no", doc.name, update_modified=False)
	log_action("group_contract_saved", "Group Contract", doc.name, doc.property,
	           rationale=doc.decision_ref or "", after_snapshot=_contract_snapshot(doc))
	return doc.name


def billed_as_listed(contract) -> bool:
	"""Does the contract bill a listed room or person that does not arrive
	(management decision, 28 Dec 2026: as the contract says)? A per-room
	contract approved before the term existed keeps billing its rooms as
	listed; a per-person one bills only who arrived (Batagonun, 27 Dec)."""
	rule = contract.get("no_show_rule")
	if rule:
		return rule == "Billed as listed"
	return contract.pricing_basis == "Per room per night"


def _contract_snapshot(doc) -> dict:
	return {"pricing_basis": doc.pricing_basis, "exemption_scope": doc.exemption_scope,
	        "night_rule": doc.night_rule, "lump_sum_amount": flt(doc.lump_sum_amount),
	        "lump_sum_holiday_rule": doc.lump_sum_holiday_rule, "day_rule": doc.day_rule,
	        "no_show_rule": doc.get("no_show_rule") or None,
	        "early_departure_fee": doc.get("early_departure_fee") or "None",
	        "rates": [{"room_type": r.room_type, "occupancy": cint(r.occupancy) or None,
	                   "meal_plan_code": r.meal_plan_code,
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
	seen = set()
	for r in doc.rates:
		key = (r.room_type or "", cint(r.occupancy))
		if key in seen:
			out.append(_("one price only for each room type and number of persons (two rows say {0})").format(
				" / ".join(str(x) for x in key if x) or _("every room type")))
		seen.add(key)
		if cint(r.occupancy) and basis not in ("Per person per night", "Per person per day"):
			out.append(_("a price by the number of persons only on a per-person contract"))
	if basis == "Per person per day" and not doc.day_rule:
		out.append(_("which days a per-day price counts"))
	# a room listed for the stay whose guest never comes: as the contract says,
	# never assumed (management decision, 28 Dec 2026)
	if basis == "Per room per night" and not doc.get("no_show_rule"):
		out.append(_("whether a listed room whose guest does not arrive is billed"))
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
	_sells_here(doc.category, doc.property)
	gaps = missing_terms(doc)
	if gaps:
		frappe.throw(_("The contract does not say: {0}. Complete it and approve it then.")
		             .format("; ".join(gaps)), title=_("Contract incomplete"))
	doc.status, doc.approved_by, doc.approved_on = "Approved", frappe.session.user, now_datetime()
	_write(doc)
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
		r.rates = [{"room_type": x.room_type, "occupancy": cint(x.occupancy) or None,
		            "accommodation_rate": flt(x.accommodation_rate),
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
	_write(doc)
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
	_write(doc)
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
	_write(doc)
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
	_sells_here(c.category, property)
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
		_write(m)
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


def _counts(m, night, planned: bool = False) -> bool:
	"""Does the trainee count on this night (in this room, when the member
	carries the windows of one room)? A replaced trainee who never arrived
	does not; a cancelled one never does."""
	if m.status == "Cancelled" or (m.status == "Replaced" and not m.arrived_at):
		return False
	d = getdate(night)
	if not getdate(m.arrival_date) <= d < getdate(m.departure_date):
		return False
	# a trainee is billed from arrival (Batagonun, 27 Dec 2026): one who has not
	# arrived counts only for nights still to come, never for a night already
	# closed; one who arrives late has the arrival moved to that day (check-in)
	if not planned and not m.get("arrived_at") and m.status == "Expected" and m.get("property"):
		bd = getdate(_business_date(m.property))
		# the night audit closes the business date: from then that night is over
		# too, and a trainee who did not come is not billed for it
		if d < bd or (d == bd and frappe.flags.get("kamra_closing_night")):
			return False
	windows = m.get("windows")
	if windows is None:
		return True
	return any(getdate(a) <= d < getdate(b or m.departure_date) for a, b in windows)


def _segments(m) -> list:
	"""The rooms the trainee slept in, in order: (reservation, room, first
	night, the day they left the room or None while still in it). A member
	recorded before the history existed has one segment from its booking."""
	rows = frappe.get_all("Team Member Room", filters={"parent": m.name, "parenttype": "Team Member"},
	                      fields=["name", "reservation", "room", "room_type", "date_from", "date_to"],
	                      order_by="date_from asc, idx asc")
	if rows:
		return rows
	if not m.get("reservation"):
		return []
	start = max(getdate(m.arrival_date), getdate(m.get("moved_on") or m.arrival_date))
	return [frappe._dict(name=None, reservation=m.reservation, room=m.room,
	                     room_type=frappe.db.get_value("Room", m.room, "room_type") if m.room else None,
	                     date_from=start, date_to=None)]


def _add_segment(member: str, reservation: str, room: str, date_from) -> None:
	n = frappe.db.count("Team Member Room", {"parent": member, "parenttype": "Team Member"})
	frappe.get_doc({"doctype": "Team Member Room", "parent": member, "parenttype": "Team Member",
	                "parentfield": "room_history", "idx": n + 1, "reservation": reservation, "room": room,
	                "room_type": frappe.db.get_value("Room", room, "room_type"), "date_from": str(date_from),
	                "moved_by": frappe.session.user, "moved_at": now_datetime()}).db_insert()


def _room_members(reservation: str) -> list:
	"""The trainees who sleep, or slept, in this room booking, each with the
	windows of nights spent in it: a trainee who moved keeps the nights of
	the old room there."""
	fields = ["name", "full_name", "status", "arrival_date", "departure_date", "arrived_at", "moved_on",
	          "guest", "id_type", "id_number", "reservation", "room", "property"]
	names = set(frappe.get_all("Team Member", filters={"reservation": reservation}, pluck="name"))
	names |= set(frappe.get_all("Team Member Room", filters={"reservation": reservation,
	                                                         "parenttype": "Team Member"}, pluck="parent"))
	out = []
	for m in frappe.get_all("Team Member", filters={"name": ("in", list(names) or [""])}, fields=fields):
		m.windows = [(s.date_from, s.date_to) for s in _segments(m) if s.reservation == reservation]
		if m.windows:
			out.append(m)
	return out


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
	gb = frappe.get_doc("Group Booking", m.group_booking)
	_rate_row(frappe.get_doc("Group Contract", gb.group_contract), frappe.db.get_value("Room", room, "room_type"))
	start = max(getdate(m.arrival_date), getdate(m.get("moved_on") or m.arrival_date))
	for night in _nights(start, m.departure_date):
		if sum(1 for x in others if _counts(x, night)) + 1 > cap:
			frappe.throw(_("Room {0} sleeps {1}; it is full on {2}.").format(r.room_number, cap, night),
			             title=_("Room full"))


def _rate_row(contract, room_type: str | None, persons: int | None = None):
	"""The contract's price for the room type: its own row, or the row the
	contract gives for every room type. Never another type's price (review of
	27 Dec 2026, 2.3): a room type the contract does not price is refused.

	A training team's contract prices the person in the room (Batagonun, 27
	Dec 2026). Where the contract also prices by how many share the room, the
	row for that number is taken; persons is the number listed in the room
	that night, so a trainee who has not come does not change the others'
	price. persons None only asks whether the type is priced at all."""
	if contract.pricing_basis == "Lump sum":
		return frappe._dict(accommodation_rate=0, meal_rate=0)
	rows = contract.rates or []
	order = [(room_type, persons), (room_type, 0), ("", persons), ("", 0)] if persons else []
	for want_type, want_occ in order:
		for r in rows:
			if (r.room_type or "") == (want_type or "") and cint(r.occupancy) == want_occ:
				if want_type or not r.room_type:
					return r
	if persons is None:
		for r in rows:
			if r.room_type and r.room_type == room_type:
				return r
		for r in rows:
			if not r.room_type:
				return r
	code = frappe.db.get_value("Room Type", room_type, "room_type_code") or room_type
	if persons and any(cint(r.occupancy) for r in rows):
		frappe.throw(_("Contract {0} has no price for {1} persons in room type {2}. Add it to a new contract, "
		               "or change the rooming.").format(contract.name, persons, code), title=_("No contract price"))
	frappe.throw(_("Contract {0} has no price for room type {1}. Add it to a new contract, or put the "
	               "trainee in a room type the contract prices.").format(contract.name, code),
		title=_("No contract price"))


def _by_persons(contract) -> bool:
	return any(cint(r.occupancy) for r in contract.rates or [])


def _listed_in(reservation: str | None, night) -> int | None:
	"""How many trainees the rooming list puts in the room that night."""
	if not reservation:
		return None
	return sum(1 for m in _room_members(reservation) if m.status != "Cancelled" and _counts(m, night, planned=True)) or None


def _night_price(contract, room_type, reservation, night):
	persons = _listed_in(reservation, night) if _by_persons(contract) else None
	return _rate_row(contract, room_type, persons)


def _meal_plan(contract, property: str) -> str | None:
	if not any(flt(r.meal_rate) > 0 for r in contract.rates or []):
		return None
	code = next((r.meal_plan_code for r in contract.rates if r.meal_plan_code), None)
	filters = {"property": property, "disabled": 0}
	if code:
		filters["code"] = code
	return frappe.db.get_value("Meal Plan", filters, "name", order_by="is_default desc")


def _inclusive_net(res, gross: float, kind: str, tax_pct: float) -> float:
	"""A team contract's price includes the service and the tax (Batagonun,
	27 Dec 2026, for team contracts only): the night's bill lines carry the
	net, and the service (the hotel's room levy, when it is a percentage) and
	the tax the folio adds on top come back to the contract's price. The order
	is the hotel's own (pricing.room_net_rate): the levy taxed, or not."""
	from decimal import Decimal

	from kamra.pricing import extra_net, levy_is_percent, levy_is_taxed
	if not gross:
		return 0.0
	if kind == "meals":
		from kamra.folio import _fnb_gst, booking_reading
		reading = dict(booking_reading(res), tax_included=True, levy_included=True)
		return round(float(extra_net(res.property, gross, _fnb_gst(res.property), reading)), 6)
	prop = frappe.get_cached_doc("Property", res.property)
	levy = Decimal(str(prop.get("room_levy_percent") or 0)) / 100 \
		if levy_is_percent(prop) and not res.get("levy_exempt") else Decimal(0)
	tax = Decimal(str(tax_pct or 0)) / 100
	g = Decimal(str(gross))
	net = g / ((1 + levy) * (1 + tax)) if levy_is_taxed(res.property) else g / (1 + tax + levy)
	return round(float(net), 6)


def _night_rows(res, gb, contract, members) -> list[dict]:
	"""The contract's price for each night of the room: what the night is
	worth by the contract (reference), what the holiday exempts and what is
	due, all at the contract's price, service and tax included. The bill
	lines (rate, meal_amount) carry the net of that price. A contractual
	holiday makes the night CNB: occupied, not billed."""
	from kamra.folio import _charge_posted
	exempt = exempt_nights(contract, gb.team, res.check_in_date, res.check_out_date)
	rate = _rate_row(contract, res.room_type)
	acc, meal = flt(rate.accommodation_rate), flt(rate.meal_rate)
	by_persons = _by_persons(contract)
	full = contract.exemption_scope == "Full package"
	old = {str(r.stay_date): r for r in res.get("night_rates") or []}
	rows = []
	for night in _nights(res.check_in_date, res.check_out_date):
		# on the bill already: the night's Room line is the record (posted_minor
		# carries the expected posting before the audit, so it is not)
		if not res.is_new() and night in old and _charge_posted(res.name, "Room", night):
			rows.append(old[night].as_dict())  # on the bill: as it was
			continue
		basis = contract.pricing_basis
		as_listed = billed_as_listed(contract)
		n = sum(1 for m in members if _counts(m, night, planned=as_listed and basis != "Per room per night"))
		if by_persons and basis != "Lump sum":
			listed_now = sum(1 for m in members if _counts(m, night, planned=True))
			rate = _rate_row(contract, res.room_type, listed_now or None)
			acc, meal = flt(rate.accommodation_rate), flt(rate.meal_rate)
		# a room priced as a room: billed as listed or only once its guest has
		# arrived, as the contract says (management decision, 28 Dec 2026)
		listed = sum(1 for m in members if _counts(m, night, planned=as_listed)) if basis == "Per room per night" else n
		cnb = night in exempt and listed > 0
		if basis == "Per room per night":
			room_ref, meals_ref = (acc if listed else 0), meal * n
		elif basis == "Lump sum":
			room_ref = meals_ref = 0
		else:  # per person per night or per day: each night is a person-night
			room_ref, meals_ref = acc * n, meal * n
		room_due = 0 if cnb else room_ref
		meals_due = 0 if (cnb and full) else meals_ref
		rows.append({
			"stay_date": night, "rate": _inclusive_net(res, room_due, "room", contract.gst_rate),
			"meal_amount": _inclusive_net(res, meals_due, "meals", contract.gst_rate),
			"gst_rate": flt(contract.gst_rate), "members": n,
			"billing_status": "CNB" if cnb else "Billable",
			"entitlement_category": contract.category, "price_scope": f"Contract {contract.name}",
			"components": json.dumps({"contract": {"room": room_due, "meals": meals_due,
			                                       "room_reference": room_ref, "meals_reference": meals_ref,
			                                       "inclusive": 1}}),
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
	starts = [max(getdate(m.arrival_date), getdate(a)) for m in members for a, _b in m.windows]
	ends = [min(getdate(m.departure_date), getdate(b or m.departure_date)) for m in members for _a, b in m.windows]
	if res.status == "Confirmed":
		res.check_in_date = min(starts)
	# a room never has fewer than one night (Reservation.validate_dates)
	res.check_out_date = max(max(ends), getdate(add_days(res.check_in_date, 1)))
	peak = max((sum(1 for m in members if _counts(m, n))
	            for n in _nights(res.check_in_date, res.check_out_date)), default=1)
	res.adults = max(peak, 1)
	res.meal_plan = _meal_plan(contract, res.property)
	res.auto_price = 0
	rows = _night_rows(res, gb, contract, members)
	res.set("night_rates", rows)
	# the contract's price includes service and tax: the stay's total is that price
	gross = sum(cint(r["agreed_minor"]) for r in rows) / 100
	base = sum(flt(r["rate"]) + flt(r["meal_amount"]) for r in rows)
	res.amount_before_tax, res.tax_amount, res.amount_after_tax = base, round(gross - base, 2), gross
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
	_sells_here(frappe.db.get_value("Group Contract", frappe.db.get_value(
		"Group Booking", m.group_booking, "group_contract"), "category"), m.property)
	_check_room(m, room)
	res = frappe.db.get_value("Reservation", {"group_booking": m.group_booking, "room": room,
	                                          "status": ("in", ("Confirmed", "Checked In"))}, "name")
	if not res:
		res = _new_room_booking(m, room)
	frappe.db.set_value("Team Member", member, {"reservation": res, "room": room})
	_add_segment(member, res, room, m.arrival_date)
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
	if getdate(bd) > getdate(m.arrival_date):
		# arrived late: billed from the day of arrival, the planned date kept in the log
		frappe.db.set_value("Team Member", member, "arrival_date", str(getdate(bd)))
		log_action("team_member_late_arrival", "Team Member", member, m.property, rationale=m.full_name,
		           before_snapshot={"arrival_date": str(m.arrival_date)}, after_snapshot={"arrival_date": str(bd)})
		_sync(m.reservation)
	member_folio(member)  # the trainee's own bill opens on arrival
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


def _move_segment(m, res: str, room: str) -> None:
	"""The history follows the move: a trainee in house leaves the old room
	on the move date and keeps the nights spent there; one who has not slept
	there yet simply has the room changed."""
	segs = _segments(m)
	open_seg = next((s for s in reversed(segs) if not s.date_to), None)
	start = getdate(m.get("moved_on") or m.arrival_date)
	if open_seg and open_seg.name is None:  # recorded before the history: write it now
		_add_segment(m.name, open_seg.reservation, open_seg.room, open_seg.date_from)
		open_seg = _segments(m)[-1]
	if open_seg and getdate(open_seg.date_from) < start:
		frappe.db.set_value("Team Member Room", open_seg.name, "date_to", str(start), update_modified=False)
		_add_segment(m.name, res, room, start)
	elif open_seg:
		frappe.db.set_value("Team Member Room", open_seg.name, {
			"reservation": res, "room": room, "room_type": frappe.db.get_value("Room", room, "room_type"),
			"moved_by": frappe.session.user, "moved_at": now_datetime()}, update_modified=False)
	else:
		_add_segment(m.name, res, room, max(getdate(m.arrival_date), start))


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
	_sells_here(frappe.db.get_value("Group Contract", frappe.db.get_value(
		"Group Booking", m.group_booking, "group_contract"), "category"), m.property)
	_check_room(m, room)
	res = frappe.db.get_value("Reservation", {"group_booking": m.group_booking, "room": room,
	                                          "status": ("in", ("Confirmed", "Checked In"))}, "name")
	if not res:
		res = _new_room_booking(m, room)
	frappe.db.set_value("Team Member", member, {"reservation": res, "room": room,
	                                            "moved_on": m.get("moved_on")})
	_move_segment(m, res, room)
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
	_write(new)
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
	        "free_rooms": [r for r in free if r.name not in {x["room"] for x in rooms}],
	        "business_date": str(_business_date(gb.property))}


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
	if not m.arrived_at:
		# the trainee's bill opens on arrival (Batagonun, 27 Dec 2026)
		frappe.throw(_("{0} has not arrived: the bill opens on arrival.").format(m.full_name))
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
		"reservation", "room", "property"]) if x.status != "Cancelled" and not (x.status == "Replaced" and not x.arrived_at)]


def _night_room(m, night) -> tuple[str | None, str | None]:
	"""The room booking and room type the trainee slept in on the night."""
	d = getdate(night)
	for s in _segments(m):
		if getdate(s.date_from) <= d < getdate(s.date_to or m.departure_date):
			return s.reservation, s.room_type or (frappe.db.get_value("Room", s.room, "room_type") if s.room else None)
	return None, None


def _posted_minor(group_booking: str) -> int:
	folios = frappe.get_all("Folio", filters={"group_booking": group_booking, "folio_type": "Group"}, pluck="name")
	if not folios:
		return 0
	# what the bill carries for the contract, its service and tax included,
	# as the contract's prices are (team contracts include them)
	total = frappe.db.sql("""SELECT COALESCE(SUM(amount + IFNULL(gst_amount, 0)), 0) FROM `tabFolio Charge`
		WHERE parent IN %(f)s AND charge_type IN %(t)s
		  AND IFNULL(void_reason, '') = ''""", {"f": folios, "t": CONTRACT_LINES})[0][0]
	return minor(flt(total))


def _adjusted(group_booking: str, statuses=("Approved",)) -> tuple[int, set]:
	"""The approved settlements of the stay: their total and the nights they
	settled (reservation|night)."""
	total, nights = 0, set()
	for a in frappe.get_all("Contract Adjustment", filters={"group_booking": group_booking,
	                                                         "status": ("in", statuses)},
	                        fields=["amount_minor", "nights"]):
		total += cint(a.amount_minor)
		nights |= set(json.loads(a.nights or "[]"))
	return total, nights


def _late_exempt(group_booking: str) -> list[dict]:
	"""Nights already on the bill as billable that an approved holiday now
	exempts. The night stays as it was billed; what it should not have
	cost is settled by an approved adjustment (review of 27 Dec 2026, 2.2)."""
	from kamra.folio import _charge_posted
	gb = frappe.get_doc("Group Booking", group_booking)
	c = frappe.get_doc("Group Contract", gb.group_contract)
	exempt = exempt_nights(c, gb.team, gb.check_in_date, add_days(gb.check_out_date, 1))
	full = c.exemption_scope == "Full package"
	out = []
	for res in frappe.get_all("Reservation", filters={"group_booking": group_booking,
	                                                  "status": ("not in", ("Cancelled", "No Show"))}, pluck="name"):
		for r in frappe.get_all("Reservation Night Rate", filters={"parent": res, "parenttype": "Reservation"},
		                        fields=["stay_date", "rate", "meal_amount", "billing_status", "components"]):
			night = str(r.stay_date)
			if r.billing_status == "CNB" or night not in exempt or not _charge_posted(res, "Room", night):
				continue
			# at the contract's price, as billed (service and tax included)
			gross = (json.loads(r.components or "{}") or {}).get("contract") or {}
			if gross:
				value = flt(gross.get("room")) + (flt(gross.get("meals")) if full else 0)
			else:  # a night priced before the contract carried its gross
				value = flt(r.rate) + (flt(r.meal_amount) if full else 0)
			if value:
				out.append({"key": f"{res}|{night}", "reservation": res, "night": night, "minor": minor(value)})
	return out


@frappe.whitelist()
@require_perm("Group Booking", "read")
def contract_billing(group_booking: str) -> dict:
	"""What the team's contract comes to for the stay, kept apart (review of
	27 Dec 2026, 2.2): the contract's value (reference), what the approved
	holidays exempt, what is due, what is on the bill, the approved
	settlements, and the holidays approved after their nights were billed
	that still wait for a settlement. Each night is priced at the room type
	the trainee slept in that night. The occupancy is not reduced by a
	holiday: the rooms and trainees stay."""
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
	as_listed = billed_as_listed(c)
	for m in ms:
		nights = [n for n in _nights(m.arrival_date, m.departure_date)
		          if _counts(m, n, planned=as_listed and basis != "Per room per night")]
		off = [n for n in nights if n in exempt]
		member_nights += len(nights)
		exempt_member_nights += len(off)
		if basis == "Per room per night":  # as listed, or as arrived: as the contract says
			for n in _nights(m.arrival_date, m.departure_date):
				if _counts(m, n, planned=as_listed):
					res = _night_room(m, n)[0]
					if res:
						per_res.setdefault(res, set()).add(n)
		for n in nights:
			res, rt = _night_room(m, n)
			if res and basis != "Per room per night":
				per_res.setdefault(res, set()).add(n)
			if basis in ("Per person per night", "Per room per night"):
				rate = _night_price(c, rt, res, n) if res else _rate_row(c, frappe.db.get_value(
					"Room", m.room, "room_type") if m.room else None) if basis != "Lump sum" else None
				acc, meal = flt(rate.accommodation_rate), flt(rate.meal_rate)
				if basis == "Per person per night":
					ref += acc + meal
					ex += (acc + (meal if full else 0)) if n in exempt else 0
				else:
					ref += meal
					ex += (meal if full else 0) if n in exempt else 0
		if basis == "Per person per day":
			first = _night_room(m, nights[0]) if nights else (None, None)
			rt = first[1] or (frappe.db.get_value("Room", m.room, "room_type") if m.room else None)
			rate = _night_price(c, rt, first[0], nights[0]) if nights else _rate_row(c, rt)
			acc, meal = flt(rate.accommodation_rate), flt(rate.meal_rate)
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
			acc = flt(_rate_row(c, frappe.db.get_value("Reservation", res, "room_type")).accommodation_rate)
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
	adjustments, settled = _adjusted(group_booking)
	posted_all = _posted_minor(group_booking)
	late = [x for x in _late_exempt(group_booking) if x["key"] not in settled]
	return {
		"group_booking": group_booking, "contract": c.name, "pricing_basis": basis,
		"exemption_scope": c.exemption_scope, "night_rule": c.night_rule,
		"no_show_rule": c.get("no_show_rule") or None, "billed_as_listed": int(as_listed),
		"prices_include_tax_and_service": 1,
		"members": len(ms), "member_nights": member_nights,
		"billed_member_nights": member_nights - exempt_member_nights,
		"exempt_member_nights": exempt_member_nights,
		"room_nights": room_nights, "exempt_room_nights": exempt_room_nights,
		"contract_value_minor": reference_minor,
		"reference_minor": reference_minor, "exempt_minor": exempt_minor,
		"due_minor": reference_minor - exempt_minor,
		# what the bill carries for the contract, without the approved settlements
		"posted_minor": posted_all - adjustments,
		"adjustments_minor": adjustments,
		"net_posted_minor": posted_all,
		"late_exempt_minor": sum(x["minor"] for x in late),
		"late_exempt_nights": [x["night"] for x in late],
		"exempt_dates": sorted(exempt),
	}


@frappe.whitelist()
@require_perm("Group Booking", "read")
def member_billing(member: str) -> dict:
	"""One trainee's stay, whatever rooms it took: the nights, the rooms in
	order, and what the contract makes due for that trainee (per-person
	pricing), with the trainee's link to the team, contract, party and hotel."""
	m = _member(member)
	gb = frappe.get_doc("Group Booking", m.group_booking)
	c = frappe.get_doc("Group Contract", gb.group_contract)
	exempt = exempt_nights(c, gb.team, m.arrival_date, m.departure_date)
	full = c.exemption_scope == "Full package"
	nights = [n for n in _nights(m.arrival_date, m.departure_date) if _counts(m, n)]
	due = 0.0
	for n in nights:
		res_n, rt = _night_room(m, n)
		rt = rt or (frappe.db.get_value("Room", m.room, "room_type") if m.room else None)
		if c.pricing_basis == "Per person per night":
			rate = _night_price(c, rt, res_n, n)
			acc, meal = flt(rate.accommodation_rate), flt(rate.meal_rate)
			due += 0 if (n in exempt and full) else (meal if n in exempt else acc + meal)
	return {"member": member, "team": gb.team, "group_booking": gb.name, "contract": c.name,
	        "contract_party": gb.company, "property": gb.property, "category": c.category,
	        "nights": len(nights), "exempt_nights": len([n for n in nights if n in exempt]),
	        "due_minor": minor(due) if c.pricing_basis == "Per person per night" else None,
	        "segments": [{"reservation": s.reservation, "room": s.room, "date_from": str(s.date_from),
	                      "date_to": str(s.date_to or m.departure_date)} for s in _segments(m)]}


@frappe.whitelist(methods=["POST"])
@require_perm("Group Booking", "manage_group")
def request_contract_adjustment(group_booking: str, reason: str) -> str:
	"""Ask for the settlement of nights billed before a holiday covering them
	was approved. The nights stay as billed; the settlement is one credit
	line, posted only when someone other than the one who asked approves it."""
	gb = _stay(group_booking)
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give the reason."))
	_total, taken = _adjusted(group_booking, ("Draft", "Approved"))
	items = [x for x in _late_exempt(group_booking) if x["key"] not in taken]
	if not items:
		frappe.throw(_("No billed night waits for a settlement."), title=_("Nothing to settle"))
	doc = frappe.get_doc({"doctype": "Contract Adjustment", "property": gb.property, "group_booking": gb.name,
	                      "group_contract": gb.group_contract, "amount_minor": -sum(x["minor"] for x in items),
	                      "nights": json.dumps([x["key"] for x in items]), "reason": reason.strip(),
	                      "status": "Draft", "prepared_by": frappe.session.user, "prepared_on": now_datetime()})
	_write(doc)
	log_action("contract_adjustment_requested", "Contract Adjustment", doc.name, gb.property,
	           rationale=reason.strip(), after_snapshot={"amount_minor": doc.amount_minor,
	                                                     "nights": [x["night"] for x in items]})
	return doc.name


def _settle_lines(doc, posting) -> None:
	"""The settlement's credit lines on the team's bill, one set per night it
	settles, each against the room booking and night it corrects (the way
	KAMRA posts any later change to a charged night: folio.post_rate_lines).
	At the contract's price, service and tax included, as the night was
	billed: the room's net with the contract's tax, its service line, and the
	package meals' net with the hotel's food tax when the holiday exempts the
	whole package."""
	from kamra.folio import _fnb_gst, post_rate_lines
	c = frappe.get_doc("Group Contract", doc.group_contract)
	full = c.exemption_scope == "Full package"
	prop = frappe.get_cached_doc("Property", doc.property)
	from kamra.pricing import levy_is_percent, levy_is_taxed
	pct = flt(prop.get("room_levy_percent")) if levy_is_percent(prop) else 0
	folio = group_folio(doc.group_booking)
	by_res: dict = {}
	for key in json.loads(doc.nights or "[]"):
		res_name, night = key.split("|")
		row = frappe.db.get_value("Reservation Night Rate", {"parent": res_name, "parenttype": "Reservation",
		                                                     "stay_date": night}, ["components"], as_dict=True)
		gross = (json.loads((row or {}).get("components") or "{}") or {}).get("contract") or {}
		res = frappe.get_doc("Reservation", res_name)
		room_net = _inclusive_net(res, flt(gross.get("room")), "room", c.gst_rate)
		lines = by_res.setdefault(res_name, [])
		label = _("Contract {0}: holiday approved after billing, settlement {1}").format(c.name, doc.name)
		lines.append({"folio": folio, "night": night, "description": label, "amount": -room_net,
		              "gst_rate": flt(c.gst_rate)})
		levy = round(room_net * pct / 100, 6) if pct and not res.get("levy_exempt") else 0
		if levy:
			lines.append({"folio": folio, "night": night, "description": label, "charge_type": "Room Levy",
			              "amount": -levy, "gst_rate": flt(c.gst_rate) if levy_is_taxed(doc.property) else 0})
		if full and flt(gross.get("meals")):
			lines.append({"folio": folio, "night": night, "description": label + " (meals)",
			              "amount": -_inclusive_net(res, flt(gross.get("meals")), "meals", c.gst_rate),
			              "gst_rate": _fnb_gst(doc.property)})
	for res_name, lines in by_res.items():
		post_rate_lines(frappe.get_doc("Reservation", res_name), lines)


@frappe.whitelist(methods=["POST"])
@require_perm("Folio", "bill")
def approve_contract_adjustment(name: str) -> dict:
	doc = frappe.get_doc("Contract Adjustment", name)
	assert_property_access(doc.property)
	_approver(doc.prepared_by)
	if doc.status != "Draft":
		frappe.throw(_("Settlement {0} is {1}.").format(name, doc.status))
	posting = _business_date(doc.property)
	key = f"contract-adjustment:{name}"
	_settle_lines(doc, posting)
	doc.status, doc.approved_by, doc.approved_on = "Approved", frappe.session.user, now_datetime()
	doc.posting_date, doc.charge_key = posting, key
	_write(doc)
	log_action("contract_adjustment_approved", "Contract Adjustment", name, doc.property,
	           rationale=doc.reason, after_snapshot={"amount_minor": doc.amount_minor})
	return {"adjustment": name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("Folio", "bill")
def reject_contract_adjustment(name: str, reason: str) -> dict:
	doc = frappe.get_doc("Contract Adjustment", name)
	assert_property_access(doc.property)
	_approver(doc.prepared_by)
	if doc.status != "Draft" or len((reason or "").strip()) < 3:
		frappe.throw(_("A draft settlement is rejected with the reason."))
	doc.status = "Rejected"
	_write(doc)
	log_action("contract_adjustment_rejected", "Contract Adjustment", name, doc.property, rationale=reason)
	return {"adjustment": name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
@require_perm("Folio", "bill")
def post_contract_balance(group_booking: str) -> dict:
	"""Bring the team's bill to what the contract says is due: what the room
	nights did not post (a lump sum, the extra day of a per-day price) goes
	on the group's bill as one line, once. Posting it again posts only a
	difference."""
	return _post_balance(group_booking)


def _post_balance(group_booking: str, target_minor: int | None = None, why: str = "") -> dict:
	"""Post on the group's bill what brings it to target_minor (the whole due
	when None). A share (target given) never posts back: a bill already at or
	above it is left as it is."""
	gb = _stay(group_booking)
	b = contract_billing(group_booking)
	target = b["due_minor"] if target_minor is None else min(int(target_minor), b["due_minor"])
	diff = target - b["net_posted_minor"]
	if not diff or (target_minor is not None and diff < 0):
		return {**b, "posted_now_minor": 0}
	from kamra.folio import post_rate_lines
	folio = group_folio(group_booking)
	tax = flt(frappe.db.get_value("Group Contract", b["contract"], "gst_rate"))
	res = frappe.get_all("Reservation", filters={"group_booking": group_booking,
	                                              "status": ("not in", ("Cancelled", "No Show"))},
	                     pluck="name", order_by="check_in_date asc", limit=1)
	if not res:
		frappe.throw(_("The team's stay has no room yet."))
	label = why or _("balance due by the contract")
	# the difference is at the contract's price, tax included: the line carries its net
	post_rate_lines(frappe.get_doc("Reservation", res[0]), [{
		"folio": folio, "night": _business_date(gb.property),
		"description": _("Contract {0}: {1}").format(b["contract"], label),
		"amount": round(diff / 100 / (1 + tax / 100), 6), "gst_rate": tax}])
	frappe.db.set_value("Group Booking", group_booking, "contract_posted_minor",
	                    cint(gb.contract_posted_minor) + diff, update_modified=False)
	log_action("contract_balance_posted", "Group Booking", group_booking, gb.property,
	           rationale=f"{diff / 100:.2f} {label}")
	# what this call posted, apart from posted_minor (what the bill carries)
	return {**contract_billing(group_booking), "posted_now_minor": diff}


def lump_sum_postings(property: str, business_date) -> list[dict]:
	"""The night audit's step for contracts at a lump sum (management decision,
	28 Dec 2026: posted at the end of each month and on departure). On the
	last night of a month the bill is brought to the share of the sum for the
	nights stayed so far; on the stay's last night the rest is posted. A
	settlement approved later still goes through the adjustment path."""
	bd = getdate(business_date)
	month_end = getdate(add_days(bd, 1)).day == 1
	out = []
	rows = frappe.get_all("Group Booking", filters={
		"property": property, "group_contract": ("is", "set"),
		"check_in_date": ("<=", bd), "check_out_date": (">=", add_days(bd, -31))},
		fields=["name", "group_contract", "check_in_date"])
	for gb in rows:
		if frappe.db.get_value("Group Contract", gb.group_contract, "pricing_basis") != "Lump sum":
			continue
		live = frappe.get_all("Reservation", filters={
			"group_booking": gb.name, "status": ("in", ("Confirmed", "Checked In", "Checked Out"))},
			fields=["check_in_date", "check_out_date", "status"])
		if not live:
			continue
		first = min(getdate(r.check_in_date) for r in live)
		out_date = max(getdate(r.check_out_date) for r in live)
		departed = bd >= getdate(add_days(out_date, -1)) or all(r.status == "Checked Out" for r in live)
		if not departed and not month_end:
			continue
		try:
			if departed:
				done = _post_balance(gb.name, why=_("lump sum, on departure"))
			else:
				total = max(date_diff(out_date, first), 1)
				stayed = min(date_diff(bd, first) + 1, total)
				b = contract_billing(gb.name)
				share = round(b["due_minor"] * stayed / total)
				done = _post_balance(gb.name, share, _("lump sum, {0} of {1} nights to month end").format(stayed, total))
		except Exception:
			frappe.log_error(title=f"Night audit: lump sum of {gb.name} not posted")
			continue
		if done["posted_now_minor"]:
			out.append({"group_booking": gb.name, "posted_minor": done["posted_now_minor"],
			            "when": "departure" if departed else "month end"})
	return out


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
	in_house = [m for m in present if m.status == "In House"]
	return {
		"group_booking": group_booking, "team": gb.team, "date": date,
		# contracted (the team's planned number), listed, still expected, in house,
		# and those who actually came (in house or left): never mixed (review 2.1)
		"planned_members": cint(gb.planned_members), "contracted_members": cint(gb.planned_members),
		"listed_members": len(ms), "expected_members": sum(1 for m in ms if m.status == "Expected"),
		"present_members": sum(1 for m in ms if m.status == "In House"),
		"actual_members": sum(1 for m in ms if m.arrived_at),
		"persons_in_house": len(in_house), "persons_billed_basis": len(present),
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


@frappe.whitelist()
@require_perm("Group Booking", "read")
def meals_due(property: str, date: str | None = None) -> dict:
	"""The kitchen's list for the day (review of 27 Dec 2026, priority 2): each
	team in house with the meals its contract gives, how many persons eat, and
	whether the meals are billed or exempt by a contractual holiday. Counts
	only: no names or ID numbers leave the front office for the kitchen."""
	assert_property_access(property)
	date = str(getdate(date or _business_date(property)))
	rows, totals = [], {"B": [0, 0], "L": [0, 0], "D": [0, 0]}
	split = {"BB": "B", "HB": "BD", "FB": "BLD", "AP": "BLD"}
	for gb in frappe.get_all("Group Booking", filters={"property": property, "team": ("is", "set"),
	                                                   "status": ("!=", "Cancelled"), "check_in_date": ("<=", date),
	                                                   "check_out_date": (">", date)},
	                         fields=["name", "team", "group_name", "group_contract"], order_by="group_name asc"):
		c = frappe.get_doc("Group Contract", gb.group_contract)
		plan = _meal_plan(c, property)
		code = (frappe.db.get_value("Meal Plan", plan, "code") or "").upper() if plan else ""
		ms = _members(gb.name)
		counted = [m for m in ms if _counts(m, date)]
		in_house = [m for m in counted if m.status == "In House"]
		exempt = date in exempt_nights(c, gb.team, date, add_days(date, 1)) and c.exemption_scope == "Full package"
		meals = split.get(code, "")
		row = {"group_booking": gb.name, "team": gb.team, "team_name": gb.group_name, "meal_plan": code or None,
		       "meals": list(meals), "persons_listed": len(counted), "persons_in_house": len(in_house),
		       "billing": "Exempt" if exempt else "Billed", "unknown_split": bool(code and not meals)}
		rows.append(row)
		for meal in meals:
			totals[meal][1 if exempt else 0] += len(counted)
	return {"date": date, "teams": rows,
	        "totals": {k: {"billed": v[0], "exempt": v[1]} for k, v in totals.items()}}
