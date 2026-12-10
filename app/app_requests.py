"""License requests made by the desktop app (docs: WEBSITE_INTEGRATION.md, section 2)."""
import hashlib
import hmac
import secrets
import unicodedata

from . import db
from .license_v1 import is_valid_machine_code

PRODUCT = "natra-restaurant"
MAX_OPEN_PER_MACHINE = 3
OPEN_DAYS = 14      # an unfinished request stops counting against the machine
TOKEN_DAYS = 90     # after the request was made or last reviewed


class TooMany(Exception):
    pass


def _text(data, field, label, limit):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Enter the {label}.")
    value = value.strip()
    # Cc = control characters, Cs = lone surrogates (cannot be stored)
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in value):
        raise ValueError(f"Remove the special characters from the {label}.")
    if len(value) > limit:
        raise ValueError(f"The {label} is too long (limit {limit} characters).")
    return value


def clean(data):
    machine = data.get("machine_code")
    if not isinstance(machine, str) or not is_valid_machine_code(machine):
        raise ValueError("The machine code is not valid.")
    return (machine, _text(data, "restaurant", "restaurant name", 100),
            _text(data, "contact", "contact details", 200))


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create(machine, restaurant, contact):
    """Store a request awaiting proof. Returns (request_id, status_token)."""
    token = secrets.token_urlsafe(32)
    conn = db.get_db()
    with conn, conn.cursor() as cur:     # one transaction: commit, or roll back on error
        # serialise requests for one machine so the limit cannot be raced
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (machine,))
        cur.execute("""SELECT count(*) AS n FROM license_requests
            WHERE hardware_id = %s AND source = 'app' AND status IN ('awaiting_proof', 'pending')
              AND created_at > now() - make_interval(days => %s)""", (machine, OPEN_DAYS))
        if cur.fetchone()["n"] >= MAX_OPEN_PER_MACHINE:
            raise TooMany()
        cur.execute("""INSERT INTO license_requests
            (source, status, product_code, hardware_id, restaurant, contact, access_hash)
            VALUES ('app', 'awaiting_proof', %s, %s, %s, %s, %s) RETURNING public_id""",
            (PRODUCT, machine, restaurant, contact, _hash(token)))
        public_id = cur.fetchone()["public_id"]
    return public_id, token


def status(request_id, token, machine):
    """The answer for the app, or None for anything that does not match (one same 404)."""
    row = db.query("""SELECT id, hardware_id, access_hash, status, admin_note,
            COALESCE(reviewed_at, created_at) > now() - make_interval(days => %s) AS fresh
        FROM license_requests WHERE public_id = %s""", (TOKEN_DAYS, request_id), one=True)
    # compare even when there is no row, so both cases take the same path
    token_ok = hmac.compare_digest(_hash(token), row["access_hash"] if row else "0" * 64)
    if not (row and token_ok and row["hardware_id"] == machine and row["fresh"]):
        return None
    if row["status"] in ("awaiting_proof", "pending"):
        return {"status": "pending"}
    if row["status"] == "rejected":
        reason = row["admin_note"] or "The request was not approved. Please contact us."
        return {"status": "rejected", "reason": reason[:200]}
    issued = db.query("""SELECT license_key FROM licenses
        WHERE request_id = %s AND machine_code = %s AND NOT revoked
        ORDER BY issued_at DESC, created_at DESC LIMIT 1""", (row["id"], machine), one=True)
    if issued:
        return {"status": "approved", "license": issued["license_key"]}
    # approved with an old NATRA1 key, or the license was revoked
    return {"status": "rejected",
            "reason": "No usable key for this request. Please send a new request."}
