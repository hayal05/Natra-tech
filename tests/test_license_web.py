"""Phase 5 (W-30): website request form, "Add proof" and the status page. Real PostgreSQL, see support.py."""
import hashlib
import io
import os
import unittest
from unittest import mock

from support import MACHINE, READY, DbCase

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
FORM = {"customer_name": "Abebe Kebede", "customer_email": "abebe@example.com", "restaurant": "Natra Grill",
        "machine_code": MACHINE, "payment_note": "TXN 123"}


def upload(data=PNG, name="pay.png"):
    return (io.BytesIO(data), name)


@unittest.skipUnless(READY, "TEST_DATABASE_URL or web packages missing")
class LicenseWebTest(DbCase):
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
        env = mock.patch.dict(os.environ, {"NATRA_LICENSE_PRIVATE_KEY": license_v1.b64u_encode(seed)})
        env.start()
        self.addCleanup(env.stop)
        self.visitor = self.app.test_client()          # no admin session
        with self.visitor.session_transaction() as s:
            s["_csrf"] = "v"

    def web(self, client=None, **change):
        data = {"csrf_token": "v", **FORM, "payment_proof": upload(), **change}
        data = {k: v for k, v in data.items() if v is not None}
        return (client or self.visitor).post("/license/request", data=data, content_type="multipart/form-data")

    def proof(self, ticket, client=None, **change):
        data = {"csrf_token": "v", "request_id": ticket["request_id"], "status_token": ticket["status_token"],
                "payment_proof": upload(), **change}
        data = {k: v for k, v in data.items() if v is not None}
        return (client or self.visitor).post("/license/proof", data=data, content_type="multipart/form-data")

    def admin_act(self, action, **fields):
        return self.client.post("/admin/licenses/1/review", data={"csrf_token": "k", "action": action, **fields})

    # -- the request form
    def test_form_shows_the_new_fields_and_no_product_code(self):
        page = self.visitor.get("/license/request").data
        self.assertIn(b'name="machine_code"', page)
        self.assertNotIn(b'name="product_code"', page)
        self.assertNotIn(b'name="hardware_id"', page)

    def test_a_valid_request_is_stored_with_the_fixed_product_and_a_canonical_code(self):
        reply = self.web(machine_code=" 7k2m 9qxd-4tpa h3wz ")
        self.assertEqual(reply.status_code, 302)
        row = self.sql("""SELECT source, status, product_code, hardware_id, restaurant, customer_name,
                          proof_mime, payment_note, access_hash FROM license_requests""")[0]
        self.assertEqual(row[:8], ("web", "pending", "natra-restaurant", MACHINE, "Natra Grill", "Abebe Kebede",
                                   "image/png", "TXN 123"))
        token = reply.headers["Location"].rsplit("/", 1)[1]
        self.assertEqual(row[8], hashlib.sha256(token.encode()).hexdigest())
        self.assertNotEqual(row[8], token)
        self.assertEqual(self.visitor.get(reply.headers["Location"]).status_code, 200)

    def test_restaurant_name_is_optional(self):
        self.assertEqual(self.web(restaurant="").status_code, 302)
        self.assertIsNone(self.sql("SELECT restaurant FROM license_requests")[0][0])

    def test_bad_input_gets_a_readable_error_and_stores_nothing(self):
        bad = [{"machine_code": "OLD-HARDWARE-ID"}, {"machine_code": "7K2M-9QXD-4TPA-H3W0"},
               {"machine_code": ""}, {"customer_name": "A"}, {"customer_name": "A\x00B C"},
               {"customer_email": "nope"}, {"restaurant": "x" * 101}, {"payment_note": "x" * 151},
               {"payment_proof": None}, {"payment_proof": upload(b"not an image")},
               {"payment_proof": upload(PNG + b"0" * (2 * 1024 * 1024))}, {"payment_proof": upload(b"")}]
        for change in bad:
            self.sql("DELETE FROM rate_limits")            # the address limit has its own test
            reply = self.web(**change)
            self.assertEqual(reply.status_code, 400, change)
            self.assertIn(b'role="alert"', reply.data)
        self.assertEqual(self.sql("SELECT count(*) FROM license_requests"), [(0,)])

    def test_the_form_is_rate_limited_per_address(self):
        codes = [self.web(machine_code="bad").status_code for _ in range(11)]
        self.assertEqual(codes, [400] * 10 + [429])

    def test_posts_still_need_csrf(self):
        self.assertEqual(self.visitor.post("/license/request", data={}).status_code, 400)
        self.assertEqual(self.visitor.post("/license/proof", data={}).status_code, 400)

    # -- add proof (a request that came from the app)
    def test_add_proof_completes_an_app_request(self):
        t = self.ticket()
        self.assertEqual(self.post("status", t).json, {"status": "pending"})
        reply = self.proof(t, payment_note="Telebirr 55")
        self.assertEqual(reply.status_code, 302)
        row = self.sql("SELECT status, proof_mime, payment_note, source FROM license_requests")[0]
        self.assertEqual(row, ("pending", "image/png", "Telebirr 55", "app"))
        self.assertEqual(self.client.get("/admin/licenses/1/proof").status_code, 302)   # screenshots need an admin login
        self.admin()
        shown = self.client.get("/admin/licenses/1/proof")
        self.assertEqual((shown.status_code, shown.mimetype, shown.data), (200, "image/png", PNG))

    def test_wrong_id_or_token_gets_the_same_answer(self):
        t = self.ticket()
        answers = set()
        for change in ({"request_id": "f" * 32}, {"status_token": "x" * 43}, {"request_id": "short"},
                       {"status_token": ""}):
            reply = self.proof(t, **change)
            self.assertEqual(reply.status_code, 400, change)
            answers.add(reply.data.count(b"could not find a request"))
        self.assertEqual(answers, {1})
        self.assertEqual(self.sql("SELECT status, proof_data FROM license_requests"), [("awaiting_proof", None)])

    def test_a_bad_screenshot_leaves_the_request_waiting(self):
        t = self.ticket()
        for change in ({"payment_proof": None}, {"payment_proof": upload(b"hello")}):
            self.assertEqual(self.proof(t, **change).status_code, 400)
        self.assertEqual(self.sql("SELECT status FROM license_requests"), [("awaiting_proof",)])

    def test_proof_cannot_be_replaced_or_added_after_review(self):
        t = self.ticket()
        self.assertEqual(self.proof(t).status_code, 302)
        again = self.proof(t, payment_proof=upload(PNG + b"1"))
        self.assertEqual(again.status_code, 400)
        self.assertIn(b"already has its payment proof", again.data)
        self.assertEqual(bytes(self.sql("SELECT proof_data FROM license_requests")[0][0]), PNG)
        self.sql("UPDATE license_requests SET status='rejected'")
        self.assertEqual(self.proof(t).status_code, 400)

    def test_proof_attempts_are_limited(self):
        t = self.ticket()
        codes = [self.proof(t, request_id=t["request_id"][:-1] + "0", payment_proof=None).status_code
                 for _ in range(11)]
        self.assertEqual(codes[:10], [400] * 10)
        self.assertEqual(codes[10], 429)

    # -- the status page
    def test_status_page_for_a_request_waiting_for_proof(self):
        t = self.ticket()
        page = self.visitor.get("/license/status/" + t["status_token"]).data.decode()
        self.assertIn("waiting for proof of payment", page)
        self.assertIn(f'name="request_id" value="{t["request_id"]}"', page)
        self.assertIn(t["status_token"], page)
        self.assertIn("data-copy-from", page)
        self.assertEqual(self.visitor.get("/license/status/" + "x" * 43).status_code, 404)

    def test_the_form_on_the_status_page_works(self):
        t = self.ticket()
        page = self.visitor.get("/license/status/" + t["status_token"])
        self.assertIn(b'action="/license/proof"', page.data)
        done = self.proof(t)
        self.assertEqual(done.headers["Location"], "/license/status/" + t["status_token"])
        after = self.visitor.get(done.headers["Location"]).data
        self.assertIn(b"have been submitted", after)
        self.assertNotIn(b'type="file"', after)

    def test_approved_status_page_end_to_end(self):
        reply = self.web()
        link = reply.headers["Location"]
        self.admin()
        self.admin_act("mark_paid")
        self.admin_act("approve")
        key = self.sql("SELECT license_key FROM licenses")[0][0]
        page = self.visitor.get(link).data.decode()
        self.assertIn(key, page)
        self.assertIn('data-copy-from="license-key"', page)
        self.assertIn("readonly", page)
        self.assertNotIn("have been submitted", page)
        self.lv.verify_key(key, {"k1": self.public}, machine=MACHINE)

    def test_an_app_request_with_proof_is_approved_without_an_override(self):
        t = self.ticket()
        self.proof(t)
        self.admin()
        self.assertEqual(self.admin_act("approve").status_code, 400)     # not ticked yet
        self.admin_act("mark_paid")
        self.assertEqual(self.admin_act("approve").status_code, 302)
        answer = self.post("status", t).json
        self.assertEqual(answer["status"], "approved")
        self.lv.verify_key(answer["license"], {"k1": self.public}, machine=MACHINE)
        self.assertEqual(self.sql("SELECT note FROM license_audit WHERE action='approve'"), [("perpetual",)])

    def test_rejected_and_revoked_pages_never_show_a_key(self):
        link = self.web().headers["Location"]
        self.admin()
        self.admin_act("mark_paid")
        self.admin_act("approve")
        lid = self.sql("SELECT license_id::text FROM licenses")[0][0]
        self.admin_act("revoke", license_id=lid, reason="Refunded")
        page = self.visitor.get(link).data
        self.assertIn(b"No usable key", page)
        self.assertNotIn(self.sql("SELECT license_key FROM licenses")[0][0].encode(), page)

    def test_the_copy_script_is_served_and_allowed_by_the_csp(self):
        reply = self.visitor.get("/static/js/license.js")
        self.assertEqual(reply.status_code, 200)
        self.assertIn("script-src 'self'", reply.headers["Content-Security-Policy"])
        self.assertNotIn(b"innerHTML", reply.data)

    def test_pages_escape_what_people_typed(self):
        link = self.web(restaurant="<b>x</b>").headers["Location"]
        self.assertNotIn(b"<b>x</b>", self.visitor.get(link).data)


if __name__ == "__main__":
    unittest.main()
