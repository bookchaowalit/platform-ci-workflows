#!/usr/bin/env bash
# Puts the two tools release.py needs besides Java in ~/.local/share/mobile-store: rcodesign signs iPhone apps on
# Linux, bundletool reads Android app bundles. Both are fixed versions with a checked sum.
set -euo pipefail

to="$HOME/.local/share/mobile-store"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$to"

get() { # address, sum, file
  curl -fsSL --retry 3 -o "$work/$3" "$1"
  echo "$2  $work/$3" | sha256sum -c --quiet -
}

get "https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F0.29.0/apple-codesign-0.29.0-x86_64-unknown-linux-musl.tar.gz" \
  dbe85cedd8ee4217b64e9a0e4c2aef92ab8bcaaa41f20bde99781ff02e600002 rcodesign.tar.gz
tar -xzf "$work/rcodesign.tar.gz" -C "$work"
install -m 755 "$work"/apple-codesign-*/rcodesign "$to/rcodesign"

get "https://github.com/google/bundletool/releases/download/1.18.3/bundletool-all-1.18.3.jar" \
  a099cfa1543f55593bc2ed16a70a7c67fe54b1747bb7301f37fdfd6d91028e29 bundletool.jar
install -m 644 "$work/bundletool.jar" "$to/bundletool.jar"
"$to/rcodesign" --version
java -jar "$to/bundletool.jar" version
