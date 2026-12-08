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

# A shellcheck that fails to run (exit >= 2) is an error, never a clean result.
BROKEN_BIN="$TEST_DIR/broken-bin"
mkdir -p "$BROKEN_BIN"
printf '#!/bin/sh\necho "internal error" >&2\nexit 3\n' > "$BROKEN_BIN/shellcheck"
chmod +x "$BROKEN_BIN/shellcheck"
check shellcheck "$BROKEN_BIN:$PATH"
[ "$STATUS" -eq 2 ] || fail "failing shellcheck exited $STATUS instead of 2: $OUTPUT"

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

# Built-in rules do not flag valid POSIX look-alikes.
cat > "$FX/posix-lookalikes.sh" <<'SH'
#!/bin/sh
printf '%s\n' "$1" | grep -q '[[:space:]]'
grep 'foo$' file
echo "${VAR:-default}" "${N:=1}"
[ "$a" = "$b" ] && echo same
SH
set +e
OUTPUT="$(cd "$FX" && python3 "$CHECK" --engine builtin posix-lookalikes.sh 2>&1)"
STATUS=$?
set -e
[ "$STATUS" -eq 0 ] || fail "built-in rules flagged valid POSIX: $OUTPUT"

# Dockerfile: each FROM resets SHELL; `RUN [ -f x ]` is shell form, not exec form.
cat > "$FX/Dockerfile.multi" <<'DOCKER'
FROM debian AS build
SHELL ["/bin/bash", "-c"]
RUN [[ -n "$X" ]] && echo bash-ok
FROM alpine
RUN [ -f /x ] && [[ -n "$Y" ]]
DOCKER
set +e
OUTPUT="$(cd "$FX" && python3 "$CHECK" --engine builtin Dockerfile.multi 2>&1)"
set -e
printf '%s' "$OUTPUT" | grep -q '^Dockerfile.multi:5: ' || fail "second stage or [ ] RUN not checked: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q '^Dockerfile.multi:3: ' && fail "bash stage checked as sh: $OUTPUT"

# Workflow defaults are read line by line: bash default is not sh, sh default is, and a large
# file without `shell: sh` finishes quickly (no catastrophic regex backtracking).
{
  printf 'defaults:\n  run:\n    shell: bash\n\njobs:\n  a:\n    steps:\n'
  for i in $(seq 1 400); do printf '      - run: echo %s\n\n' "$i"; done
  printf '      - run: "[[ -n x ]]"\n'
} > "$FX/.github/workflows/big.yml"
START="$(date +%s)"
set +e
OUTPUT="$(cd "$FX" && python3 "$CHECK" --engine builtin .github/workflows/big.yml 2>&1)"
STATUS=$?
set -e
[ $(( $(date +%s) - START )) -lt 10 ] || fail "workflow parsing is too slow"
[ "$STATUS" -eq 0 ] || fail "bash-default workflow checked as sh: $OUTPUT"
printf 'defaults:\n  run:\n    shell: sh\njobs:\n  a:\n    steps:\n      - run: source ./x\n' > "$FX/.github/workflows/shdefault.yml"
set +e
OUTPUT="$(cd "$FX" && python3 "$CHECK" --engine builtin .github/workflows/shdefault.yml 2>&1)"
set -e
printf '%s' "$OUTPUT" | grep -q 'shdefault.yml:7: ' || fail "sh default not applied: $OUTPUT"

# Range mode: only lines this change added, measured from the merge base.
REPO2="$TEST_DIR/repo2"
git init -q -b main "$REPO2"
git -C "$REPO2" config user.name "Git Workflow Test"
git -C "$REPO2" config user.email "git-workflow@example.invalid"
printf '#!/bin/sh\n[[ -n "$legacy" ]] && echo old\necho base\n' > "$REPO2/legacy.sh"
git -C "$REPO2" add legacy.sh && git -C "$REPO2" commit -qm base
git -C "$REPO2" checkout -q -b feature
printf '#!/bin/sh\n[[ -n "$legacy" ]] && echo old\necho base\necho changed\n' > "$REPO2/legacy.sh"
git -C "$REPO2" add legacy.sh && git -C "$REPO2" commit -qm "touch legacy"
git -C "$REPO2" checkout -q main
printf '#!/bin/sh\nx=$(cat <<< "$1")\n' > "$REPO2/main-only.sh"
git -C "$REPO2" add main-only.sh && git -C "$REPO2" commit -qm "main moved"
set +e
OUTPUT="$(python3 "$CHECK" --engine builtin --repo "$REPO2" --range main feature 2>&1)"
STATUS=$?
set -e
[ "$STATUS" -eq 0 ] || fail "legacy line or base-only file reported: $OUTPUT"
set +e
OUTPUT="$(python3 "$CHECK" --engine builtin --repo "$REPO2" --range main feature --all-lines 2>&1)"
set -e
printf '%s' "$OUTPUT" | grep -q '^legacy.sh:2: ' || fail "--all-lines did not report the legacy line: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q 'main-only.sh' && fail "file changed only on the base was attributed to the PR"

