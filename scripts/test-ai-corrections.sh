#!/usr/bin/env bash
# Behavior tests for skills/ai-corrections/scripts/append-correction.py: append-only, header once,
# safe table cells, file precedence, concurrent writers, and input validation.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
APPEND="$ROOT_DIR/skills/ai-corrections/scripts/append-correction.py"
TEST_DIR="$(mktemp -d)"
trap 'rm -rf "${TEST_DIR:?}"' EXIT

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

unset AI_CORRECTIONS_FILE
export HOME="$TEST_DIR/home"
mkdir -p "$HOME" "$TEST_DIR/project"
cd "$TEST_DIR/project"

# Default path, created with one header.
python3 "$APPEND" --who "claude-code worker" --what "Said CI was green without checking" \
  --prevention "Run gh pr checks first" --date 2026-12-01 >/dev/null
LOG="$HOME/.local/share/ceibo-ceo/ai-corrections.md"
[ -f "$LOG" ] || fail "default log not created"
grep -qF '| Date | Who | What went wrong | Prevention |' "$LOG" || fail "header missing"
grep -qF '| 2026-12-01 | claude-code worker | Said CI was green without checking | Run gh pr checks first |' "$LOG" \
  || fail "row missing: $(cat "$LOG")"

# Second append keeps the first row and does not repeat the header.
BEFORE="$(cat "$LOG")"
python3 "$APPEND" --who codex --what $'Used a | pipe\nand two lines' --prevention 'Escape \ and |' >/dev/null
case "$(cat "$LOG")" in "$BEFORE"*) ;; *) fail "existing content was modified" ;; esac
[ "$(grep -c '^| Date |' "$LOG")" = 1 ] || fail "header written twice"
grep -qF '| codex | Used a \| pipe<br>and two lines | Escape \\ and \| |' "$LOG" || fail "cell escaping wrong: $(tail -1 "$LOG")"
[ "$(grep -c '^| ' "$LOG")" = 4 ] || fail "expected header, separator, and two rows"
grep -qF "| $(date +%F) | codex |" "$LOG" || fail "date did not default to today"

# A file without a trailing newline still gets the row on its own line.
printf '# notes\n| Date | Who | What went wrong | Prevention |\n| --- | --- | --- | --- |\n| old | a | b | c |' > "$TEST_DIR/no-newline.md"
python3 "$APPEND" --file "$TEST_DIR/no-newline.md" --who a --what b --prevention c --date 2026-12-02 >/dev/null
tail -n 2 "$TEST_DIR/no-newline.md" | head -1 | grep -qxF '| old | a | b | c |' || fail "old row was joined or lost"
tail -n 1 "$TEST_DIR/no-newline.md" | grep -qxF '| 2026-12-02 | a | b | c |' || fail "new row not on its own line"

# Precedence: --file > env > project config > default.
mkdir -p .git-workflow
printf 'aiCorrections:\n  file: "%s/from-config.md"  # project log\n' "$TEST_DIR" > .git-workflow/config.yaml
git init -q .
python3 "$APPEND" --who w --what x --prevention y >/dev/null
[ -f "$TEST_DIR/from-config.md" ] || fail "config file path ignored"
AI_CORRECTIONS_FILE="$TEST_DIR/from-env.md" python3 "$APPEND" --who w --what x --prevention y >/dev/null
[ -f "$TEST_DIR/from-env.md" ] || fail "env path ignored"
AI_CORRECTIONS_FILE="$TEST_DIR/from-env.md" python3 "$APPEND" --file "$TEST_DIR/from-flag.md" --who w --what x --prevention y >/dev/null
[ -f "$TEST_DIR/from-flag.md" ] || fail "--file ignored"
[ "$(grep -c '^| 20' "$TEST_DIR/from-env.md")" = 1 ] || fail "--file did not override env"

# Config errors and unresolved paths exit 2 instead of writing somewhere else.
printf 'aiCorrections:\n  fil: typo.md\n' > .git-workflow/config.yaml
set +e
python3 "$APPEND" --who w --what x --prevention y >/dev/null 2>&1; [ $? -eq 2 ] || fail "section without file: was not an error"
printf 'other: 1\n' > .git-workflow/config.yaml
mkdir -p .claude && printf 'aiCorrections:\n  file: %s/from-legacy.md\n' "$TEST_DIR" > .claude/config.yaml
python3 "$APPEND" --who w --what x --prevention y >/dev/null 2>&1; [ $? -eq 0 ] || fail "legacy config not read"
AI_CORRECTIONS_FILE='$UNSET_VAR_FOR_TEST/log.md' python3 "$APPEND" --who w --what x --prevention y >/dev/null 2>&1
[ $? -eq 2 ] || fail "undefined variable in path was not an error"
set -e
[ -f "$TEST_DIR/from-legacy.md" ] || fail "legacy config path ignored"
[ ! -e "\$UNSET_VAR_FOR_TEST" ] || fail "created a literal \$UNSET directory"

# The canonical config wins over the legacy one; `file:` under another section is ignored.
printf 'other:\n  file: %s/wrong-section.md\naiCorrections:\n  file: %s/canonical.md\n' "$TEST_DIR" "$TEST_DIR" > .git-workflow/config.yaml
python3 "$APPEND" --who w --what x --prevention y >/dev/null || fail "canonical config failed"
[ -f "$TEST_DIR/canonical.md" ] || fail "canonical config did not win over legacy"
[ ! -e "$TEST_DIR/wrong-section.md" ] || fail "file: from another section was used"

# Carriage returns never split a row.
python3 "$APPEND" --file "$TEST_DIR/cr.md" --who w --what $'line1\r\nline2\rline3' --prevention y >/dev/null
[ "$(grep -c '^| 20' "$TEST_DIR/cr.md")" = 1 ] || fail "carriage return split the row"
grep -q $'\r' "$TEST_DIR/cr.md" && fail "carriage return written to the log"

# Concurrent writers: every row lands, header once.
CONCURRENT="$TEST_DIR/concurrent.md"
for i in $(seq 1 20); do
  python3 "$APPEND" --file "$CONCURRENT" --who "worker-$i" --what "w$i" --prevention "p$i" >/dev/null &
done
wait
[ "$(grep -c '^| 20.* | worker-' "$CONCURRENT")" = 20 ] || fail "concurrent rows lost: $(grep -c worker- "$CONCURRENT")"
[ "$(grep -c '^| Date |' "$CONCURRENT")" = 1 ] || fail "concurrent writers duplicated the header"

# Validation: empty fields and bad dates exit 2 without touching the file.
SIZE="$(wc -c < "$LOG")"
for args in "--who '' --what x --prevention y" "--who a --what '  ' --prevention y" "--who a --what x --prevention y --date 12/01/2026"; do
  set +e
  eval python3 "\"$APPEND\"" $args >/dev/null 2>&1
  STATUS=$?
  set -e
  [ "$STATUS" -eq 2 ] || fail "invalid input ($args) exited $STATUS"
done
[ "$(wc -c < "$LOG")" = "$SIZE" ] || fail "invalid input changed the log"
set +e
python3 "$APPEND" --file /proc/no-such-dir/log.md --who a --what b --prevention c >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 2 ] || fail "unwritable file exited $STATUS"

printf 'ok: ai-corrections appends rows safely and never rewrites the log\n'
