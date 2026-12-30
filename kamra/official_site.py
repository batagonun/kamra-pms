"""The training site, the official site and the archive (go-live plan,
30 Dec 2026): a hotel is tried out on its training site and starts
for real on a new site beside it, which gets the setup and no operation.

A site knows its own kind (Single "Official Site"), so nobody picks a
database and a mistake in a link cannot turn one into the other:

  Training   every site until its hotel goes live. Nothing it does reaches a
             guest, a payment company, a channel or the tax authority.
  Preparing  a new site that took the setup. Nothing is sold or posted on it.
  Official   the hotel's own site from its start.
  Archive    the training site after the start: read only, still openable.
  Cancelled  an official site whose start was undone before anything real was
             recorded: read only too, and kept.

The setup moves as a package: every doctype of KAMRA is setup or operation
(kamra.site_tables) and one that is neither stops the move. What arrives is
read back from the new database and its fingerprint has to equal the
package's, so a room, a price or a permission can neither be lost nor changed
on the way. Passwords and keys never move."""

from __future__ import annotations

import base64
import hashlib
import json
import os

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from kamra import site_tables as st
from kamra.authz import require_it_admin

TRAINING, PREPARING, OFFICIAL, ARCHIVE, CANCELLED = "Training", "Preparing", "Official", "Archive", "Cancelled"
READ_ONLY = (ARCHIVE, CANCELLED)
DOCTYPE = "Official Site"
FORMAT = "KAMRA-SETUP-1"
NOT_COMPARED = ("modified", "modified_by", "_user_tags", "_comments", "_assign", "_liked_by", "_seen")
OUR_APPS = ("frappe", "payments")  # their doctypes are Frappe's machinery


# ------------------------------------------------------------ what this site is

def kind() -> str:
	"""Training, Preparing, Official or Archive; "" on a site made before
	sites had a kind, until its next update marks it Training."""
	return frappe.db.get_single_value(DOCTYPE, "kind") or ""


def _tests_running() -> bool:
	"""A developer's test site does everything, unless a test asks otherwise."""
	return bool(frappe.conf.get("allow_tests")) and not frappe.flags.site_kind_in_tests


def set_kind(new: str, **values) -> None:
	doc = frappe.get_doc(DOCTYPE)
	before = doc.kind or ""
	doc.update({"kind": new, "marked_at": now_datetime(), "marked_by": frappe.session.user, **values})
	doc.flags.via_official_site = doc.flags.ignore_permissions = True
	doc.save()
	from kamra.savings import log_action
	log_action("site_kind_changed", DOCTYPE, DOCTYPE, rationale=f"{before or '-'} > {new}")


def set_fields(**values) -> None:
	"""What the go-live steps note about this site, its kind staying as it is."""
	doc = frappe.get_doc(DOCTYPE)
	doc.update(values)
	doc.flags.via_official_site = doc.flags.ignore_permissions = True
	doc.save()


def mark_training() -> None:
	"""after_install and after_migrate: a site with no kind is a training one.
	No hotel had gone live when kinds were added."""
	if frappe.db.exists("DocType", DOCTYPE) and not kind():
		set_kind(TRAINING)


def outside_blocked() -> bool:
	"""Whether this site must keep to itself: nothing real goes to a guest, a
	channel, a payment company or the tax authority from it."""
	return not _tests_running() and kind() != OFFICIAL


def refuse_outside(what: str) -> None:
	if outside_blocked():
		frappe.throw(_("{0}: not sent. This is not the hotel's official site.").format(what),
		             title=_("Training site"))


@frappe.whitelist()
def site_state() -> dict:
	"""For the strip every screen shows on a site that is not the official one."""
	k = kind()
	return {"kind": k, "real": k == OFFICIAL, "read_only": k in READ_ONLY}


# ------------------------------------------------------------ hooks

def keep_archive_read_only() -> None:
	"""before_request: on an archive, and on a site whose start was cancelled,
	the database itself refuses a change, whatever screen or endpoint asks."""
	if getattr(frappe.local, "request", None) is None or _tests_running() or kind() not in READ_ONLY:
		return
	from frappe.app import setup_read_only_mode
	if frappe.db.transaction_writes:
		frappe.db.commit()  # Frappe's own note of a sign-in, written before this hook
	setup_read_only_mode()


