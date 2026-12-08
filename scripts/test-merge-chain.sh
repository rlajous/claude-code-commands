#!/usr/bin/env bash
# Behavior tests for scripts/merge-chain.sh against a local bare remote and a fake gh that
# squash-merges with real Git objects.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
SCRIPT="$ROOT_DIR/scripts/merge-chain.sh"
TEST_DIR="$(mktemp -d)"
trap 'rm -rf "${TEST_DIR:?}"' EXIT

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

ORIGIN="$TEST_DIR/origin.git"
WORK="$TEST_DIR/work"
STATE="$TEST_DIR/state"
FAKE_BIN="$TEST_DIR/bin"
mkdir -p "$STATE" "$FAKE_BIN"
export GIT_AUTHOR_NAME="Git Workflow Test" GIT_AUTHOR_EMAIL="git-workflow@example.invalid"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"

git init -q --bare -b main "$ORIGIN"
git clone -q "$ORIGIN" "$WORK" 2>/dev/null
cd "$WORK"
git checkout -q -b main
printf 'base\n' > app.txt && git add app.txt && git commit -qm base && git push -q origin main
# Stack: a (from main) -> b (from a) -> c (from b), each touching its own file.
git checkout -q -b a && printf 'a\n' > a.txt && git add a.txt && git commit -qm "a" && git push -q origin a
git checkout -q -b b && printf 'b\n' > b.txt && git add b.txt && git commit -qm "b" && git push -q origin b
git checkout -q -b c && printf 'c\n' > c.txt && git add c.txt && git commit -qm "c" && git push -q origin c
git checkout -q main

# PR state files: <n>.branch, <n>.base, <n>.state. Fake mergeability: $STATE/<n>.merge (default CLEAN).
for spec in "1 a main" "2 b a" "3 c b"; do
  set -- $spec
  printf '%s' "$2" > "$STATE/$1.branch"; printf '%s' "$3" > "$STATE/$1.base"; printf 'OPEN' > "$STATE/$1.state"
done

cat > "$FAKE_BIN/gh" <<'GH'
#!/usr/bin/env bash
set -euo pipefail
S="$MERGE_CHAIN_STATE"; O="$MERGE_CHAIN_ORIGIN"
printf '%s\n' "$*" >> "$S/calls.log"
[ "$1" = pr ] || exit 1
sub="$2"; n="$3"; shift 3
branch="$(cat "$S/$n.branch")"
case "$sub" in
  view)
    if [ "${MERGE_CHAIN_FAIL_VIEW_AFTER:-}" != "" ] && [ "$(cat "$S/$MERGE_CHAIN_FAIL_VIEW_AFTER.state")" = MERGED ] && [ "$n" != "$MERGE_CHAIN_FAIL_VIEW_AFTER" ]; then
      echo "API rate limit exceeded" >&2; exit 1
    fi
    head="$(git --git-dir="$O" rev-parse "refs/heads/$branch")"
    merge="$(cat "$S/$n.merge" 2>/dev/null || printf CLEAN)"
    mergeable=MERGEABLE; [ "$merge" = DIRTY ] && mergeable=CONFLICTING
    printf '{"state":"%s","headRefName":"%s","headRefOid":"%s","baseRefName":"%s","mergeable":"%s","mergeStateStatus":"%s"}\n' \
      "$(cat "$S/$n.state")" "$branch" "$head" "$(cat "$S/$n.base")" "$mergeable" "$merge" ;;
  edit)
    [ "${MERGE_CHAIN_FAIL_EDIT:-0}" = 1 ] && { echo "HTTP 502" >&2; exit 1; }
    [ "$1" = --base ] && printf '%s' "$2" > "$S/$n.base" ;;
  merge)
    [ "${MERGE_CHAIN_FAIL_MERGE:-0}" = 1 ] && { echo "GraphQL: Required status check is expected" >&2; exit 1; }
    [ "$1" = --squash ] && [ "$2" = --match-head-commit ] || { echo "unexpected merge args" >&2; exit 1; }
    head="$(git --git-dir="$O" rev-parse "refs/heads/$branch")"
    [ "$3" = "$head" ] || { echo "head mismatch" >&2; exit 1; }
    [ "$(cat "$S/$n.base")" = main ] || { echo "base is not main" >&2; exit 1; }
    main="$(git --git-dir="$O" rev-parse refs/heads/main)"
    git --git-dir="$O" merge-base --is-ancestor "$main" "$head" || { echo "not based on main" >&2; exit 1; }
    squash="$(git --git-dir="$O" commit-tree "$head^{tree}" -p "$main" -m "squash #$n")"
    git --git-dir="$O" update-ref refs/heads/main "$squash"
    if [ "${MERGE_CHAIN_MAIN_EDIT:-0}" = 1 ]; then
      # Simulate another PR landing on main right after this merge, editing app.txt.
      index_file="$S/main-edit.index"
      GIT_INDEX_FILE="$index_file" git --git-dir="$O" read-tree refs/heads/main
      blob="$(printf 'from main\n' | git --git-dir="$O" hash-object -w --stdin)"
      GIT_INDEX_FILE="$index_file" git --git-dir="$O" update-index --cacheinfo "100644,$blob,app.txt"
      tree="$(GIT_INDEX_FILE="$index_file" git --git-dir="$O" write-tree)"
      edit="$(git --git-dir="$O" commit-tree "$tree" -p refs/heads/main -m "main edit")"
      git --git-dir="$O" update-ref refs/heads/main "$edit"
      rm -f "${index_file:?}"
    fi
    if [ -n "${MERGE_CHAIN_MOVE_ON_MERGE:-}" ]; then
      # Simulate the author pushing to the next PR while the chain runs.
      moved="$(git --git-dir="$O" rev-parse "refs/heads/$MERGE_CHAIN_MOVE_ON_MERGE")"
      extra="$(git --git-dir="$O" commit-tree "$moved^{tree}" -p "$moved" -m "late push")"
      git --git-dir="$O" update-ref "refs/heads/$MERGE_CHAIN_MOVE_ON_MERGE" "$extra"
    fi
    printf 'MERGED' > "$S/$n.state" ;;
