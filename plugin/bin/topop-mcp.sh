#!/bin/sh
# top-op MCP server launcher for the Claude Code plugin. Needs only sh, curl or wget, and tar.
# - uses uv from PATH, else downloads a pinned, checksum-verified uv into the plugin data folder;
# - runs top-op from the GitHub source archive (no git), updating it at most once a day;
# - starts offline from uv's cache, so a missing network never blocks a cached install.
# stdout is the MCP channel: every message from this script goes to stderr.
set -eu

UV_VERSION=0.11.32
SRC="${TOPOP_PLUGIN_SOURCE:-https://github.com/grint0uc/top-op/archive/refs/heads/main.tar.gz}"
REFRESH_MINUTES="${TOPOP_REFRESH_MINUTES:-1440}"

say() { printf 'top-op: %s\n' "$*" >&2; }
die() { say "$*"; exit 1; }

data="${TOPOP_PLUGIN_DATA:-}"
case "$data" in "" | *'${'*) data="${XDG_DATA_HOME:-$HOME/.local/share}/top-op-plugin" ;; esac
mkdir -p "$data"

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
  if command -v curl >/dev/null 2>&1; then curl -fsSL --retry 3 -o "$2" "$1"
  elif command -v wget >/dev/null 2>&1; then wget -q -O "$2" "$1"
  else die "need curl or wget to download uv"; fi
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  elif command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | cut -d' ' -f1
  else die "need sha256sum or shasum to verify uv"; fi
}

unpack_zip() { # zip dir
  if command -v unzip >/dev/null 2>&1; then unzip -q "$1" -d "$2"
  elif command -v powershell.exe >/dev/null 2>&1; then
    z=$1 d=$2
    if command -v cygpath >/dev/null 2>&1; then z=$(cygpath -w "$1") d=$(cygpath -w "$2"); fi
    powershell.exe -NoProfile -NonInteractive -Command \
      "Expand-Archive -LiteralPath '$z' -DestinationPath '$d'" >&2
  else die "need unzip or PowerShell to unpack uv"; fi
}

install_uv() {
  t=$(uv_target) || exit 1
  target=${t% *} ext=${t#* }
  want=$(uv_sha256 "$target") || die "no pinned checksum for $target"
  dir="$data/uv-$UV_VERSION"
  tmp="$data/.uv-$UV_VERSION.$$"
  rm -rf "$tmp"
  mkdir -p "$tmp/x"
  say "first start: downloading uv $UV_VERSION ($target)"
  fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$target.$ext" "$tmp/uv.$ext"
  got=$(sha256_of "$tmp/uv.$ext")
  [ "$got" = "$want" ] || { rm -rf "$tmp"; die "uv download failed its checksum ($got)"; }
  if [ "$ext" = zip ]; then unpack_zip "$tmp/uv.zip" "$tmp/x"; else tar -xzf "$tmp/uv.tar.gz" -C "$tmp/x"; fi
  bin=$(find "$tmp/x" -type f \( -name uv -o -name uv.exe \) | head -n 1)
  [ -n "$bin" ] || { rm -rf "$tmp"; die "uv archive had no uv binary"; }
  chmod +x "$bin"
  mkdir -p "$tmp/bin"
  mv "$bin" "$tmp/bin/"
  # a second session starting at the same time may already have put its copy in place
  [ -d "$dir" ] || mv "$tmp/bin" "$dir" 2>/dev/null || [ -d "$dir" ]
  rm -rf "$tmp"
}

find_uv() {
  if [ -n "${TOPOP_UV:-}" ]; then echo "$TOPOP_UV"; return; fi
  if command -v uv >/dev/null 2>&1; then command -v uv; return; fi
  for b in "$data/uv-$UV_VERSION/uv" "$data/uv-$UV_VERSION/uv.exe"; do
    if [ -x "$b" ]; then echo "$b"; return; fi
  done
  install_uv >&2
  for b in "$data/uv-$UV_VERSION/uv" "$data/uv-$UV_VERSION/uv.exe"; do
    if [ -x "$b" ]; then echo "$b"; return; fi
  done
  die "could not install uv"
}

UV=$(find_uv)
case "$UV" in
  "$data"/*) # our own uv: keep Python, wheels and the cache in the plugin's folder (removed with it)
    export UV_CACHE_DIR="${UV_CACHE_DIR:-$data/cache}"
    export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$data/python}"
    export UV_PYTHON_PREFERENCE="${UV_PYTHON_PREFERENCE:-only-managed}" ;;
esac
stamp="$data/last-update"
# check: uv options, then a quick `topop --help` (all output to the log, never to stdout)
check() { "$UV" tool run "$@" --from "$SRC" topop --help; }

fresh=""
if [ -f "$stamp" ] && [ -n "$(find "$stamp" -mmin "-$REFRESH_MINUTES" 2>/dev/null)" ]; then fresh=1; fi

if [ -z "$fresh" ]; then
  [ -f "$stamp" ] || say "first start: installing top-op, Python and numpy/scipy (a few minutes, once)"
  if check --refresh-package topop >"$data/last-update.log" 2>&1; then
    : >"$stamp"
  else
    say "could not update top-op (offline?); using the installed copy, see $data/last-update.log"
  fi
fi

if check --offline >/dev/null 2>&1; then
  exec "$UV" tool run --offline --from "$SRC" topop mcp
fi
die "top-op is not installed yet and the download failed; check the network and restart (log: $data/last-update.log)"
