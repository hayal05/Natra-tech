"""Signing key helper for NATRA activation keys (format: the desktop app's docs/LICENSE_FORMAT.md).

  python scripts/generate_license_keys.py --public-from-env [--kid k1]
      Reads the EXISTING private seed from the environment variable NATRA_LICENSE_PRIVATE_KEY and prints ONLY the
      public key (base64url and as a Rust array for license/keys.rs). The seed is never printed in this mode.
      Run it on your own computer with the variable set from the Render secret, then clear it. Use this when the
      existing key was never exposed (decision D8).

  python scripts/generate_license_keys.py --new [--kid k1]
      Makes a NEW keypair and prints the private seed ONCE (put it only in the Render secret, nowhere else), the
      public key, and the Rust array. Use this if the old seed was ever shown in a chat, a screenshot, a log, a repo
      or an email.

Never paste the private seed into a chat, an issue or a commit. Only the PUBLIC key goes into the desktop app.
"""
import argparse
import os
import sys

import importlib.util

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

# Load by path: app/__init__.py imports the database driver, which this script does not need.
_spec = importlib.util.spec_from_file_location(
    "license_v1", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "license_v1.py"))
_lv = importlib.util.module_from_spec(_spec)
sys.modules["license_v1"] = _lv
_spec.loader.exec_module(_lv)
b64u_encode, load_private_key, public_key_bytes, valid_kid = (
    _lv.b64u_encode, _lv.load_private_key, _lv.public_key_bytes, _lv.valid_kid)


def rust_entry(kid, public):
    body = ", ".join(f"0x{b:02x}" for b in public)
    return f'("{kid}", [{body}])'


def show_public(kid, private):
    public = public_key_bytes(private)
    print(f"KID={kid}")
    print("OFFLINE_APP_PUBLIC_KEY=" + b64u_encode(public))
    print("Rust (license/keys.rs, TRUSTED_KEYS):")
    print("    " + rust_entry(kid, public) + ",")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--public-from-env", action="store_true", help="print only the public key of the existing seed")
    mode.add_argument("--new", action="store_true", help="make a new keypair (prints the seed once)")
    parser.add_argument("--kid", default="k1", help="key id inside every license (default k1)")
    args = parser.parse_args(argv)
    if not valid_kid(args.kid):
        parser.error("kid must be 1-32 characters of a-z 0-9 - _")

    if args.public_from_env:
        try:
            private = load_private_key(os.environ.get("NATRA_LICENSE_PRIVATE_KEY", ""))
        except ValueError:
            print("NATRA_LICENSE_PRIVATE_KEY is missing or is not a valid 32-byte Ed25519 seed.", file=sys.stderr)
            return 1
        show_public(args.kid, private)
        return 0

    private = Ed25519PrivateKey.generate()
    seed = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                 serialization.NoEncryption())
    print("NATRA_LICENSE_PRIVATE_KEY=" + b64u_encode(seed))
    print("^ SECRET: put it only in the Render secret environment settings. Do not paste it anywhere else.")
    show_public(args.kid, private)
    return 0


if __name__ == "__main__":
    sys.exit(main())
