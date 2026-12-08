#!/usr/bin/env bash
# Asserts that every review entry point enforces the agent review fallback when a bot reviewer
# (CodeRabbit or similar) does not review, and that a self-review never counts as a review.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
POLICY="$ROOT_DIR/skills/review/references/agent-review-policy.md"

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

require() {
  local file="$1"
  local needle="$2"
  grep -qF -- "$needle" "$ROOT_DIR/$file" || fail "$file does not mention: $needle"
}

[ -f "$POLICY" ] || fail "agent review policy reference is missing"

# The policy covers every trigger, the agents, the self-review rule, and the PR note.
for needle in "Rate limit" "Skipped" "Paused" "15 minutes" "Summary only" \
  "pr-reviewer" "silent-failure-hunter" "pr-test-analyzer" \
  "self-review of the diff does not count" "Reviewed by agents" "BASE_SHA...HEAD_SHA" \
  "commit: .commit.oid" "re-run the required agents on the new head" "Any other reviewer"; do
  require skills/review/references/agent-review-policy.md "$needle"
done

# Each entry point links the policy and repeats the non-negotiable parts inline.
require skills/review/SKILL.md "references/agent-review-policy.md"
require skills/review-watch/SKILL.md "{SKILL_DIR}/../review/references/agent-review-policy.md"
require skills/finish/SKILL.md "{SKILL_DIR}/../review/references/agent-review-policy.md"
for file in skills/review/SKILL.md skills/review-watch/SKILL.md skills/finish/SKILL.md; do
  require "$file" "silent-failure-hunter"
  require "$file" "pr-test-analyzer"
  grep -qiE "self-review (of the diff )?(does not|is not)|is a self-review and does not count" "$ROOT_DIR/$file" \
    || fail "$file does not say that a self-review does not count"
done

# Review Watch cannot let the Tier 1 cost gate or the ledger skip the mandatory agent review.
require skills/review-watch/SKILL.md "run Tier 2 anyway"
require skills/review-watch/SKILL.md "record it only after the mandatory Tier 2 agent review ran"

# User-facing docs point at the policy.
for file in README.md COMMANDS.md docs/SUBAGENTS.md; do
  require "$file" "agent-review-policy.md"
done

printf 'ok: agent review policy enforced in review, review-watch, finish, and docs\n'
