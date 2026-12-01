"""Signing an ETA document.

Egyptian e-invoices carry a CAdES-BES signature made with the company's
e-seal, a USB token that never leaves the hotel. Kamra does not hold the
key: it sends the canonical text to a small signing service on a computer
the token is plugged into and gets the signature back.

The service contract (POST, JSON):
  request  {"document": "<canonical text>", "sha256": "<hex digest>"}
  response {"signature": "<base64 CMS / CAdES-BES>"}
with ``Authorization: Bearer <signing service key>``.
"""

import hashlib

import requests

from kamra.eta.client import ETAError

TIMEOUT = 30
UNSIGNED = "Unsigned (preprod test only)"


def sign(s, canonical: str) -> str | None:
	"""The signature value, or None where the preprod test mode sends the
	document unsigned. Production never goes out unsigned."""
	if s.signer_mode == UNSIGNED:
		if s.environment == "Production":
			raise ETAError("Production invoices must be signed - set a signing service.")
		return None
	if not s.signer_url:
		raise ETAError("No signing service URL is set.")
	digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
	headers = {}
	key = s.get_password("signer_token", raise_exception=False)
	if key:
		headers["Authorization"] = f"Bearer {key}"
	r = requests.post(s.signer_url, json={"document": canonical, "sha256": digest},
	                  headers=headers, timeout=TIMEOUT)
	if r.status_code != 200:
		raise ETAError(f"Signing service failed ({r.status_code}): {r.text[:300]}")
	signature = (r.json() or {}).get("signature")
	if not signature:
		raise ETAError("Signing service returned no signature.")
	return signature
