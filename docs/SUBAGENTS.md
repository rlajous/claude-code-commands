# Git Workflow agents

Git Workflow includes eight specialized agents. The Markdown files in `agents/` are canonical; setup installs generated Codex definitions into `.codex/agents/` and Claude continues to discover the canonical files through its plugin package.

| Agent | Purpose | Codex sandbox |
| --- | --- | --- |
| `pr-reviewer` | Reviews code quality, security, performance, tests, and documentation | `read-only` |
| `silent-failure-hunter` | Finds swallowed errors and misleading fallbacks | `read-only` |
| `type-design-analyzer` | Evaluates invariants and type design | `read-only` |
| `pr-test-analyzer` | Identifies behavioral test-coverage gaps | `read-only` |
| `comment-analyzer` | Detects inaccurate comments and documentation | `read-only` |
| `version-delta-analyst` | Researches breaking changes and migration steps | `read-only` |
| `release-validator` | Runs pre-release checks and reports readiness | `workspace-write` |
| `qa-executor` | Executes QA plans and records results | `workspace-write` |

## Invocation

The workflow skills delegate to these agents when appropriate:

- `/review` in Claude or `$review` in Codex fans out to the review specialists and waits for every report.
- When a bot reviewer (CodeRabbit or similar) does not review a PR, `/review`, `/review-watch`, and `/finish` run `pr-reviewer` + `silent-failure-hunter` (+ `pr-test-analyzer` when tests change) as the review. A self-review of the diff does not count. See [agent review policy](../skills/review/references/agent-review-policy.md).
- `/release` or `$release` delegates release validation and, when dependencies or APIs changed, version-delta analysis.
- `/start-qa` or `$start-qa` delegates large QA plans to `qa-executor`.

You can also request an agent explicitly, for example: “Use the `pr-reviewer` agent to review these changes.” Routine edits do not automatically create agent sessions.

## Maintaining agents

Edit `agents/<name>.md`, then regenerate Codex TOML files:

```bash
node scripts/generate-codex-agents.mjs
node scripts/generate-codex-agents.mjs --check
```

Generated definitions intentionally omit model and reasoning settings so they inherit the parent Codex session.

## Claude Code model and context policy

All eight canonical Claude agents explicitly use `model: sonnet`. Claude workflows run required
specialists in batches of at most two, keeping one lead responsible for decisions and synthesis.
Workers receive bounded task briefs and return findings, verification, and blockers rather than
full logs. They do not spawn workers. Small edits stay in the lead session.

For a local Opus lead with Sonnet delegation, merge these keys into user settings, preserving
other keys and existing environment values:

```json
{
  "model": "opus",
  "env": {
    "CLAUDE_CODE_SUBAGENT_MODEL": "sonnet",
    "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"
  },
  "autoCompactWindow": 200000
}
```

The force setting requires Claude Code 2.1.257 or later. It covers built-in and named subagents;
conversation forks and subagent skills with `model: inherit` are exceptions, so do not use them
for this policy. The two-worker instruction can also be backed by the native spawn limit;
see [Claude usage controls](https://github.com/rlajous/claude-code-commands/blob/main/docs/CLAUDE_USAGE.md) for settings, exceptions, and local scripts. Explicit
launch flags and higher-priority settings may override the lead model or compaction default.
Inspect `/tasks` and actual session logs to verify effective models. See the official
[subagent model documentation](https://code.claude.com/docs/en/sub-agents#run-every-subagent-on-one-model).

Use background completion notifications for long commands and one background PR waiter for
review/CI status. Keep verbose logs on disk. Near 180k context tokens save a handoff and compact;
start fresh between unrelated tasks. The auto-compact window is a backstop, not a strict ceiling.

Start new sessions after changing settings; leave existing work running. To undo, restore only
the changed model, environment, and auto-compact keys and instructions from your backup, avoiding
unrelated settings updated since rollout. Compare requests, model mix, cache writes, context
sizes, and task outcomes on similar completed work before claiming savings. Deduplicate log
messages by message ID, retaining final usage. Codex definitions still omit model settings and
are unaffected by this Claude frontmatter change.
