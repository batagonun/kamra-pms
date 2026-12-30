"""What a hotel truly has on the day it goes live: the bookings to come, the
guests in house, the deposits, the companies' bills, the tills' floats and
the suppliers' bills. Entered from the hotel's own papers on its official
site before Go Live (kamra.migrate and kamra.golive read the files), and never
from the training.

The system manager types the statement's own totals, or says that there is
nothing to open with. Go Live stays shut while a count or a piaster differs
from what KAMRA holds. No other person's approval is asked for (decided 30
Dec 2026); the decision and the totals are kept with the start."""

from __future__ import annotations

import json
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, flt

from kamra import official_site as site
from kamra import site_tables as st

NONE, STATEMENT = "None", "Statement"
OPENING_PRICE = "opening"  # Reservation Night Rate.price_status: sold before Go Live
FREE = {"COMP": "Complimentary", "HU": "House Use"}  # the file's Stay Kind: a night nobody pays for
MEALS = {"RO": None, "EP": "EP", "BB": "CP", "CP": "CP", "HB": "MAP", "MAP": "MAP", "FB": "AP", "AP": "AP"}
LABELS = {
	"booking": "Bookings to come",
	"in_house": "Guests in house and their balances",
	"deposit": "Deposits on bookings",
	"security": "Refundable security deposits",
	"ar": "Company bills and credits",
	"float": "Cash floats",
	"vendor": "Supplier bills",
}


# ------------------------------------------------------------ when it may be entered

@contextmanager
def entry(property: str):
	"""Around each step that writes what a file holds. On an official site
	only before its start: afterwards there is no opening, only operation."""
	if site._tests_running():
		yield
		return
	k = site.kind()
	if k in (site.OFFICIAL, *site.READ_ONLY):
		frappe.throw(_("Opening balances are entered before Go Live, and this site is {0}.").format(_(k)),
		             title=_("Already started"))
	if k == site.PREPARING and property != frappe.db.get_single_value(site.DOCTYPE, "setup_property"):
		frappe.throw(_("{0} is not the hotel of this site.").format(property))
	was = frappe.flags.opening_entry
	frappe.flags.opening_entry = k == site.PREPARING
	try:
		yield
	finally:
		frappe.flags.opening_entry = was


# ------------------------------------------------------------ what the daily needs of a stay

def stay_terms(property: str, category: str, meal: str, company: str, sold_at: str,
               free: str, live: bool) -> tuple[dict, list[str]]:
	"""A booking row's guest category, meal plan and party, as KAMRA knows
	them. While a site is prepared a value that is not known, or a live stay
	with no category, stops the row: the daily counts by them. In any other
	import they are left out, as they were before the file had them."""
	strict = site.kind() == site.PREPARING and not site._tests_running()
	out, wrong = {"guest_category": None, "meal_plan": None, "company": None, "market_segment": None}, []
	free = (free or "").strip().upper()
	if free in FREE:
		out["market_segment"] = FREE[free]
	elif free:
		wrong.append(f"unknown stay kind '{free}' (COMP, HU or blank)")
	category, meal, company = (category or "").strip(), (meal or "").strip().upper(), (company or "").strip()
	if category:
		code = frappe.db.get_value("Entitlement Category", {"code": category.upper()}, "name") or \
			frappe.db.get_value("Entitlement Category", {"category_name": category}, "name")
		from kamra.entitlement_categories import available
		ok, why = available(code, property) if code else (False, f"unknown guest category '{category}'")
		if ok:
			out["guest_category"] = code
		else:
			wrong.append(why)
	elif live and free != "HU":
		wrong.append("no guest category")
	if free in FREE and flt(sold_at):
		wrong.append("a complimentary or house use stay has no price")
	if live and free not in FREE and not flt(sold_at):
		wrong.append("no total amount: write what the whole stay was sold at")
	if meal:
		plan = MEALS[meal] and frappe.db.get_value(
			"Meal Plan", {"property": property, "code": MEALS[meal], "disabled": 0}, "name") if meal in MEALS else ""
		if plan or meal in ("RO", "EP"):
			out["meal_plan"] = plan
		else:
			wrong.append(f"the hotel has no meal plan '{meal}'")
	if company:
		from kamra.golive import _find_company
		out["company"] = _find_company(company)
		if not out["company"]:
			wrong.append(f"unknown company '{company}' - import the companies file first")
	return out, wrong if strict else []


