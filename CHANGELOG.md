# Changelog

## Unreleased

### Added

- Add a POSIX `sh` portability check (`skills/review/scripts/check-sh-portability.py`) to `/review`,
  `/review-watch` Tier 1, and the commit-review hook. It finds bashisms (`[[`, `<<<`, arrays,
  `source`, `function`) in sh-shebang scripts, CodeBuild buildspecs, Dockerfile `RUN`, `shell: sh`
  workflow steps, and `sh -c` strings, using `shellcheck -s sh`, then `checkbashisms`, then built-in
  patterns with a degraded-mode warning.
- Add `scripts/merge-chain.sh` and the [Stacked PRs](docs/STACKED_PRS.md) guide. Given an ordered
  list of PRs, the script squash-merges the first with `--match-head-commit`, then for each next PR
  rebases its own commits onto `main` (`rebase --onto`), pushes with `--force-with-lease`, changes
  the base, waits until it is mergeable, and merges it. It requires `--merge` to merge, supports
  `--dry-run`, and stops with resume commands on conflicts.
- Add the `/evidence-grid` and `$evidence-grid` skill: real screenshots of N devices x M locales
  (optionally before/after) become a Markdown table for the PR description, uploaded with
  `gh pr edit --attach`, and a self-contained HTML grid page. `build-grid.py` orders devices and
  locales, lists missing combinations, and fails on gaps with `--strict`.
- Add the `/ai-corrections` and `$ai-corrections` skill. On "anotá la corrección", "log this AI
  mistake", and similar requests it appends one row (date, who, what went wrong, prevention) to
  the AI corrections log (`aiCorrections.file`, `$AI_CORRECTIONS_FILE`, or
  `~/.local/share/ceibo-ceo/ai-corrections.md`). Writes are append-only under an exclusive lock,
  with the header written once and table cells escaped.
- Add `scripts/sync-agent-skills.sh` for a user-wide installation shared by every local agent:
  `~/.agents/skills` becomes the canonical store, this checkout's skills and named agents are
  linked for Claude Code and Codex without a plugin prefix, skills created in `~/.claude/skills` or
  `$CODEX_HOME/skills` are adopted into the store, and claude.ai synced skills are shared with
  non-Claude agents.
- Add the `hooks/safe-rm.py` `PreToolUse` guard for Claude Code and Codex. It blocks `rm` when a
  path argument expands an unguarded variable (`rm -rf $D/*`, `rm $X`) and suggests `"${VAR:?}"` or
  a literal path, without flagging literal paths, `"${VAR:?}"`, heredoc bodies, or `git rm`. Opt out
  with `safe-rm: false` in `.git-workflow/git-workflow.local.md`.

### Changed

- Make agent review mandatory when a bot reviewer such as CodeRabbit does not review a PR (rate
  limit, skipped, paused, summary only, or no review after about 15 minutes): `/review`,
  `/review-watch`, and `/finish` run `pr-reviewer` + `silent-failure-hunter` (+ `pr-test-analyzer`
  when tests change), state that a self-review of the diff does not count, and note in the PR that
  agents reviewed it.
- Add a migration number collision check for parallel PRs. `/commit` and `/finish` run
  `check-migration-numbers.py` (root wrapper `scripts/check-migration-numbers.sh`) when
  `migrations.glob` is configured, compare new numbered migrations with the base branch and every
  other open PR, and suggest the next free number.

## 2.8.0

### Added

- Add the `/close-customer-loop` and `$close-customer-loop` skill that enforces verifying a
  customer/partner-reported fix live in production and replying in the original thread before a
  ticket is marked Done, plus the two acceptance-criteria lines to add when creating such tickets.

## 2.7.0

### Added

- Add the `/plan-tdd` and `$plan-tdd` skill that turns a description or ticket into a reviewed TDD
  plan — clarifying questions for missing context, RED-GREEN-REFACTOR behavior cycles with an
  explicit risk matrix (privilege escalation, data leakage, impersonation), and a self-contained
  HTML brief plus machine-readable `plan.yaml` that `/tdd` implements.

## 2.6.0

