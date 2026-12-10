"""Private manual-payment license requests: submission and read queries.

Signing and the admin actions live in `license_issue.py`; the old NATRA1 signer was retired in phase 4 (W-29).
"""
import hashlib
import re
import secrets
import unicodedata

from . import db
from .app_requests import PRODUCT
from .license_v1 import normalize_machine_code

MAX_PROOF = 2 * 1024 * 1024
KINDS = {"image/jpeg", "image/png", "image/webp"}
NOT_FOUND = "We could not find a request with that id and token. Check both and try again."


def _mime(blob):
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(blob) > 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp"
    return None


def _plain(value, label, low, high, required=True):
    """Trimmed text of low..high characters without control characters."""
    value = (value or "").strip()
    if not value and not required:
        return ""
    if not low <= len(value) <= high or any(unicodedata.category(c) in ("Cc", "Cs") for c in value):
        raise ValueError(f"Please enter {label} ({low}-{high} characters)." if required
                         else f"{label[0].upper() + label[1:]} is too long or has special characters.")
    return value


def read_proof(proof):
    """(bytes, mime) of an uploaded screenshot, or ValueError with a sentence the person can read."""
    if not proof or not proof.filename:
        raise ValueError("Upload your payment screenshot.")
    blob = proof.read(MAX_PROOF + 1)
    if not blob or len(blob) > MAX_PROOF:
        raise ValueError("Payment screenshot must be 2 MB or less.")
    mime = _mime(blob)
    if mime not in KINDS:
        raise ValueError("Upload a JPG, PNG or WebP screenshot.")
    return blob, mime


def _note(form):
    note = (form.get("payment_note") or "").strip()
    if len(note) > 150 or any(unicodedata.category(c) in ("Cc", "Cs") for c in note):
        raise ValueError("Payment reference is too long or has special characters.")
    return note


def clean_submission(form, files):
    """The website request form. The product is fixed; the machine code follows the app's rule."""
    name = _plain(form.get("customer_name"), "your full name", 2, 120)
    email = (form.get("customer_email") or "").strip()
    if not 5 <= len(email) <= 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("Enter a valid email address.")
    restaurant = _plain(form.get("restaurant"), "the restaurant name", 1, 100, required=False)
    machine = normalize_machine_code(form.get("machine_code"))
    if machine is None:
        raise ValueError("The machine code is not valid. Copy it from the app's activation screen: "
                         "four groups of four letters and digits, like 7K2M-9QXD-4TPA-H3WZ.")
    note = _note(form)
    blob, mime = read_proof(files.get("payment_proof"))
    return name, email, restaurant or None, machine, note, blob, mime


def create_request(values):
    token = secrets.token_urlsafe(32)
    access_hash = hashlib.sha256(token.encode()).hexdigest()
    name, email, restaurant, machine, note, blob, mime = values
    db.execute("""INSERT INTO license_requests (
       customer_name,customer_email,restaurant,product_code,hardware_id,payment_note,
       proof_data,proof_mime,access_hash
    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
               (name, email, restaurant, PRODUCT, machine, note, blob, mime, access_hash))
    return token


def add_proof(request_id, token, file, form):
    """Attach the screenshot to a request that came from the app (status awaiting_proof -> pending)."""
    request_id, token = (request_id or "").strip(), (token or "").strip()
    if not (8 <= len(request_id) <= 64 and 8 <= len(token) <= 128):
        raise ValueError(NOT_FOUND)
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = db.query("SELECT status FROM license_requests WHERE public_id = %s AND access_hash = %s",
                   (request_id, digest), one=True)
    if not row:
        raise ValueError(NOT_FOUND)
    if row["status"] != "awaiting_proof":
        raise ValueError("This request already has its payment proof, or it was already reviewed.")
    note = _note(form)
    blob, mime = read_proof(file)
    done = db.execute("""UPDATE license_requests SET proof_data=%s, proof_mime=%s, status='pending',
        payment_note=COALESCE(NULLIF(%s, ''), payment_note)
        WHERE public_id=%s AND access_hash=%s AND status='awaiting_proof' RETURNING id""",
                      (blob, mime, note, request_id, digest), returning=True)
    if not done:  # reviewed or completed by someone else a moment ago
        raise ValueError("This request already has its payment proof, or it was already reviewed.")
    return token


def customer_request(token):
    """The private status page. The key shown is the newest usable v1 license, never an old NATRA1 key."""
    if not token or len(token) > 128:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    return db.query("""SELECT r.id, r.product_code, r.hardware_id, r.status, r.admin_note, r.created_at,
               r.legacy, r.public_id, r.restaurant, r.source, (r.proof_mime IS NOT NULL) AS has_proof, l.license_key
        FROM license_requests r
        LEFT JOIN LATERAL (SELECT license_key FROM licenses
                           WHERE request_id = r.id AND NOT revoked
                           ORDER BY issued_at DESC, created_at DESC LIMIT 1) l ON true
        WHERE r.access_hash = %s""", (digest,), one=True)


def list_requests(status, search=""):
    if status not in ("awaiting_proof", "pending", "approved", "rejected"):
        status = "pending"
    search = search.strip()[:100]
    where, args = "status = %s", [status]
    if search:  # LIKE wildcards typed by the admin are searched for literally
        where += """ AND concat_ws(' ', customer_name, customer_email, restaurant, contact,
                       hardware_id, public_id, id::text) ILIKE %s"""
        args.append("%" + re.sub(r"([\\%_])", r"\\\1", search) + "%")
    return db.query("SELECT id, customer_name, customer_email, product_code, hardware_id, payment_note, source,"
                    " restaurant, contact, status, paid, legacy, created_at, reviewed_at FROM license_requests"
                    f" WHERE {where} ORDER BY created_at DESC LIMIT 200", args)


def admin_request(request_id):
    return db.query("""SELECT id, customer_name, customer_email, product_code,
        hardware_id, payment_note, proof_mime, source, restaurant, contact, status, paid, legacy,
        license_key, admin_note, created_at, reviewed_at
        FROM license_requests WHERE id=%s""", (request_id,), one=True)


def request_licenses(request_id):
    return db.query("""SELECT license_id, kid, issued_at, expires_at, revoked, revoked_at, revoke_reason, license_key
        FROM licenses WHERE request_id = %s ORDER BY issued_at DESC, created_at DESC""", (request_id,))


def request_audit(request_id):
    return db.query("""SELECT actor, action, note, license_id, created_at FROM license_audit
        WHERE request_id = %s ORDER BY created_at DESC, id DESC LIMIT 50""", (request_id,))


def checks(item):
    """What the admin should see before approving (W-12)."""
    canonical = normalize_machine_code(item["hardware_id"])
    others = db.query("""SELECT r.id FROM licenses l JOIN license_requests r ON r.id = l.request_id
        WHERE l.machine_code = %s AND NOT l.revoked AND l.request_id <> %s
          AND (l.expires_at IS NULL OR l.expires_at > now()) ORDER BY l.issued_at DESC LIMIT 5""",
        (canonical or "", item["id"])) if canonical else []
    return {"machine_ok": canonical == item["hardware_id"], "machine_fixable": bool(canonical),
            "has_proof": bool(item["proof_mime"]), "paid": item["paid"],
            "other_requests": [r["id"] for r in others]}


def get_proof(request_id):
    return db.query("SELECT proof_data, proof_mime FROM license_requests WHERE id=%s",
                    (request_id,), one=True)