def price_as_sold(doc, category: str | None) -> None:
	"""The nights of a stay sold before the start: its category on each, and
	the price it was sold at, split evenly. The meals of its plan come out of
	the total first, so the daily keeps food apart from rooms."""
	total = flt(doc.amount_after_tax)
	if doc.market_segment in FREE.values():
		doc.meal_plan = None  # its meals are not billed either
		nights = (frappe.utils.getdate(doc.check_out_date) - frappe.utils.getdate(doc.check_in_date)).days
		doc.set("night_rates", [{"stay_date": frappe.utils.add_days(doc.check_in_date, i), "rate": 0, "gst_rate": 0,
		                         "meal_amount": 0, "entitlement_category": category, "price_scope": "Opening",
		                         "price_status": OPENING_PRICE} for i in range(max(nights, 1))])
		return
	if total <= 0 or doc.get("auto_price"):
		return
	from kamra.channel_manager import lock_channel_rates
	from kamra.pricing import extra_reading, meal_night_net
	nights = max((frappe.utils.getdate(doc.check_out_date) - frappe.utils.getdate(doc.check_in_date)).days, 1)
	shown = net = 0.0
	if doc.meal_plan:
		mp = frappe.db.get_value("Meal Plan", doc.meal_plan, ["price_per_adult", "price_per_child"], as_dict=True)
		shown = cint(doc.adults) * flt(mp.price_per_adult) + cint(doc.children) * flt(mp.price_per_child)
		net = round(float(meal_night_net(doc.property, mp, doc.adults or 1, doc.children or 0,
		                                 extra_reading(doc.property, None))), 6)
	room = round(total - shown * nights, 6)
	if room <= 0:
		frappe.throw(_("The total does not cover the meals of the plan for {0} night(s).").format(nights))
	lock_channel_rates(doc, room)
	from kamra.entitlement_engine import minor
	for r in doc.night_rates:
		sold = minor(flt(r.rate) + net)
		r.update({"meal_amount": net, "entitlement_category": category, "price_scope": "Opening",
		          "price_status": OPENING_PRICE, "agreed_minor": sold, "approved_minor": sold, "reference_minor": sold})


# ------------------------------------------------------------ the totals

def entered(property: str) -> dict:
	"""What KAMRA holds of the opening now, category by category."""
	from kamra import golive as g
	digits = g._digits(property)

	def of(values, count=None):
		values = list(values)
		return {"count": len(values) if count is None else count, "total": round(sum(values), digits) + 0.0}
	return {
		"booking": {"count": frappe.db.count("Reservation", {"property": property,
		                                                     "status": ("in", g.DEPOSIT_STATUSES)}), "total": None},
		"in_house": of(g._kamra_in_house(property).values(),
		               frappe.db.count("Reservation", {"property": property, "status": "Checked In"})),
		"deposit": of(g._kamra_deposits(property).values()),
		"security": of(g._kamra_deposits(property, held=True).values()),
		"ar": of(amount for _company, amount in g._kamra_ar(property).values()),
		"float": of(g._kamra_floats(property).values()),
		"vendor": of(g._kamra_vendor(property).values()),
	}


def _typed(totals, digits: int) -> dict:
	totals = frappe.parse_json(totals) if isinstance(totals, str) else dict(totals or {})
	out = {}
	for cat in LABELS:
		row = totals.get(cat) or {}
		count, total = row.get("count"), row.get("total")
		try:
			count, total = int(count or 0), None if cat == "booking" else float(total or 0)
		except (TypeError, ValueError):
			count = -1
		if count < 0 or (total is not None and (total != total or abs(total) > 1e12)):
			frappe.throw(_("Type the count and the total of: {0}.").format(_(LABELS[cat])))
		out[cat] = {"count": count, "total": None if total is None else round(total, digits)}
	return out


