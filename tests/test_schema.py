"""Licensing migration (W-03, W-27) against a real PostgreSQL.

Set TEST_DATABASE_URL to a THROWAWAY database; the test works in its own schema
and drops it afterwards. Skipped when the variable or psycopg2 is missing.
"""
import os
import pathlib
import unittest
import uuid

try:
    import psycopg2
except ImportError:  # pragma: no cover
    psycopg2 = None

URL = os.environ.get("TEST_DATABASE_URL")
SCHEMA = (pathlib.Path(__file__).resolve().parent.parent / "database" / "schema.sql").read_text()
MARKER = "-- Licensing phase 2"
OLD_SCHEMA = SCHEMA[:SCHEMA.index(MARKER)]

WEB = {"customer_name": "Abebe", "customer_email": "a@b.co", "product_code": "p1",
       "hardware_id": "OLD-HARDWARE-ID", "proof_data": b"x", "proof_mime": "image/png"}
APP = {"source": "app", "restaurant": "Natra Grill", "contact": "0911", "product_code": "p1",
       "hardware_id": "7K2M-9QXD-4TPA-H3WZ", "status": "awaiting_proof"}


@unittest.skipUnless(URL and psycopg2, "TEST_DATABASE_URL not set")
class LicensingSchemaTest(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg2.connect(URL)
        self.conn.autocommit = True
        self.cur = self.conn.cursor()
        self.name = "t_" + uuid.uuid4().hex
        self.cur.execute(f"CREATE SCHEMA {self.name}")
        self.cur.execute(f"SET search_path TO {self.name}")
        # an existing site: old tables with rows in them, then the upgrade, twice
        self.cur.execute(OLD_SCHEMA)
        self.old_pending = self.insert(**WEB)
        self.old_approved = self.insert(**WEB, status="approved", license_key="NATRA1.a.b")
        self.cur.execute(SCHEMA)
        self.cur.execute(SCHEMA)

    def tearDown(self):
        self.cur.execute(f"DROP SCHEMA {self.name} CASCADE")
        self.conn.close()

    def insert(self, table="license_requests", **row):
        if table == "license_requests":
            row.setdefault("access_hash", uuid.uuid4().hex * 2)
        marks = ",".join(["%s"] * len(row))
        returning = " RETURNING id" if table == "license_requests" else ""
        self.cur.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({marks}){returning}",
                         list(row.values()))
        return self.cur.fetchone()[0] if returning else None

    def refused(self, table="license_requests", **row):
        with self.assertRaises(psycopg2.Error, msg=row):
            self.insert(table, **row)

    def license(self, **change):
        row = {"license_id": str(uuid.uuid4()), "request_id": self.old_pending,
               "machine_code": "7K2M-9QXD-4TPA-H3WZ", "customer": "Natra Grill", "kid": "k1",
               "license_key": "abc.def", "issued_at": "2026-12-10T00:00:00Z"}
        row.update(change)
        return row

    def test_old_rows_are_kept_and_backfilled(self):
        self.cur.execute("SELECT public_id, source, paid, legacy FROM license_requests ORDER BY id")
        rows = self.cur.fetchall()
        self.assertEqual([r[1:] for r in rows], [("web", False, False), ("web", False, True)])
        self.assertEqual(len({r[0] for r in rows}), 2)
        self.assertTrue(all(len(r[0]) == 32 for r in rows))

    def test_old_signer_after_upgrade_is_flagged_legacy(self):
        self.cur.execute("UPDATE license_requests SET status='approved', license_key='NATRA1.c.d'"
                         " WHERE id=%s RETURNING legacy", (self.old_pending,))
        self.assertTrue(self.cur.fetchone()[0])

    def test_request_rules(self):
        self.insert(**WEB)
        app = self.insert(**APP)
        self.refused(**{**APP, "status": "pending"})            # no proof yet
        self.refused(**{**WEB, "proof_data": None, "proof_mime": None})
        self.refused(**{**APP, "contact": None})
        self.refused(**{**WEB, "customer_email": None})
        self.refused(**{**APP, "proof_data": b"x"})             # proof without type
        self.refused(**{**APP, "source": "api"})
        self.cur.execute("UPDATE license_requests SET proof_data='x', proof_mime='image/png',"
                         " status='pending' WHERE id=%s", (app,))
        self.insert(**{**APP, "status": "rejected"})            # spam can be rejected

    def test_license_rules(self):
        self.insert("licenses", **self.license())
        self.insert("licenses", **self.license())               # renewal: second row
        for bad in ({"machine_code": "7K2M-9QXD-4TPA-H3W0"}, {"machine_code": "7k2m-9qxd-4tpa-h3wz"},
                    {"license_key": "NATRA1.a.b"}, {"customer": "  "}, {"kid": "K 1"},
                    {"expires_at": "2026-12-09T00:00:00Z"}, {"revoked": True},
                    {"request_id": 999999}):
            self.refused("licenses", **self.license(**bad))
        with self.assertRaises(psycopg2.Error):                 # a license keeps its request
            self.cur.execute("DELETE FROM license_requests WHERE id=%s", (self.old_pending,))


if __name__ == "__main__":
    unittest.main()