esac
GH
chmod +x "$FAKE_BIN/gh"
export PATH="$FAKE_BIN:$PATH" MERGE_CHAIN_STATE="$STATE" MERGE_CHAIN_ORIGIN="$ORIGIN"

# No mode: refuses, merges nothing.
if bash "$SCRIPT" 1 2 3 >/dev/null 2>&1; then fail "ran without --merge or --dry-run"; fi
grep -q '^pr merge' "$STATE/calls.log" 2>/dev/null && fail "merged without --merge"

# Dry run: prints the plan, changes nothing.
DRY="$(bash "$SCRIPT" --dry-run 1 2 3)"
printf '%s' "$DRY" | grep -q '\[dry-run\] gh pr merge 1 --squash --match-head-commit' || fail "dry run lacks merge plan: $DRY"
printf '%s' "$DRY" | grep -q '\[dry-run\] git rebase --onto origin/main' || fail "dry run lacks rebase plan"
grep -qE '^pr (merge|edit)' "$STATE/calls.log" && fail "dry run mutated PRs"
[ "$(git --git-dir="$ORIGIN" rev-list --count main)" = 1 ] || fail "dry run changed main"

# Invalid inputs.
if bash "$SCRIPT" --merge abc >/dev/null 2>&1; then fail "accepted a non-numeric PR"; fi
if bash "$SCRIPT" --dry-run 2 3 >/dev/null 2>&1; then fail "accepted a chain whose first PR does not target main"; fi

# A PR that is not stacked on the previous one is rejected before any change.
git -C "$WORK" checkout -q -b d main && printf 'd\n' > "$WORK/d.txt" && git -C "$WORK" add d.txt \
  && git -C "$WORK" commit -qm d && git -C "$WORK" push -q origin d && git -C "$WORK" checkout -q main
printf 'd' > "$STATE/4.branch"; printf 'a' > "$STATE/4.base"; printf 'OPEN' > "$STATE/4.state"
if bash "$SCRIPT" --merge --interval 0 --timeout 0 1 4 > "$TEST_DIR/unstacked.log" 2>&1; then fail "accepted an unstacked chain"; fi
grep -q 'is not stacked' "$TEST_DIR/unstacked.log" || fail "unstacked chain not explained: $(cat "$TEST_DIR/unstacked.log")"
[ "$(cat "$STATE/1.state")" = OPEN ] || fail "unstacked chain merged PR #1"

# Merge failures (branch protection, GitHub errors) stop with resume commands, not a raw error.
if MERGE_CHAIN_FAIL_MERGE=1 bash "$SCRIPT" --merge --interval 0 --timeout 0 1 2 3 > "$TEST_DIR/merge-fail.log" 2>&1; then
  fail "failed merge did not stop the chain"
fi
grep -q 'merging #1 failed' "$TEST_DIR/merge-fail.log" || fail "merge failure not reported: $(cat "$TEST_DIR/merge-fail.log")"
grep -q 'git rebase --onto origin/main' "$TEST_DIR/merge-fail.log" || fail "merge failure printed no resume commands"
[ "$(cat "$STATE/1.state")" = OPEN ] || fail "PR #1 marked merged after a failed merge"

