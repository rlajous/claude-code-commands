#!/usr/bin/env bash
# Behavior tests for the migration number collision check (base branch, open PRs, staged mode).

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
CHECK="$ROOT_DIR/scripts/check-migration-numbers.sh"
TEST_DIR="$(mktemp -d)"
trap 'rm -rf "${TEST_DIR:?}"' EXIT

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

REPO="$TEST_DIR/repo"
FAKE_BIN="$TEST_DIR/bin"
mkdir -p "$REPO/db/migrations" "$FAKE_BIN"

# Fake gh: prints $GH_FIXTURE, or fails when GH_FAIL=1.
cat > "$FAKE_BIN/gh" <<'GH'
#!/usr/bin/env bash
[ "${GH_FAIL:-0}" = 1 ] && { echo "HTTP 502" >&2; exit 1; }
printf '%s' "${GH_FIXTURE:-[]}"
GH
chmod +x "$FAKE_BIN/gh"
export PATH="$FAKE_BIN:$PATH"

git -C "$REPO" init -q -b main
git -C "$REPO" config user.name "Git Workflow Test"
git -C "$REPO" config user.email "git-workflow@example.invalid"
touch "$REPO/db/migrations/0001_init.sql" "$REPO/db/migrations/0002_users.sql" "$REPO/README.md"
git -C "$REPO" add -A
git -C "$REPO" commit -qm base
git -C "$REPO" checkout -q -b feature

# run_check [args...]: sets STATUS and OUTPUT (stdout + stderr).
run_check() {
  set +e
  OUTPUT="$(cd "$REPO" && bash "$CHECK" --base main "$@" 2>&1)"
  STATUS=$?
  set -e
}

# No configuration: no-op.
touch "$REPO/db/migrations/0002_dup.sql"
git -C "$REPO" add -A && git -C "$REPO" commit -qm dup
run_check
[ "$STATUS" -eq 0 ] || fail "unconfigured check exited $STATUS"
printf '%s' "$OUTPUT" | grep -q "nothing to check" || fail "unconfigured check did not say so"

mkdir -p "$REPO/.git-workflow"
cat > "$REPO/.git-workflow/config.yaml" <<'YAML'
migrations:
  glob: "db/migrations/*.sql"   # numbered SQL files
  numberPattern: "^(\\d+)_"
YAML

# Collision with the base branch, with a zero-padded suggestion.
run_check --no-prs
[ "$STATUS" -eq 1 ] || fail "base collision exited $STATUS: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "COLLISION: db/migrations/0002_dup.sql" || fail "base collision not reported: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "main: db/migrations/0002_users.sql" || fail "colliding base file not named: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "next free number: 0003" || fail "wrong suggestion: $OUTPUT"

# Free number with no open PRs.
git -C "$REPO" mv db/migrations/0002_dup.sql db/migrations/0003_orders.sql
git -C "$REPO" commit -qm renumber
GH_FIXTURE='[]' run_check
[ "$STATUS" -eq 0 ] || fail "free number exited $STATUS: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "ok: db/migrations/0003_orders.sql" || fail "free number not confirmed: $OUTPUT"

# Collision with another open PR; this branch's own PR is ignored.
export GH_FIXTURE='[
 {"number": 41, "headRefName": "feature", "files": [{"path": "db/migrations/0003_orders.sql"}]},
 {"number": 42, "headRefName": "other", "files": [{"path": "db/migrations/0003_payments.sql"}, {"path": "src/app.ts"}]},
 {"number": 43, "headRefName": "third", "files": [{"path": "db/migrations/0004_audit.sql"}]}
]'
run_check
[ "$STATUS" -eq 1 ] || fail "PR collision exited $STATUS: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "PR #42 (other): db/migrations/0003_payments.sql" || fail "colliding PR not named: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "PR #41" && fail "own PR reported as a collision: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "next free number: 0005" || fail "suggestion ignores other PRs: $OUTPUT"

