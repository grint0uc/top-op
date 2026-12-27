#!/bin/sh
# top-op MCP server launcher for the Claude Code plugin. Needs only sh, curl or wget, and tar.
# - first start: uv from PATH, else a pinned, sha256-checked uv downloaded into the plugin data
#   folder; then `uv tool install` of top-op from the GitHub source archive (no git) into a
#   versioned folder there;
# - every start runs that installed copy directly: no uv, no network;
# - at most once a day a background refresh installs the latest source into a new folder and
#   switches to it only once it runs, so a failed or cut-off update never breaks the next start.
# stdout is the MCP channel: every message from this script goes to stderr.
set -eu

UV_VERSION=0.11.32
SRC="${TOPOP_PLUGIN_SOURCE:-https://github.com/grint0uc/top-op/archive/refs/heads/main.tar.gz}"
REFRESH_MINUTES="${TOPOP_REFRESH_MINUTES:-1440}"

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
  rm -rf "$data"/.uv-*.* # leftovers of downloads that were cut off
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

# sets UV; with our own uv, Python and uv's cache also live in the plugin's folder (removed with it)
use_uv() {
  if [ -n "${TOPOP_UV:-}" ]; then UV=$TOPOP_UV; return; fi
  if command -v uv >/dev/null 2>&1; then UV=$(command -v uv); return; fi
  UV=$(own_uv) || { (install_uv) >&2; UV=$(own_uv) || die "could not install uv"; }
  export UV_CACHE_DIR="${UV_CACHE_DIR:-$data/cache}"
  export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$data/python}"
  export UV_PYTHON_PREFERENCE="${UV_PYTHON_PREFERENCE:-only-managed}"
}

env_bin() { # env id -> its topop executable
  for b in "$data/envs/$1/bin/topop" "$data/envs/$1/bin/topop.exe"; do
    if [ -x "$b" ]; then echo "$b"; return 0; fi
  done
  return 1
}

current_bin() {
  id=$(cat "$data/current" 2>/dev/null) || return 1
  env_bin "$id"
}

# installs top-op into a new env folder; switches `current` to it once `topop --help` runs there
install_env() {
  id="$(now).$$"
  dir="$data/envs/$id"
  if UV_TOOL_DIR="$dir/tools" UV_TOOL_BIN_DIR="$dir/bin" \
    "$UV" tool install --force --refresh-package topop --from "$SRC" topop >&2 &&
    b=$(env_bin "$id") && "$b" --help >/dev/null 2>&1; then
    prev=$(cat "$data/current" 2>/dev/null || true)
    printf '%s\n' "$id" >"$data/current.$$"
    mv -f "$data/current.$$" "$data/current"
    [ -z "$prev" ] || printf '%s\n' "$prev" >"$data/previous"
    return 0
  fi
  rm -rf "$dir"
  return 1
}

# drops envs that are neither current nor previous and older than two days (a server started
# from one may still be running)
prune_envs() {
  keep1=$(cat "$data/current" 2>/dev/null || true)
  keep2=$(cat "$data/previous" 2>/dev/null || true)
  limit=$(($(now) - 2 * 86400))
  for d in "$data"/envs/*; do
    [ -d "$d" ] || continue
    id=${d##*/}
    if [ "$id" = "$keep1" ] || [ "$id" = "$keep2" ]; then continue; fi
    case "${id%%.*}" in "" | *[!0-9]*) continue ;; esac
    if [ "${id%%.*}" -lt "$limit" ]; then rm -rf "$d" 2>/dev/null || true; fi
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
  use_uv
  if install_env; then say "updated top-op; the next start uses it"; fi
  prune_envs
}

[ -z "${TOPOP_LAUNCHER_LIB:-}" ] || return 0 # tests source the functions above

mkdir -p "$data/envs"

if bin=$(current_bin); then
  if stale "$data/last-attempt" "$REFRESH_MINUTES"; then
    now >"$data/last-attempt"
    (refresh) </dev/null >/dev/null 2>"$data/last-update.log" &
  fi
  exec "$bin" mcp
fi

say "first start: installing top-op with its own Python and numpy/scipy (a few minutes, once)"
use_uv
install_env || die "could not install top-op; check the network and restart (the next try keeps what finished downloading)"
now >"$data/last-attempt"
bin=$(current_bin) || die "top-op installed but did not start"
exec "$bin" mcp
