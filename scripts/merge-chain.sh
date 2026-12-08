#!/usr/bin/env bash
# Squash-merge a chain of stacked pull requests, one after another, onto the base branch.
#
# Why: with squash merges, merging PR 1 of a stack rewrites its commits into one new commit on
# main. PR 2 still carries PR 1's original commits, so it shows them again and usually conflicts.
# The fix is mechanical (rebase PR 2's own commits onto main, retarget it, wait for CI, merge, and
# repeat), which makes it a good fit for a script rather than a manual sequence.
#
# For each PR after the first, the script:
#   1. rebases only that PR's own commits onto the updated base:
#      git rebase --onto origin/<base> <previous PR's head SHA> <branch>
#   2. pushes with --force-with-lease pinned to the PR's old head SHA,
#   3. changes the PR base to <base>,
#   4. waits until GitHub reports it mergeable (CLEAN/HAS_HOOKS) and
#   5. squash-merges with --match-head-commit, so a push nobody reviewed is never merged.
#
# Safety: nothing is merged without --merge. --dry-run prints the plan and changes nothing. All Git
# work happens in a temporary worktree; your checkout is not touched. Branches are not deleted.
#
# Usage: scripts/merge-chain.sh (--dry-run | --merge) [--base main] [--timeout 1800]
#                               [--interval 20] [--allow-unstable] PR [PR ...]

set -euo pipefail

usage() {
  sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'
}

die() {
  printf 'merge-chain: %s\n' "$1" >&2
  exit "${2:-1}"
}

MODE=""
BASE="main"
TIMEOUT=1800
INTERVAL=20
ALLOW_UNSTABLE=0
PRS=()

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run) MODE="dry-run" ;;
    --merge) MODE="merge" ;;
    --base) [ -n "${2:-}" ] || die "--base needs a branch" 2; BASE="$2"; shift ;;
    --timeout) [[ "${2:-}" =~ ^[0-9]+$ ]] || die "--timeout needs seconds" 2; TIMEOUT="$2"; shift ;;
    --interval) [[ "${2:-}" =~ ^[0-9]+$ ]] || die "--interval needs seconds" 2; INTERVAL="$2"; shift ;;
    --allow-unstable) ALLOW_UNSTABLE=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) die "unknown option: $1" 2 ;;
    *) [[ "$1" =~ ^[0-9]+$ ]] || die "PR must be a number: $1" 2; PRS+=("$1") ;;
  esac
  shift
done

[ -n "$MODE" ] || die "pass --dry-run to preview or --merge to merge; nothing is merged without --merge" 2
[ "${#PRS[@]}" -ge 1 ] || die "give the PR numbers in merge order" 2
command -v gh >/dev/null 2>&1 || die "gh is required"
command -v python3 >/dev/null 2>&1 || die "python3 is required"
git rev-parse --git-dir >/dev/null 2>&1 || die "run inside the repository"

# pr_field <pr> <field>: one field of `gh pr view --json`.
pr_field() {
  gh pr view "$1" --json "$2" | python3 -c '
import json, sys
value = json.load(sys.stdin).get(sys.argv[1])
print("" if value is None else value)' "$2"
}

run() {
  if [ "$MODE" = "dry-run" ]; then
    printf '  [dry-run] %s\n' "$*"
  else
    printf '  + %s\n' "$*"
    "$@"
  fi
}

wait_mergeable() {
  local pr="$1"
  local waited=0
  local state
  local merge_state
  while :; do
    state="$(pr_field "$pr" mergeable)"
    merge_state="$(pr_field "$pr" mergeStateStatus)"
    case "$state/$merge_state" in
      MERGEABLE/CLEAN|MERGEABLE/HAS_HOOKS) return 0 ;;
      MERGEABLE/UNSTABLE)
        [ "$ALLOW_UNSTABLE" -eq 1 ] && return 0
        ;;
      CONFLICTING/*|*/DIRTY) stop "$CURRENT_INDEX" "PR #$pr has conflicts with $BASE; resolve them, then run the chain from #$pr" ;;
      */BEHIND) stop "$CURRENT_INDEX" "PR #$pr is behind $BASE after the rebase; update it, then run the chain from #$pr" ;;
    esac
    [ "$waited" -lt "$TIMEOUT" ] || stop "$CURRENT_INDEX" "PR #$pr not mergeable after ${TIMEOUT}s ($state/$merge_state): check CI and reviews, then run the chain from #$pr"
    printf '  waiting for PR #%s: %s/%s (%ss)\n' "$pr" "$state" "$merge_state" "$waited"
    sleep "$INTERVAL"
    waited=$((waited + INTERVAL))
  done
}

