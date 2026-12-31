#!/bin/sh
# top-op MCP server launcher for the Claude Code plugin. Needs only sh, curl or wget, and tar.
# - first start: uv from PATH, else a pinned, sha256-checked uv downloaded into the plugin data
#   folder; then `uv tool install` of top-op from the GitHub source archive (no git), with a
#   Python of its own, into a versioned folder there;
# - every start runs that installed copy directly: no uv, no network;
# - at most once a day a background refresh installs the latest source (if its ETag changed) into
#   a new folder and switches only once it runs, so a failed update never breaks the next start;
# - a changed source (plugin update pinning a new tag) is installed the same way, right away,
#   in the background; the start after that runs it.
# - installs pin the Python and dependency versions CI tests (constraints.txt, exported from
#   uv.lock); if that fails (the source moved past them), the newest versions are installed.
# - an install is used only once its Python imports top-op's MCP server, numpy, scipy and trimesh.
# stdout is the MCP channel: every message from this script goes to stderr.
set -eu

UV_VERSION=0.11.32
SRC="${TOPOP_PLUGIN_SOURCE:-https://github.com/grint0uc/top-op/archive/refs/heads/main.tar.gz}"
REFRESH_MINUTES="${TOPOP_REFRESH_MINUTES:-1440}"
PYTHON_VERSION="${TOPOP_PLUGIN_PYTHON:-3.13}" # the Python CI tests with (uv.lock has its wheels)
CONSTRAINTS="${TOPOP_PLUGIN_CONSTRAINTS:-$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)/constraints.txt}"

case "$(uname -s)" in
  # Git Bash started as a plain sh may put C:\Windows\System32 (find.exe, sort.exe) first
  MINGW* | MSYS* | CYGWIN*) PATH="/usr/bin:$PATH" ;;
esac

say() { printf 'top-op: %s\n' "$*" >&2; }
die() { say "$*"; exit 1; }

data="${TOPOP_PLUGIN_DATA:-}"
case "$data" in "" | *'${'*) data="${XDG_DATA_HOME:-$HOME/.local/share}/top-op-plugin" ;; esac

now() { date +%s; }

# true when the file holding an epoch time is missing, unreadable or older than $2 minutes
stale() {
  t=$(cat "$1" 2>/dev/null) || return 0
  case "$t" in "" | *[!0-9]*) return 0 ;; esac
  [ $(($(now) - t)) -ge $(($2 * 60)) ]
}

uv_target() {
  os=$(uname -s)
  arch=$(uname -m)
  case "$arch" in
    x86_64 | amd64) arch=x86_64 ;;
    arm64 | aarch64) arch=aarch64 ;;
    *) die "unsupported CPU '$arch'; install uv (https://docs.astral.sh/uv/) and restart" ;;
  esac
  case "$os" in
    Darwin) echo "$arch-apple-darwin tar.gz" ;;
    Linux)
      if ls /lib/ld-musl-* >/dev/null 2>&1; then echo "$arch-unknown-linux-musl tar.gz"
      else echo "$arch-unknown-linux-gnu tar.gz"; fi ;;
    MINGW* | MSYS* | CYGWIN*) echo "$arch-pc-windows-msvc zip" ;;
    *) die "unsupported OS '$os'; install uv (https://docs.astral.sh/uv/) and restart" ;;
  esac
}