def gaps(property: str) -> list[str]:
	"""What stops the start as far as the opening goes, every reason at once."""
	from kamra import golive as g
	from kamra.localization import amount_text
	doc = frappe.get_doc(site.DOCTYPE)
	if doc.opening_choice not in (NONE, STATEMENT):
		return [_("the opening balances are not settled: type the statement's totals, or choose that there are none")]
	now, bad = entered(property), []
	declared = json.loads(doc.opening_totals or "{}")
	for cat, here in now.items():
		if doc.opening_choice == NONE:
			# a till's usual float is a setting, so it is not an opening balance until a statement says so
			if cat != "float" and here["count"]:
				bad.append(_("you chose no opening balances and KAMRA holds {0}: {1}").format(_(LABELS[cat]), here["count"]))
			continue
		said = declared.get(cat) or {"count": 0, "total": 0.0}
		if cat == "float" and not said["count"]:
			continue
		if said["count"] != here["count"]:
			bad.append(_("{0}: the statement has {1} and KAMRA {2}").format(_(LABELS[cat]), said["count"], here["count"]))
		if here["total"] is not None and not g._same(said["total"], here["total"], g._digits(property)):
			bad.append(_("{0}: the statement's total is {1} and KAMRA's {2}").format(
				_(LABELS[cat]), amount_text(property, said["total"]), amount_text(property, here["total"])))
	have = g._kamra_in_house(property)
	for r in frappe.get_all("Reservation", filters={"property": property, "status": "Checked In"},
	                        fields=["name", "guest_name"]):
		if r.name not in have:
			bad.append(_("{0} is in house and has no opening balance: add the row, even at 0").format(
				r.guest_name or r.name))
	return bad


def record(property: str) -> str:
	"""One line for the log of the start."""
	doc = frappe.get_doc(site.DOCTYPE)
	if doc.opening_choice == NONE:
		return "no opening balances"
	return "opening " + ", ".join(f"{c} {r['count']}" + ("" if r["total"] is None else f"/{r['total']}")
	                              for c, r in json.loads(doc.opening_totals or "{}").items() if r["count"])


# ------------------------------------------------------------ the system manager's steps

def _preparing(step: str) -> str:
	from kamra.start import _locked_kind, _system_manager
	_system_manager(step)
	if _locked_kind() != site.PREPARING:
		frappe.throw(_("The opening is settled on a site being prepared, before Go Live."))
	return frappe.db.get_single_value(site.DOCTYPE, "setup_property")


def view(property: str) -> dict:
	doc = frappe.get_doc(site.DOCTYPE)
	return {"choice": doc.opening_choice or "", "declared": json.loads(doc.opening_totals or "{}"),
	        "entered": entered(property), "labels": {c: _(v) for c, v in LABELS.items()}, "gaps": gaps(property)}


@frappe.whitelist(methods=["POST"])
def settle(choice: str, totals=None) -> dict:
	"""The statement's own totals, as typed from the paper, or that there are
	none. Kept even while they differ; the start is what waits."""
	from kamra.golive import _digits
	property = _preparing("settle_opening")
	if choice not in (NONE, STATEMENT):
		frappe.throw(_("Choose the statement or that there are no opening balances."))
	typed = _typed(totals, _digits(property)) if choice == STATEMENT else {}
	if choice == STATEMENT and not any(r["count"] for r in typed.values()):
		frappe.throw(_("The statement is empty. If there is nothing to open with, choose that there are none."))
	site.set_fields(opening_choice=choice, opening_totals=json.dumps(typed), opening_at=frappe.utils.now_datetime(),
	                opening_by=frappe.session.user)
	from kamra.savings import log_action
	log_action("opening_settled", "Property", property, property, rationale=record(property))
	return view(property)


@frappe.whitelist(methods=["POST"])
def start_over(password: str) -> dict:
	"""Take every opening entry off a site that has not started, to enter a
	corrected statement. The setup stays, and nothing real can be there: the
	site takes no operation before its start."""
	from kamra.start import _own_password
	property = _preparing("opening_start_over")
	_own_password(password)
	gone = {}
	for dt in sorted(st.OPERATION - st.LOGS):
		n = frappe.db.count(dt)
		if not n:
			continue
		gone[dt] = n
		for child in frappe.get_meta(dt).get_table_fields():
			frappe.db.delete(child.options, {"parenttype": dt})
		frappe.db.delete(dt)
	site.set_fields(opening_choice=None, opening_totals=None, opening_at=None, opening_by=None)
	from kamra.savings import log_action
	log_action("opening_started_over", "Property", property, property,
	           rationale=", ".join(f"{k} {v}" for k, v in gone.items())[:500] or "-")
	return view(property)