# Validate the whole chain before touching anything. Indexed arrays (not `declare -A`) keep the
# script working on the bash 3.2 that ships with macOS.
printf 'merge-chain: %s %s onto %s\n' "$MODE" "${PRS[*]}" "$BASE"
BRANCHES=()
ORIGINAL_SHAS=()
for pr in "${PRS[@]}"; do
  state="$(pr_field "$pr" state)" || die "could not read PR #$pr"
  [ "$state" = "OPEN" ] || die "PR #$pr is $state, not OPEN"
  BRANCHES+=("$(pr_field "$pr" headRefName)")
  ORIGINAL_SHAS+=("$(pr_field "$pr" headRefOid)")
  index=$((${#BRANCHES[@]} - 1))
  printf '  #%s %s @ %s (base %s)\n' "$pr" "${BRANCHES[$index]}" "${ORIGINAL_SHAS[$index]:0:12}" "$(pr_field "$pr" baseRefName)"
done
[ "$(pr_field "${PRS[0]}" baseRefName)" = "$BASE" ] || die "the first PR (#${PRS[0]}) must target $BASE"

# Each PR must contain the previous PR's head: that is what makes `rebase --onto` drop exactly the
# commits already squashed. A chain resumed after a partial run fails here, before any change.
git fetch -q origin "$BASE" "${BRANCHES[@]}" || die "could not fetch $BASE and the PR branches"
for index in "${!PRS[@]}"; do
  [ "$index" -gt 0 ] || continue
  git merge-base --is-ancestor "${ORIGINAL_SHAS[$((index - 1))]}" "${ORIGINAL_SHAS[$index]}" \
    || die "PR #${PRS[$index]} does not contain the head of #${PRS[$((index - 1))]}; it is not stacked on it. Rebase it onto $BASE by hand, then run the chain from it"
done

# After a stop, print the exact commands to finish the remaining PRs by hand.
stop() {
  local failed_index="$1"
  local message="$2"
  local index
  printf 'merge-chain: %s\n' "$message" >&2
  printf 'To finish by hand (original heads are needed because squash rewrote history):\n' >&2
  for index in "${!PRS[@]}"; do
    [ "$index" -gt "$failed_index" ] || continue
    printf '  git rebase --onto origin/%s %s %s  # PR #%s, then push --force-with-lease and gh pr edit %s --base %s\n' \
      "$BASE" "${ORIGINAL_SHAS[$((index - 1))]}" "${BRANCHES[$index]}" "${PRS[$index]}" "${PRS[$index]}" "$BASE" >&2
  done
  exit 1
}

WORKTREE=""
cleanup() {
  if [ -n "$WORKTREE" ]; then
    git worktree remove --force "${WORKTREE:?}" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT
if [ "$MODE" = "merge" ]; then
  WORKTREE="$(mktemp -d "${TMPDIR:-/tmp}/merge-chain.XXXXXX")"
  git fetch -q origin "$BASE" || die "could not fetch $BASE"
  git worktree add -q --detach "$WORKTREE" "origin/$BASE" || die "could not create a temporary worktree"
fi

for index in "${!PRS[@]}"; do
  CURRENT_INDEX="$index"
  pr="${PRS[$index]}"
  branch="${BRANCHES[$index]}"
  head="${ORIGINAL_SHAS[$index]}"
  printf '\nPR #%s (%s)\n' "$pr" "$branch"
  if [ "$index" -gt 0 ]; then
    # Commits up to the previous PR's original head belong to the previous PR, already squashed.
    upstream="${ORIGINAL_SHAS[$((index - 1))]}"
    if [ "$MODE" = "dry-run" ]; then
      printf '  [dry-run] git rebase --onto origin/%s %s %s\n' "$BASE" "${upstream:0:12}" "$branch"
      printf '  [dry-run] git push --force-with-lease=%s:%s origin %s\n' "$branch" "${head:0:12}" "$branch"
      printf '  [dry-run] gh pr edit %s --base %s\n' "$pr" "$BASE"
      head="<rebased-head-of-#$pr>"
    else
      git -C "$WORKTREE" fetch -q origin "$BASE" "$branch" \
        || stop "$((index - 1))" "could not fetch $BASE and $branch"
      [ "$(git -C "$WORKTREE" rev-parse "refs/remotes/origin/$branch")" = "$head" ] \
        || stop "$((index - 1))" "PR #$pr head moved since the chain started; run the chain from #$pr"
      # Detached HEAD: never create or reset a local branch, which is shared with the caller's
      # checkout (it may be checked out there, or hold unpushed commits).
      git -C "$WORKTREE" checkout -q --detach "$head"
      printf '  + git rebase --onto origin/%s %s (detached at %s)\n' "$BASE" "${upstream:0:12}" "$branch"
      if ! git -C "$WORKTREE" rebase -q --onto "origin/$BASE" "$upstream"; then
        git -C "$WORKTREE" rebase --abort >/dev/null 2>&1 || true
        stop "$((index - 1))" "rebase of #$pr onto $BASE conflicted"
      fi
      run git -C "$WORKTREE" push -q --force-with-lease="refs/heads/$branch:$head" origin "HEAD:refs/heads/$branch" \
        || stop "$((index - 1))" "push of the rebased #$pr was rejected (someone pushed to $branch?)"
      run gh pr edit "$pr" --base "$BASE" \
        || stop "$((index - 1))" "#$pr was rebased and pushed, but changing its base to $BASE failed; run gh pr edit $pr --base $BASE"
      head="$(git -C "$WORKTREE" rev-parse HEAD)"
    fi
  fi
  if [ "$MODE" = "merge" ]; then
    wait_mergeable "$pr"
    current="$(pr_field "$pr" headRefOid)"
    [ "$current" = "$head" ] || stop "$index" "PR #$pr head is $current, expected $head; not merging"
  else
    printf '  [dry-run] wait until PR #%s is MERGEABLE (CLEAN/HAS_HOOKS%s)\n' "$pr" "$([ "$ALLOW_UNSTABLE" -eq 1 ] && printf '/UNSTABLE')"
  fi
  if ! run gh pr merge "$pr" --squash --match-head-commit "$head"; then
    [ "$MODE" = "merge" ] || exit 1
    stop "$index" "merging #$pr failed (branch protection, checks, or GitHub error); merge it by hand"
  fi
done

printf '\nmerge-chain: %s complete for %s\n' "$MODE" "${PRS[*]}"
