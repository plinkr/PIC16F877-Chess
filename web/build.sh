#!/usr/bin/env bash
# Builds the web version in web/dist. It needs clang, lld and Python 3.12, not XC8.
#   web/build.sh [firmware.hex]
set -euo pipefail

hex="$(realpath "${1:-"$(dirname "${BASH_SOURCE[0]}")/../main.hex"}")"
cd "$(dirname "${BASH_SOURCE[0]}")"

mkdir -p dist
rm -rf dist/*
cp -r site/. dist
cp "$hex" dist/main.hex

generated="$(mktemp -d)"
trap 'rm -rf "$generated"' EXIT
python3 translate.py "$hex" >"$generated/firmware.c"
clang --target=wasm32 -mbulk-memory -std=gnu99 -O2 -Wall -Wextra -ffreestanding -nostdlib -I "$generated" \
    -Wl,--no-entry -Wl,--strip-all -o dist/pic.wasm pic.c
echo "Site: $PWD/dist"
