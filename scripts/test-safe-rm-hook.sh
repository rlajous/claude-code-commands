#!/usr/bin/env bash
# Behavior tests for hooks/safe-rm.py: blocks rm with unguarded variables, allows literal paths
# and "${VAR:?}", and never blocks on text that only looks like an rm command.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
HOOK="$ROOT_DIR/hooks/safe-rm.py"
TEST_DIR="$(mktemp -d)"
trap 'rm -rf "${TEST_DIR:?}"' EXIT

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

payload() {
  COMMAND_VALUE="$1" CWD_VALUE="${2:-$TEST_DIR}" python3 -c '
import json, os
print(json.dumps({"cwd": os.environ["CWD_VALUE"], "tool_name": "Bash",
                  "tool_input": {"command": os.environ["COMMAND_VALUE"]}}))'
}

# run_hook <command> [cwd]: sets STATUS and STDERR.
run_hook() {
  set +e
  STDERR="$(payload "$1" "${2:-$TEST_DIR}" | python3 "$HOOK" 2>&1 >/dev/null)"
  STATUS=$?
  set -e
}

expect_block() {
  run_hook "$1"
  [ "$STATUS" -eq 2 ] || fail "expected block (exit 2), got $STATUS for: $1"
  printf '%s' "$STDERR" | grep -qF ':?}' || fail "block message lacks a \${VAR:?} suggestion for: $1"
}

expect_allow() {
  run_hook "$1"
  [ "$STATUS" -eq 0 ] || fail "expected allow (exit 0), got $STATUS for: $1 ($STDERR)"
}

# Positive cases: unguarded variables in rm paths.
expect_block 'rm -rf $D/*'
expect_block 'rm $X'
expect_block 'rm -rf "$D"/build'
expect_block 'rm -rf "${D}/build"'
expect_block 'rm -f ${FILE:-}'
expect_block 'cd /tmp && rm -rf $WORK'
expect_block 'mkdir -p out; rm -r out/$NAME'
expect_block 'sudo rm -rf $PREFIX/lib'
expect_block 'env FOO=1 rm $TARGET'
expect_block 'LC_ALL=C rm -- $X'
expect_block '/bin/rm -rf $D'
expect_block 'true || rm -rf $D'
expect_block 'ls | xargs echo; rm $1'
expect_block $'echo start\nrm -rf $BUILD_DIR'
expect_block 'for d in a b; do rm -rf $d/*; done'
expect_block 'if [ -n "$X" ]; then rm -rf $X; fi'
expect_block 'f() { rm -rf $1; }'
expect_block '! rm $X'
expect_block 'nice -n 10 rm -rf $X'
expect_block 'sudo -u root rm $X'
expect_block 'env -u V rm $X'
expect_block 'timeout 5 rm -rf $X'
expect_block 'find . -name x | xargs -0 rm -rf $PREFIX'
expect_block 'D=; rm -rf ${D?}/*'
expect_block 'bash -c "rm -rf $D/*"'
expect_block "sh -c 'rm -rf \$D'"
expect_block 'eval "rm -rf $D"'
expect_block $'bash <<EOF\nrm -rf $D/*\nEOF'
expect_block $'sh <<\'EOF\'\nrm -rf $D/*\nEOF'
expect_block 'echo $(rm -rf $DIR/*)'
expect_block 'x=$(rm -rf $D/*)'
expect_block 'echo "$(rm -rf $D)"'
expect_block 'echo `rm -rf $D/*`'
expect_block 'find . -name "*.tmp" -exec rm -rf $D {} \;'

# The message shows the guarded form.
run_hook 'rm -rf $D/*'
printf '%s' "$STDERR" | grep -qF '"${D:?}"/*' || fail "suggestion for \$D/* is not \"\${D:?}\"/*: $STDERR"

# Negative cases: literal paths, guarded variables, and look-alikes.
expect_allow 'rm -rf build/'
expect_allow 'rm -f /tmp/report.txt ./a b'
expect_allow 'rm -rf "${D:?}"/*'
expect_allow 'rm -rf "${D:?missing}/build"'
expect_allow 'rm -rf ${D:?}'
expect_allow 'rm -rf "${TEST_DIR:?}"'
expect_allow "rm -f '\$NOT_EXPANDED'"
expect_allow 'rm -f \$LITERAL'
expect_allow 'rm -f /tmp/lock.$$'
expect_allow 'git rm --cached $FILE'
expect_allow 'echo rm $X'
expect_allow 'printf "%s" "rm -rf $D"'
expect_allow 'npm run format'
expect_allow 'rm -rf node_modules # cleanup $X'
expect_allow 'grep -r "rm \$X" docs/'
expect_allow $'cat > script.sh <<\'EOF\'\nrm -rf $D/*\nEOF\nchmod +x script.sh'
expect_allow $'cat <<-EOF > x\n\trm $X\n\tEOF'
expect_allow 'rm -rf "$(mktemp -d)"'
expect_allow 'firmware --check $X'
expect_allow $'git commit -m "$(cat <<\'EOF\'\nfix: avoid "cd x && rm -rf $D" in docs\nEOF\n)"'
expect_allow $'gh pr create --body "$(cat <<\'EOF\'\nRun "rm -rf $D/*" only with a guard (see #38)\nEOF\n)"'
expect_allow 'rm -rf "${TMPDIR:-/tmp}/build"'
expect_allow 'rm -f "${CACHE_DIR:=/var/cache/app}/x"'
expect_allow 'rm -f x 2>"$LOG"'
expect_allow 'rm x > $OUT'
expect_allow 'rm -f x 2>&1 >$OUT'
expect_allow 'ssh host ls'

