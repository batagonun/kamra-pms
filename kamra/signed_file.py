"""A file one program signs and the other proves came from it, with no link
between them (go-live plan, 30 Dec 2026): WAFY signs the start file, KAMRA
signs its certificate that a site never operated.

    {"format": ..., "content": "<JSON text>", "sha256": ..., "key": ..., "signature": ...}

- content is text and is signed as it stands, byte for byte in UTF-8, so the
  two programs never have to write the same JSON the same way;
- key is the signer's public point on P-256, X then Y, 64 bytes in base64;
- signature is ECDSA with SHA-256 over content, r then s, 64 bytes in base64,
  which is what .NET gives by itself.

A signature proves nothing until the reader knows whose key it is. Each
program shows a short code of its own key, 16 letters and digits (80 bits of
the key's SHA-256), and the system manager types it once in the other. The
fingerprint alone proves nothing: anybody can work out a new one."""

from __future__ import annotations

import base64
import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature

LETTERS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # no I, L, O or U
CODE_SEED = b"WAFY-KAMRA-KEY-1"
FIELDS = {"format", "content", "sha256", "key", "signature"}
BIGGEST = 2_000_000


class NotSound(Exception):
	"""The file is not one, was changed, or is not from the program expected."""


def new_key() -> str:
	return ec.generate_private_key(ec.SECP256R1()).private_bytes(
		serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


def _load(pem: str):
	return serialization.load_pem_private_key(pem.encode(), password=None)


def _point(pem: str) -> bytes:
	n = _load(pem).public_key().public_numbers()
	return n.x.to_bytes(32, "big") + n.y.to_bytes(32, "big")


def short_code(point: bytes) -> str:
	n = int.from_bytes(hashlib.sha256(CODE_SEED + point).digest()[:10], "big")
	s = "".join(LETTERS[n >> 5 * i & 31] for i in reversed(range(16)))
	return "-".join(s[i:i + 4] for i in range(0, 16, 4))


def code_of(pem: str) -> str:
	return short_code(_point(pem))


def typed_code(text: str | None) -> str | None:
	"""A code as a person typed it, in the one way it is kept, or None."""
	s = "".join(str(text or "").upper().replace("-", " ").split())
	return "-".join(s[i:i + 4] for i in range(0, 16, 4)) if len(s) == 16 and set(s) <= set(LETTERS) else None


def sign(form: str, content: dict, pem: str) -> str:
	text = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
	r, s = decode_dss_signature(_load(pem).sign(text.encode(), ec.ECDSA(hashes.SHA256())))
	return json.dumps({"format": form, "content": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
	                   "key": base64.b64encode(_point(pem)).decode(),
	                   "signature": base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode()},
	                  ensure_ascii=False)


def _bytes(value, size: int) -> bytes:
	try:
		out = base64.b64decode(str(value), validate=True)
	except ValueError as e:
		raise NotSound("not whole") from e
	if len(out) != size:
		raise NotSound("not whole")
	return out


def read(text: str | bytes, form: str, code: str) -> tuple[dict, str]:
	"""The content and its SHA-256, when the file is of this form and signed by
	the program whose short code was typed here. Anything else is refused."""
	if isinstance(text, bytes):
		try:
			text = text.decode("utf-8-sig")
		except UnicodeDecodeError as e:
			raise NotSound("not a file of this kind") from e
	if len(text) > BIGGEST:
		raise NotSound("not a file of this kind")
	try:
		f = json.loads(text.lstrip("\ufeff"))
	except ValueError as e:
		raise NotSound("not a file of this kind") from e
	if not isinstance(f, dict) or f.get("format") != form or set(f) != FIELDS or not isinstance(f["content"], str):
		raise NotSound("not a file of this kind")
	point, sig = _bytes(f["key"], 64), _bytes(f["signature"], 64)
	if short_code(point) != code:
		raise NotSound("signed by another program")
	body = f["content"].encode()
	try:
		key = ec.EllipticCurvePublicNumbers(int.from_bytes(point[:32], "big"), int.from_bytes(point[32:], "big"),
		                                    ec.SECP256R1()).public_key()
		key.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")), body,
		           ec.ECDSA(hashes.SHA256()))
	except (InvalidSignature, ValueError) as e:
		raise NotSound("changed after it was signed") from e
	digest = hashlib.sha256(body).hexdigest()
	if digest != f["sha256"]:
		raise NotSound("changed after it was signed")
	try:
		content = json.loads(f["content"])
	except ValueError as e:
		raise NotSound("not whole") from e
	if not isinstance(content, dict):
		raise NotSound("not whole")
	return content, digest