class JobNotForThisSite(Exception):
	"""A queued job is dropped: the site is an archive or has not started."""


def skip_job(method=None, kwargs=None, transaction_type=None) -> None:
	"""before_job: an archive runs nothing, and a site being prepared none of
	KAMRA's own (night audit, room lists, reminders) before its start."""
	if _tests_running():
		return
	k = kind()
	if k in READ_ONLY or (k == PREPARING and str(method).startswith("kamra.")):
		frappe.local.job = None  # execute_job's cleanup doesn't run past a before_job raise
		raise JobNotForThisSite(f"{method}: this site is {k}")


def hold_before_the_start(doc, method=None) -> None:
	"""before_insert and before_save: a site being prepared takes no operation
	of the hotel before its start, except what the opening itself brings in.
	On the official site each operation holds the kind of the site, shared, to
	the end of its transaction: a cancellation at the same moment waits for it
	and finds it, or closes the site first and this is refused."""
	if doc.doctype not in st.OPERATION or doc.doctype in st.LOGS or _tests_running():
		return
	k = kind()
	if k == OFFICIAL:
		try:
			row = frappe.db.sql("SELECT value FROM `tabSingles` WHERE doctype = %s AND field = 'kind' LOCK IN SHARE MODE", DOCTYPE)
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			# MariaDB ended this one so that the cancellation could go on
			frappe.db.rollback()
			frappe.throw(_("The state of this site is being changed at this moment, so this was not recorded. Try again."),
			             title=_("Not recorded"))
		k = row[0][0] if row else ""
	if k == PREPARING and not (doc.flags.via_opening or frappe.flags.opening_entry):
		frappe.throw(_("The official site has not started yet: nothing is recorded on it before Go Live."),
		             title=_("Not started"))
	if k == CANCELLED:
		frappe.throw(_("The start of this site was cancelled: nothing more is recorded on it."), title=_("Start cancelled"))


def hold_email(doc, method=None) -> None:
	"""Email Queue before_insert: outside the official site a message goes only
	to the people who sign in here. One to anybody else is kept, unsent, so the
	step that wrote it can still be tried out."""
	if not outside_blocked():
		return
	to = [r.recipient for r in doc.recipients]
	staff = set(frappe.get_all("User", filters={"name": ("in", to or [""]), "enabled": 1}, pluck="name"))
	if set(to) - staff:
		doc.status = "Error"
		doc.error = _("Not sent: this is not the hotel's official site.")


# ------------------------------------------------------------ reading the setup

def unclassified() -> list[str]:
	"""Doctypes, and defaults of KAMRA's, that nobody said are setup or
	operation. Frappe's own are its machinery."""
	listed = set(st.SETUP) | st.OPERATION | st.AGAIN
	core = set(frappe.get_all("Module Def", filters={"app_name": ("in", OUR_APPS)}, pluck="name"))
	rows = frappe.get_all("DocType", filters={"istable": 0, "is_virtual": 0}, fields=["name", "module", "custom"])
	out = [r.name for r in rows if (r.custom or r.module not in core) and r.name not in listed]
	keys = frappe.get_all("DefaultValue", filters={"parent": ("in", ("__default", "__global")),
	                                               "defkey": ("like", "kamra%")}, pluck="defkey", distinct=True)
	return sorted(out) + sorted(k for k in keys if not k.startswith((*st.DEFAULTS_SETUP, *st.DEFAULTS_AGAIN)))


def _cell(v):
	return v if v is None or isinstance(v, (int, float, str)) else str(v)


def _columns(dt: str, drop=()) -> list[str]:
	meta = frappe.get_meta(dt)
	secret = {f.fieldname for f in meta.fields if f.fieldtype == "Password"}
	return sorted(set(frappe.db.get_table_columns(dt)) - set(NOT_COMPARED) - secret - set(drop))