# An unexpected gh failure mid-chain still prints resume commands (EXIT trap).
# Reset: PR 1 open again is not possible after a merge, so use a dry state copy.
cp -R "$STATE" "$TEST_DIR/state-backup"
git --git-dir="$ORIGIN" for-each-ref --format='%(objectname) %(refname)' refs/heads > "$TEST_DIR/refs-before"
if MERGE_CHAIN_FAIL_VIEW_AFTER=1 bash "$SCRIPT" --merge --interval 0 --timeout 0 1 2 3 > "$TEST_DIR/outage.log" 2>&1; then
  fail "gh outage did not stop the chain"
fi
grep -q 'unexpected error' "$TEST_DIR/outage.log" || fail "outage not reported: $(cat "$TEST_DIR/outage.log")"
grep -q 'git rebase --onto origin/main' "$TEST_DIR/outage.log" || fail "outage printed no resume commands: $(cat "$TEST_DIR/outage.log")"
# Restore the remote and PR state for the next scenarios.
while read -r sha ref; do git --git-dir="$ORIGIN" update-ref "$ref" "$sha"; done < "$TEST_DIR/refs-before"
rm -rf "${STATE:?}" && mv "$TEST_DIR/state-backup" "$STATE"

# Run from a checkout of a stack branch that has an unpushed local commit: the script must not
# touch local branches (they are shared with the temporary worktree).
git -C "$WORK" checkout -q b
printf 'local\n' > "$WORK/local.txt" && git -C "$WORK" add local.txt && git -C "$WORK" commit -qm "local only"
LOCAL_B="$(git -C "$WORK" rev-parse b)"

# A conflict on the last PR stops before merging it and prints how to finish.
printf 'DIRTY' > "$STATE/3.merge"
if (cd "$WORK" && bash "$SCRIPT" --merge --interval 0 --timeout 0 1 2 3) > "$TEST_DIR/dirty.log" 2>&1; then fail "conflicting PR did not stop the chain"; fi
[ "$(git -C "$WORK" rev-parse b)" = "$LOCAL_B" ] || fail "local branch b was reset by the script"
[ "$(git -C "$WORK" branch --show-current)" = b ] || fail "caller checkout switched branches"
git -C "$WORK" checkout -q main
grep -q 'has conflicts' "$TEST_DIR/dirty.log" || fail "conflict not reported: $(cat "$TEST_DIR/dirty.log")"
for n in 1 2; do
  [ "$(cat "$STATE/$n.state")" = MERGED ] || fail "PR #$n was not merged before the conflict: $(cat "$TEST_DIR/dirty.log")"
  [ "$(cat "$STATE/$n.base")" = main ] || fail "PR #$n base not changed to main"
done
[ "$(cat "$STATE/3.state")" = OPEN ] || fail "conflicting PR was merged"
[ "$(cat "$STATE/3.base")" = main ] || fail "PR #3 was not retargeted before the wait"
rm -f "${STATE:?}/3.merge"

# Resume from #3: already rebased onto main, so it merges directly.
bash "$SCRIPT" --merge --interval 0 --timeout 0 3 > "$TEST_DIR/merge.log" 2>&1 || fail "resume failed: $(cat "$TEST_DIR/merge.log")"
[ "$(cat "$STATE/3.state")" = MERGED ] || fail "PR #3 not merged on resume"
git -C "$WORK" fetch -q origin
[ "$(git -C "$WORK" rev-list --count origin/main)" = 4 ] || fail "main should have base + 3 squash commits"
for f in a.txt b.txt c.txt; do
  git -C "$WORK" cat-file -e "origin/main:$f" || fail "$f missing on main"
done
git -C "$WORK" cat-file -e "origin/main:d.txt" 2>/dev/null && fail "unrelated PR content reached main"
# Each rebased branch carries only its own commit on top of the previous squash.
[ "$(git -C "$WORK" rev-list --count origin/main~2..origin/b)" = 1 ] || fail "b was not rebased onto main"
[ "$(git -C "$WORK" rev-list --count origin/main~1..origin/c)" = 1 ] || fail "c was not rebased onto main"
grep -q -- '--match-head-commit' "$STATE/calls.log" || fail "merge did not pin the head commit"
[ "$(git -C "$WORK" worktree list | wc -l | tr -d ' ')" = 1 ] || fail "temporary worktree left behind"

