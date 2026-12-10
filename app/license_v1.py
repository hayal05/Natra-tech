"""NATRA activation keys, format version 1 (the desktop app's docs/LICENSE_FORMAT.md is the source of truth).

A key is ``b64url(payload) + "." + b64url(signature)``: unpadded base64url, one dot, and an Ed25519 signature over
the EXACT payload bytes (never over re-serialized JSON). This module has no web or database code on purpose, so the
same functions serve the signer, the admin approve action, the API and the tests.

- machine codes: the app's canonical form ``XXXX-XXXX-XXXX-XXXX`` (alphabet below), same normalization as the app;
- ``build_payload`` / ``sign_payload`` / ``issue_key``: make a key, and verify it again before it is returned;
- ``verify_key``: steps 1-5 of the spec (shape, kid, version, signature, fields), plus optional machine and expiry
  checks, with the app's stable error codes. Nothing from the payload is believed before the signature passes.

Python's Ed25519 (OpenSSL) follows RFC 8032 but is not the app's ``verify_strict``: the website only ever checks keys
signed with its own key, so the difference cannot matter here; the app stays the final judge.
"""
import base64
import binascii
import json
import re
import unicodedata
import uuid
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

FORMAT_VERSION = 1
MAX_KEY_LEN = 4096
MAX_PAYLOAD_LEN = 2048
SIGNATURE_LEN = 64
MAX_CUSTOMER_CHARS = 200
ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_SYMBOLS, GROUP_LEN = 16, 4
KID_PATTERN = re.compile(r"^[a-z0-9_-]{1,32}$")
_B64_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
TIME_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class LicenseError(ValueError):
    """Carries one of the app's stable codes in ``.code``."""

    CODES = ("malformed", "unknown_kid", "unsupported_version", "bad_signature", "invalid_field",
             "wrong_machine", "expired")

    def __init__(self, code, message=None):
        super().__init__(message or code)
        self.code = code


# ---------------------------------------------------------------- base64url (strict)

def b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    """Unpadded base64url only. Python's own decoder silently skips bad characters; this one does not."""
    if not text or not _B64_PATTERN.fullmatch(text) or len(text) % 4 == 1:
        raise LicenseError("malformed")
    try:
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise LicenseError("malformed") from exc
    if b64u_encode(data) != text:  # non-canonical trailing bits
        raise LicenseError("malformed")
    return data


# ---------------------------------------------------------------- machine code (same rule as license/machine.rs)

def normalize_machine_code(text):
    """What a person typed -> canonical code, or None. Trim, uppercase, spaces and '-' are the same; never guesses."""
    if not isinstance(text, str):
        return None
    symbols = [c for c in text.strip().upper() if c not in " -"]
    if len(symbols) != CODE_SYMBOLS or any(c not in ALPHABET for c in symbols):
        return None
    return "-".join("".join(symbols[i:i + GROUP_LEN]) for i in range(0, CODE_SYMBOLS, GROUP_LEN))


def is_valid_machine_code(text) -> bool:
    """The strict canonical form only (what the app sends and what a key must contain)."""
    return isinstance(text, str) and normalize_machine_code(text) == text and len(text) == 19


# ---------------------------------------------------------------- time

def format_time(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("naive datetime")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text):
    if not isinstance(text, str) or not TIME_PATTERN.fullmatch(text):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------- building a payload

def valid_kid(kid) -> bool:
    return isinstance(kid, str) and bool(KID_PATTERN.fullmatch(kid))


def valid_license_id(text) -> bool:
    if not isinstance(text, str) or len(text) != 36 or text != text.lower():
        return False
    try:
        return str(uuid.UUID(text)) == text
    except ValueError:
        return False


def clean_customer(name):
    """Trimmed 1-200 characters, no control characters, or None."""
    if not isinstance(name, str):
        return None
    if any(unicodedata.category(c) == "Cc" for c in name):
        return None
    name = name.strip()
    return name if 1 <= len(name) <= MAX_CUSTOMER_CHARS else None


def build_payload(kid, license_id, machine, customer, issued, expires=None) -> bytes:
    """The exact payload bytes that get signed. ``expires=None`` leaves the field OUT (never null)."""
    customer = clean_customer(customer)
    if not valid_kid(kid) or not valid_license_id(license_id) or not is_valid_machine_code(machine) or customer is None:
        raise ValueError("invalid license field")
    if expires is not None and expires <= issued:
        raise ValueError("expires must be later than issued")
    fields = {"v": FORMAT_VERSION, "kid": kid, "id": license_id, "machine": machine, "customer": customer,
              "issued": format_time(issued)}
    if expires is not None:
        fields["expires"] = format_time(expires)
    payload = json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_PAYLOAD_LEN:
        raise ValueError("payload too large")
    return payload


# ---------------------------------------------------------------- keys

def load_private_key(encoded):
    """The 32-byte seed as unpadded base64url (the Render secret). Never log or print the argument."""
    try:
        seed = b64u_decode((encoded or "").strip())
        if len(seed) != 32:
            raise ValueError
        return Ed25519PrivateKey.from_private_bytes(seed)
    except (LicenseError, ValueError) as exc:
        raise ValueError("Signing key configuration is invalid.") from exc


def public_key_bytes(private: Ed25519PrivateKey) -> bytes:
    from cryptography.hazmat.primitives import serialization
    return private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def sign_payload(private: Ed25519PrivateKey, payload: bytes) -> str:
    return b64u_encode(payload) + "." + b64u_encode(private.sign(payload))