# Obfuscated rm forms.
expect_block '\rm $X'
expect_block '"rm" -rf $X'
expect_block 'command rm $X'
expect_block $'rm -rf \\\n  $D/*'
expect_block 'ls | xargs -I{} rm $D/{}'

# Malformed shell never crashes the lexer: the guard answers 0 or 2, never a traceback.
for broken in 'rm $X "unterminated' "rm \$X 'unterminated" 'rm $X $(unterminated' 'rm ${X' 'rm $X `unterminated' $'cat <<EOF\nrm $X'; do
  run_hook "$broken"
  case "$STATUS" in 0|2) ;; *) fail "malformed shell exited $STATUS: $broken" ;; esac
  printf '%s' "$STDERR" | grep -q Traceback && fail "traceback for: $broken"
done

# A guarded rm a few levels deep is still allowed (the depth cap only blocks real nesting).
expect_allow 'bash -c "bash -c \"eval rm -rf \\\"\${D:?}\\\"/x\""'

# Code nested deeper than the guard scans is blocked, not skipped.
DEEP='rm -rf $D'
for _ in 1 2 3 4 5 6 7; do DEEP="eval $(printf '%q' "$DEEP")"; done
run_hook "$DEEP"
[ "$STATUS" -eq 2 ] || fail "deeply nested rm was allowed ($STATUS): $DEEP"
expect_allow 'echo $(date) && rm -rf build'

# A local settings file without `safe-rm: false` keeps the guard on.
mkdir -p "$TEST_DIR/other/.git-workflow" "$TEST_DIR/legacy/.claude"
printf 'review-on-commit: true\nsafe-rm: true\n' > "$TEST_DIR/other/.git-workflow/git-workflow.local.md"
run_hook 'rm -rf $D/*' "$TEST_DIR/other"
[ "$STATUS" -eq 2 ] || fail "settings file without safe-rm: false disabled the guard"
printf 'safe-rm: false\n' > "$TEST_DIR/legacy/.claude/git-workflow.local.md"
run_hook 'rm -rf $D/*' "$TEST_DIR/legacy"
[ "$STATUS" -eq 0 ] || fail "legacy opt-out was ignored"

# Payload shapes: wrong types are non-blocking errors (1); no command is allowed (0).
for bad in '[]' '{"tool_input": "rm $X"}' '{"tool_input": {"command": ["rm", "$X"]}}'; do
  set +e
  printf '%s' "$bad" | python3 "$HOOK" >/dev/null 2>&1
  STATUS=$?
  set -e
  [ "$STATUS" -eq 1 ] || fail "payload $bad exited $STATUS instead of 1"
done
set +e
printf '%s' '{"tool_name": "Bash"}' | python3 "$HOOK" >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 0 ] || fail "payload without a command exited $STATUS"

# An internal analysis error fails closed (exit 2), so a crash never allows an rm.
set +e
payload 'rm -rf $D' | HOOK_PATH="$HOOK" python3 -c '
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("safe_rm", os.environ["HOOK_PATH"])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
def broken(*_args, **_kwargs):
    raise RuntimeError("simulated")
module.find_violations = broken
sys.exit(module.main())' >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 2 ] || fail "internal error exited $STATUS instead of failing closed"

# Opt-out: project file and environment variable.
mkdir -p "$TEST_DIR/opted/.git-workflow"
printf 'safe-rm: false\n' > "$TEST_DIR/opted/.git-workflow/git-workflow.local.md"
run_hook 'rm -rf $D/*' "$TEST_DIR/opted"
[ "$STATUS" -eq 0 ] || fail "project opt-out was ignored"
mkdir -p "$TEST_DIR/opted/sub/dir"
run_hook 'rm -rf $D/*' "$TEST_DIR/opted/sub/dir"
[ "$STATUS" -eq 0 ] || fail "project opt-out was ignored from a subdirectory"
set +e
payload 'rm -rf $D/*' | GIT_WORKFLOW_SAFE_RM=off python3 "$HOOK" >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 0 ] || fail "GIT_WORKFLOW_SAFE_RM=off was ignored"

# Malformed input is a non-blocking error, not a silent pass or a block.
set +e
printf '{not-json' | python3 "$HOOK" >/dev/null 2>&1
STATUS=$?
set -e
[ "$STATUS" -eq 1 ] || fail "malformed input exited $STATUS instead of 1"

printf 'ok: safe-rm hook blocks unguarded rm variables and allows guarded or literal paths\n'