# ---- More failure paths, each on a fresh stack based on the current main ----
git -C "$WORK" fetch -q origin && git -C "$WORK" checkout -q -B main origin/main
# new_pr <number> <branch> <base branch in git> <base for the PR> <file> [content]
new_pr() {
  git -C "$WORK" checkout -q -b "$2" "$3"
  printf '%s\n' "${6:-$2}" > "$WORK/$5" && git -C "$WORK" add "$5" && git -C "$WORK" commit -qm "$2"
  git -C "$WORK" push -q origin "$2"
  printf '%s' "$2" > "$STATE/$1.branch"; printf '%s' "$4" > "$STATE/$1.base"; printf 'OPEN' > "$STATE/$1.state"
  git -C "$WORK" checkout -q main
}

# Real rebase conflict: the second PR edits app.txt, and main changes app.txt meanwhile.
new_pr 11 x main main x.txt
new_pr 12 y x x app.txt "from y"
Y_BEFORE="$(git --git-dir="$ORIGIN" rev-parse refs/heads/y)"
if MERGE_CHAIN_MAIN_EDIT=1 bash "$SCRIPT" --merge --interval 0 --timeout 0 11 12 > "$TEST_DIR/rebase.log" 2>&1; then fail "rebase conflict did not stop"; fi
grep -q 'rebase of #12 onto main conflicted' "$TEST_DIR/rebase.log" || fail "rebase conflict not reported: $(cat "$TEST_DIR/rebase.log")"
grep -q "git rebase --onto origin/main .* y " "$TEST_DIR/rebase.log" || fail "rebase conflict printed no resume command"
[ "$(cat "$STATE/12.state")" = OPEN ] || fail "conflicting PR was merged"
[ "$(git --git-dir="$ORIGIN" rev-parse refs/heads/y)" = "$Y_BEFORE" ] || fail "conflicting branch was pushed"
[ "$(git -C "$WORK" worktree list | wc -l | tr -d ' ')" = 1 ] || fail "worktree left behind after a rebase conflict"

# UNSTABLE (failing non-required checks) needs --allow-unstable.
git -C "$WORK" fetch -q origin && git -C "$WORK" checkout -q -B main origin/main
new_pr 21 u main main u.txt
printf 'UNSTABLE' > "$STATE/21.merge"
if bash "$SCRIPT" --merge --interval 0 --timeout 0 21 > "$TEST_DIR/unstable.log" 2>&1; then fail "UNSTABLE merged without --allow-unstable"; fi
grep -q 'not mergeable after 0s' "$TEST_DIR/unstable.log" || fail "UNSTABLE timeout not reported: $(cat "$TEST_DIR/unstable.log")"
[ "$(cat "$STATE/21.state")" = OPEN ] || fail "UNSTABLE PR merged"
bash "$SCRIPT" --merge --allow-unstable --interval 0 --timeout 0 21 >/dev/null 2>&1 || fail "--allow-unstable did not merge"
[ "$(cat "$STATE/21.state")" = MERGED ] || fail "UNSTABLE PR not merged with --allow-unstable"

# Retarget failure after the rebase was pushed: specific message, PR left open.
git -C "$WORK" fetch -q origin && git -C "$WORK" checkout -q -B main origin/main
new_pr 31 z1 main main z1.txt
new_pr 32 z2 z1 z1 z2.txt
if MERGE_CHAIN_FAIL_EDIT=1 bash "$SCRIPT" --merge --interval 0 --timeout 0 31 32 > "$TEST_DIR/edit.log" 2>&1; then fail "edit failure did not stop"; fi
grep -q 'changing its base to main failed' "$TEST_DIR/edit.log" || fail "edit failure not reported: $(cat "$TEST_DIR/edit.log")"
[ "$(cat "$STATE/32.state")" = OPEN ] || fail "PR merged after a failed retarget"

# The next PR's head moves while the chain runs: stop, and never force-push over it.
git -C "$WORK" fetch -q origin && git -C "$WORK" checkout -q -B main origin/main
new_pr 41 w1 main main w1.txt
new_pr 42 w2 w1 w1 w2.txt
if MERGE_CHAIN_MOVE_ON_MERGE=w2 bash "$SCRIPT" --merge --interval 0 --timeout 0 41 42 > "$TEST_DIR/moved.log" 2>&1; then fail "moved head did not stop"; fi
grep -q 'head moved since the chain started' "$TEST_DIR/moved.log" || fail "moved head not reported: $(cat "$TEST_DIR/moved.log")"
[ "$(git --git-dir="$ORIGIN" log -1 --format=%s refs/heads/w2)" = "late push" ] || fail "late push was overwritten"
[ "$(cat "$STATE/42.state")" = OPEN ] || fail "PR merged after its head moved"

printf 'ok: merge-chain refuses without --merge, dry-runs, rejects unstacked chains, stops on conflict, and squash-merges a stack\n'
