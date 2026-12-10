"""Tests for app/license_v1.py. Run: python -m unittest discover -s tests -v   (no database, no network)

The vectors in tests/license_vectors.json are COPIED from the desktop app (tests/license_vectors.json there); keep
the two files identical. They are signed with a throwaway TEST key, never a real one.
"""
import base64
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import importlib.util  # noqa: E402


def _load_license_v1():
    """Load app/license_v1.py by path: it needs only `cryptography`, so these tests run without the database driver."""
    spec = importlib.util.spec_from_file_location("license_v1", ROOT / "app" / "license_v1.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["license_v1"] = module
    spec.loader.exec_module(module)
    return module


lv = _load_license_v1()

VECTORS = json.loads((ROOT / "tests" / "license_vectors.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 9, 9, 0, 0, tzinfo=timezone.utc)
LID = "0192f3a4-7b1c-7d2e-9a3b-5c6d7e8f9a0b"
MACHINE = "7K2M-9QXD-4TPA-H3WZ"


def keypair(seed=b"\x01" * 32):
    private = Ed25519PrivateKey.from_private_bytes(seed)
    return private, {"k1": lv.public_key_bytes(private)}


def forge(private, payload: bytes):
    return lv.sign_payload(private, payload)


def payload_with(**over):
    fields = {"v": 1, "kid": "k1", "id": LID, "machine": MACHINE, "customer": "Natra Grill",
              "issued": "2026-12-01T08:30:00Z"}
    fields.update(over)
    return json.dumps({k: v for k, v in fields.items() if v is not ...}, separators=(",", ":")).encode()


class SharedVectors(unittest.TestCase):
    """W-02: the app's own vectors give the app's own answers."""

    def run_vector(self, vector):
        keys = VECTORS["public_keys"]
        now = lv.parse_time(VECTORS["now"])
        try:
            lv.verify_key(vector["key"], keys, machine=VECTORS["machine"], now=now)
            return "valid"
        except lv.LicenseError as err:
            return err.code

    def test_every_vector_gives_its_expected_result(self):
        self.assertGreaterEqual(len(VECTORS["vectors"]), 3)
        for vector in VECTORS["vectors"]:
            with self.subTest(vector["name"]):
                self.assertEqual(self.run_vector(vector), vector["expect"])

    def test_valid_vector_fields(self):
        fields = lv.verify_key(VECTORS["vectors"][0]["key"], VECTORS["public_keys"])
        self.assertEqual(fields["customer"], "Natra Grill")
        self.assertEqual(fields["machine"], VECTORS["machine"])
        self.assertEqual(fields["kid"], "test-1")


class MachineCodes(unittest.TestCase):
    def test_normalization_matches_the_app(self):
        for text in ("7k2m 9qxd 4tpa h3wz", "7K2M9QXD4TPAH3WZ", "  7k2m-9qxd-4tpa-h3wz\n", "7K2M-9QXD 4TPA-H3WZ"):
            self.assertEqual(lv.normalize_machine_code(text), MACHINE, text)

    def test_refused_never_guessed(self):
        for text in ("", "7K2M-9QXD-4TPA", "7K2M-9QXD-4TPA-H3WZ-AAAA", "0K2M-9QXD-4TPA-H3WZ", "7K2M-9QXD-4TPA-H3WI",
                     "7K2M-9QXD-4TPA-H3W!", None, 12345, "7K2M_9QXD_4TPA_H3WZ", "７K2M-9QXD-4TPA-H3WZ"):
            self.assertIsNone(lv.normalize_machine_code(text), repr(text))

    def test_strict_validity_is_the_canonical_form_only(self):
        self.assertTrue(lv.is_valid_machine_code(MACHINE))
        self.assertFalse(lv.is_valid_machine_code("7k2m-9qxd-4tpa-h3wz"))
        self.assertFalse(lv.is_valid_machine_code("7K2M9QXD4TPAH3WZ"))
        self.assertFalse(lv.is_valid_machine_code(None))

    def test_the_app_known_answer_codes_are_valid(self):
        for code in ("VGGN-B3BC-FYQ5-SUE3", "STAB-VJPR-MJJJ-LP52", "2EEN-AAUD-LV8W-NAQT", "8SBK-VWMT-8JYH-V3BL"):
            self.assertTrue(lv.is_valid_machine_code(code), code)


class Issuing(unittest.TestCase):
    def setUp(self):
        self.private, self.keys = keypair()
        self.issued = datetime(2026, 12, 10, 8, 30, 0, tzinfo=timezone.utc)

    def issue(self, **over):
        args = dict(kid="k1", license_id=LID, machine=MACHINE, customer="Natra Grill", issued=self.issued,
                    expires=self.issued + timedelta(days=365))
        args.update(over)
        return lv.issue_key(self.private, **args)

    def test_round_trip_with_expiry(self):
        key = self.issue()
        fields = lv.verify_key(key, self.keys, machine=MACHINE, now=self.issued)
        self.assertEqual(fields["id"], LID)
        self.assertEqual(fields["expires"], self.issued + timedelta(days=365))

    def test_perpetual_key_has_no_expires_field_and_never_null(self):
        key = self.issue(expires=None)
        payload = lv.b64u_decode(key.split(".")[0])
        self.assertNotIn(b"expires", payload)
        self.assertNotIn(b"null", payload)
        fields = lv.verify_key(key, self.keys, now=self.issued + timedelta(days=36500))
        self.assertIsNone(fields["expires"])

    def test_exact_payload_bytes_are_what_is_signed(self):
        key = self.issue()
        payload = lv.b64u_decode(key.split(".")[0])
        self.assertEqual(payload, lv.build_payload("k1", LID, MACHINE, "Natra Grill", self.issued,
                                                   self.issued + timedelta(days=365)))
        self.assertTrue(payload.startswith(b'{"v":1,"kid":"k1","id":"'))
        self.assertNotIn(b" ", payload.replace(b"Natra Grill", b""))

    def test_key_has_no_padding_no_whitespace_one_dot_and_fits(self):
        key = self.issue()
        self.assertEqual(key.count("."), 1)
        self.assertNotIn("=", key)
        self.assertFalse(any(c.isspace() for c in key))
        self.assertLess(len(key), lv.MAX_KEY_LEN)

    def test_unicode_customer_is_kept_as_utf8(self):
        key = self.issue(customer="  ናትራ ሬስቶራንት  ")
        self.assertEqual(lv.verify_key(key, self.keys)["customer"], "ናትራ ሬስቶራንት")

    def test_expiry_in_the_past_is_expired(self):
        key = self.issue(expires=self.issued + timedelta(days=1))
        with self.assertRaises(lv.LicenseError) as ctx:
            lv.verify_key(key, self.keys, now=self.issued + timedelta(days=2))
        self.assertEqual(ctx.exception.code, "expired")

    def test_wrong_machine(self):
        key = self.issue()
        with self.assertRaises(lv.LicenseError) as ctx:
            lv.verify_key(key, self.keys, machine="2EEN-AAUD-LV8W-NAQT")
        self.assertEqual(ctx.exception.code, "wrong_machine")

    def test_refuses_to_build_bad_input(self):
        bad = [dict(kid="K1"), dict(kid=""), dict(license_id=LID.upper()), dict(license_id="not-a-uuid"),
               dict(machine="7k2m-9qxd-4tpa-h3wz"), dict(machine="short"), dict(customer="   "),
               dict(customer="x" * 201), dict(customer="line\nbreak"), dict(expires=self.issued),
               dict(expires=self.issued - timedelta(days=1))]
        for over in bad:
            with self.subTest(over), self.assertRaises(ValueError):
                self.issue(**over)

    def test_customer_of_exactly_200_characters_is_accepted(self):
        self.assertEqual(len(lv.verify_key(self.issue(customer="x" * 200), self.keys)["customer"]), 200)


class MalformedAndHostile(unittest.TestCase):
    def setUp(self):
        self.private, self.keys = keypair()
        self.good = forge(self.private, payload_with())

    def code(self, key, keys=None):
        with self.assertRaises(lv.LicenseError) as ctx:
            lv.verify_key(key, keys or self.keys)
        return ctx.exception.code

    def test_good_key_passes(self):
        self.assertEqual(lv.verify_key(self.good, self.keys)["id"], LID)

    def test_shape_errors_are_malformed(self):
        payload_b64, sig_b64 = self.good.split(".")
        cases = ["", ".", "abc", payload_b64, payload_b64 + "." + sig_b64 + ".x", payload_b64 + "=." + sig_b64,
                 payload_b64 + "." + sig_b64 + "=", payload_b64.replace("e", "+", 1) + "." + sig_b64,
                 payload_b64 + "/" + "." + sig_b64, payload_b64 + "." + sig_b64[:-4],
                 payload_b64 + ".@@@@", " " + self.good, self.good + "\n", "A" * (lv.MAX_KEY_LEN + 1)]
        for key in cases:
            with self.subTest(key[:30]):
                self.assertEqual(self.code(key), "malformed")

    def test_non_string_is_malformed(self):
        for key in (None, 5, b"x", ["a"]):
            self.assertEqual(self.code(key), "malformed")

    def test_noncanonical_trailing_bits_are_malformed(self):
        payload_b64, sig_b64 = self.good.split(".")
        last = sig_b64[-1]
        other = "B" if last != "B" else "C"
        # the 64-byte signature's last symbol only carries 4 bits: changing its unused bits must not decode
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        variants = [sig_b64[:-1] + c for c in alphabet if c != last]
        self.assertTrue(any(self.safe(payload_b64 + "." + v) == "malformed" for v in variants))
        self.assertTrue(other)

    def safe(self, key):
        try:
            lv.verify_key(key, self.keys)
            return "valid"
        except lv.LicenseError as err:
            return err.code

    def test_unknown_kid(self):
        self.assertEqual(self.code(self.good, {"other": self.keys["k1"]}), "unknown_kid")

    def test_bad_kid_inside_payload_is_malformed(self):
        for kid in ("K1", "", "a" * 33, 5, None, "k 1"):
            key = forge(self.private, payload_with(kid=kid))
            with self.subTest(repr(kid)):
                self.assertEqual(self.code(key), "malformed")

    def test_non_object_payloads_are_malformed(self):
        for payload in (b"[]", b"[1,2]", b'"x"', b"123", b" {}", b"\xef\xbb\xbf{}", b"{", b"\xff\xfe"):
            self.assertEqual(self.code(forge(self.private, payload)), "malformed", payload)

    def test_signature_by_another_key_is_bad_signature(self):
        other, _ = keypair(b"\x02" * 32)
        self.assertEqual(self.code(forge(other, payload_with())), "bad_signature")

    def test_changed_payload_is_bad_signature(self):
        _, sig_b64 = self.good.split(".")
        changed = lv.b64u_encode(payload_with(customer="Someone Else"))
        self.assertEqual(self.code(changed + "." + sig_b64), "bad_signature")

    def test_unsupported_version_only_after_the_signature(self):
        self.assertEqual(self.code(forge(self.private, payload_with(v=2))), "unsupported_version")
        other, _ = keypair(b"\x02" * 32)
        self.assertEqual(self.code(forge(other, payload_with(v=2))), "bad_signature")

    def test_unreadable_version_is_malformed(self):
        for v in ("1", None, 1.5, True, [1]):
            with self.subTest(repr(v)):
                self.assertEqual(self.code(forge(self.private, payload_with(v=v))), "malformed")
        self.assertEqual(self.code(forge(self.private, payload_with(v=...))), "malformed")

    def test_duplicate_field_names_are_refused(self):
        dup_kid = b'{"v":1,"kid":"k1","kid":"k1","id":"%s","machine":"%s","customer":"A","issued":"2026-12-01T08:30:00Z"}'
        self.assertEqual(self.code(forge(self.private, dup_kid % (LID.encode(), MACHINE.encode()))), "malformed")
        dup_v = b'{"v":1,"v":1,"kid":"k1","id":"%s","machine":"%s","customer":"A","issued":"2026-12-01T08:30:00Z"}'
        self.assertEqual(self.code(forge(self.private, dup_v % (LID.encode(), MACHINE.encode()))), "malformed")
        dup_other = (b'{"v":1,"kid":"k1","id":"%s","machine":"%s","customer":"A","customer":"B",'
                     b'"issued":"2026-12-01T08:30:00Z"}') % (LID.encode(), MACHINE.encode())
        self.assertEqual(self.code(forge(self.private, dup_other)), "invalid_field")
        dup_unknown = (b'{"v":1,"kid":"k1","id":"%s","machine":"%s","customer":"A","issued":"2026-12-01T08:30:00Z",'
                       b'"x":1,"x":2}') % (LID.encode(), MACHINE.encode())
        self.assertEqual(self.code(forge(self.private, dup_unknown)), "invalid_field")

    def test_a_nested_object_with_repeated_names_is_not_a_duplicate_at_top_level(self):
        payload = (b'{"v":1,"kid":"k1","id":"%s","machine":"%s","customer":"A","issued":"2026-12-01T08:30:00Z",'
                   b'"extra":{"a":1,"a":2}}') % (LID.encode(), MACHINE.encode())
        self.assertEqual(lv.verify_key(forge(self.private, payload), self.keys)["customer"], "A")

    def test_invalid_fields(self):
        cases = {
            "id upper": dict(id=LID.upper()), "id short": dict(id="1234"), "id missing": dict(id=...),
            "machine lower": dict(machine="7k2m-9qxd"), "machine empty group": dict(machine="AAAA--BBBB"),
            "machine too short": dict(machine="A-B"), "machine long": dict(machine="A" * 129),
            "customer empty": dict(customer=""), "customer blank": dict(customer="   "),
            "customer control": dict(customer="a\x07b"), "customer long": dict(customer="x" * 201),
            "customer number": dict(customer=5), "issued date only": dict(issued="2026-12-01"),
            "issued no Z": dict(issued="2026-12-01T08:30:00"), "issued offset": dict(issued="2026-12-01T08:30:00+00:00"),
            "issued fraction": dict(issued="2026-12-01T08:30:00.5Z"), "issued bad date": dict(issued="2026-13-01T08:30:00Z"),
            "expires null": dict(expires=None), "expires number": dict(expires=5),
            "expires before issued": dict(expires="2026-11-01T00:00:00Z"),
            "expires equal issued": dict(expires="2026-12-01T08:30:00Z"),
            "features not list": dict(features="x"), "features not strings": dict(features=[1]),
        }
        for name, over in cases.items():
            with self.subTest(name):
                self.assertEqual(self.code(forge(self.private, payload_with(**over))), "invalid_field")

    def test_unknown_and_reserved_fields_are_accepted(self):
        key = forge(self.private, payload_with(features=["a", "b"], note="signed extra"))
        self.assertEqual(lv.verify_key(key, self.keys)["features"], ["a", "b"])

    def test_oversized_payload_is_malformed(self):
        big = payload_with(customer="x" * 300, note="y" * 2100)
        self.assertEqual(self.code(forge(self.private, big)), "malformed")


class KeyFilesAndScript(unittest.TestCase):
    def test_private_key_loading(self):
        seed = lv.b64u_encode(b"\x07" * 32)
        private = lv.load_private_key(seed + "\n")
        self.assertEqual(len(lv.public_key_bytes(private)), 32)
        for bad in ("", None, "abc", lv.b64u_encode(b"\x07" * 31), lv.b64u_encode(b"\x07" * 33), "!!!!",
                    base64.urlsafe_b64encode(b"\x07" * 32).decode()):  # padded form is refused too
            with self.subTest(repr(bad)), self.assertRaises(ValueError):
                lv.load_private_key(bad)

    def run_script(self, *args, env=None):
        base = {k: v for k, v in os.environ.items() if k != "NATRA_LICENSE_PRIVATE_KEY"}
        base.update(env or {})
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "generate_license_keys.py"), *args],
                              capture_output=True, text=True, env=base)

    def test_public_from_env_prints_only_the_public_key(self):
        seed = lv.b64u_encode(b"\x07" * 32)
        done = self.run_script("--public-from-env", "--kid", "k1", env={"NATRA_LICENSE_PRIVATE_KEY": seed})
        self.assertEqual(done.returncode, 0, done.stderr)
        public = lv.b64u_encode(lv.public_key_bytes(lv.load_private_key(seed)))
        self.assertIn("OFFLINE_APP_PUBLIC_KEY=" + public, done.stdout)
        self.assertNotIn(seed, done.stdout + done.stderr)
        self.assertNotIn("PRIVATE_KEY=", done.stdout)
        raw = lv.public_key_bytes(lv.load_private_key(seed))
        self.assertIn('("k1", [' + ", ".join(f"0x{b:02x}" for b in raw) + "])", done.stdout)
        self.assertEqual(len(raw), 32)

    def test_public_from_env_with_missing_or_bad_seed_fails_without_echoing(self):
        done = self.run_script("--public-from-env")
        self.assertEqual(done.returncode, 1)
        done = self.run_script("--public-from-env", env={"NATRA_LICENSE_PRIVATE_KEY": "SECRETISH-not-a-key"})
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("SECRETISH", done.stdout + done.stderr)

    def test_new_key_mode_prints_a_seed_once_that_matches_the_public_key(self):
        done = self.run_script("--new", "--kid", "k2")
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = dict(l.split("=", 1) for l in done.stdout.splitlines() if "=" in l and not l.startswith("^"))
        seed = lines["NATRA_LICENSE_PRIVATE_KEY"]
        self.assertEqual(done.stdout.count(seed), 1)
        public = lv.b64u_encode(lv.public_key_bytes(lv.load_private_key(seed)))
        self.assertEqual(lines["OFFLINE_APP_PUBLIC_KEY"], public)
        self.assertEqual(lines["KID"], "k2")

    def test_bad_kid_is_refused_by_the_script(self):
        self.assertNotEqual(self.run_script("--new", "--kid", "K 1").returncode, 0)

    def test_a_key_issued_with_the_script_seed_verifies_with_the_printed_public_key(self):
        seed = lv.b64u_encode(b"\x09" * 32)
        done = self.run_script("--public-from-env", env={"NATRA_LICENSE_PRIVATE_KEY": seed})
        public = next(l.split("=", 1)[1] for l in done.stdout.splitlines() if l.startswith("OFFLINE_APP_PUBLIC_KEY="))
        issued = datetime(2026, 12, 10, tzinfo=timezone.utc)
        key = lv.issue_key(lv.load_private_key(seed), "k1", LID, MACHINE, "Natra Grill", issued)
        self.assertEqual(lv.verify_key(key, {"k1": public}, machine=MACHINE)["customer"], "Natra Grill")


if __name__ == "__main__":
    unittest.main()
