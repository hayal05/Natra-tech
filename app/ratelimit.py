"""Fixed-window counters in PostgreSQL: shared by all workers, kept across restarts."""
import hashlib
import hmac

from flask import current_app, request

from . import db


def client_ip():
    """Visitor address. Render sits behind Cloudflare, which sets CF-Connecting-IP itself."""
    if current_app.config["ENV"] == "production":
        forwarded = request.headers.get("CF-Connecting-IP", "").strip()
        if forwarded:
            return forwarded
    return request.remote_addr or "unknown"


def allow(name, subject, limit, seconds):
    """Count one hit; False once `subject` passed `limit` in the current window.

    The subject is stored only as a keyed hash, so the table holds no addresses."""
    key = current_app.config["SECRET_KEY"].encode()
    digest = hmac.new(key, subject.encode("utf-8", "replace"), hashlib.sha256).hexdigest()
    row = db.execute(
        """INSERT INTO rate_limits (bucket, window_start)
           VALUES (%s, to_timestamp(floor(extract(epoch FROM now()) / %s) * %s))
           ON CONFLICT (bucket, window_start) DO UPDATE SET hits = rate_limits.hits + 1
           RETURNING hits""",
        (f"{name}:{digest}", seconds, seconds), returning=True)
    return row["hits"] <= limit


def cleanup():
    db.execute("DELETE FROM rate_limits WHERE window_start < now() - interval '2 days'")
