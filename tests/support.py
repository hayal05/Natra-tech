"""Shared harness: a Flask test client on a throwaway schema in a real PostgreSQL (needs TEST_DATABASE_URL)."""
import importlib.util
import os
import pathlib
import unittest
import uuid

URL = os.environ.get("TEST_DATABASE_URL")
READY = URL and all(importlib.util.find_spec(m) for m in ("flask", "psycopg2", "dotenv"))
SCHEMA = pathlib.Path(__file__).resolve().parent.parent / "database" / "schema.sql"
MACHINE = "7K2M-9QXD-4TPA-H3WZ"


@unittest.skipUnless(READY, "TEST_DATABASE_URL or web packages missing")
class DbCase(unittest.TestCase):
    def setUp(self):
        import psycopg2
        from psycopg2.extensions import make_dsn
        from unittest import mock
        from app import create_app
        from app.config import Config

        self.name = "t_" + uuid.uuid4().hex
        self.conn = psycopg2.connect(URL)
        self.conn.autocommit = True
        self.cur = self.conn.cursor()
        self.cur.execute(f"CREATE SCHEMA {self.name}")
        self.cur.execute(f"SET search_path TO {self.name}")
        self.cur.execute(SCHEMA.read_text())
        with mock.patch.object(Config, "ENV", "development"):
            self.app = create_app()
        self.app.config.update(DATABASE_URL=make_dsn(URL, options=f"-c search_path={self.name}"),
                               SECRET_KEY="test", ENV="development", SESSION_COOKIE_SECURE=False)
        self.client = self.app.test_client()
        # one endless window, so a run that crosses the hour cannot reset a limit mid-test
        from app import ratelimit
        real = ratelimit.allow
        patch = mock.patch.object(ratelimit, "allow",
                                  lambda name, subject, limit, _s: real(name, subject, limit, 10**9))
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.cur.execute(f"DROP SCHEMA {self.name} CASCADE")
        self.conn.close()

    def sql(self, text, *args):
        self.cur.execute(text, args)
        return self.cur.fetchall() if self.cur.description else None

    def post(self, path, body, **kw):
        return self.client.post("/api/license/" + path, json=body, **kw)

    def make(self, **change):
        body = {"machine_code": MACHINE, "restaurant": "Natra Grill", "contact": "0911", **change}
        return self.post("requests", body)

    def ticket(self):
        made = self.make()
        self.assertEqual(made.status_code, 201, made.json)
        return {**made.json, "machine_code": MACHINE}

    def admin(self):
        self.sql("INSERT INTO admins (id, username, password_hash) VALUES (1, 'a', 'x')")
        with self.client.session_transaction() as s:
            s.update(_csrf="k", admin_id=1, admin_name="a")