# gh failure degrades to a base-only check with a warning.
GH_FAIL=1 run_check
[ "$STATUS" -eq 0 ] || fail "gh failure changed the result: $STATUS $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "warning: gh pr list failed" || fail "gh failure not warned: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "open PRs were NOT checked" || fail "base-only verdict not stated: $OUTPUT"
GH_FAIL=1 run_check --require-prs
[ "$STATUS" -eq 2 ] || fail "--require-prs did not fail without gh: $STATUS"
unset GH_FIXTURE

# Staged mode checks only staged additions; list-style glob from config.
cat > "$REPO/.git-workflow/config.yaml" <<'YAML'
migrations:
  glob:
    - "db/migrations/*.sql"
    - "prisma/migrations/*/migration.sql"
  numberPattern: '^(\d+)_'
YAML
touch "$REPO/db/migrations/0001_again.sql"
git -C "$REPO" add db/migrations/0001_again.sql
run_check --staged --no-prs
[ "$STATUS" -eq 1 ] || fail "staged collision exited $STATUS: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "COLLISION: db/migrations/0001_again.sql" || fail "staged collision not reported: $OUTPUT"
git -C "$REPO" reset -q db/migrations/0001_again.sql
rm -f "$REPO/db/migrations/0001_again.sql"

# A canonical config without the section falls through to the legacy file.
mv "$REPO/.git-workflow/config.yaml" "$TEST_DIR/config.saved"
printf 'other: true\n' > "$REPO/.git-workflow/config.yaml"
mkdir -p "$REPO/.claude" && cp "$TEST_DIR/config.saved" "$REPO/.claude/config.yaml"
GH_FIXTURE='[]' run_check
printf '%s' "$OUTPUT" | grep -q "ok: db/migrations/0003_orders.sql" || fail "legacy config not used: $OUTPUT"
rm "$REPO/.claude/config.yaml"
mv "$TEST_DIR/config.saved" "$REPO/.git-workflow/config.yaml"

# gh missing or returning garbage: base-only check, clearly stated, no crash.
NO_GH_BIN="$TEST_DIR/no-gh-bin"
mkdir -p "$NO_GH_BIN"
for tool in python3 git; do ln -sf "$(command -v "$tool")" "$NO_GH_BIN/$tool"; done
set +e
OUTPUT="$(cd "$REPO" && PATH="$NO_GH_BIN:/usr/bin:/bin" bash "$CHECK" --base main 2>&1)"
STATUS=$?
set -e
if command -v gh >/dev/null 2>&1 && PATH="$NO_GH_BIN:/usr/bin:/bin" command -v gh >/dev/null 2>&1; then
  printf 'note: gh is installed in /usr/bin; skipping the gh-missing case\n'
else
  [ "$STATUS" -eq 0 ] || fail "missing gh changed the result: $STATUS $OUTPUT"
  printf '%s' "$OUTPUT" | grep -q "gh is not installed" || fail "missing gh not warned: $OUTPUT"
fi
GH_FIXTURE='garbage' run_check
[ "$STATUS" -eq 0 ] || fail "invalid gh JSON changed the result: $STATUS $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "invalid JSON" || fail "invalid gh JSON not warned: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "open PRs were NOT checked" || fail "invalid gh JSON verdict not stated"

# Base auto-detection: no --base uses main; a repo without main/master exits 2.
set +e
OUTPUT="$(cd "$REPO" && GH_FIXTURE='[]' bash "$CHECK" 2>&1)"
STATUS=$?
set -e
[ "$STATUS" -eq 0 ] || fail "auto-detected base failed: $STATUS $OUTPUT"
LONE="$TEST_DIR/lone"
git init -q -b trunk "$LONE"
git -C "$LONE" config user.name t && git -C "$LONE" config user.email t@example.invalid
mkdir -p "$LONE/.git-workflow" && cp "$REPO/.git-workflow/config.yaml" "$LONE/.git-workflow/"
git -C "$LONE" commit -q --allow-empty -m init
set +e
(cd "$LONE" && bash "$CHECK" --no-prs >/dev/null 2>&1)
STATUS=$?
set -e
[ "$STATUS" -eq 2 ] || fail "missing base branch exited $STATUS"

