"""The move of the setup tried between two real databases: a training site with
a row in every table of KAMRA, and a new site beside it. Test sites only, every
value is invented and nothing is sent.

    bench --site <training> execute kamra.tests.official_site_two_sites.fill
    bench --site <training> execute kamra.tests.official_site_two_sites.send --kwargs "{'path': '/tmp/setup.json'}"
    bench --site <new>      execute kamra.tests.official_site_two_sites.take --kwargs "{'path': '/tmp/setup.json'}"

fill needs a site with a hotel on it, as kamra.scripts.seed_demo makes."""

from __future__ import annotations

import json

import frappe
from frappe.utils import now_datetime, nowdate

from kamra import official_site as site
from kamra import site_tables as st

MARK = "ZZTEST"
SECRET = "ZZ-NOT-A-REAL-KEY"
NUMBER = {"Int": 3, "Check": 1, "Float": 1.25, "Percent": 7.5, "Currency": 123.45, "Rating": 0.6, "Duration": 60}


def _value(f, n: int, property: str, allowed: dict):
	if f.fieldname in allowed:
		return next((v for v in allowed[f.fieldname] if v), None)
	if f.fieldtype == "Link":
		if f.options == "Property":
			return property
		if f.options in st.OPERATION | st.AGAIN:
			return None
		if f.options in st.SETUP:
			return frappe.db.exists(f.options, f"{MARK}-{f.options}")
		return frappe.db.get_value(f.options, {}, "name") if frappe.db.table_exists(f.options) else None
	if f.fieldtype == "Dynamic Link":
		return None
	if f.fieldtype == "Select":
		return next((o for o in (f.options or "").split("\n") if o), None)
	if f.fieldtype in NUMBER:
		return NUMBER[f.fieldtype]
	return {"Date": nowdate(), "Datetime": str(now_datetime()), "Time": "10:20:30", "JSON": '{"أ": 1}'}.get(
		f.fieldtype, f"{MARK} قيمة {n} {f.fieldname}"[:60] if f.fieldtype not in ("Attach", "Attach Image") else None)


def _row(dt: str, name: str, property: str, n: int, allowed: dict, extra: dict | None = None) -> None:
	meta = frappe.get_meta(dt)
	have = set(frappe.db.get_table_columns(dt))
	now = now_datetime()
	row = {"name": name, "creation": now, "modified": now, "owner": "Administrator", "modified_by": "Administrator",
	       "docstatus": 0, "idx": 1, **(extra or {})}
	for f in meta.fields:
		if f.fieldname in have and f.fieldname not in row:
			row[f.fieldname] = _value(f, n, property, allowed)
	frappe.db.bulk_insert(dt, list(row), [tuple(row.values())])


def fill(property: str | None = None) -> dict:
	"""One more row, written straight to the database, in every table of setup
	and of operation, each with one line in every child table."""
	property = property or frappe.db.get_value("Property", {}, "name", order_by="creation")
	out = {"setup": 0, "operation": 0, "lines": 0}
	for part, tables in (("setup", list(st.SETUP)), ("operation", sorted(st.OPERATION))):
		for n, dt in enumerate(tables):
			meta = frappe.get_meta(dt)
			if meta.issingle or dt == "Property":
				continue
			name = f"{MARK}-{dt}"
			if not frappe.db.exists(dt, name):
				_row(dt, name, property, n, st.SETUP.get(dt, {}).get("only", {}))
				out[part] += 1
			for f in meta.get_table_fields():
				if not frappe.db.exists(f.options, f"{name}-{f.fieldname}"):
					_row(f.options, f"{name}-{f.fieldname}", property, n, {},
					     {"parent": name, "parenttype": dt, "parentfield": f.fieldname})
					out["lines"] += 1
	out["secrets"] = _secrets()
	out["pictures"] = _picture(property)
	frappe.db.commit()
	return out


def _secrets() -> int:
	"""A password or a key in every field of the setup that takes one."""
	from frappe.utils.password import set_encrypted_password
	n = 0
	for dt in (*st.SETUP, *st.AGAIN):
		for f in frappe.get_meta(dt).fields:
			if f.fieldtype == "Password" and not frappe.get_meta(dt).issingle:
				set_encrypted_password(dt, f"{MARK}-{dt}", SECRET, f.fieldname)
				n += 1
	return n


def _picture(property: str) -> int:
	"""A picture on every setup field that shows one."""
	from frappe.utils.file_manager import save_file
	n = 0
	for dt in st.SETUP:
		for f in frappe.get_meta(dt).fields:
			if f.fieldtype in ("Attach", "Attach Image"):
				name = property if dt == "Property" else f"{MARK}-{dt}"
				doc = save_file(f"{frappe.scrub(dt)}_{f.fieldname}.png", b"\x89PNG invented " + dt.encode(), dt, name,
				                is_private=n % 2, df=f.fieldname)
				frappe.db.set_value(dt, name, f.fieldname, doc.file_url, update_modified=False)
				n += 1
	return n


def send(path: str, property: str | None = None) -> dict:
	property = property or frappe.db.get_value("Property", {}, "name", order_by="creation")
	package = site.export_setup(property)
	with open(path, "w") as h:
		h.write(package)
	p = json.loads(package)
	return {"property": property, "hash": p["hash"], "bytes": len(package),
	        "secret_inside": SECRET in package, "files": len(p["setup"]["files"]),
	        "rows": sum(len(t["rows"]) for t in p["setup"]["tables"].values()),
	        "tables": sum(1 for t in p["setup"]["tables"].values() if t["rows"])}


def take(path: str) -> dict:
	with open(path) as h:
		package = h.read()
	r = site.import_setup(package)
	frappe.db.commit()
	return {"kind": site.kind(), "same": site.fingerprint(site.collect(r["property"])) == r["hash"], "hash": r["hash"],
	        "rows": sum(r["moved"].values()), "tables": len(r["moved"]),
	        "operation_here": [dt for dt in sorted(st.OPERATION - st.LOGS) if frappe.db.count(dt)],
	        "keys_here": keys_here()}


def keys_here() -> list[str]:
	"""Passwords and keys of the setup's tables that are on this site."""
	return sorted({f"{r[0]}.{r[1]}" for r in frappe.db.sql(
		"SELECT doctype, fieldname FROM `__Auth` WHERE NOT (doctype = 'User' AND name = 'Administrator')")})
