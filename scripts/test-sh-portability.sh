#!/usr/bin/env bash
# Behavior tests for skills/review/scripts/check-sh-portability.py: finds bashisms only in code that
# runs under sh, maps findings to source lines, and degrades with a warning without shellcheck.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
CHECK="$ROOT_DIR/skills/review/scripts/check-sh-portability.py"
TEST_DIR="$(mktemp -d)"
trap 'rm -rf "${TEST_DIR:?}"' EXIT

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

FX="$TEST_DIR/fixtures"
mkdir -p "$FX/.github/workflows"
cat > "$FX/buildspec.yml" <<'YAML'
version: 0.2
phases:
  build:
    commands:
      - echo "plain"
      - if [[ -n "$X" ]]; then echo y; fi
      - |
        set -e
        read -r a <<< "$B"
YAML
cat > "$FX/buildspec-bash.yml" <<'YAML'
version: 0.2
env:
  shell: bash
phases:
  build:
    commands:
      - if [[ -n "$X" ]]; then echo y; fi
YAML
cat > "$FX/Dockerfile" <<'DOCKER'
FROM alpine
RUN apk add curl && \
    if [[ -f /x ]]; then echo; fi
RUN ["sh", "-c", "[[ exec form is not checked ]]"]
SHELL ["/bin/bash", "-c"]
RUN arr=(a b); echo "${arr[0]}"
DOCKER
cat > "$FX/.github/workflows/ci.yml" <<'YAML'
jobs:
  a:
    steps:
      - name: posix
        shell: sh
        run: |
          echo start
          source ./env
      - name: bash default
        run: |
          [[ -n "$X" ]]
YAML
cat > "$FX/compose.yml" <<'YAML'
services:
  a:
    command: sh -c "cat <<< hi"
  b:
    command: bash -c "cat <<< fine"
YAML
printf '#!/bin/sh\nfunction f { :; }\necho ok\n' > "$FX/posix.sh"
printf '#!/usr/bin/env bash\n[[ -n "$1" ]] && arr=(a)\n' > "$FX/bash.sh"
printf '#!/bin/sh\nif [ -n "$1" ]; then printf "%%s\\n" "$1"; fi\n' > "$FX/clean.sh"
FILES=(buildspec.yml buildspec-bash.yml Dockerfile .github/workflows/ci.yml compose.yml posix.sh bash.sh clean.sh)

# check <engine> [PATH override]: sets STATUS and OUTPUT.
check() {
  set +e
  OUTPUT="$(cd "$FX" && env PATH="${2:-$PATH}" python3 "$CHECK" --engine "$1" "${FILES[@]}" 2>&1)"
  STATUS=$?
  set -e
}

assert_findings() {
  local engine="$1"
  [ "$STATUS" -eq 1 ] || fail "$engine: expected exit 1, got $STATUS: $OUTPUT"
  for expected in 'buildspec.yml:6: ' 'buildspec.yml:9: ' 'Dockerfile:3: ' '.github/workflows/ci.yml:8: ' 'compose.yml:3: ' 'posix.sh:2: '; do
    printf '%s\n' "$OUTPUT" | grep -qF -- "$expected" || fail "$engine: missing finding $expected in: $OUTPUT"
  done
  for unexpected in 'buildspec-bash.yml' 'Dockerfile:6' 'Dockerfile:4' 'ci.yml:11' 'compose.yml:5' 'bash.sh' 'clean.sh'; do
    if printf '%s\n' "$OUTPUT" | grep -qF -- "$unexpected"; then
      fail "$engine: false positive $unexpected in: $OUTPUT"
    fi
  done
}

if command -v shellcheck >/dev/null 2>&1; then
  check shellcheck
  assert_findings shellcheck
  printf '%s' "$OUTPUT" | grep -q 'SC3010' || fail "shellcheck codes are not reported: $OUTPUT"
else
  printf 'note: shellcheck not installed; skipping the shellcheck engine cases\n'
fi

check builtin
assert_findings builtin

# Auto mode without shellcheck or checkbashisms degrades to the built-in rules with a warning.
MIN_BIN="$TEST_DIR/min-bin"
mkdir -p "$MIN_BIN"
ln -s "$(command -v python3)" "$MIN_BIN/python3"
ln -s "$(command -v git)" "$MIN_BIN/git"
check auto "$MIN_BIN"
assert_findings auto-degraded
printf '%s' "$OUTPUT" | grep -q 'warning: shellcheck and checkbashisms are not installed' || fail "degraded mode was not announced"

# Explicitly requesting a missing engine is an error, not a silent pass.
check shellcheck "$MIN_BIN"
[ "$STATUS" -eq 2 ] || fail "missing explicit engine exited $STATUS"

# Clean input exits 0 with no output.
set +e
OUTPUT="$(cd "$FX" && python3 "$CHECK" --engine builtin clean.sh bash.sh 2>&1)"
STATUS=$?
set -e
[ "$STATUS" -eq 0 ] && [ -z "$OUTPUT" ] || fail "clean files reported: $STATUS $OUTPUT"

# Range mode reads changed files from the head commit.
REPO="$TEST_DIR/repo"
git init -q "$REPO"
git -C "$REPO" config user.name "Git Workflow Test"
git -C "$REPO" config user.email "git-workflow@example.invalid"
printf '#!/bin/sh\necho base\n' > "$REPO/run.sh"
git -C "$REPO" add run.sh && git -C "$REPO" commit -qm base
BASE_SHA="$(git -C "$REPO" rev-parse HEAD)"
printf '#!/bin/sh\necho base\nx=$(cat <<< "$1")\n' > "$REPO/run.sh"
git -C "$REPO" add run.sh && git -C "$REPO" commit -qm change
set +e
OUTPUT="$(python3 "$CHECK" --engine builtin --repo "$REPO" --range "$BASE_SHA" HEAD 2>&1)"
STATUS=$?
set -e
[ "$STATUS" -eq 1 ] || fail "range mode exited $STATUS: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q '^run.sh:3: ' || fail "range mode finding missing: $OUTPUT"
set +e
python3 "$CHECK" --repo "$REPO" --range no-such-ref HEAD >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 2 ] || fail "bad range exited $STATUS"

printf 'ok: sh portability check finds bashisms only where sh runs\n'
