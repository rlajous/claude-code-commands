#!/usr/bin/env bash
# Behavior tests for skills/evidence-grid/scripts/build-grid.py.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
BUILD="$ROOT_DIR/skills/evidence-grid/scripts/build-grid.py"
VALIDATE_HTML="$ROOT_DIR/skills/change-brief/scripts/validate-self-contained-html.py"
TEST_DIR="$(mktemp -d)"
trap 'rm -rf "${TEST_DIR:?}"' EXIT

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

# png <path>: a valid 1x1 PNG.
png() {
  python3 -c 'import base64,sys; open(sys.argv[1],"wb").write(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))' "$1"
}

GRID="$TEST_DIR/grid"
mkdir -p "$GRID"
for device in iphone-se pixel-7 ipad_11; do
  for locale in en es pt-BR; do
    png "$GRID/${device}__${locale}.png"
  done
done
printf 'not an image\n' > "$GRID/notes.txt"
mv "$GRID/iphone-se__en.png" "$GRID/iphone-se__en.jpg"

OUTPUT="$(python3 "$BUILD" "$GRID" --devices pixel-7,iphone-se,ipad_11 --locales es,en,pt-BR --title "PR 9 grid" --strict)" \
  || fail "complete grid failed: $OUTPUT"
MD="$GRID/grid.md"
HTML="$GRID/grid.html"
[ -f "$MD" ] && [ -f "$HTML" ] || fail "outputs not written"
grep -qF '| Device | es | en | pt-BR |' "$MD" || fail "locale order not respected: $(cat "$MD")"
[ "$(grep -n '^| pixel 7 |' "$MD" | cut -d: -f1)" -lt "$(grep -n '^| iphone se |' "$MD" | cut -d: -f1)" ] \
  || fail "device order not respected"
grep -qF '![pixel 7, es](./pixel-7__es.png)' "$MD" || fail "cells do not use relative paths for gh --attach"
grep -qF '![ipad 11, pt-BR](./ipad_11__pt-BR.png)' "$MD" || fail "single underscore inside a device name broke parsing"
grep -qF '(./iphone-se__en.jpg)' "$MD" || fail "JPEG cell missing"
[ "$(grep -o 'data:image/png;base64,' "$HTML" | wc -l | tr -d ' ')" = 8 ] || fail "HTML does not embed all 8 PNGs"
grep -q 'data:image/jpeg;base64,' "$HTML" || fail "HTML does not embed the JPEG with its MIME type"
grep -qE 'class="missing"|Missing:' "$HTML" && fail "complete grid reports missing cells"
python3 "$VALIDATE_HTML" "$HTML" >/dev/null || fail "grid.html is not self-contained"

# Missing cells: listed; exit 1 only with --strict.
rm "$GRID/pixel-7__pt-BR.png"
python3 "$BUILD" "$GRID" >/dev/null 2>&1 || fail "missing cell failed without --strict"
grep -qF 'Missing: pixel-7 x pt-BR' "$MD" || fail "missing cell not listed in Markdown"
grep -q 'class="missing"' "$HTML" || fail "missing cell not shown in HTML"
set +e
python3 "$BUILD" "$GRID" --strict >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 1 ] || fail "--strict with a missing cell exited $STATUS"

# Expected devices from --devices count even with no images yet.
set +e
python3 "$BUILD" "$GRID" --devices iphone-se,pixel-7,ipad_11,galaxy-fold --strict >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 1 ] || fail "expected device without images was not reported"

# Before/after states produce one table per state, before first.
STATES="$TEST_DIR/states"
mkdir -p "$STATES"
for state in after before; do
  for device in iphone-se pixel-7; do
    png "$STATES/${device}__en__${state}.png"
  done
done
python3 "$BUILD" "$STATES" --strict >/dev/null || fail "state grid failed"
[ "$(grep -c '^| Device |' "$STATES/grid.md")" = 2 ] || fail "expected one table per state"
[ "$(grep -n '^\*\*Before\*\*' "$STATES/grid.md" | cut -d: -f1)" -lt "$(grep -n '^\*\*After\*\*' "$STATES/grid.md" | cut -d: -f1)" ] \
  || fail "before must come first"

