"""Go Live: the hotel's real operation starts (go-live plan, 30 Dec 2026).

The system manager alone decides it, in WAFY, and WAFY writes the start file:
the start's own number (GL-0001), its night, the first daily's number and the
rooms. Here the system manager opens that file on the hotel's official site
and presses Go Live once, with their own password. The night and the number
come from the file and are typed nowhere, so the two programs cannot differ.
The button is gone for good after it: what makes it go is the start itself.

A start is undone only before anything real is recorded. KAMRA looks, closes
the site in the same step and signs a certificate that it never operated,
which is what WAFY needs to undo it on its side. That no daily arrived proves
nothing."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate, now_datetime

from kamra import official_site as site
from kamra import signed_file
from kamra import site_tables as st

START_FILE, CERTIFICATE = "WAFY-START-1", "KAMRA-NO-OPERATION-1"
START_NO = re.compile(r"GL-[0-9]{4,6}")
KEY_FIELD = "signing_key"
TRIES, WAIT = 5, 600
WHY = {"not a file of this kind": "This is not a start file.",
       "not whole": "The file is not whole.",
       "signed by another program": "The file was not signed by the WAFY whose code is on this site.",
       "changed after it was signed": "The file was changed after WAFY signed it."}


# ------------------------------------------------------------ who and how

def _system_manager(step: str) -> None:
	"""The highest role alone, whatever the screen shows; an attempt by any
	other is kept in the log though it is refused."""
	from kamra.authz import IT_ADMIN
	if getattr(frappe.local, "request", None):
		frappe.local.lang = "ar"  # the screen is in Arabic whatever this user reads elsewhere
	if set(IT_ADMIN) & set(frappe.get_roles()):
		return
	from kamra.savings import log_action
	log_action("go_live_refused", site.DOCTYPE, site.DOCTYPE, rationale=f"{step}: {frappe.session.user}",
	           approval_status="Rejected")
	frappe.db.commit()  # nosemgrep -- the refusal below would undo the note of it
	frappe.throw(_("Only the system manager does this."), frappe.PermissionError)


def _own_password(password: str) -> None:
	from frappe.utils.password import check_password
	key = f"kamra_go_live_tries:{frappe.session.user}"
	if cint(frappe.cache.get_value(key)) >= TRIES:
		frappe.throw(_("Too many wrong passwords. Try again in ten minutes."))
	try:
		check_password(frappe.session.user, password or "", delete_tracker_cache=False)
	except frappe.AuthenticationError:
		frappe.cache.set_value(key, cint(frappe.cache.get_value(key)) + 1, expires_in_sec=WAIT)
		frappe.local.response.pop("http_status_code", None)
		frappe.throw(_("The password is wrong."))
	frappe.cache.delete_value(key)


def _locked_kind() -> str:
	"""The site's kind as it is now, held until this step ends: a payment and
	a cancellation at the same moment go one after the other."""
	row = frappe.db.sql("SELECT value FROM `tabSingles` WHERE doctype = %s AND field = 'kind' FOR UPDATE", site.DOCTYPE)
	return (row[0][0] if row else "") or ""


# ------------------------------------------------------------ the two short codes

def _own_key() -> str:
	from frappe.utils.password import get_decrypted_password, set_encrypted_password
	pem = get_decrypted_password(site.DOCTYPE, site.DOCTYPE, KEY_FIELD, raise_exception=False)
	if not pem:
		pem = signed_file.new_key()
		set_encrypted_password(site.DOCTYPE, site.DOCTYPE, pem, KEY_FIELD)
	return pem


@frappe.whitelist(methods=["POST"])
def exchange_codes(wafy_code: str) -> dict:
	"""Once for each hotel, while its official site is prepared: WAFY's short
	code is typed here and this site's is typed in WAFY."""
	_system_manager("exchange_codes")
	if _locked_kind() != site.PREPARING:
		frappe.throw(_("The codes are exchanged on a site being prepared."))
	code = signed_file.typed_code(wafy_code)
	if not code:
		frappe.throw(_("WAFY's code is 16 letters and digits. Copy it again from WAFY."))
	ours = signed_file.code_of(_own_key())
	if code == ours:
		frappe.throw(_("This is this site's own code. Type the one WAFY shows."))
	site.set_fields(wafy_code=code)
	from kamra.savings import log_action
	log_action("go_live_codes", site.DOCTYPE, site.DOCTYPE, rationale=f"WAFY {code}, KAMRA {ours}")
	return {"wafy_code": code, "kamra_code": ours}