uv_sha256() {
  case "$1" in
    aarch64-apple-darwin) echo ed336d0ba49db8ef89b2b41fffa372ce63bd032f22a56f001c265891aec32829 ;;
    x86_64-apple-darwin) echo 77f5ca26c0de20e992a3677a174fe1121ee25c36f9b1434a863f75bf077a05eb ;;
    x86_64-unknown-linux-gnu) echo aab924fd522efd06f1c5f3b93a243864fc453132c94b2dc49f1371b528a4b967 ;;
    aarch64-unknown-linux-gnu) echo 4d4fa08d95b06642e5800df6a22bd71455f23f988269e18da2847971d8c0bf31 ;;
    x86_64-unknown-linux-musl) echo 1fd052f196108d87e61fc3d98fe06b4ec758c9a1eb1466a6fd1a436fe45885f2 ;;
    aarch64-unknown-linux-musl) echo d70cdae687feb6aad9a09fe8d686df8c8efaf69a1007fa581379a2025adc10a5 ;;
    x86_64-pc-windows-msvc) echo acfde570451cfdb8689fa159a138ee805ba4e241c466432750302c86254b0984 ;;
    aarch64-pc-windows-msvc) echo a7427ea0440bb826b6716d1837ff3d173b8e7d496cb09ee8f456b4e023a2fdcd ;;
    *) return 1 ;;
  esac
}

fetch() { # url dest
  if command -v curl >/dev/null 2>&1; then curl -fsSL --retry 3 --connect-timeout 20 -o "$2" "$1"
  elif command -v wget >/dev/null 2>&1; then wget -q -T 20 -O "$2" "$1"
  else die "need curl or wget to download uv"; fi
}

# hashed from stdin: with a file name, GNU sha256sum escapes backslashes (C:\...) in its output
sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum <"$1" | cut -d' ' -f1
  elif command -v shasum >/dev/null 2>&1; then shasum -a 256 <"$1" | cut -d' ' -f1
  else die "need sha256sum or shasum to verify uv"; fi
}

unpack_zip() { # zip dir
  if command -v unzip >/dev/null 2>&1; then unzip -q "$1" -d "$2"
  elif command -v powershell.exe >/dev/null 2>&1; then
    z=$1 d=$2
    if command -v cygpath >/dev/null 2>&1; then z=$(cygpath -w "$1") d=$(cygpath -w "$2"); fi
    # paths go in through the environment, never into the command text
    TOPOP_Z=$z TOPOP_D=$d powershell.exe -NoProfile -NonInteractive -Command \
      'Expand-Archive -LiteralPath $env:TOPOP_Z -DestinationPath $env:TOPOP_D' >&2
  else die "need unzip or PowerShell to unpack uv"; fi
}

