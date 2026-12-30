"""HTTP calls to the Egyptian Tax Authority's invoicing API.

Every call goes to the environment the property's ETA Settings name
(Preprod by default). A site can point them at a test double with the
site_config key ``eta_url_overrides`` ({"id": ..., "api": ..., "portal": ...}).
"""

import frappe
import requests

URLS = {
	"Preprod": {"id": "https://id.preprod.eta.gov.eg",
	            "api": "https://api.preprod.invoicing.eta.gov.eg",
	            "portal": "https://preprod.invoicing.eta.gov.eg"},
	"Production": {"id": "https://id.eta.gov.eg",
	               "api": "https://api.invoicing.eta.gov.eg",
	               "portal": "https://invoicing.eta.gov.eg"},
}
TIMEOUT = 30


class ETAError(Exception):
	pass


def urls(environment: str) -> dict:
	base = dict(URLS.get(environment) or URLS["Preprod"])
	base.update(frappe.conf.get("eta_url_overrides") or {})
	return base


def token(s) -> str:
	"""An access token for the property's ERP credentials, cached until a
	minute before it expires."""
	from kamra.official_site import outside_blocked
	if s.environment not in (None, "", "Preprod") and outside_blocked():  # the authority's test system stays open
		raise ETAError("Not sent: only the hotel's official site reaches the tax authority.")
	key = f"kamra:eta_token:{s.name}:{s.environment}"
	cached = frappe.cache.get_value(key)
	if cached:
		return cached
	secret = s.get_password("client_secret", raise_exception=False)
	if not (s.client_id and secret):
		raise ETAError("ETA client ID and secret are not set.")
	r = requests.post(urls(s.environment)["id"] + "/connect/token", data={
		"grant_type": "client_credentials", "client_id": s.client_id,
		"client_secret": secret, "scope": "InvoicingAPI"}, timeout=TIMEOUT)
	if r.status_code != 200:
		raise ETAError(f"ETA login failed ({r.status_code}): {r.text[:300]}")
	body = r.json()
	frappe.cache.set_value(key, body["access_token"],
	                       expires_in_sec=max(int(body.get("expires_in", 3600)) - 60, 60))
	return body["access_token"]


def _call(s, method: str, path: str, **kw):
	headers = {"Authorization": f"Bearer {token(s)}", "Content-Type": "application/json"}
	r = requests.request(method, urls(s.environment)["api"] + path,
	                     headers=headers, timeout=TIMEOUT, **kw)
	if r.status_code >= 500:
		raise ETAError(f"ETA {method} {path} failed ({r.status_code}): {r.text[:300]}")
	try:
		body = r.json() if r.content else {}
	except ValueError:
		body = {"raw": r.text[:1000]}
	return r.status_code, body


def submit(s, documents: list[dict]):
	return _call(s, "POST", "/api/v1/documentsubmissions", json={"documents": documents})


def document_status(s, uuid: str):
	return _call(s, "GET", f"/api/v1/documents/{uuid}/raw")


def cancel(s, uuid: str, reason: str):
	return _call(s, "PUT", f"/api/v1.0/documents/state/{uuid}/state",
	             json={"status": "cancelled", "reason": reason[:300]})


def public_url(s, uuid: str, long_id: str) -> str:
	return f"{urls(s.environment)['portal']}/print/documents/{uuid}/share/{long_id}"