def _public(key):
    if isinstance(key, Ed25519PublicKey):
        return key
    raw = b64u_decode(key) if isinstance(key, str) else bytes(key)
    if len(raw) != 32:
        raise ValueError("public key must be 32 bytes")
    return Ed25519PublicKey.from_public_bytes(raw)


# ---------------------------------------------------------------- verifying (spec section 4, steps 1-5, then 6-7)

def parse_key(key):
    """Step 1: shape. Returns (payload_bytes, signature_bytes)."""
    if not isinstance(key, str) or not key or len(key) > MAX_KEY_LEN:
        raise LicenseError("malformed")
    parts = key.split(".")
    if len(parts) != 2:
        raise LicenseError("malformed")
    payload, signature = b64u_decode(parts[0]), b64u_decode(parts[1])
    if not payload or len(payload) > MAX_PAYLOAD_LEN or len(signature) != SIGNATURE_LEN:
        raise LicenseError("malformed")
    return payload, signature


def _load(payload: bytes):
    """Decode the payload JSON. Returns (dict, names of the TOP-LEVEL fields in order, duplicates kept).

    ``object_pairs_hook`` runs for every nested object first and for the outermost object last, so the last list
    collected is the top level. A plain dict would hide a duplicate field name; two JSON parsers can disagree
    about which duplicate wins, so the spec makes any duplicate invalid.
    """
    if not payload.startswith(b"{"):
        raise ValueError("not an object")
    collected = []

    def hook(items):
        collected.append([k for k, _ in items])
        return dict(items)

    value = json.loads(payload.decode("utf-8"), object_pairs_hook=hook)
    if not isinstance(value, dict) or not collected:
        raise ValueError("not an object")
    return value, collected[-1]


def read_kid(payload: bytes):
    """Step 2: ``kid`` only (a duplicate or malformed ``kid`` is ``malformed``), before the signature is checked."""
    try:
        value, names = _load(payload)
    except (ValueError, RecursionError) as exc:  # UnicodeDecodeError is a ValueError
        raise LicenseError("malformed") from exc
    kid = value.get("kid")
    if names.count("kid") != 1 or not valid_kid(kid):
        raise LicenseError("malformed")
    return kid


def read_version(payload: bytes):
    """Step 3: ``v`` as an integer; unreadable or duplicated is ``malformed``. Used only AFTER the signature passed."""
    try:
        value, names = _load(payload)
    except (ValueError, RecursionError) as exc:
        raise LicenseError("malformed") from exc
    v = value.get("v")
    if names.count("v") != 1 or type(v) is not int:
        raise LicenseError("malformed")
    return v


def parse_payload(payload: bytes) -> dict:
    """Step 5: every field validated. Returns plain Python values (times as aware datetimes)."""
    bad = LicenseError("invalid_field")
    try:
        value, names = _load(payload)
    except (ValueError, RecursionError) as exc:
        raise bad from exc
    if len(names) != len(set(names)):
        raise bad  # a duplicate field name, even for an unknown field
    v = value.get("v")
    if type(v) is not int or v != FORMAT_VERSION:
        raise bad
    kid, lid, machine = value.get("kid"), value.get("id"), value.get("machine")
    if not valid_kid(kid) or not valid_license_id(lid):
        raise bad
    if not (isinstance(machine, str) and 8 <= len(machine) <= 128
            and all(re.fullmatch(r"[A-Z0-9]+", g) for g in machine.split("-"))):
        raise bad
    customer = clean_customer(value.get("customer"))
    if customer is None:
        raise bad
    issued = parse_time(value.get("issued"))
    if issued is None:
        raise bad
    expires = None
    if "expires" in value:
        expires = parse_time(value["expires"])
        if expires is None or expires <= issued:
            raise bad
    features = value.get("features", [])
    if not (isinstance(features, list) and all(isinstance(f, str) for f in features)):
        raise bad
    return {"kid": kid, "id": lid, "machine": machine, "customer": customer, "issued": issued,
            "expires": expires, "features": features}


def verify_key(key, public_keys, *, machine=None, now=None) -> dict:
    """Run the app's checks in the app's order. ``public_keys`` maps kid -> 32 raw bytes or unpadded base64url.

    Raises ``LicenseError`` with the app's code. With ``machine`` also step 6, with ``now`` also step 7.
    Returns the validated payload dict.
    """
    payload, signature = parse_key(key)                      # 1
    kid = read_kid(payload)                                  # 2
    if kid not in public_keys:
        raise LicenseError("unknown_kid")
    try:                                                     # 4
        _public(public_keys[kid]).verify(signature, payload)
    except InvalidSignature as exc:
        raise LicenseError("bad_signature") from exc
    if read_version(payload) != FORMAT_VERSION:              # 3 (only now: nothing is believed before step 4)
        raise LicenseError("unsupported_version")
    fields = parse_payload(payload)                          # 5
    if machine is not None and fields["machine"] != machine:  # 6
        raise LicenseError("wrong_machine")
    if now is not None and fields["expires"] is not None and now > fields["expires"]:  # 7
        raise LicenseError("expired")
    return fields


def issue_key(private: Ed25519PrivateKey, kid, license_id, machine, customer, issued, expires=None) -> str:
    """Build, sign and VERIFY again with the matching public key. A key that does not verify is never returned."""
    payload = build_payload(kid, license_id, machine, customer, issued, expires)
    key = sign_payload(private, payload)
    verify_key(key, {kid: public_key_bytes(private)}, machine=machine)
    return key