def _of_another_hotel(meta, row: dict, property: str) -> bool:
	return any(row.get(f.fieldname) and row[f.fieldname] != property for f in meta.fields
	           if f.fieldtype == "Link" and f.options == "Property")


def _rows(dt: str, rule: dict, property: str) -> list[dict]:
	meta = frappe.get_meta(dt)
	cols = _columns(dt, rule.get("drop", ()))
	out = []
	for r in frappe.db.sql(f"SELECT * FROM `tab{dt}` ORDER BY name", as_dict=True):  # noqa: S608 -- a name from our list
		if dt == "Property" and r.name != property:
			continue
		if dt != "Property" and _of_another_hotel(meta, r, property):
			continue
		if dt == "User Permission" and r.allow == "Property" and r.for_value != property:
			continue
		if any(r.get(f) not in ok for f, ok in rule.get("only", {}).items()):
			continue
		if any(r.get(f) in no for f, no in rule.get("not", {}).items()):
			continue
		row = {c: _cell(r.get(c)) for c in cols}
		row.update(rule.get("set", {}))
		out.append(row)
	return out


def _children(dt: str, names: set, property: str) -> dict:
	out = {}
	for f in frappe.get_meta(dt).get_table_fields():
		if f.options in st.CORE_CHILD_AGAIN or f.options in out or frappe.get_meta(f.options).is_virtual:
			continue
		meta, cols = frappe.get_meta(f.options), _columns(f.options)
		rows = frappe.db.sql(f"SELECT * FROM `tab{f.options}` WHERE parenttype = %s ORDER BY parent, parentfield, idx, name",  # noqa: S608
		                     dt, as_dict=True)
		out[f.options] = [{c: _cell(r.get(c)) for c in cols} for r in rows
		                  if r.parent in names and not _of_another_hotel(meta, r, property)]
	return out


def _files(tables: dict) -> list[dict]:
	"""The pictures and files the setup shows, with their content's SHA-256."""
	urls = set()
	for dt, t in tables.items():
		for name, rows in ((dt, t["rows"]), *t["children"].items()):
			fields = [f.fieldname for f in frappe.get_meta(name).fields if f.fieldtype in ("Attach", "Attach Image")]
			urls |= {r[f] for r in rows for f in fields if r.get(f)}
	out = []
	for f in frappe.get_all("File", filters={"file_url": ("in", list(urls) or [""]), "is_folder": 0},
	                        fields=["name", "file_name", "file_url", "is_private", "attached_to_doctype",
	                                "attached_to_name", "attached_to_field"], order_by="file_url, name"):
		if not f.file_url.startswith(("/files/", "/private/files/")):
			continue
		path = _file_path(f.file_url)
		if not os.path.exists(path):
			frappe.throw(_("The file {0} is missing from the disk.").format(f.file_url))
		with open(path, "rb") as h:
			out.append({**f, "sha256": hashlib.sha256(h.read()).hexdigest()})
	return out


def _file_path(url: str) -> str:
	folder = "private" if url.startswith("/private/files/") else "public"
	name = os.path.basename(url)
	if not name or url not in (f"/files/{name}", f"/private/files/{name}"):
		frappe.throw(_("{0} is not a file of this site.").format(url))
	return frappe.get_site_path(folder, "files", name)


def _series(tables: dict) -> dict:
	"""The counters the setup's own names came from, as high as the names that
	move, so the next season on the official site does not take the name of an
	old one. Frappe keeps one counter, with no name, for every name of the form
	SEA-{#####}, so the records of the operation named that way go on after the
	setup's highest number; a counter of the operation's own (RES-2027-) is not
	here and starts at 1."""
	have = dict(frappe.db.sql("SELECT name, current FROM `tabSeries`"))
	out = {}
	for dt, t in tables.items():
		rule = frappe.get_meta(dt).autoname or ""
		shared = rule.startswith("format:") and "{#" in rule
		for r in t["rows"]:
			stem = str(r["name"]).rstrip("0123456789")
			key = "" if shared else stem
			if stem != r["name"] and key in have and (shared or stem):
				out[key] = max(out.get(key, 0), int(str(r["name"])[len(stem):]))
	return dict(sorted(out.items()))


