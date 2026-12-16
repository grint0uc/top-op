"""Issue top-op licence keys (owner tool; not shipped in the wheel).

  python scripts/license_tool.py keygen --out ~/secrets/topop-signing.pem
      writes the Ed25519 private key (PEM, mode 0600) and prints the public key hex to add to
      topop/licensing.py PUBLIC_KEYS. Keep the PEM out of the repository.
  python scripts/license_tool.py issue --key PEM --licensee "Acme GmbH" --plan pro --seats 3 \
      --kind subscription --months 12
      prints a key. subscription: expires = issued + N months; perpetual: updates_until = issued +
      N months (default 12).
  python scripts/license_tool.py verify KEY
      prints the payload and the status of the key for this top-op release (uses PUBLIC_KEYS, or
      TOPOP_LICENSE_PUBKEY, or --pubkey HEX).
"""

from __future__ import annotations

import argparse
import calendar
import datetime as dt
import json
import os
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from topop import licensing


def add_months(day: dt.date, months: int) -> dt.date:
    """Same day N months later, clamped to the month's last day (Jan 31 + 1 -> Feb 28/29)."""
    y, m = divmod(day.month - 1 + months, 12)
    year, month = day.year + y, m + 1
    return day.replace(
        year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1])
    )


def git_work_tree(path: Path) -> Path | None:
    """The git work tree containing `path` (or its nearest existing parent), else None."""
    p = path.resolve()
    while not p.exists():
        p = p.parent
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return d
    return None


def keygen(args: argparse.Namespace) -> int:
    out = Path(args.out).expanduser()
    if out.exists():
        print(
            f"license_tool: {out} already exists; refusing to overwrite a signing key",
            file=sys.stderr,
        )
        return 1
    tree = git_work_tree(out.parent)
    if tree is not None:
        print(
            f"license_tool: {out} is inside the git work tree {tree}; write the signing key "
            "somewhere that is never committed (e.g. ~/secrets/)",
            file=sys.stderr,
        )
        return 1
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    print(licensing.public_key_hex(key))
    print(
        f"private key written to {out} (mode 0600). Add the line above to PUBLIC_KEYS in "
        "topop/licensing.py; never commit the PEM.",
        file=sys.stderr,
    )
    return 0


def _load_private(path: str) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(Path(path).expanduser().read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError(f"{path} is not an Ed25519 private key")
    return key


def issue(args: argparse.Namespace) -> int:
    if "@" in args.licensee:
        print("license_tool: licensee is a name or company, not an e-mail address", file=sys.stderr)
        return 2
    try:
        key = _load_private(args.key)
    except (OSError, ValueError, TypeError) as exc:
        print(f"license_tool: cannot load signing key: {exc}", file=sys.stderr)
        return 1
    issued = dt.date.fromisoformat(args.issued) if args.issued else dt.datetime.now(dt.UTC).date()
    end = add_months(issued, args.months)
    payload = {
        "v": 1,
        "id": args.id or f"tl-{secrets.token_hex(6)}",
        "licensee": args.licensee,
        "plan": args.plan,
        "seats": args.seats,
        "kind": args.kind,
        "issued": issued.isoformat(),
        "expires": end.isoformat() if args.kind == "subscription" else None,
        "updates_until": end.isoformat() if args.kind == "perpetual" else None,
    }
    try:
        text = licensing.sign_key(payload, key)
    except licensing.LicenseError as exc:
        print(f"license_tool: {exc}", file=sys.stderr)
        return 2
    print(text)
    print(json.dumps(payload), file=sys.stderr)
    return 0


def verify(args: argparse.Namespace) -> int:
    keys = None
    if args.pubkey:
        keys = [Ed25519PublicKey.from_public_bytes(bytes.fromhex(args.pubkey))]
    try:
        lic = licensing.decode_key(args.key, keys)
    except licensing.LicenseError as exc:
        print(f"invalid: {exc}")
        return 1
    print(json.dumps(lic.payload(), indent=1))
    st = licensing.evaluate(lic)
    print(f"{st['status']}: {st['message']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="license_tool", description="issue top-op licence keys")
    sub = p.add_subparsers(dest="command", required=True)

    k = sub.add_parser("keygen", help="new Ed25519 signing key")
    k.add_argument("--out", required=True, metavar="PATH", help="private key PEM (must not exist)")
    k.set_defaults(func=keygen)

    i = sub.add_parser("issue", help="sign a licence key")
    i.add_argument("--key", required=True, metavar="PEM")
    i.add_argument("--licensee", required=True, help="name or company (no e-mail)")
    i.add_argument("--plan", required=True, choices=licensing.PLANS)
    i.add_argument("--seats", type=int, default=1)
    i.add_argument("--kind", required=True, choices=licensing.KINDS)
    i.add_argument("--months", type=int, default=12, help="subscription length / update period")
    i.add_argument("--issued", default=None, metavar="YYYY-MM-DD", help="default: today")
    i.add_argument("--id", default=None, help="licence id (default: random)")
    i.set_defaults(func=issue)

    v = sub.add_parser("verify", help="check a key")
    v.add_argument("key", metavar="KEY")
    v.add_argument("--pubkey", default=None, metavar="HEX", help="verify against this public key")
    v.set_defaults(func=verify)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
