"""Public license request, "Add proof" and the private receipt-token status page."""
from flask import Blueprint, abort, redirect, render_template, request, url_for

from .. import licensing, ratelimit

bp = Blueprint("licenses", __name__, url_prefix="/license")

SLOW = "Too many tries from this connection. Please wait a while and try again."


@bp.after_request
def private(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@bp.route("/request", methods=["GET", "POST"])
def submit():
    error, code = None, 400
    if request.method == "POST":
        if not ratelimit.allow("web-req-ip", ratelimit.client_ip(), 10, 3600):
            error, code = SLOW, 429
        else:
            try:
                values = licensing.clean_submission(request.form, request.files)
                token = licensing.create_request(values)
                return redirect(url_for("licenses.status", token=token))
            except ValueError as exc:
                error = str(exc)
    return render_template("licenses/request.html", error=error), (code if error else 200)


@bp.route("/proof", methods=["GET", "POST"])
def proof():
    """For a request made inside the app: it has no screenshot yet. The id and token come from the app."""
    error, code, form = None, 400, request.form
    if request.method == "POST":
        request_id = form.get("request_id", "")
        if not (ratelimit.allow("proof-ip", ratelimit.client_ip(), 20, 3600)
                and ratelimit.allow("proof-id", request_id.strip()[:64], 10, 3600)):
            error, code = SLOW, 429
        else:
            try:
                token = licensing.add_proof(request_id, form.get("status_token", ""),
                                            request.files.get("payment_proof"), form)
                return redirect(url_for("licenses.status", token=token))
            except ValueError as exc:
                error = str(exc)
    return render_template("licenses/proof.html", error=error), (code if error else 200)


@bp.route("/status/<token>")
def status(token):
    row = licensing.customer_request(token)
    if not row:
        abort(404)
    return render_template("licenses/status.html", item=row, token=token)
