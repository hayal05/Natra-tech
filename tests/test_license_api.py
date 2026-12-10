"""The app's JSON API (W-04..W-09, W-28) through Flask against a real PostgreSQL.

Needs TEST_DATABASE_URL (a THROWAWAY database) and the packages in requirements.txt."""
import json
import unittest
import uuid

from support import MACHINE, READY, DbCase


@unittest.skipUnless(READY, "TEST_DATABASE_URL or web packages missing")
class LicenseApiTest(DbCase):
    def test_request_is_stored_without_the_raw_token(self):
        made = self.make()
        self.assertEqual(made.status_code, 201)
        self.assertEqual(made.headers["Cache-Control"], "no-store")
        self.assertNotIn("Set-Cookie", made.headers)
        self.assertEqual(len(made.json["status_token"]), 43)
        self.assertEqual(len(made.json["request_id"]), 32)
        row = self.sql("SELECT source, status, access_hash FROM license_requests")[0]
        self.assertEqual(row[:2], ("app", "awaiting_proof"))
        self.assertNotEqual(row[2], made.json["status_token"])

    def test_amharic_names_are_stored_as_sent(self):
        self.assertEqual(self.make(restaurant="ናትራ ግሪል").status_code, 201)
        self.assertEqual(self.sql("SELECT restaurant FROM license_requests"), [("ናትራ ግሪል",)])

    def test_bad_input_gets_a_readable_error(self):
        for change in ({"machine_code": "abc"}, {"machine_code": MACHINE.lower()},
                       {"restaurant": " "}, {"restaurant": "x" * 101}, {"contact": "x" * 201},
                       {"contact": "a\x00b"}, {"contact": "\ud800"}, {"restaurant": 5}):
            reply = self.make(**change)
            self.assertEqual(reply.status_code, 400, change)
            self.assertTrue(reply.json["error"])

    def test_bad_bodies(self):
        url = "/api/license/requests"
        for data, kind, code in (("{", "application/json", 400), ("[1]", "application/json", 400),
                                 ("[" * 9000, "application/json", 400),
                                 ("x" * 17000, "application/json", 413),
                                 (json.dumps({}), "text/plain", 415)):
            self.assertEqual(self.client.post(url, data=data, content_type=kind).status_code, code)

    def test_limit_per_machine(self):
        self.assertEqual([self.make().status_code for _ in range(4)], [201, 201, 201, 429])

    def test_limit_per_address(self):
        codes = [self.make(machine_code="bad").status_code for _ in range(11)]
        self.assertEqual(codes, [400] * 10 + [429])
        other = self.post(
            "requests", {}, environ_base={"REMOTE_ADDR": "10.0.0.9"})
        self.assertEqual(other.status_code, 400)

    def test_status_follows_the_request(self):
        t = self.ticket()
        self.assertEqual(self.post("status", t).json, {"status": "pending"})
        self.sql("UPDATE license_requests SET status='rejected', admin_note='No payment found'")
        self.assertEqual(self.post("status", t).json,
                         {"status": "rejected", "reason": "No payment found"})
        self.sql("UPDATE license_requests SET status='approved'")
        self.assertEqual(self.post("status", t).json["status"], "rejected")   # no key stored
        self.sql("""INSERT INTO licenses (license_id, request_id, machine_code, customer, kid,
            license_key, issued_at) SELECT %s, id, hardware_id, restaurant, 'k1', 'abc.def', now()
            FROM license_requests""", str(uuid.uuid4()))
        self.assertEqual(self.post("status", t).json,
                         {"status": "approved", "license": "abc.def"})

    def test_every_mismatch_is_the_same_404(self):
        t = self.ticket()
        bad = [{**t, "request_id": "f" * 32}, {**t, "status_token": "x" * 43},
               {**t, "machine_code": "2222-2222-2222-2222"}, {**t, "request_id": "a\x00" * 8},
               {**t, "status_token": None}, {}]
        for body in bad:
            reply = self.post("status", body)
            self.assertEqual((reply.status_code, reply.json), (404, {"error": "not found"}), body)
        self.sql("UPDATE license_requests SET created_at = now() - interval '91 days'")
        self.assertEqual(self.post("status", t).status_code, 404)

    def test_status_limit_per_request(self):
        t = self.ticket()
        codes = [self.post("status", t).status_code for _ in range(91)]
        self.assertEqual(codes, [200] * 90 + [429])

    def test_web_forms_still_need_csrf(self):
        self.assertEqual(self.client.post("/license/request", data={}).status_code, 400)
        self.assertEqual(self.client.post("/admin/licenses/1/review", data={}).status_code, 400)

    def test_database_outage_is_json(self):
        self.app.config["DATABASE_URL"] = "postgresql://x@127.0.0.1:1/x"
        reply = self.make()
        self.assertEqual(reply.status_code, 503)
        self.assertIn("error", reply.json)

    def test_admin_can_reject_an_app_request(self):
        t = self.ticket()
        self.admin()
        self.assertIn(b"Natra Grill", self.client.get("/admin/licenses?status=awaiting_proof").data)
        page = self.client.get("/admin/licenses/1")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(self.client.get("/admin/licenses/1/proof").status_code, 404)
        review = "/admin/licenses/1/review"
        reply = self.client.post(review, data={"csrf_token": "k", "action": "reject", "admin_note": ""})
        self.assertEqual(reply.status_code, 400)       # a reason is required
        reply = self.client.post(review, data={"csrf_token": "k", "action": "reject",
                                               "admin_note": "Call us"})
        self.assertEqual(reply.status_code, 302)
        self.assertEqual(self.post("status", t).json["reason"], "Call us")


if __name__ == "__main__":
    unittest.main()
