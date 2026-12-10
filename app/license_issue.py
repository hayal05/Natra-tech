"""Admin actions on license requests (phase 4: W-13..W-19).

Every action runs in ONE transaction and writes its audit row in it, so a key is never stored without its audit
entry, and a failed signature leaves nothing behind. Keys are format v1 only (`license_v1.py`); the old NATRA1
signer is gone (W-29).
"""
import os
import uuid
from datetime import datetime, time, timedelta, timezone

from flask import current_app

from . import db
from .license_v1 import clean_customer, issue_key, load_private_key, normalize_machine_code, valid_kid

DEFAULT_DAILY_CAP = 20
MAX_NOTE = 500
MAX_EXPIRY_YEARS = 10


class IssueError(ValueError):
    """A refusal the admin can read."""


def daily_cap():
    try:
        return max(int(os.environ.get("LICENSE_DAILY_CAP", DEFAULT_DAILY_CAP)), 1)
    except ValueError:
        return DEFAULT_DAILY_CAP


def _note(text, label="note", required=False):
    text = (text or "").strip()
    if required and not text:
        raise IssueError(f"Write a {label}.")
    if len(text) > MAX_NOTE:
        raise IssueError(f"The {label} is too long (limit {MAX_NOTE} characters).")
    return text


def parse_expiry(text, now=None):
    """'' -> None (perpetual); 'YYYY-MM-DD' -> the END of that day, UTC. Must be in the future."""
    text = (text or "").strip()
    if not text:
        return None
    now = now or datetime.now(timezone.utc)
    try:
        day = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise IssueError("Enter the expiry date as YYYY-MM-DD, or leave it blank for a key that never expires.")
    moment = datetime.combine(day, time(23, 59, 59), tzinfo=timezone.utc)
    if moment <= now:
        raise IssueError("The expiry date must be in the future.")
    if moment > now + timedelta(days=366 * MAX_EXPIRY_YEARS):
        raise IssueError(f"The expiry date is more than {MAX_EXPIRY_YEARS} years away. Leave it blank for a perpetual key.")
    return moment


def _signer():
    encoded = os.environ.get("NATRA_LICENSE_PRIVATE_KEY", "").strip()
    if not encoded:
        raise IssueError("License signing is not configured yet. Nothing was issued.")
    try:
        private = load_private_key(encoded)
    except ValueError:
        raise IssueError("The signing key is not valid. Nothing was issued.")
    kid = os.environ.get("NATRA_LICENSE_KID", "k1").strip()
    if not valid_kid(kid):
        raise IssueError("The signing key id is not valid. Nothing was issued.")
    return private, kid


def _audit(cur, actor, action, request_id=None, license_id=None, note=None):
    cur.execute("INSERT INTO license_audit (actor, action, request_id, license_id, note) VALUES (%s,%s,%s,%s,%s)",
                (actor, action, request_id, license_id, (note or None) and note[:MAX_NOTE]))


def _lock_request(cur, request_id):
    cur.execute("""SELECT id, source, status, paid, product_code, hardware_id, customer_name, restaurant, legacy,
                          (proof_mime IS NOT NULL) AS has_proof, admin_note
                   FROM license_requests WHERE id = %s FOR UPDATE""", (request_id,))
    row = cur.fetchone()
    if not row:
        raise IssueError("Request does not exist.")
    return row


def _licenses(cur, request_id):
    cur.execute("""SELECT license_id, license_key, expires_at, revoked FROM licenses
                   WHERE request_id = %s ORDER BY issued_at DESC, created_at DESC""", (request_id,))
    return cur.fetchall()