# shellcheck output parsing with canned output (runs even where shellcheck is not installed):
# only portability codes become findings, SC1xxx becomes a warning, and line numbers drop the
# shebang the checker adds to snippets.
FAKE_SC="$TEST_DIR/fake-sc"
mkdir -p "$FAKE_SC"
cat > "$FAKE_SC/shellcheck" <<'SC'
#!/bin/sh
for f; do :; done
echo "$f:3:1: warning: In POSIX sh, [[ ]] is undefined. [SC3010]"
echo "$f:2:1: warning: foo appears unused. [SC2034]"
echo "$f:4:1: error: Couldn't parse this. [SC1073]"
exit 1
SC
chmod +x "$FAKE_SC/shellcheck"
printf 'version: 0.2\nphases:\n  build:\n    commands:\n      - echo one\n      - echo two\n      - echo three\n' > "$FX/buildspec-canned.yml"
set +e
OUTPUT="$(cd "$FX" && PATH="$FAKE_SC:$PATH" python3 "$CHECK" --engine shellcheck buildspec-canned.yml 2>"$TEST_DIR/sc.err")"
STATUS=$?
set -e
[ "$STATUS" -eq 1 ] || fail "canned shellcheck output exited $STATUS: $OUTPUT"
# Each buildspec command is its own snippet, so the canned SC3010 maps to each command's line.
printf '%s' "$OUTPUT" | grep -q 'SC2034' && fail "non-portability code SC2034 was reported: $OUTPUT"
[ "$(printf '%s\n' "$OUTPUT" | sed -n 's/^buildspec-canned.yml:\([0-9]*\): SC3010.*/\1/p' | tr '\n' ' ')" = "5 6 7 " ] \
  || fail "findings not mapped to each command's line: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q 'SC1073' && fail "parse error reported as a finding: $OUTPUT"
grep -q 'could not fully check buildspec-canned.yml:[0-9]*: SC1073' "$TEST_DIR/sc.err" || fail "parse error not warned: $(cat "$TEST_DIR/sc.err")"

# checkbashisms engine: output parsing and failure exit codes.
FAKE_CB="$TEST_DIR/fake-cb"
mkdir -p "$FAKE_CB"
printf '#!/bin/sh\nfor f; do :; done\necho "possible bashism in $f line 2 (alternative test command ([[ foo ]] should be [ foo ])):" >&2\necho "  [[ x ]]" >&2\nexit 1\n' > "$FAKE_CB/checkbashisms"
chmod +x "$FAKE_CB/checkbashisms"
set +e
OUTPUT="$(cd "$FX" && PATH="$FAKE_CB:$PATH" python3 "$CHECK" --engine checkbashisms posix.sh 2>&1)"
STATUS=$?
set -e
[ "$STATUS" -eq 1 ] || fail "checkbashisms finding exited $STATUS: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q '^posix.sh:2: checkbashisms: alternative test command' || fail "checkbashisms output not parsed: $OUTPUT"
printf '#!/bin/sh\necho "cannot open" >&2\nexit 2\n' > "$FAKE_CB/checkbashisms"
set +e
OUTPUT="$(cd "$FX" && PATH="$FAKE_CB:$PATH" python3 "$CHECK" --engine checkbashisms posix.sh 2>&1)"
STATUS=$?
set -e
[ "$STATUS" -eq 2 ] || fail "failing checkbashisms exited $STATUS instead of 2"

# Range mode ignores a renamed clean script and deleted files.
git -C "$REPO2" checkout -q feature
git -C "$REPO2" mv legacy.sh renamed-legacy.sh
printf '#!/bin/sh\necho clean\n' > "$REPO2/clean.sh"
git -C "$REPO2" add clean.sh && git -C "$REPO2" commit -qm "rename and add clean"
set +e
OUTPUT="$(python3 "$CHECK" --engine builtin --repo "$REPO2" --range main feature 2>&1)"
STATUS=$?
set -e
[ "$STATUS" -eq 0 ] || fail "rename of an unchanged legacy script was reported: $OUTPUT"


printf 'ok: sh portability check finds bashisms only where sh runs\n'