# A state with a missing cell is labeled with its state, and --strict fails.
rm "${STATES:?}/pixel-7__en__after.png"
python3 "$BUILD" "$STATES" >/dev/null 2>&1 || fail "partial state failed without --strict"
grep -qF 'Missing: pixel-7 x en (after)' "$STATES/grid.md" || fail "missing after cell not labeled: $(cat "$STATES/grid.md")"
set +e
python3 "$BUILD" "$STATES" --strict >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 1 ] || fail "partial state with --strict exited $STATUS"
png "$STATES/pixel-7__en__after.png"

# User text is escaped in the HTML page.
ESC="$TEST_DIR/escape"
mkdir -p "$ESC"
png "$ESC/phone__a&b.png"
python3 "$BUILD" "$ESC" --title '<img src=x onerror=alert(1)>' >/dev/null || fail "escape grid failed"
grep -q '<img src=x' "$ESC/grid.html" && fail "title was not escaped in grid.html"
grep -qF '&lt;img src=x onerror=alert(1)&gt;' "$ESC/grid.html" || fail "escaped title missing"
grep -qF 'a&amp;b' "$ESC/grid.html" || fail "locale was not escaped in grid.html"
python3 "$VALIDATE_HTML" "$ESC/grid.html" >/dev/null || fail "escaped grid.html is not self-contained"

# Unsupported captures are reported, not silently treated as missing.
printf 'x' > "$STATES/ipad__en__after.heic"
WARN="$(python3 "$BUILD" "$STATES" 2>&1 >/dev/null || true)"
printf '%s' "$WARN" | grep -q 'skipped ipad__en__after.heic' || fail "unsupported capture not reported: $WARN"
rm "$STATES/ipad__en__after.heic"

# I/O failures exit 2 (not the --strict code 1) and leave no half-written pair.
if [ "$(id -u)" != 0 ]; then
  READONLY="$TEST_DIR/readonly"
  mkdir -p "$READONLY" && chmod 500 "$READONLY"
  set +e
  python3 "$BUILD" "$STATES" --out "$READONLY/out" >/dev/null 2>&1
  STATUS=$?
  set -e
  chmod 700 "$READONLY"
  [ "$STATUS" -eq 2 ] || fail "unwritable output exited $STATUS"
  [ ! -e "$READONLY/out/grid.md" ] && [ ! -e "$READONLY/out/grid.html" ] || fail "a partial grid was written"
  # Output directory exists but grid.html cannot be written: grid.md must not be written either.
  OUT2="$TEST_DIR/out2"
  mkdir -p "$OUT2/grid.html"
  set +e
  python3 "$BUILD" "$STATES" --out "$OUT2" >/dev/null 2>&1
  STATUS=$?
  set -e
  [ "$STATUS" -eq 2 ] || fail "unwritable grid.html exited $STATUS"
  [ ! -e "$OUT2/grid.md" ] || fail "grid.md written although grid.html failed"
fi

# Usage errors exit 2.
BAD="$TEST_DIR/bad"
mkdir -p "$BAD"
png "$BAD/screenshot-final.png"
SPACED="$TEST_DIR/spaced"
mkdir -p "$SPACED"
png "$SPACED/iphone se__en.png"
set +e
python3 "$BUILD" "$SPACED" >/dev/null 2>&1; [ $? -eq 2 ] || fail "file name with a space not rejected"
python3 "$BUILD" "$BAD" >/dev/null 2>&1; [ $? -eq 2 ] || fail "badly named file not rejected"
python3 "$BUILD" "$TEST_DIR/nope" >/dev/null 2>&1; [ $? -eq 2 ] || fail "missing directory not rejected"
mkdir -p "$TEST_DIR/empty"
python3 "$BUILD" "$TEST_DIR/empty" >/dev/null 2>&1; [ $? -eq 2 ] || fail "empty directory not rejected"
set -e

printf 'ok: evidence grid builds Markdown and self-contained HTML, orders, and reports gaps\n'