def _sign_and_store(cur, row, admin_id, expires):
    """Build, sign, SELF-VERIFY (inside issue_key), then store. Returns (license_id, key)."""
    private, kid = _signer()
    machine = normalize_machine_code(row["hardware_id"])
    if machine is None:
        raise IssueError("This request's machine code is not in the app's format, so no key can be issued. "
                         "Ask the customer to send a new request from the app.")
    customer = row["restaurant"] or row["customer_name"] or ""
    if clean_customer(customer) is None:
        raise IssueError("This request has no valid customer name for the key.")
    # one issuer at a time, so the daily cap cannot be raced
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('license-issue'))")
    cur.execute("SELECT count(*) AS n FROM licenses WHERE issued_at > now() - interval '1 day'")
    if cur.fetchone()["n"] >= daily_cap():
        raise IssueError(f"The daily limit of {daily_cap()} keys is reached. Try again tomorrow, "
                         "or raise LICENSE_DAILY_CAP on Render.")
    license_id = str(uuid.uuid4())
    issued = datetime.now(timezone.utc).replace(microsecond=0)
    try:
        key = issue_key(private, kid, license_id, machine, customer, issued, expires)
    except ValueError as exc:  # LicenseError is a ValueError; the message names no secret
        current_app.logger.error("license signing refused: %s", exc)
        raise IssueError("The key could not be built and verified. Nothing was issued.")
    cur.execute("""INSERT INTO licenses (license_id, request_id, machine_code, customer, kid, license_key,
                       issued_at, expires_at, issued_by)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (license_id, row["id"], machine, customer.strip(), kid, key, issued, expires, admin_id))
    current_app.logger.warning("license issued: id=%s request=%s kid=%s", license_id, row["id"], kid)
    return license_id, key


def approve(request_id, admin_id, actor, note="", expiry="", override=False, override_note=""):
    """Approve and issue. Returns (license_key, created). A repeat returns the same key and creates nothing."""
    note, override_note = _note(note, "customer note"), _note(override_note, "reason for the override")
    expires = parse_expiry(expiry)
    conn = db.get_db()
    with conn, conn.cursor() as cur:
        row = _lock_request(cur, request_id)
        existing = [l for l in _licenses(cur, request_id) if not l["revoked"]]
        if row["status"] == "approved" and existing:
            return existing[0]["license_key"], False
        if row["status"] == "rejected":
            raise IssueError("This request was rejected.")
        if row["status"] == "approved":
            if not row["legacy"]:
                raise IssueError("This key was revoked. Use \"Issue a new key\" to renew it.")
            # approved earlier with an old NATRA1 key (which the app refuses): re-issue, payment was checked then
        elif not (row["has_proof"] and row["paid"]):
            if not override:
                raise IssueError("Approval needs a payment screenshot and the \"payment verified\" tick. "
                                 "To approve without them, tick the override and say why.")
            _note(override_note, "reason for the override", required=True)
        license_id, key = _sign_and_store(cur, row, admin_id, expires)
        cur.execute("""UPDATE license_requests SET status='approved', license_key=%s, approved_by=%s,
                       admin_note=COALESCE(NULLIF(%s, ''), admin_note), reviewed_at=now() WHERE id=%s""",
                    (key, admin_id, note, request_id))
        detail = ("OVERRIDE: " + override_note) if override_note and not (row["has_proof"] and row["paid"]) else ""
        detail += (" | " if detail else "") + ("expires " + expires.strftime("%Y-%m-%d") if expires else "perpetual")
        _audit(cur, actor, "approve", request_id, license_id, detail)
    return key, True


def reject(request_id, admin_id, actor, reason):
    reason = _note(reason, "reason (the customer can read it)", required=True)
    conn = db.get_db()
    with conn, conn.cursor() as cur:
        row = _lock_request(cur, request_id)
        if row["status"] not in ("awaiting_proof", "pending"):
            raise IssueError("This request was already reviewed. To withdraw a key, revoke it.")
        cur.execute("""UPDATE license_requests SET status='rejected', license_key=NULL, approved_by=%s,
                       admin_note=%s, reviewed_at=now() WHERE id=%s""", (admin_id, reason, request_id))
        _audit(cur, actor, "reject", request_id, None, reason)


def set_paid(request_id, actor, paid):
    conn = db.get_db()
    with conn, conn.cursor() as cur:
        row = _lock_request(cur, request_id)
        if row["status"] not in ("awaiting_proof", "pending"):
            raise IssueError("The payment tick can only be changed before the request is reviewed.")
        if row["paid"] != paid:
            cur.execute("UPDATE license_requests SET paid=%s WHERE id=%s", (paid, request_id))
            _audit(cur, actor, "mark_paid" if paid else "unmark_paid", request_id)


def revoke(license_id, actor, reason):
    reason = _note(reason, "reason for revoking", required=True)
    try:
        uuid.UUID(license_id)
    except (ValueError, AttributeError, TypeError):
        raise IssueError("License does not exist.")
    conn = db.get_db()
    with conn, conn.cursor() as cur:
        cur.execute("SELECT request_id, revoked FROM licenses WHERE license_id = %s FOR UPDATE", (license_id,))
        row = cur.fetchone()
        if not row:
            raise IssueError("License does not exist.")
        if row["revoked"]:
            raise IssueError("This license is already revoked.")
        cur.execute("UPDATE licenses SET revoked=true, revoked_at=now(), revoke_reason=%s WHERE license_id=%s",
                    (reason, license_id))
        _audit(cur, actor, "revoke", row["request_id"], license_id, reason)
    return row["request_id"]


def renew(request_id, admin_id, actor, expiry=""):
    """A renewal is a NEW key with a NEW license id. The old one stays valid until it expires or is revoked."""
    expires = parse_expiry(expiry)
    conn = db.get_db()
    with conn, conn.cursor() as cur:
        row = _lock_request(cur, request_id)
        everything = _licenses(cur, request_id)
        if row["status"] != "approved" or not everything:
            raise IssueError("Only a request with an issued key can be renewed.")
        live = [l for l in everything if not l["revoked"]]
        if live:
            current = max((l["expires_at"] for l in live if l["expires_at"]), default=None)
            if any(l["expires_at"] is None for l in live):
                raise IssueError("This license never expires, so there is nothing to renew.")
            if expires is not None and expires <= current:
                raise IssueError("The new expiry date must be later than the current one ("
                                 + current.strftime("%Y-%m-%d") + ").")
        license_id, key = _sign_and_store(cur, row, admin_id, expires)
        cur.execute("UPDATE license_requests SET license_key=%s WHERE id=%s", (key, request_id))
        _audit(cur, actor, "renew", request_id, license_id,
               "expires " + expires.strftime("%Y-%m-%d") if expires else "perpetual")
    return key
