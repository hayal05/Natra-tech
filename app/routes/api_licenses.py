"""JSON API used by the desktop app. No cookies, no CSRF token, no redirects."""
import json
import re

import psycopg2
from flask import Blueprint, current_app, jsonify, request
from werkzeug.exceptions import HTTPException

from .. import app_requests, ratelimit

bp = Blueprint("api_licenses", __name__, url_prefix="/api/license")

MAX_BODY = 16 * 1024
ID_PATTERN = re.compile(r"[!-~]{8,256}")   # printable ASCII, no spaces


def _error(code, message):
    return jsonify(error=message), code


def _slow_down():
    return _error(429, "Too many tries. Please wait a while and try again.")


@bp.after_request
def private(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@bp.errorhandler(Exception)
def failed(exc):
    if isinstance(exc, HTTPException):
        return _error(exc.code, "The request could not be processed.")
    current_app.logger.error("license API failure", exc_info=exc)
    code = 503 if isinstance(exc, psycopg2.OperationalError) else 500
    return _error(code, "The license service is unavailable. Please try again later.")


def _body():
    """The JSON object sent, or an error reply. Never reads more than the cap."""
    if not request.is_json:
        return None, _error(415, "Send the request as JSON.")
    if (request.content_length or 0) > MAX_BODY:
        return None, _error(413, "The request is too large.")
    raw = b""
    while len(raw) <= MAX_BODY:
        chunk = request.stream.read(MAX_BODY + 1 - len(raw))
        if not chunk:
            break
        raw += chunk
    if len(raw) > MAX_BODY:
        return None, _error(413, "The request is too large.")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        return None, _error(400, "The request is not valid JSON.")
    return data, None


@bp.post("/requests")
def create():
    if not ratelimit.allow("req-ip", ratelimit.client_ip(), 10, 3600):
        return _slow_down()
    data, error = _body()
    if error:
        return error
    try:
        values = app_requests.clean(data)
    except ValueError as exc:
        return _error(400, str(exc))
    # backstop against many addresses filling the database
    if not ratelimit.allow("req-all", "all", 200, 86400):
        return _slow_down()
    try:
        request_id, token = app_requests.create(*values)
    except app_requests.TooMany:
        return _error(429, "This computer already has requests waiting. Please contact us.")
    ratelimit.cleanup()
    return jsonify(request_id=request_id, status_token=token), 201


@bp.post("/status")
def status():
    # generous per address: a restaurant's computers share one, and the app auto-checks
    if not ratelimit.allow("st-ip", ratelimit.client_ip(), 300, 3600):
        return _slow_down()
    data, error = _body()
    if error:
        return error
    values = [data.get(k) for k in ("request_id", "status_token", "machine_code")]
    if not all(isinstance(v, str) and ID_PATTERN.fullmatch(v) for v in values):
        return _error(404, "not found")
    if not ratelimit.allow("st-id", values[0], 90, 3600):
        return _slow_down()
    answer = app_requests.status(*values)
    return jsonify(answer) if answer else _error(404, "not found")