# Same number twice on this branch, padding equality, and distinct suggestions.
git -C "$REPO" checkout -q -b dupes main
touch "$REPO/db/migrations/0010_a.sql" "$REPO/db/migrations/0010_b.sql" "$REPO/db/migrations/2_padded.sql"
git -C "$REPO" add db/migrations && git -C "$REPO" commit -qm dupes
run_check --no-prs
[ "$STATUS" -eq 1 ] || fail "duplicates on one branch passed: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "this branch: db/migrations/0010_b.sql" || fail "same-branch duplicate not named: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "COLLISION: db/migrations/2_padded.sql" || fail "2 and 0002 not treated as equal: $OUTPUT"
SUGGESTIONS="$(printf '%s\n' "$OUTPUT" | sed -n 's/.*next free number: //p' | sort | uniq -d)"
[ -z "$SUGGESTIONS" ] || fail "the same next free number was suggested twice: $SUGGESTIONS"
printf '%s' "$OUTPUT" | grep -q "next free number: 0011" || fail "suggestion does not keep the padding: $OUTPUT"
git -C "$REPO" checkout -q feature

# Stacked PR carrying this branch's own migration file is not a collision; detached HEAD still
# excludes this branch's PR by head SHA.
HEAD_SHA="$(git -C "$REPO" rev-parse HEAD)"
export GH_FIXTURE="[{\"number\": 50, \"headRefName\": \"stacked\", \"headRefOid\": \"abc\", \"files\": [{\"path\": \"db/migrations/0003_orders.sql\"}]},
 {\"number\": 51, \"headRefName\": \"feature\", \"headRefOid\": \"$HEAD_SHA\", \"files\": [{\"path\": \"db/migrations/0003_dupe.sql\"}]}]"
git -C "$REPO" checkout -q --detach
run_check
[ "$STATUS" -eq 0 ] || fail "stacked PR or own PR (detached) reported: $OUTPUT"
git -C "$REPO" checkout -q feature
unset GH_FIXTURE

# Per-directory counters, Prisma-style numbered directories, and patterns without digits.
cat > "$REPO/.git-workflow/config.yaml" <<'YAML'
migrations:
  glob: ["apps/*/migrations/*.py", "prisma/migrations/*/migration.sql"]
  numberPattern: '^(\d+)_'
YAML
mkdir -p "$REPO/apps/users/migrations" "$REPO/apps/orders/migrations" "$REPO/prisma/migrations/20240101000000_init"
touch "$REPO/apps/users/migrations/0001_initial.py" "$REPO/prisma/migrations/20240101000000_init/migration.sql"
git -C "$REPO" checkout -q main
git -C "$REPO" add -A && git -C "$REPO" commit -qm "apps"
git -C "$REPO" checkout -q -b apps-feature
touch "$REPO/apps/orders/migrations/0001_initial.py"
mkdir -p "$REPO/prisma/migrations/20240101000000_dupe"
touch "$REPO/prisma/migrations/20240101000000_dupe/migration.sql"
git -C "$REPO" add -A && git -C "$REPO" commit -qm "more"
run_check --no-prs
[ "$STATUS" -eq 1 ] || fail "prisma directory collision not found: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "ok: apps/orders/migrations/0001_initial.py" || fail "per-app counters collided: $OUTPUT"
printf '%s' "$OUTPUT" | grep -q "COLLISION: prisma/migrations/20240101000000_dupe/migration.sql" || fail "prisma collision missing: $OUTPUT"
run_check --no-prs --pattern '^(v[a-z]+)_'
[ "$STATUS" -eq 2 ] || fail "pattern matching no new migration was not exit 2: $STATUS $OUTPUT"
run_check --no-prs --pattern '^\d+_'
[ "$STATUS" -eq 1 ] || fail "pattern without a group did not work: $STATUS $OUTPUT"

# Errors: invalid regex and missing base exit 2.
run_check --pattern '([' --no-prs
[ "$STATUS" -eq 2 ] || fail "invalid pattern exited $STATUS"
set +e
(cd "$REPO" && bash "$CHECK" --base no-such-branch --no-prs >/dev/null 2>&1)
STATUS=$?
set -e
[ "$STATUS" -eq 2 ] || fail "missing base exited $STATUS"

printf 'ok: migration number check covers base, open PRs, staged files, and failures\n'
