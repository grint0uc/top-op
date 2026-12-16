# Licence keys: operations (owner only)

How the maintainer creates the signing key, ships the public key, issues and checks customer keys,
and rotates keys. Customers do not need this page; they read
[USER_GUIDE.md](USER_GUIDE.md#licence-key). This page contains no secrets and must never contain any.

## How the keys work

- A key is `TOPOP1.<payload>.<signature>`. The payload is base64url JSON:
  `{v: 1, id, licensee, plan: indie|pro|enterprise, seats, kind: subscription|perpetual, issued,
  expires, updates_until}`. The signature is Ed25519 over the payload bytes.
- top-op checks the signature offline against the public keys in `PUBLIC_KEYS` in
  `topop/licensing.py`. There is no activation server and no phone-home.
- Keys are **soft**. Nothing is ever blocked. Without a valid key, top-op shows a non-commercial
  notice (status bar badge, one stderr line from `topop run` / `topop serve`, the header of every
  exported STL (GUI download, MCP export, `topop run`, `topop struts`) and the `license` field of
  `run.json` / `struts.json`).
- Status rules:
  - subscription: `valid` up to and including `expires`, then `expired`. `expires: null` never ends.
  - perpetual: `valid` while `RELEASE_DATE` (in `topop/__init__.py`) is on or before
    `updates_until`, else `not_covered`.
  - anything that does not verify: `invalid`, with a readable message.
- `seats` is printed, not enforced.
- A key cannot be revoked. Once issued, it verifies in every release that trusts its signing key.

The tool is `scripts/license_tool.py`. It is not shipped in the wheel or the desktop app. Run it from
a clone with `uv run python scripts/license_tool.py ...`.

## 1. Create the signing key (once)

Do this on a machine you trust, **outside the repository**:

```
uv run python scripts/license_tool.py keygen --out ~/secrets/topop-signing.pem
```

- It writes the private key as PEM with mode 0600 and refuses to overwrite an existing file.
- It prints the **public key** (64 hex characters) on stdout.
- Back the PEM up offline (an encrypted USB stick, a password manager attachment). Whoever has it can
  issue keys. If you lose it, you can no longer issue keys that old releases accept.
- Never commit the PEM, never put it in CI secrets, never paste it into an issue or chat. `.gitignore`
  ignores `*.pem`, and `keygen` refuses a path inside a git work tree, but keep the key out of any
  working tree all the same.

## 2. Ship the public key

Paste the printed hex into `topop/licensing.py`:

```python
PUBLIC_KEYS: list[str] = [
    "<64 hex chars printed by keygen>",
]
```

Commit and release. Until this list has an entry, every key is reported as
`invalid licence key: this build of top-op has no licence public key configured, so no key can be
verified`. That is intended. Releases made before the key was added never accept any key.

## 3. Test before a release

`TOPOP_LICENSE_PUBKEY` (comma-separated hex) replaces `PUBLIC_KEYS`, and `TOPOP_CONFIG_DIR` moves the
key file, so you can test without touching your own setup:

```
export TOPOP_CONFIG_DIR=$(mktemp -d)
uv run python scripts/license_tool.py keygen --out "$TOPOP_CONFIG_DIR/test.pem"   # prints HEX
export TOPOP_LICENSE_PUBKEY=<HEX>
KEY=$(uv run python scripts/license_tool.py issue --key "$TOPOP_CONFIG_DIR/test.pem" \
      --licensee "Demo Co" --plan pro --seats 2 --kind subscription --months 12)
uv run topop license activate "$KEY"
uv run topop license status
uv run topop license deactivate
```

Expected status: `valid`, "Pro licence for Demo Co (2 seats, subscription until <date>)". Use a
throwaway key for tests, never the real one.

## 4. Issue a key to a customer

```
uv run python scripts/license_tool.py issue --key ~/secrets/topop-signing.pem \
    --licensee "Acme GmbH" --plan pro --seats 3 --kind subscription --months 12
```

- The key goes to stdout; the payload JSON goes to stderr, for your records.
- `--licensee` is a person's or company's name. The tool refuses anything with `@`: no e-mail
  addresses in keys. The name appears in the customer's status bar and in their STL headers.
- `--months N` sets `expires` (subscription) or `updates_until` (perpetual) to `issued` + N months,
  clamped to the month's end (31 Jan + 1 month = 28/29 Feb). Default 12.
- `--issued YYYY-MM-DD` (default: today, UTC) and `--id ID` (default: `tl-` plus 12 random hex
  characters) are optional.
- `--seats` defaults to 1.

Which command for which plan (plans and prices: [PRICING.md](../PRICING.md)):

| sale | command flags |
|---|---|
| Indie or Pro, yearly subscription | `--plan indie\|pro --kind subscription --months 12` |
| Indie or Pro, monthly subscription | `--kind subscription --months 1`, a new key each paid month (or a longer key once payment is regular) |
| Indie perpetual | `--plan indie --kind perpetual --months 12` |
| Pro perpetual, N users | `--plan pro --seats N --kind perpetual --months 12` |
| Update renewal for a perpetual key | a new perpetual key with `--issued <old updates_until> --months 12` |
| Subscription renewal | a new subscription key with `--issued <old expires> --months 12` |
| Enterprise | `--plan enterprise --seats N`, kind and months as agreed |

Send the key with the invoice and the activation steps: **Help > About top-op and licence**, paste,
**Activate**, or `topop license activate KEY`.

Keep a ledger outside the repository: licence id, licensee, plan, seats, kind, issued, end date,
invoice number. The key itself can always be re-issued with the same `--id` and dates.

## 5. Check a key

When a customer sends a key or a screenshot:

```
uv run python scripts/license_tool.py verify KEY
uv run python scripts/license_tool.py verify KEY --pubkey <HEX>   # against one specific public key
```

It prints the payload and the status for the current release ("valid: ...", "expired: ...",
"not_covered: ..."), exit code 0. A key that does not verify prints `invalid: <reason>` and exits 1.
Without `--pubkey` it uses `PUBLIC_KEYS` (or `TOPOP_LICENSE_PUBKEY`).

The customer can run `topop license status --json`, or **Copy diagnostics** in the About box. Neither
contains the key.

## 6. Every release

Set `RELEASE_DATE` in `topop/__init__.py` to the release date, together with `__version__`.
Perpetual keys are checked against it: a key with `updates_until` 2027-06-30 covers a release dated
2027-06-30, not one dated 2027-07-01. A stale `RELEASE_DATE` gives perpetual customers more updates
than they paid for; a date in the future flags them too early. Release steps:
[CONTRIBUTING.md](../CONTRIBUTING.md#releases-maintainer).

## 7. Rotate the signing key

Rotate on a schedule if you like, and at once if the PEM may have leaked.

1. Generate a new key (step 1) and store it next to the old one.
2. Add the new public key to `PUBLIC_KEYS`. **Keep the old one in the list** so existing customer
   keys keep working.
3. Release. From now on, issue keys only with the new PEM.
4. Remove the old public key only when no current customer key depends on it (all expired, or all
   re-issued with the new PEM). Releases after the removal report old keys as `invalid` ("the licence
   key signature does not verify").

If the old PEM leaked, remove its public key in the next release, re-issue every current customer
with the new PEM (same `--id` and dates), and tell them to activate the new key before they update.
Old releases keep trusting the leaked key; that cannot be changed after the fact.

## Environment variables

| variable | effect |
|---|---|
| `TOPOP_LICENSE_KEY` | a key given in the environment; wins over the stored file |
| `TOPOP_LICENSE_PUBKEY` | comma-separated public keys that replace `PUBLIC_KEYS` (testing only) |
| `TOPOP_CONFIG_DIR` | where `license.key` lives (default: the per-OS settings folder) |
| `TOPOP_UPDATE_CHECK` | `1` lets `/api/about` ask GitHub for the latest release; the desktop app sets it unless it is already set |