# ------------------------------------------------------------ the start file

def directory(property: str) -> list[list[str]]:
	"""Every room as [the code the daily prints, WAFY's code of its type], in
	the order of the codes."""
	from kamra.hotel_daily_u import printed_code, room_types
	types = room_types(property)
	rows = frappe.get_all("Room", filters={"property": property}, fields=["name", "room_number", "daily_code", "room_type"])
	return sorted([printed_code(r), types[r.room_type].central if r.room_type in types else ""] for r in rows)


def directory_hash(rooms: list) -> str:
	"""SHA-256 of a line for each room, CODE|TYPE, in the order of the codes'
	bytes, each line ended by a line feed."""
	return hashlib.sha256("".join(f"{c}|{t}\n" for c, t in sorted(rooms)).encode()).hexdigest()


def room_differences(ours: list, theirs: list) -> list[str]:
	a, b = dict(ours), dict(theirs)
	return ([_("room {0} is in WAFY and not here").format(c) for c in sorted(set(b) - set(a))]
	        + [_("room {0} is here and not in WAFY").format(c) for c in sorted(set(a) - set(b))]
	        + [_("room {0} is of type {1} here and {2} in WAFY").format(c, a[c] or "-", b[c] or "-")
	           for c in sorted(set(a) & set(b)) if a[c] != b[c]])


def _content(text: str) -> tuple[dict, str]:
	code = frappe.db.get_single_value(site.DOCTYPE, "wafy_code")
	if not code:
		frappe.throw(_("Type WAFY's short code on this site first."))
	try:
		c, digest = signed_file.read(text, START_FILE, code)
	except signed_file.NotSound as e:
		frappe.throw(_(WHY[str(e)]), title=_("Start file refused"))
	try:
		night = str(getdate(c["start_night"]))
		rooms = [[str(a), str(b)] for a, b in c["rooms"]]
		sound = (START_NO.fullmatch(c["start"]) and night == c["start_night"] and re.fullmatch(r"[0-9]{6}", c["first_number"])
		         and cint(c["first_number"]) >= 1 and len(dict(rooms)) == len(rooms) == c["rooms_count"]
		         and directory_hash(rooms) == c["rooms_sha256"] and isinstance(c["hotel"], str))
	except (KeyError, TypeError, ValueError, frappe.ValidationError):
		sound = False
	if not sound:
		frappe.throw(_("The start file does not hold what a start needs. Issue it again from WAFY."))
	return {**c, "rooms": rooms}, digest


def _against(c: dict, property: str) -> list[str]:
	"""What stops this start here, every reason at once."""
	from kamra.hotel_daily_u1 import _cairo
	from kamra.hotel_daily_u2 import LAYOUT, SPEC_REV, readiness
	from kamra.settings import get_setting
	bad = []
	code = str(get_setting(property, "central_property_code") or "")
	if c["hotel"] != code:
		bad.append(_("the file is for the hotel {0} and this one is {1}").format(c["hotel"], code or "-"))
	if (c.get("spec"), c.get("layout")) != (SPEC_REV, LAYOUT):
		bad.append(_("the file is for the daily {0} {1} and this site issues {2} {3}").format(
			c.get("spec"), c.get("layout"), SPEC_REV, LAYOUT))
	if _cairo(now_datetime())[:10] < c["start_night"]:
		bad.append(_("the start is on {0} and that day has not come").format(c["start_night"]))
	from kamra.opening import gaps
	return bad + room_differences(directory(property), c["rooms"]) + readiness(property)["errors"] + gaps(property)


def _summary(c: dict, property: str) -> dict:
	return {"start": c["start"], "start_night": c["start_night"], "first_number": c["first_number"], "property": property,
	        "hotel": c["hotel"], "rooms": len(c["rooms"]), "decided_by": c.get("decided_by"), "decided_at": c.get("decided_at"),
	        "trial_nights": c.get("trial_nights")}


@frappe.whitelist(methods=["POST"])
def look(start_file: str) -> dict:
	"""What the file says and what stops it, before the button is pressed."""
	_system_manager("look")
	c, digest = _content(start_file)
	doc = frappe.get_doc(site.DOCTYPE)
	if doc.start_no:
		same = doc.start_sha256 == digest
		return {**_summary(c, doc.setup_property), "already": same,
		        "problems": [] if same else [_("this site already started with {0}").format(doc.start_no)]}
	return {**_summary(c, doc.setup_property), "already": False, "problems": _against(c, doc.setup_property)}


