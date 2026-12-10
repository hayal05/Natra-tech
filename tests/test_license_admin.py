"""Phase 4 (W-11..W-19, W-29): approve, reject, paid tick, revoke, renew, audit. Real PostgreSQL, see support.py."""
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

from support import MACHINE, READY, DbCase

REVIEW = "/admin/licenses/1/review"


def future(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%d")


@unittest.skipUnless(READY, "TEST_DATABASE_URL or web packages missing")
class LicenseAdminTest(DbCase):
    def setUp(self):
        super().setUp()
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from app import license_v1
        self.lv = license_v1
        private = Ed25519PrivateKey.generate()
        seed = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                     serialization.NoEncryption())
        self.public = license_v1.public_key_bytes(private)
        env = mock.patch.dict(os.environ, {"NATRA_LICENSE_PRIVATE_KEY": license_v1.b64u_encode(seed),
                                           "NATRA_LICENSE_KID": "k1"})
        env.start()
        self.addCleanup(env.stop)
        self.admin()

    # -- helpers
    def act(self, action, request_id=1, **fields):
        return self.client.post(f"/admin/licenses/{request_id}/review",
                                data={"csrf_token": "k", "action": action, **fields})

    def ready(self, **change):
        """An app request with proof and the paid tick: approvable by the book."""
        self.make(**change)
        self.sql("UPDATE license_requests SET status='pending', proof_data='x', proof_mime='image/png', paid=true"
                 " WHERE id = (SELECT max(id) FROM license_requests)")
        return self.sql("SELECT max(id) FROM license_requests")[0][0]

    def keys(self):
        return [r[0] for r in self.sql("SELECT license_key FROM licenses ORDER BY issued_at, created_at")]

    def audit(self):
        return [r[0] for r in self.sql("SELECT action FROM license_audit ORDER BY id")]

    def verified(self, key, **kw):
        return self.lv.verify_key(key, {"k1": self.public}, **kw)

    # -- approve
    def test_approve_issues_a_key_the_verifier_accepts(self):
        self.ready()
        reply = self.act("approve", expires="", admin_note="Thank you")
        self.assertEqual(reply.status_code, 302)
        key, = self.keys()
        fields = self.verified(key, machine=MACHINE)
        self.assertEqual((fields["customer"], fields["machine"], fields["kid"]), ("Natra Grill", MACHINE, "k1"))
        self.assertIsNone(fields["expires"])
        payload = self.lv.b64u_decode(key.split(".")[0])
        self.assertNotIn(b"expires", payload)               # left out, never null
        self.assertFalse(key.startswith("NATRA1."))
        row = self.sql("SELECT status, license_key, admin_note, approved_by FROM license_requests")[0]
        self.assertEqual(row, ("approved", key, "Thank you", 1))
        self.assertEqual(self.sql("SELECT license_id::text, issued_by FROM licenses")[0][1], 1)
        self.assertEqual(self.sql("SELECT license_id::text FROM licenses")[0][0], fields["id"])
        self.assertEqual(self.audit(), ["approve"])

    def test_the_app_receives_the_key_after_approval(self):
        t = self.ticket()
        self.sql("UPDATE license_requests SET status='pending', proof_data='x', proof_mime='image/png', paid=true")
        self.act("approve")
        answer = self.post("status", t).json
        self.assertEqual(answer["status"], "approved")
        self.assertEqual(self.verified(answer["license"], machine=MACHINE)["machine"], MACHINE)

    def test_expiry_is_the_end_of_that_day_utc(self):
        self.ready()
        day = future(30)
        self.act("approve", expires=day)
        fields = self.verified(self.keys()[0])
        self.assertEqual(fields["expires"].strftime("%Y-%m-%d %H:%M:%S"), day + " 23:59:59")
        self.assertIsNotNone(self.sql("SELECT expires_at FROM licenses")[0][0])

    def test_bad_expiry_dates_issue_nothing(self):
        self.ready()
        for bad in (future(-1), "tomorrow", "2030-02-30", future(366 * 11)):
            reply = self.act("approve", expires=bad)
            self.assertEqual(reply.status_code, 400, bad)
        self.assertEqual(self.keys(), [])
        self.assertEqual(self.sql("SELECT status FROM license_requests"), [("pending",)])

    def test_approve_twice_is_idempotent(self):
        self.ready()
        self.act("approve")
        first = self.keys()
        again = self.act("approve", expires=future(10))
        self.assertEqual(again.status_code, 302)
        self.assertEqual(self.keys(), first)
        self.assertEqual(self.audit(), ["approve"])

    def test_approval_needs_proof_and_paid_or_an_override_with_a_note(self):
        self.make()                                          # awaiting_proof, no screenshot, not paid
        self.assertEqual(self.act("approve").status_code, 400)
        self.assertEqual(self.act("approve", override="1", override_note=" ").status_code, 400)
        self.assertEqual(self.keys(), [])
        self.sql("UPDATE license_requests SET proof_data='x', proof_mime='image/png', status='pending'")
        self.assertEqual(self.act("approve").status_code, 400)       # proof but not ticked
        self.assertEqual(self.act("mark_paid").status_code, 302)
        self.assertEqual(self.act("approve").status_code, 302)
        self.assertEqual(len(self.keys()), 1)

    def test_override_works_for_an_app_request_without_proof_and_is_audited(self):
        self.make()
        reply = self.act("approve", override="1", override_note="Paid in cash at the office")
        self.assertEqual(reply.status_code, 302)
        self.assertEqual(len(self.keys()), 1)
        note = self.sql("SELECT note FROM license_audit")[0][0]
        self.assertTrue(note.startswith("OVERRIDE: Paid in cash"))
        # the customer-visible note stays free of it
        self.assertIsNone(self.sql("SELECT admin_note FROM license_requests")[0][0])

    def test_a_machine_code_the_app_would_refuse_is_never_signed(self):
        self.ready()
        self.sql("UPDATE license_requests SET hardware_id = 'OLD-HARDWARE-ID'")
        reply = self.act("approve")
        self.assertEqual(reply.status_code, 400)
        self.assertIn(b"not in the app", reply.data)
        self.assertEqual((self.keys(), self.sql("SELECT status FROM license_requests")), ([], [("pending",)]))

    def test_a_web_request_with_a_tidy_lowercase_code_is_normalized(self):
        self.sql("""INSERT INTO license_requests (source, customer_name, customer_email, product_code, hardware_id,
                    proof_data, proof_mime, access_hash, paid)
                    VALUES ('web', 'Abebe', 'a@b.co', 'p', '7k2m-9qxd-4tpa-h3wz', 'x', 'image/png', %s, true)""",
                 "h" * 64)
        self.assertEqual(self.act("approve").status_code, 302)
        self.assertEqual(self.verified(self.keys()[0], machine=MACHINE)["customer"], "Abebe")

    def test_no_signing_key_or_a_broken_one_issues_nothing(self):
        self.ready()
        for value in ("", "not-a-key", "AAAA"):
            with mock.patch.dict(os.environ, {"NATRA_LICENSE_PRIVATE_KEY": value}):
                reply = self.act("approve")
            self.assertEqual(reply.status_code, 400, value)
            self.assertNotIn(value.encode() or b"\0", reply.data)
        self.assertEqual((self.keys(), self.audit()), ([], []))

    def test_a_key_that_fails_its_self_check_leaves_nothing_behind(self):
        self.ready()
        with mock.patch("app.license_issue.issue_key", side_effect=ValueError("bad_signature")):
            reply = self.act("approve")
        self.assertEqual(reply.status_code, 400)
        self.assertEqual((self.keys(), self.audit(), self.sql("SELECT status FROM license_requests")),
                         ([], [], [("pending",)]))

    def test_a_database_error_after_signing_rolls_everything_back(self):
        self.ready()
        with mock.patch("app.license_issue._audit", side_effect=RuntimeError("boom")):
            self.assertEqual(self.act("approve").status_code, 500)
        self.assertEqual((self.keys(), self.sql("SELECT status, license_key FROM license_requests")),
                         ([], [("pending", None)]))

    def test_daily_cap(self):
        with mock.patch.dict(os.environ, {"LICENSE_DAILY_CAP": "2"}):
            for i in range(3):
                n = self.ready(machine_code="2222-3333-4444-555" + "6789"[i])
                reply = self.act("approve", request_id=n)
                self.assertEqual(reply.status_code, 302 if i < 2 else 400, i)
        self.assertEqual(len(self.keys()), 2)

    # -- legacy (W-29)
    def test_the_old_signer_is_gone(self):
        from app import licensing
        self.assertFalse(hasattr(licensing, "sign_license"))
        self.assertFalse(hasattr(licensing, "review"))

    def test_an_old_natra1_approval_can_be_reissued_as_v1(self):
        self.sql("""INSERT INTO license_requests (source, customer_name, customer_email, product_code, hardware_id,
                    proof_data, proof_mime, access_hash, status, license_key)
                    VALUES ('web', 'Abebe', 'a@b.co', 'p', %s, 'x', 'image/png', %s, 'approved', 'NATRA1.a.b')""",
                 MACHINE, "l" * 64)
        self.assertTrue(self.sql("SELECT legacy FROM license_requests")[0][0])
        page = self.client.get("/admin/licenses/1")
        self.assertIn(b"old-format key", page.data)
        self.assertEqual(self.act("approve").status_code, 302)           # no paid tick needed: checked back then
        key, = self.keys()
        self.verified(key, machine=MACHINE)
        self.assertFalse(self.sql("SELECT legacy FROM license_requests")[0][0])
        self.assertEqual(self.act("approve").status_code, 302)           # still idempotent
        self.assertEqual(len(self.keys()), 1)

    def test_customer_status_page_never_shows_an_old_key(self):
        token = "tok-" + "a" * 40
        import hashlib
        self.sql("""INSERT INTO license_requests (source, customer_name, customer_email, product_code, hardware_id,
                    proof_data, proof_mime, access_hash, status, license_key)
                    VALUES ('web', 'Abebe', 'a@b.co', 'p', %s, 'x', 'image/png', %s, 'approved', 'NATRA1.a.b')""",
                 MACHINE, hashlib.sha256(token.encode()).hexdigest())
        anonymous = self.app.test_client()
        page = anonymous.get(f"/license/status/{token}")
        self.assertIn(b"needs to be replaced", page.data)
        self.assertNotIn(b"NATRA1.", page.data)
        self.act("approve")
        page = anonymous.get(f"/license/status/{token}")
        self.assertIn(self.keys()[0].encode(), page.data)

    # -- reject, paid tick
    def test_reject_needs_a_reason_and_the_app_shows_it(self):
        t = self.ticket()
        self.assertEqual(self.act("reject", admin_note="  ").status_code, 400)
        self.assertEqual(self.act("reject", admin_note="x" * 501).status_code, 400)
        self.assertEqual(self.act("reject", admin_note="No payment found").status_code, 302)
        self.assertEqual(self.post("status", t).json, {"status": "rejected", "reason": "No payment found"})
        self.assertEqual(self.audit(), ["reject"])
        self.assertEqual(self.act("reject", admin_note="again").status_code, 400)
        self.assertEqual(self.act("approve", override="1", override_note="x").status_code, 400)

    def test_paid_tick_is_audited_once_per_change_and_locks_after_review(self):
        self.make()
        for action in ("mark_paid", "mark_paid", "unmark_paid"):
            self.assertEqual(self.act(action).status_code, 302)
        self.assertEqual(self.audit(), ["mark_paid", "unmark_paid"])
        self.act("reject", admin_note="no")
        self.assertEqual(self.act("mark_paid").status_code, 400)

    # -- revoke, renew
    def test_revoke_marks_the_license_and_the_app_stops_getting_a_key(self):
        t = self.ticket()
        self.sql("UPDATE license_requests SET status='pending', proof_data='x', proof_mime='image/png', paid=true")
        self.act("approve")
        lid = self.sql("SELECT license_id::text FROM licenses")[0][0]
        self.assertEqual(self.act("revoke", license_id=lid, reason="").status_code, 400)
        self.assertEqual(self.act("revoke", license_id="nonsense", reason="r").status_code, 400)
        self.assertEqual(self.act("revoke", license_id=str(uuid.uuid4()), reason="r").status_code, 400)
        self.assertEqual(self.act("revoke", license_id=lid, reason="Refunded").status_code, 302)
        row = self.sql("SELECT revoked, revoked_at IS NOT NULL, revoke_reason FROM licenses")[0]
        self.assertEqual(row, (True, True, "Refunded"))
        self.assertEqual(self.post("status", t).json["status"], "rejected")
        self.assertEqual(self.act("revoke", license_id=lid, reason="again").status_code, 400)
        self.assertEqual(self.audit(), ["approve", "revoke"])
        # a revoked key is not silently re-issued by pressing approve again
        self.assertEqual(self.act("approve").status_code, 400)
        self.assertEqual(len(self.keys()), 1)

    def test_renew_is_a_new_key_with_a_later_expiry(self):
        t = self.ticket()
        self.sql("UPDATE license_requests SET status='pending', proof_data='x', proof_mime='image/png', paid=true")
        self.act("approve", expires=future(30))
        old, = self.keys()
        self.assertEqual(self.act("renew", expires=future(10)).status_code, 400)     # not later
        self.assertEqual(self.act("renew", expires="nope").status_code, 400)
        self.assertEqual(self.act("renew", expires=future(400)).status_code, 302)
        keys = self.keys()
        self.assertEqual(len(keys), 2)
        ids = {self.verified(k)["id"] for k in keys}
        self.assertEqual(len(ids), 2)                                                # new license id
        self.assertEqual(self.post("status", t).json["license"], keys[1])             # the newest is served
        self.assertEqual(self.sql("SELECT license_key FROM license_requests"), [(keys[1],)])
        self.assertEqual(self.audit(), ["approve", "renew"])
        self.assertEqual(self.sql("SELECT count(*) FROM licenses WHERE NOT revoked"), [(2,)])   # old one stays valid

    def test_a_perpetual_license_cannot_be_renewed_but_a_fully_revoked_one_can(self):
        self.ready()
        self.act("approve")
        self.assertEqual(self.act("renew", expires=future(20)).status_code, 400)
        lid = self.sql("SELECT license_id::text FROM licenses")[0][0]
        self.act("revoke", license_id=lid, reason="Replaced")
        self.assertEqual(self.act("renew", expires=future(20)).status_code, 302)
        self.assertEqual(len(self.keys()), 2)

    def test_renew_before_any_approval_is_refused(self):
        self.make()
        self.assertEqual(self.act("renew").status_code, 400)

    # -- admin pages
    def test_pages_render_in_every_state_and_escape_input(self):
        self.ready(restaurant="<script>alert(1)</script>")
        pages = ["/admin/licenses/1"]
        self.act("mark_paid")
        pages.append("/admin/licenses/1")
        self.act("approve", expires=future(5))
        pages.append("/admin/licenses/1")
        self.act("revoke", license_id=self.sql("SELECT license_id::text FROM licenses")[0][0], reason="r")
        self.act("renew", expires=future(9))
        pages.append("/admin/licenses/1")
        for url in pages:
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200, url)
            self.assertNotIn(b"<script>alert(1)", page.data)
        body = self.client.get("/admin/licenses/1").data
        for expected in (b"Revoked", b"Active", b"History", b"revoke", b"renew"):
            self.assertIn(expected, body)
        self.assertEqual(self.client.get("/admin/licenses/99").status_code, 404)
        self.assertEqual(self.client.get("/admin/licenses?status=approved").status_code, 200)

    def test_checks_show_another_live_license_for_the_machine(self):
        self.ready()
        self.act("approve")
        self.make()                                           # a second request, same machine
        page = self.client.get("/admin/licenses/2").data
        self.assertIn(b"No other live license for this machine: <a", page)

    def test_search_finds_by_restaurant_code_and_id_and_treats_wildcards_literally(self):
        self.make(restaurant="Natra Grill")
        self.make(restaurant="Sheba Cafe", machine_code="2222-3333-4444-5555")
        status = "awaiting_proof"
        def found(q):
            return self.client.get("/admin/licenses", query_string={"status": status, "q": q}).data
        self.assertIn(b"Sheba Cafe", found("sheba"))
        self.assertNotIn(b"Natra Grill", found("sheba"))
        self.assertIn(b"Natra Grill", found("7K2M-9QXD"))
        self.assertIn(b"Natra Grill", found(self.sql("SELECT public_id FROM license_requests WHERE id=1")[0][0]))
        self.assertIn(b"No matching requests", found("%"))
        self.assertIn(b"No matching requests", found("_____"))
        self.assertIn(b"Sheba Cafe", found(""))

    def test_unknown_action_and_missing_csrf_are_refused(self):
        self.make()
        self.assertEqual(self.act("explode").status_code, 400)
        self.assertEqual(self.client.post(REVIEW, data={"action": "reject", "admin_note": "x"}).status_code, 400)
        anonymous = self.app.test_client()
        with anonymous.session_transaction() as s:
            s["_csrf"] = "k"
        reply = anonymous.post(REVIEW, data={"csrf_token": "k", "action": "reject", "admin_note": "x"})
        self.assertEqual(reply.status_code, 302)                # sent to the login page, nothing changed
        self.assertEqual(self.sql("SELECT status FROM license_requests"), [("awaiting_proof",)])


if __name__ == "__main__":
    unittest.main()