### Added

- Add the opt-in `/notifications` and `$notifications` skill for main-agent completion alerts and
  new `APPROVED`, `CHANGES_REQUESTED`, or `COMMENTED` reviews on pull requests you authored.
- Register Claude Code and Codex `Stop` hooks without modifying user-global configuration, with
  project-local Codex checkout registration and concurrent per-turn deduplication.
- Add `notifications --doctor` and `notifications --daemon-command`, plus a unified GraphQL daemon
  that shares polling with Review Watch and creates a silent first-run review baseline.

### Changed

- Move ownership of the notifier, configuration parser, and GitHub watcher to the `notifications`
  skill while retaining root and `review-watch` compatibility wrappers.
- Store PR review node IDs in local XDG state with a 2,000-entry cap and continue storing Review
  Watch requests by head SHA.

## 2.5.2

- Resolve deterministic resources from each loaded skill directory so installed and checkout-local
  Codex skills work without `PLUGIN_ROOT` or `CLAUDE_PLUGIN_ROOT`.
- Keep root helper commands as compatibility wrappers while colocating watcher, review, HTML,
  status, SARIF, and synchronization implementations with their owning skills.
- Add checkout-local Codex discovery plus `review-watch --doctor` and `--daemon-command`.
- Harden notification arguments, embedded status JSON, HTML/CSP validation, watcher ledger order,
  and synchronization prune bookkeeping.
- Make change briefs decision-oriented and readable in under 10 minutes, with business rules,
  diagrams, conditional UI/mobile screenshots, API cURL exchanges, risks, and evidence gaps.
- Include repository, PR number, author, and title in review-watch notifications; fetch live queue
  metadata with GraphQL and keep validation runs from sending desktop test notifications.
- Add complete Review Watch and Change Brief guides, real macOS notification captures, and a
  downloadable self-contained HTML example.

## 2.5.1

- Enforce `reviewWatch.enabled`, daemon interval, notification sound, linter, known-issue, and safe review-event configuration.
- Add tested review-event selection for blocking, clean, comment-only, and self-authored pull requests.
- Harden change-brief HTML with a restrictive CSP and parser-based zero-network validation.

## 2.5.0

- Added the `review-watch` auto-reviewer: a console daemon (`scripts/review-watch.sh`) that listens for pull requests requesting your review and pings you with a local sound and desktop notification (`scripts/notify.sh`), plus a `review-watch` skill that reviews each PR in a loop.
- The `review-watch` skill runs cheap deterministic checks first (project linters + a growing `references/known-issues.md` ruleset) and only escalates to the full review fan-out when those pass, posting `REQUEST_CHANGES` on problems and `APPROVE` when clean.
- Added the `change-brief` skill: generates a self-contained human-readable HTML explainer of a change (Problem / Root cause / Fix / Verification, before/after), written to `.git-workflow/change-brief/`. Produced automatically when a watched PR passes.
- The `review` skill can now post `REQUEST_CHANGES`/`APPROVE`/`COMMENT` reviews (previously `COMMENT` only), with a self-review guard.
- Opt-in via `reviewWatch.enabled` in `.git-workflow/config.yaml`.

## 2.4.0

- Added native Codex plugin packaging for the same 17 workflow skills shipped to Claude Code.
- Added eight generated, project-scoped Codex agents while retaining the canonical Markdown agent definitions.
- Moved shared configuration and generated state to `.git-workflow/`, with read-only fallback support for legacy `.claude/` files from the `2.3.0` baseline.
- Added safe setup and update synchronization with host selection, dry runs, customization protection, explicit pruning, managed-file ownership, and local-directory or explicit Git-URL sources.
- Added host-specific commit-review delivery: asynchronous re-wake for Claude Code and synchronous `additionalContext` output for Codex compatibility.
- Hardened review ranges, hook retry behavior, status warnings, manifest validation, agent generation, and release validation.

Requirements for repository workflows are Git, Bash, and the GitHub CLI for GitHub operations. Setup, update, and HTML status generation require Node.js; hook input and Codex output handling require Python 3; synchronization previews require `diff`.