@frappe.whitelist(methods=["POST"])
def go_live(start_file: str, password: str) -> dict:
	"""The button. All of it happens or none does."""
	_system_manager("go_live")
	_own_password(password)
	was = _locked_kind()
	c, digest = _content(start_file)
	doc = frappe.get_doc(site.DOCTYPE)
	if doc.start_no:
		if was == site.OFFICIAL and doc.start_sha256 == digest:
			return {**_summary(c, doc.setup_property), "already": True, "training": doc.training_state}
		frappe.throw(_("This site already started with {0}.").format(doc.start_no), title=_("Already started"))
	if was != site.PREPARING:
		frappe.throw(_("A hotel starts on its official site, once its setup is there."))
	property = doc.setup_property
	bad = _against(c, property)
	if bad:
		frappe.throw(_("The hotel cannot start: {0}.").format("; ".join(bad[:20])), title=_("Not ready"))
	numbering = frappe.get_doc({"doctype": "Hotel Daily Numbering", "property": property,
	                            "start_no": cint(c["first_number"]), "start_night": c["start_night"],
	                            "source_ref": c["start"]})
	numbering.flags.via_opening = numbering.flags.via_go_live = True
	numbering.insert(ignore_permissions=True)
	frappe.db.set_value("Property", property, "business_date", c["start_night"], update_modified=False)
	at = now_datetime()
	site.set_kind(site.OFFICIAL, start_no=c["start"], start_night=c["start_night"], first_number=c["first_number"],
	              start_sha256=digest, start_file=start_file, opened_at=at, opened_by=frappe.session.user,
	              trial_nights=cint(c.get("trial_nights")))
	from kamra.opening import record
	from kamra.savings import log_action
	log_action("go_live", "Property", property, property,
	           rationale=f"{c['start']}, {c['start_night']}, {c['first_number']}, {digest[:16]}, {record(property)}"[:500])
	frappe.clear_cache()
	frappe.db.after_commit.add(close_training)
	return {**_summary(c, property), "already": False}


# ------------------------------------------------------------ the training site beside it

def _there(name: str, job, *args) -> None:
	"""One step on the training site, in a connection of its own: a thread has
	its own site, user and transaction."""
	out: list = []

	def run():
		try:
			frappe.init(name, force=True)
			frappe.connect()
			frappe.set_user("Administrator")
			job(*args)
			frappe.db.commit()  # nosemgrep -- its own connection to its own database
		except Exception as e:
			out.append(e)
		finally:
			frappe.destroy()
	t = threading.Thread(target=run)
	t.start()
	t.join()
	if out:
		raise out[0]


def beside(name: str | None) -> bool:
	"""Whether that is another site of this same machine."""
	return bool(name) and re.fullmatch(r"[A-Za-z0-9._-]+", name) is not None and name != frappe.local.site and \
		os.path.exists(os.path.join(frappe.local.sites_path, name, "site_config.json"))


def _shut(start: str, property: str) -> None:
	if site.kind() == site.ARCHIVE and frappe.db.get_single_value(site.DOCTYPE, "start_no") == start:
		return
	others = frappe.get_all("Property", filters={"name": ("!=", property), "disabled": 0}, pluck="name")
	if others or not frappe.db.exists("Property", property):
		raise frappe.ValidationError(_("The training site is not this hotel's alone: {0}.").format(", ".join(others) or "-"))
	site.make_archive(start)


def _reopen(start: str) -> None:
	if site.kind() == site.ARCHIVE and frappe.db.get_single_value(site.DOCTYPE, "start_no") == start:
		site.set_kind(site.TRAINING, start_no=None, archive_checks=None)


def _to_training(job, done: str, *args) -> str:
	doc = frappe.get_doc(site.DOCTYPE)
	if not beside(doc.training_site):
		state = "Not on this machine"
	else:
		try:
			_there(doc.training_site, job, doc.start_no, *args)
			state = done
		except Exception as e:
			frappe.log_error(title="Go Live: the training site")
			state = f"Not done: {e}"[:140]
	site.set_fields(training_state=state)
	frappe.db.commit()  # nosemgrep -- runs after the start's own commit
	return state


def close_training() -> str:
	return _to_training(_shut, "Archived", frappe.db.get_single_value(site.DOCTYPE, "setup_property"))


def open_training() -> str:
	return _to_training(_reopen, "Training again")