install_uv() { # run in a subshell; writes nothing to stdout
  t=$(uv_target) || exit 1
  target=${t% *} ext=${t#* }
  want=$(uv_sha256 "$target") || die "no pinned checksum for $target"
  dir="$data/uv-$UV_VERSION"
  tmp="$data/.uv-$UV_VERSION.$$"
  trap 'rm -rf "$tmp"' EXIT
  trap 'exit 1' INT TERM HUP
  for old in "$data"/.uv-*.*; do # leftovers of cut-off downloads, not those still running
    [ -d "$old" ] || continue
    pid=${old##*.}
    case "$pid" in "" | *[!0-9]*) continue ;; esac
    kill -0 "$pid" 2>/dev/null || rm -rf "$old"
  done
  mkdir -p "$tmp/x" "$tmp/bin"
  say "first start: downloading uv $UV_VERSION ($target)"
  fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$target.$ext" "$tmp/uv.$ext"
  got=$(sha256_of "$tmp/uv.$ext")
  [ "$got" = "$want" ] || die "uv download failed its checksum (got $got)"
  if [ "$ext" = zip ]; then unpack_zip "$tmp/uv.zip" "$tmp/x"; else tar -xzf "$tmp/uv.tar.gz" -C "$tmp/x"; fi
  for b in "$tmp/x/uv.exe" "$tmp/x/uv-$target/uv" "$tmp/x/uv"; do
    if [ -f "$b" ]; then chmod +x "$b"; mv "$b" "$tmp/bin/"; break; fi
  done
  [ -n "$(ls "$tmp/bin")" ] || die "uv archive had no uv binary"
  # a second session starting at the same time may already have put its copy in place
  [ -d "$dir" ] || mv "$tmp/bin" "$dir" 2>/dev/null || [ -d "$dir" ]
}

own_uv() {
  for b in "$data/uv-$UV_VERSION/uv" "$data/uv-$UV_VERSION/uv.exe"; do
    if [ -x "$b" ]; then echo "$b"; return 0; fi
  done
  return 1
}

# another session's uv download still running?
uv_download_running() {
  for d in "$data"/.uv-*.*; do
    [ -d "$d" ] && kill -0 "${d##*.}" 2>/dev/null && return 0
  done
  return 1
}

# sets UV. top-op always gets a Python of its own in the plugin's folder (removed with it), so
# nothing the user does to their Pythons breaks it; with our own uv, uv's cache lives there too.
use_uv() {
  export UV_PYTHON_INSTALL_DIR="$data/python"
  export UV_PYTHON_PREFERENCE=only-managed
  export UV_PYTHON_DOWNLOADS=automatic # env beats a uv.toml that turned downloads off
  unset UV_PYTHON UV_NO_MANAGED_PYTHON UV_OFFLINE
  if [ -n "${TOPOP_UV:-}" ]; then UV=$TOPOP_UV; return; fi
  if command -v uv >/dev/null 2>&1; then UV=$(command -v uv); return; fi
  export UV_CACHE_DIR="${UV_CACHE_DIR:-$data/cache}"
  if UV=$(own_uv); then return; fi
  (install_uv) >&2 || true
  waited=0
  until UV=$(own_uv); do # a session started at the same moment may be fetching it
    uv_download_running && [ "$waited" -lt 300 ] || die "could not install uv"
    sleep 2
    waited=$((waited + 2))
  done
}

# env id -> its topop executable, if the env and its Python are still there
env_bin() {
  [ -n "$1" ] || return 1
  e="$data/envs/$1"
  [ -e "$e/tools/topop/bin/python" ] || [ -e "$e/tools/topop/Scripts/python.exe" ] || return 1
  for b in "$e/bin/topop" "$e/bin/topop.exe"; do
    if [ -x "$b" ]; then echo "$b"; return 0; fi
  done
  return 1
}

env_python() {
  for p in "$data/envs/$1/tools/topop/bin/python" "$data/envs/$1/tools/topop/Scripts/python.exe"; do
    if [ -x "$p" ]; then echo "$p"; return 0; fi
  done
  return 1
}

# env id: does what `topop mcp` needs import there (not just the CLI, which imports little)?
env_works() {
  ew_bin=$(env_bin "$1") && "$ew_bin" --help >/dev/null 2>&1 && ew_py=$(env_python "$1") &&
    "$ew_py" -c 'import numpy, scipy, trimesh, topop.mcp_server' >/dev/null 2>&1
}

# uv tool install of top-op into env dir $1; extra uv options follow
tool_install() {
  ti_dir=$1
  shift
  UV_TOOL_DIR="$ti_dir/tools" UV_TOOL_BIN_DIR="$ti_dir/bin" \
    "$UV" tool install --force --refresh-package topop --python "$PYTHON_VERSION" "$@" \
    --from "$SRC" topop >&2
}

current_id() { cat "$data/current" 2>/dev/null; }

# the archive's ETag (empty if unknown), so an unchanged source is not installed again
remote_etag() {
  command -v curl >/dev/null 2>&1 || return 0
  curl -sfIL --connect-timeout 20 --max-time 60 "$SRC" 2>/dev/null |
    tr -d '\r' | awk 'tolower($1) == "etag:" { e = $2 } END { print e }'
}

# installs top-op with the tested versions (else the newest) into a new env folder
tool_install_pinned() {
  if [ -f "$CONSTRAINTS" ]; then
    tool_install "$1" --constraints "$CONSTRAINTS" && return 0
    say "installing the tested dependency versions failed; trying the newest ones"
    rm -rf "$1"
  fi
  tool_install "$1"
}

# installs top-op into a new env folder; switches `current` to it once it passes env_works.
# $1: the archive's ETag as seen just before (empty: unknown, the next refresh installs again)
install_env() {
  ie_tag=${1:-}
  ie_id="$(now).$$"
  ie_dir="$data/envs/$ie_id"
  if tool_install_pinned "$ie_dir" && env_works "$ie_id" &&
    printf '%s\n' "$SRC" >"$ie_dir/source" && printf '%s\n' "$ie_tag" >"$ie_dir/etag"; then
    ie_prev=$(current_id || true)
    if printf '%s\n' "$ie_id" >"$data/current.$$" && mv -f "$data/current.$$" "$data/current"; then
      [ -z "$ie_prev" ] || printf '%s\n' "$ie_prev" >"$data/previous" || true
      return 0
    fi
    rm -f "$data/current.$$"
  fi
  rm -rf "$ie_dir"
  return 1
}

# envs that are neither current nor previous get a `retired` stamp; they are deleted two days
# after it (a server started from one may still be running)
prune_envs() {
  keep1=$(current_id || true)
  keep2=$(cat "$data/previous" 2>/dev/null || true)
  for d in "$data"/envs/*; do
    [ -d "$d" ] || continue
    if [ "${d##*/}" = "$keep1" ] || [ "${d##*/}" = "$keep2" ]; then rm -f "$d/retired"; continue; fi
    if [ ! -f "$d/retired" ]; then now >"$d/retired" || true
    elif stale "$d/retired" 2880; then rm -rf "$d" 2>/dev/null || true; fi
  done
}

refresh() { # background, one at a time
  lock="$data/refresh.lock"
  if ! mkdir "$lock" 2>/dev/null; then
    stale "$lock/started" 60 || return 0
    rm -rf "$lock"
    mkdir "$lock" 2>/dev/null || return 0
  fi
  trap 'rm -rf "$lock"' EXIT
  now >"$lock/started"
  tag=$(remote_etag)
  cur=$(current_id || true)
  if [ -n "$tag" ] && [ "$tag" = "$(cat "$data/envs/$cur/etag" 2>/dev/null)" ] &&
    [ "$SRC" = "$(cat "$data/envs/$cur/source" 2>/dev/null)" ]; then
    say "top-op is up to date"
  else
    use_uv
    if install_env "$tag"; then say "updated top-op; the next start uses it"
    else say "update failed; keeping the installed copy"; fi
  fi
  prune_envs
  say "refresh done"
}

[ -z "${TOPOP_LAUNCHER_LIB:-}" ] || return 0 # tests source the functions above

mkdir -p "$data/envs"

if bin=$(env_bin "$(current_id)"); then
  moved=""
  if [ "$(cat "$data/envs/$(current_id)/source" 2>/dev/null)" != "$SRC" ]; then
    moved=1
    say "the plugin changed top-op's source; installing it in the background for the next start"
  fi
  if [ -n "$moved" ] || stale "$data/last-attempt" "$REFRESH_MINUTES"; then
    now >"$data/last-attempt" || true
    (refresh) </dev/null >/dev/null 2>"$data/last-update.log" &
  fi
  exec "$bin" mcp
fi

if [ -f "$data/current" ]; then say "the installed copy is broken; installing top-op again"
else say "first start: installing top-op with its own Python and numpy/scipy (a few minutes, once)"; fi
use_uv
if install_env; then
  now >"$data/last-attempt" || true
  bin=$(env_bin "$(current_id)") || die "top-op installed but did not start"
  exec "$bin" mcp
fi
# helps when the current env folder is damaged (not when the shared python/ folder is gone)
if bin=$(env_bin "$(cat "$data/previous" 2>/dev/null)"); then
  say "could not install top-op; starting the previous copy"
  exec "$bin" mcp
fi
die "could not install top-op (network down, or uv could not get Python $PYTHON_VERSION; see above); restart to try again, the next try keeps what finished downloading"