def collect(property: str) -> dict:
	"""The hotel's setup as this site's database has it now."""
	tables = {}
	for dt, rule in {**st.CORE, **st.SETUP}.items():
		rows = _rows(dt, rule, property)
		tables[dt] = {"rows": rows, "children": _children(dt, {r["name"] for r in rows}, property)}
	defaults = {d.defkey: d.defvalue for d in frappe.get_all(
		"DefaultValue", filters={"parent": ("in", ("__default", "__global")), "defkey": ("like", "kamra%")},
		fields=["defkey", "defvalue"], order_by="defkey") if d.defkey.startswith(st.DEFAULTS_SETUP)}
	system = frappe.get_doc("System Settings")
	return {"tables": tables, "defaults": defaults,
	        "system": {f: _cell(system.get(f)) for f in st.SYSTEM_SETTINGS if system.meta.has_field(f)},
	        "series": _series(tables), "files": _files(tables)}


def fingerprint(setup: dict) -> str:
	return hashlib.sha256(json.dumps(setup, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
	                                 default=str).encode()).hexdigest()


def differences(a: dict, b: dict) -> list[str]:
	"""Where two readings of a setup differ, in words a person can follow."""
	out = []
	for dt in sorted({*a["tables"], *b["tables"]}):
		x, y = (({r["name"]: r for r in s["tables"].get(dt, {}).get("rows", [])}) for s in (a, b))
		out += [f"{dt} {n}: {_('missing')}" for n in sorted(set(x) - set(y))]
		out += [f"{dt} {n}: {_('extra')}" for n in sorted(set(y) - set(x))]
		out += [f"{dt} {n}: {', '.join(sorted(k for k in {*x[n], *y[n]} if x[n].get(k) != y[n].get(k)))}"
		        for n in sorted(set(x) & set(y)) if x[n] != y[n]]
		if a["tables"].get(dt, {}).get("children") != b["tables"].get(dt, {}).get("children"):
			out.append(f"{dt}: {_('its lines differ')}")
	return out + [k for k in ("defaults", "system", "series", "files") if a[k] != b[k]]


def left_behind(setup: dict) -> list[str]:
	"""Setup that points to the operation: it would point to nothing on the
	official site, so the move stops and names it."""
	stay = st.OPERATION | st.AGAIN
	out = []
	for dt, t in setup["tables"].items():
		for name, rows in ((dt, t["rows"]), *t["children"].items()):
			links = [f for f in frappe.get_meta(name).fields if f.fieldtype in ("Link", "Dynamic Link")]
			for f in links:
				for r in rows:
					target = r.get(f.options) if f.fieldtype == "Dynamic Link" else f.options
					if r.get(f.fieldname) and target in stay:
						out.append(f"{name} {r['name']}: {f.fieldname} = {r[f.fieldname]}")
	return out


def _versions() -> dict:
	return {a: frappe.get_attr(f"{a}.__version__") for a in ("frappe", "kamra")}


@frappe.whitelist(methods=["POST"])
@require_it_admin
def export_setup(property: str) -> str:
	"""The package the official site starts from. It holds no operation, no
	password and no key. Taking it changes nothing here."""
	if not frappe.db.exists("Property", property):
		frappe.throw(_("There is no hotel {0} on this site.").format(property))
	unknown = unclassified()
	if unknown:
		frappe.throw(_("Nobody said whether these are setup or operation, so nothing moves: {0}.")
		             .format(", ".join(unknown)), title=_("Unknown tables"))
	setup = collect(property)
	loose = left_behind(setup)
	if loose:
		frappe.throw(_("This setup points to the training's operation: {0}.").format("; ".join(loose[:20])))
	content = {}
	for f in setup["files"]:
		with open(_file_path(f["file_url"]), "rb") as h:
			content[f["file_url"]] = base64.b64encode(h.read()).decode()
	from kamra.savings import log_action
	digest = fingerprint(setup)
	log_action("setup_exported", "Property", property, property, rationale=digest[:16])
	return json.dumps({"format": FORMAT, "property": property, "site": frappe.local.site, "versions": _versions(), "hash": digest,
	                   "made_at": str(now_datetime()), "made_by": frappe.session.user, "setup": setup,
	                   "content": content}, ensure_ascii=False, default=str)