@frappe.whitelist(methods=["POST"])
def try_training_again() -> str:
	"""The start stands whatever happened to the training site; this closes, or
	after a cancellation opens, the training site that could not be reached."""
	_system_manager("try_training_again")
	k = site.kind()
	if k not in (site.OFFICIAL, site.CANCELLED):
		frappe.throw(_("There is nothing to do for the training site."))
	return close_training() if k == site.OFFICIAL else open_training()


# ------------------------------------------------------------ undoing a start

def first_operation(since) -> dict | None:
	"""The first real thing recorded or changed after the site opened, read
	past this transaction's own view, so what another one has just written
	counts. What the opening brought in before is setup."""
	first = None
	for dt in sorted(st.OPERATION - st.LOGS - st.BY_ITSELF):
		for r in frappe.db.sql(f"""SELECT name, GREATEST(creation, modified) FROM `tab{dt}`
				WHERE creation > %s OR modified > %s ORDER BY 2 LIMIT 1 LOCK IN SHARE MODE""", (since, since)):  # noqa: S608 -- a name from our list
			if not first or r[1] < first["at"]:
				first = {"table": dt, "name": r[0], "at": r[1]}
	return first


@frappe.whitelist(methods=["POST"])
def cancel_start(reason: str, password: str) -> dict:
	"""Undo the start, or say what stops it. Either way the answer is a signed
	file for WAFY, which cancels only on a certificate that nothing was
	recorded. The site is closed in the same step and is kept."""
	_system_manager("cancel_start")
	reason = " ".join((reason or "").split())
	if len(reason) < 5:
		frappe.throw(_("Write why the start is cancelled."))
	_own_password(password)
	if _locked_kind() != site.OFFICIAL:
		frappe.throw(_("There is no start to cancel on this site."))
	from kamra.hotel_daily import _user_code, _utc
	from kamra.savings import log_action
	doc = frappe.get_doc(site.DOCTYPE)
	first = first_operation(get_datetime(doc.opened_at))
	code = json.loads(json.loads(doc.start_file)["content"])["hotel"]
	content = {"start": doc.start_no, "hotel": code, "start_night": str(doc.start_night), "start_sha256": doc.start_sha256,
	           "opened_at": _utc(doc.opened_at), "checked_at": _utc(now_datetime()), "result": "OPERATED" if first else "NONE",
	           "first": {"kind": first["table"], "at": _utc(first["at"])} if first else None,
	           "asked_by": _user_code(frappe.session.user), "reason": reason[:500]}
	file = signed_file.sign(CERTIFICATE, content, _own_key())
	log_action("go_live_cancel_refused" if first else "go_live_cancelled", "Property", doc.setup_property, doc.setup_property,
	           rationale=f"{doc.start_no}: {reason[:200]}" + (f" | {first['table']} {first['at']}" if first else ""),
	           approval_status="Rejected" if first else "Executed")
	if first:
		return {"cancelled": False, "first": {"table": first["table"], "name": first["name"], "at": str(first["at"])},
		        "file": file}
	site.set_kind(site.CANCELLED, cancelled_at=now_datetime(), cancelled_by=frappe.session.user,
	              cancel_reason=reason[:500], certificate=file)
	frappe.db.after_commit.add(open_training)
	return {"cancelled": True, "file": file}


@frappe.whitelist()
def certificate() -> str:
	"""The certificate again, for a copy that was lost."""
	_system_manager("certificate")
	return frappe.db.get_single_value(site.DOCTYPE, "certificate") or ""


@frappe.whitelist()
def state() -> dict:
	"""For the Go Live screen: what this site is and what it still needs."""
	_system_manager("state")
	doc = frappe.get_doc(site.DOCTYPE)
	out = {"kind": doc.kind, "property": doc.setup_property, "wafy_code": doc.wafy_code, "start": doc.start_no,
	       "start_night": str(doc.start_night or ""), "first_number": doc.first_number,
	       "opened_at": str(doc.opened_at or ""), "opened_by": doc.opened_by, "training": doc.training_state,
	       "cancelled_at": str(doc.cancelled_at or ""), "can_press": doc.kind == site.PREPARING and bool(doc.wafy_code)}
	if doc.kind == site.TRAINING:
		from kamra.hotel_daily_u2 import readiness
		out["hotels"] = [{"name": p, **readiness(p)} for p in frappe.get_all("Property", {"disabled": 0}, pluck="name")]
	if doc.kind == site.PREPARING:
		out["kamra_code"] = signed_file.code_of(_own_key())
		from kamra.opening import view
		out["opening"] = view(doc.setup_property)
		frappe.db.commit()  # nosemgrep -- a GET that made this site's key on its first look keeps it
	return out
