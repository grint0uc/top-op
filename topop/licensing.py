"""Soft commercial licence keys: verified offline, never block anything.

A key is `TOPOP1.<base64url(JSON payload)>.<base64url(Ed25519 signature over the payload bytes)>`.
Without a valid key top-op runs exactly the same; it only shows a non-commercial notice (CLI
stderr line, GUI banner, STL header text). Nothing here prints; callers decide what to show.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import datetime as dt
import json
import os
import sys
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from topop import RELEASE_DATE, __version__

KEY_PREFIX = "TOPOP1"
# Raw Ed25519 public keys (64 hex chars each) whose signatures are accepted; several = rotation.
# Empty until the owner runs `python scripts/license_tool.py keygen --out PATH` and pastes the
# printed public key here. TOPOP_LICENSE_PUBKEY (comma-separated hex) replaces this list (tests).
PUBLIC_KEYS: list[str] = []

PRICING_URL = "https://github.com/grint0uc/top-op/blob/main/PRICING.md"
NONCOMMERCIAL_NOTICE = (
    "top-op: non-commercial use only (PolyForm Noncommercial). Commercial plans: " + PRICING_URL
)
PLANS = ("indie", "pro", "enterprise")
KINDS = ("subscription", "perpetual")
KEY_FILE = "license.key"
MAX_KEY_CHARS = 8192

Status = Literal["noncommercial", "valid", "expired", "not_covered", "invalid"]


class LicenseError(ValueError):
    """A key that cannot be used: malformed, bad signature, unknown signer, bad payload."""


@dataclass(frozen=True)
class License:
    id: str
    licensee: str
    plan: str
    seats: int
    kind: str
    issued: dt.date
    expires: dt.date | None
    updates_until: dt.date | None

    def payload(self) -> dict[str, Any]:
        def iso(d: dt.date | None) -> str | None:
            return None if d is None else d.isoformat()

        return {
            "v": 1,
            "id": self.id,
            "licensee": self.licensee,
            "plan": self.plan,
            "seats": self.seats,
            "kind": self.kind,
            "issued": self.issued.isoformat(),
            "expires": iso(self.expires),
            "updates_until": iso(self.updates_until),
        }


# ---- encoding ------------------------------------------------------------------------------------


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    if not text or any(c not in _B64URL for c in text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


_B64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def sign_key(payload: dict[str, Any], private_key: Ed25519PrivateKey) -> str:
    """The key string for `payload` (validated first, so the issuer cannot mint unusable keys)."""
    _parse_payload(payload)
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return f"{KEY_PREFIX}.{_b64e(raw)}.{_b64e(private_key.sign(raw))}"


def public_key_hex(key: Ed25519PrivateKey | Ed25519PublicKey) -> str:
    pub = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
    return pub.public_bytes_raw().hex()


def trusted_keys() -> list[Ed25519PublicKey]:
    """PUBLIC_KEYS, or TOPOP_LICENSE_PUBKEY when set. Malformed entries are skipped."""
    env = os.environ.get("TOPOP_LICENSE_PUBKEY")
    hexes = [h.strip() for h in env.split(",")] if env is not None else list(PUBLIC_KEYS)
    keys = []
    for h in hexes:
        try:
            keys.append(Ed25519PublicKey.from_public_bytes(bytes.fromhex(h)))
        except ValueError:
            continue
    return keys


def _date(payload: dict, name: str, required: bool = False) -> dt.date | None:
    value = payload.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise LicenseError(f"licence field {name!r} must be a YYYY-MM-DD date")
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise LicenseError(f"licence field {name!r} is not a YYYY-MM-DD date: {value!r}") from None


def _parse_payload(payload: Any) -> License:
    if not isinstance(payload, dict):
        raise LicenseError("licence payload is not a JSON object")
    if payload.get("v") != 1:
        raise LicenseError(
            f"licence format version {payload.get('v')!r} is not supported by top-op "
            f"{__version__}; update top-op"
        )
    lid, licensee = payload.get("id"), payload.get("licensee")
    if not isinstance(lid, str) or not lid.strip():
        raise LicenseError("licence field 'id' is missing")
    if not isinstance(licensee, str) or not licensee.strip():
        raise LicenseError("licence field 'licensee' is missing")
    plan, kind, seats = payload.get("plan"), payload.get("kind"), payload.get("seats")
    if plan not in PLANS:
        raise LicenseError(f"unknown plan {plan!r} (expected one of {', '.join(PLANS)})")
    if kind not in KINDS:
        raise LicenseError(f"unknown licence kind {kind!r} (expected one of {', '.join(KINDS)})")
    if isinstance(seats, bool) or not isinstance(seats, int) or seats < 1:
        raise LicenseError("licence field 'seats' must be a positive integer")
    issued = _date(payload, "issued", required=True)
    assert issued is not None
    return License(
        id=lid.strip(),
        licensee=licensee.strip(),
        plan=plan,
        seats=seats,
        kind=kind,
        issued=issued,
        expires=_date(payload, "expires"),
        updates_until=_date(payload, "updates_until"),
    )


def decode_key(key: str, keys: list[Ed25519PublicKey] | None = None) -> License:
    """Parse and verify a key string. LicenseError (with a user-facing message) if unusable."""
    if not isinstance(key, str):
        raise LicenseError("the licence key must be text")
    text = "".join(key.split())  # pasted keys may be wrapped over several lines
    if not text:
        raise LicenseError("the licence key is empty")
    if len(text) > MAX_KEY_CHARS:
        raise LicenseError("this is not a top-op licence key (far too long)")
    parts = text.split(".")
    if len(parts) != 3 or parts[0] != KEY_PREFIX:
        raise LicenseError(
            f"this is not a top-op licence key (expected {KEY_PREFIX}.<payload>.<signature>)"
        )
    try:
        raw, sig = _b64d(parts[1]), _b64d(parts[2])
    except (ValueError, binascii.Error):
        raise LicenseError(
            "the licence key is damaged (not valid base64url); copy it again"
        ) from None
    keys = trusted_keys() if keys is None else keys
    if not keys:
        raise LicenseError(
            "this build of top-op has no licence public key configured, so no key can be verified"
        )
    for pub in keys:
        try:
            pub.verify(sig, raw)
            break
        except InvalidSignature:
            continue
    else:
        raise LicenseError(
            "the licence key signature does not verify (damaged, edited, or not issued for top-op)"
        )
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise LicenseError("the licence payload is not valid JSON") from None
    return _parse_payload(payload)


# ---- evaluation ----------------------------------------------------------------------------------


def _status(status: Status, message: str, lic: License | None = None) -> dict[str, Any]:
    p = lic.payload() if lic else {}
    return {
        "status": status,
        "license_id": p.get("id"),
        "plan": p.get("plan"),
        "licensee": p.get("licensee"),
        "seats": p.get("seats"),
        "kind": p.get("kind"),
        "issued": p.get("issued"),
        "expires": p.get("expires"),
        "updates_until": p.get("updates_until"),
        "message": message,
    }


def evaluate(
    lic: License, today: dt.date | None = None, release_date: str | None = None
) -> dict[str, Any]:
    """Status dict of a verified licence for this release on `today`."""
    today = today or dt.datetime.now().astimezone().date()  # the user's local day
    release = dt.date.fromisoformat(release_date or RELEASE_DATE)
    seats = f"{lic.seats} seat{'s' if lic.seats != 1 else ''}"
    who = f"{lic.plan.capitalize()} licence for {lic.licensee} ({seats}"
    if lic.kind == "subscription":
        if lic.expires is not None and today > lic.expires:
            return _status(
                "expired",
                f"{who}) expired on {lic.expires.isoformat()}; renew it to keep commercial use "
                f"({PRICING_URL})",
                lic,
            )
        until = f", subscription until {lic.expires.isoformat()}" if lic.expires else ""
        return _status("valid", f"{who}{until})", lic)
    if lic.updates_until is not None and release > lic.updates_until:
        return _status(
            "not_covered",
            f"{who}): the key covers versions released up to {lic.updates_until.isoformat()}; "
            f"top-op {__version__} was released on {release.isoformat()}. Keep using an earlier "
            f"version commercially, or renew updates ({PRICING_URL})",
            lic,
        )
    until = f", updates until {lic.updates_until.isoformat()}" if lic.updates_until else ""
    return _status("valid", f"{who}, perpetual{until})", lic)


def check_key(key: str, today: dt.date | None = None) -> dict[str, Any]:
    """Status dict of a key string; never raises."""
    try:
        return evaluate(decode_key(key), today)
    except LicenseError as exc:
        return _status("invalid", f"invalid licence key: {exc}")


# ---- storage -------------------------------------------------------------------------------------


def config_dir() -> Path:
    """Per-user config dir: TOPOP_CONFIG_DIR, else the OS convention."""
    override = os.environ.get("TOPOP_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    return platform_config_dir(sys.platform, os.name, os.environ, Path.home())


def platform_config_dir(platform: str, os_name: str, env: Mapping[str, str], home: Path) -> Path:
    """macOS ~/Library/Application Support/top-op, Windows %APPDATA%/top-op, else
    $XDG_CONFIG_HOME/top-op or ~/.config/top-op."""
    if platform == "darwin":
        return home / "Library" / "Application Support" / "top-op"
    if os_name == "nt":
        appdata = env.get("APPDATA")
        return (Path(appdata) if appdata else home / "AppData" / "Roaming") / "top-op"
    xdg = env.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else home / ".config") / "top-op"


def key_file() -> Path:
    return config_dir() / KEY_FILE


def stored_key() -> tuple[str | None, str | None]:
    """(key text, source) with source "env" (TOPOP_LICENSE_KEY) or "file"; (None, None) if none.

    OSError if the key file exists but cannot be read."""
    env = os.environ.get("TOPOP_LICENSE_KEY")
    if env and env.strip():
        return env.strip(), "env"
    path = key_file()
    if not path.is_file():
        return None, None
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    return (text, "file") if text else (None, None)


def status(today: dt.date | None = None) -> dict[str, Any]:
    """Licence status of this installation. Never raises; never contains the key itself."""
    try:
        key, source = stored_key()
    except OSError as exc:
        out = _status("invalid", f"could not read the licence file {key_file()}: {exc.strerror}")
        return {**out, "source": "file"}
    if key is None:
        return {**_status("noncommercial", NONCOMMERCIAL_NOTICE), "source": None}
    return {**check_key(key, today), "source": source}


def activate(key: str, today: dt.date | None = None) -> dict[str, Any]:
    """Verify `key` and store it in the config dir. LicenseError if it is not a usable key
    (expired / not-covered keys are stored: they are genuine, only not current). OSError if
    the file cannot be written."""
    lic = decode_key(key)
    path = key_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()  # a stale temp file from a crash would keep its old (maybe wider) mode
    # created 0600 from the start: the key is never readable by other users, not even briefly
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("".join(key.split()) + "\n")
    os.replace(tmp, path)
    out = {**evaluate(lic, today), "source": "file"}
    if os.environ.get("TOPOP_LICENSE_KEY", "").strip():
        out["message"] += "; note: TOPOP_LICENSE_KEY is set and takes precedence over the file"
    return out


def deactivate() -> bool:
    """Remove the stored key file; True if there was one. TOPOP_LICENSE_KEY is not affected."""
    try:
        key_file().unlink()
    except FileNotFoundError:
        return False
    return True


# ---- what exports carry --------------------------------------------------------------------------


def is_licensed(st: dict[str, Any] | None = None) -> bool:
    return (st or status())["status"] == "valid"


def notice(st: dict[str, Any] | None = None) -> str | None:
    """One line for CLI stderr when not commercially licensed, else None."""
    st = st or status()
    if st["status"] == "valid":
        return None
    if st["status"] == "noncommercial":
        return NONCOMMERCIAL_NOTICE
    plans = "" if PRICING_URL in st["message"] else f" Plans: {PRICING_URL}"
    return f"top-op: {st['message']}. Until then: non-commercial use only.{plans}"


def stl_header(st: dict[str, Any] | None = None) -> str:
    """80-byte-safe ASCII text for binary STL headers."""
    st = st or status()
    if st["status"] == "valid":
        text = f"top-op {__version__} licensed to {st['licensee']}"
    else:
        text = f"top-op {__version__} non-commercial use"
    text = _ascii(text)
    # an STL header starting with "solid" makes readers treat the file as ASCII STL
    if text.lower().startswith("solid"):
        text = "_" + text
    return text[:80]


def stamp_stl(data: bytes, header: str | None = None) -> bytes:
    """Binary STL with its 80-byte header replaced by `header` (default `stl_header()`).
    Anything that is not a binary STL (too short, ASCII) is returned unchanged."""
    if len(data) < 84 or len(data) != 84 + 50 * int.from_bytes(data[80:84], "little"):
        return data
    text = _ascii(header if header is not None else stl_header()).encode("ascii")[:80]
    return text.ljust(80, b" ") + data[80:]


def _ascii(text: str) -> str:
    """Printable ASCII ("Müller GmbH" -> "Muller GmbH"); STL headers are 7-bit by convention."""
    flat = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return "".join(c if " " <= c <= "~" else " " for c in flat)


def license_field(st: dict[str, Any] | None = None) -> dict[str, Any]:
    """The `license` field of JSON result/report exports (no key, no secrets)."""
    st = st or status()
    return {
        "status": st["status"],
        "licensee": st["licensee"] if st["status"] == "valid" else None,
        "plan": st["plan"] if st["status"] == "valid" else None,
        "license_id": st["license_id"] if st["status"] == "valid" else None,
        "notice": None if st["status"] == "valid" else NONCOMMERCIAL_NOTICE,
        "top_op": __version__,
    }