# ------------------------------------------------------------ the new site

def what_is_here() -> list[str]:
	"""What stops this site from being a new one: any operation, any hotel."""
	return [dt for dt in ("Property", *sorted(st.OPERATION - st.LOGS))
	        if frappe.db.exists("DocType", dt) and frappe.db.count(dt)]


def _insert(dt: str, rows: list[dict]) -> None:
	if not rows:
		return
	now, cols = now_datetime(), sorted(rows[0])
	frappe.db.bulk_insert(dt, [*cols, "modified", "modified_by"],
	                      [(*(r[c] for c in cols), now, r.get("owner")) for r in rows])


def _replace(dt: str, t: dict, whole: bool) -> None:
	"""The package's rows in place of the ones here: the whole table for
	KAMRA's (a new site has a few made at its installation), only the same
	names for Frappe's."""
	names = [r["name"] for r in t["rows"]]
	if whole:
		frappe.db.delete(dt)
	elif names:
		frappe.db.delete(dt, {"name": ("in", names)})
	for child, rows in t["children"].items():
		if whole:
			frappe.db.delete(child, {"parenttype": dt})
		elif names:
			frappe.db.delete(child, {"parenttype": dt, "parent": ("in", names)})
		_insert(child, rows)
	_insert(dt, t["rows"])


def _broken_links(setup: dict) -> list[str]:
	out = []
	for dt, t in setup["tables"].items():
		for name, rows in ((dt, t["rows"]), *t["children"].items()):
			for f in frappe.get_meta(name).fields:
				if f.fieldtype != "Link" or f.options in ("DocType", "Role"):
					continue
				wanted = {r[f.fieldname] for r in rows if r.get(f.fieldname)}
				if wanted and not frappe.get_meta(f.options).is_virtual:
					have = {x.lower() for x in frappe.get_all(f.options, filters={"name": ("in", list(wanted))}, pluck="name")}
					out += [f"{name}.{f.fieldname}: {w}" for w in sorted(wanted) if str(w).lower() not in have]
	return out


@frappe.whitelist(methods=["POST"])
@require_it_admin
def import_setup(package: str) -> dict:
	"""Make this new, empty site the hotel's official one to be: its setup and
	nothing else. All of it goes in or none, and what is in is read back and
	compared before the site is marked."""
	p = json.loads(package) if isinstance(package, str) else package
	if not isinstance(p, dict) or p.get("format") != FORMAT:
		frappe.throw(_("This is not a setup package of KAMRA."))
	setup = p["setup"]
	if fingerprint(setup) != p.get("hash"):
		frappe.throw(_("The package was changed after it was made."), title=_("Fingerprint differs"))
	if p["versions"] != _versions():
		frappe.throw(_("The package was made by {0} and this site runs {1}. Both sites need the same version.")
		             .format(p["versions"], _versions()))
	if kind() not in ("", TRAINING):
		frappe.throw(_("This site is already {0}.").format(_(kind())))
	here = what_is_here()
	if here:
		frappe.throw(_("The official site starts on a new site. This one already has: {0}.").format(", ".join(here)),
		             title=_("Not a new site"))
	unknown = unclassified()
	if unknown:
		frappe.throw(_("Nobody said whether these are setup or operation, so nothing moves: {0}.")
		             .format(", ".join(unknown)), title=_("Unknown tables"))
	_make_custom_fields(setup["tables"]["Custom Field"])
	for dt, t in setup["tables"].items():
		if dt not in st.CORE and dt not in st.SETUP:
			frappe.throw(_("{0} does not move.").format(dt))
		_replace(dt, t, whole=dt in st.SETUP)
	for k, v in setup["defaults"].items():
		frappe.defaults.set_global_default(k, v)
	for stem, n in setup["series"].items():
		frappe.db.sql("""INSERT INTO `tabSeries` (name, current) VALUES (%s, %s)
			ON DUPLICATE KEY UPDATE current = GREATEST(current, VALUES(current))""", (stem, cint(n)))
	system = frappe.get_doc("System Settings")
	system.update(setup["system"])
	system.flags.ignore_mandatory = system.flags.ignore_permissions = True
	system.save()
	written = _write_files(setup["files"], p.get("content") or {})
	frappe.clear_cache()
	try:
		broken = _broken_links(setup)
		if broken:
			frappe.throw(_("These point to something that did not move: {0}.").format("; ".join(broken[:20])))
		now_here = collect(p["property"])
		if fingerprint(now_here) != p["hash"]:
			frappe.throw(_("What arrived differs from the package: {0}.")
			             .format("; ".join(differences(setup, now_here)[:20])), title=_("Setup differs"))
		set_kind(PREPARING, setup_property=p["property"], setup_hash=p["hash"],
		         training_site=str(p.get("site") or ""))
	except Exception:
		for path in written:
			os.remove(path)
		raise
	return {"kind": PREPARING, "property": p["property"], "hash": p["hash"],
	        "moved": {dt: len(t["rows"]) for dt, t in setup["tables"].items() if t["rows"]}}


def _make_custom_fields(t: dict) -> None:
	"""A hotel's own fields need their columns first. Adding a column commits,
	so it comes before anything else is written: a stop later leaves an unused
	column on an empty site and nothing more."""
	for row in t["rows"]:
		if not frappe.db.exists("Custom Field", row["name"]):
			frappe.get_doc({"doctype": "Custom Field", **row}).insert(ignore_permissions=True)


def _write_files(files: list[dict], content: dict) -> list[str]:
	written = []
	now = now_datetime()
	for f in files:
		data = base64.b64decode(content.get(f["file_url"]) or "")
		if hashlib.sha256(data).hexdigest() != f["sha256"]:
			frappe.throw(_("The file {0} in the package is not whole.").format(f["file_url"]))
		path = _file_path(f["file_url"])
		if not os.path.exists(path):
			os.makedirs(os.path.dirname(path), exist_ok=True)
			with open(path, "wb") as h:
				h.write(data)
			written.append(path)
		frappe.db.delete("File", {"name": f["name"]})
		row = {k: v for k, v in f.items() if k != "sha256"}
		frappe.db.bulk_insert("File", [*row, "file_size", "content_hash", "folder", "creation", "modified", "owner", "modified_by"],
		                      [(*row.values(), len(data), hashlib.md5(data, usedforsecurity=False).hexdigest(),
		                        "Home/Attachments", now, now, "Administrator", "Administrator")])
	return written


# ------------------------------------------------------------ the archive

def _operation_checks() -> dict:
	"""How many rows each table of KAMRA holds and the database's own checksum
	of them, children included."""
	out = {}
	names = set(st.SETUP) | st.OPERATION - st.LOGS
	for dt in sorted(names | {f.options for n in names for f in frappe.get_meta(n).get_table_fields()}):
		meta = frappe.get_meta(dt)
		if meta.issingle or meta.is_virtual:
			continue
		out[dt] = [frappe.db.count(dt), str(frappe.db.sql(f"CHECKSUM TABLE `tab{dt}`")[0][1])]
	return out


def make_archive(start: str | None = None) -> None:
	"""The training site after its hotel started on the official one. Nothing
	is deleted. Called by the go-live step, never by a button of its own."""
	if kind() != TRAINING:
		frappe.throw(_("Only a training site becomes an archive."))
	set_kind(ARCHIVE, start_no=start, archive_checks=json.dumps(_operation_checks()))


@frappe.whitelist()
@require_it_admin
def check_archive() -> list[str]:
	"""The tables that are not as they were when the site was archived. A
	change made outside the program is found here, though not prevented."""
	was = json.loads(frappe.db.get_single_value(DOCTYPE, "archive_checks") or "{}")
	now = _operation_checks()
	return [dt for dt in sorted({*was, *now}) if was.get(dt) != now.get(dt)]
