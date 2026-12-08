# Skills reference

Git Workflow provides the same skills to Claude Code and Codex. Invoke a skill as `/name` in Claude and `$name` in Codex; marketplace-installed Claude skills may use `/git-workflow:name`.

## Skill format

Each `skills/<name>/SKILL.md` starts with standard `name` and `description` fields. Claude also consumes its supported frontmatter fields; Codex relies on the standard fields and the parent session's permissions. The host-neutral body is shared.

Reference: https://code.claude.com/docs/en/skills

Discover more command ideas: [skills.sh](https://skills.sh/)

## Frontmatter Fields

The following extended fields are retained for Claude compatibility:

```yaml
---
description: What this command does and when to use it
argument-hint: "[optional-arg]"
disable-model-invocation: true
allowed-tools: Read, Grep, Glob, Bash
user-invocable: true
model: sonnet
---
```

### Field Reference

| Field | Type | Description |
|-------|------|-------------|
| `description` | string | What the command does and when to use it. Shown in autocomplete. |
| `argument-hint` | string | Hint shown during autocomplete (e.g., `[ticket-id]`, `<required-arg>`). |
| `disable-model-invocation` | boolean | When `true`, prevents Claude from auto-invoking this command. User must explicitly call it. |
| `allowed-tools` | string | Comma-separated list of tools Claude can use without asking permission. |
| `user-invocable` | boolean | When `true` (default), command appears in slash command menu. Set to `false` for internal-only commands. |
| `model` | string | Override the model for this command: `sonnet`, `opus`, or `haiku`. |

### Field Details

#### `description`

A brief description of what the command does. This appears in the slash command menu and helps Claude understand when to suggest the command.

```yaml
description: Create a feature branch from a ticket ID
```

#### `argument-hint`

Shows users what arguments the command accepts:

- `[brackets]` indicate optional arguments
- `<angle-brackets>` indicate required arguments
- Can include multiple parts: `<ticket-id> [--url <url>]`

```yaml
argument-hint: "[ticket-id]"
```

#### `disable-model-invocation`

When set to `true`, Claude will not automatically invoke this command. Codex plugin ingestion requires this shared field to be absent or `false`, so Git Workflow keeps it `false` and puts confirmation requirements for side effects in each skill body.

```yaml
disable-model-invocation: false
```

#### `allowed-tools`

Specifies which tools Claude can use without asking for permission when executing this command. Useful for commands that need to read files or search code.

```yaml
allowed-tools: Read, Grep, Glob
```

Skill bodies describe host-neutral actions such as reading files, searching text, running shell commands, fetching authoritative documentation, and asking the user for a decision. Each host maps those actions to its available tools and current permissions.

**Security Note**: Only grant the tools necessary for the command to function. Read-only commands should not have `Write`, `Edit`, or `Bash` access.

#### `user-invocable`

Controls whether the command appears in the slash command menu. Defaults to `true`.

```yaml
user-invocable: true   # Appears in menu (default)
user-invocable: false  # Hidden from menu, for internal use
```

#### `model`

Override the default model for this command. Useful for complex tasks that benefit from more capable models, or simple tasks that can use faster models.

```yaml
model: sonnet  # Default, balanced performance
model: opus    # Most capable, for complex reasoning
model: haiku   # Fastest, for simple tasks
```

## Available skills

The tables show Claude syntax. Replace the leading `/` with `$` in Codex.

### Setup & Maintenance

| Command | Description | Arguments |
|---------|-------------|-----------|
| `/setup` | Interactive setup for MCP servers and project configuration | - |
| `/status` | Show where you are in the workflow and the recommended next step | `[--html]` |
| `/update` | Update commands and agents from the source repository | `[--host <claude\|codex\|both>] [--dry-run] [--prune] [--force] [--source <path-or-git-url>]` |
| `/clean-gone` | Delete local branches whose upstream is gone on the remote, and remove their worktrees | `[--dry-run]` |
| `/notifications` | Diagnose opt-in agent-complete and authored-PR review notifications | `[--doctor] [--daemon-command]` |

### PR Workflow

| Command | Description | Arguments |
|---------|-------------|-----------|
| `/start` | Create feature branch from ticket | `[ticket-id]` |
| `/plan-tdd` | Design a reviewed TDD plan (HTML brief + YAML) before writing code | `[description or ticket-id]` |
| `/tdd` | Implement ticket using TDD (RED-GREEN-REFACTOR) | `<ticket-id>` |
| `/commit` | Stage and commit with formatting | - |
| `/finish` | Create PR with description | - |
| `/review` | Comprehensive code review on a PR | `[pr-number-or-url] [--sarif]` |
| `/review-request` | Draft a paste-ready PR review request | `[pr-number-or-url]` |
| `/review-watch` | Auto-review PRs that request your review in a loop (linters + fan-out; REQUEST_CHANGES / APPROVE) | `[pr-url-or-number] [--drain] [--comment-only] [--doctor] [--daemon-command]` |
| `/change-brief` | Generate a sub-10-minute HTML decision brief with contextual evidence | `[pr-url-or-number]` |
| `/evidence-grid` | Build a device x locale screenshot grid for the PR (Markdown + self-contained HTML) | `[pr] [--devices a,b] [--locales x,y]` |

### Release Management

| Command | Description | Arguments |
|---------|-------------|-----------|
| `/release` | Create release branch and PR | - |
| `/release-notes` | Generate GitHub release notes | - |
| `/sync` | Back-merge main to staging | - |

### QA Testing

| Command | Description | Arguments |
|---------|-------------|-----------|
| `/plan-qa` | Generate QA test plan | `<ticket-id> [--url <url>]` |
| `/start-qa` | Execute QA tests | `[plan-file]` |

### Documentation

| Command | Description | Arguments |
|---------|-------------|-----------|
| `/rfc` | Create a new RFC document from template with auto-numbering | `<title>` |

### Team & Reporting

| Command | Description | Arguments |
|---------|-------------|-----------|
| `/ai-corrections` | Append a row (date, who, what went wrong, prevention) to the AI corrections log, never overwriting | `[what went wrong]` |
| `/standup` | Generate an async standup (Did / Next / Blockers) from recent activity | `[--since <when>] [--author <user>] [--org <org>]` |
| `/close-customer-loop` | Verify a customer/partner-reported fix is live in prod and the reporter has been told, before closing the ticket | - |

## Using Commands

### Direct invocation

Use a forward slash in Claude or a dollar sign in Codex:

```text
/start PROJ-123
/commit
/finish
$start PROJ-123
$commit
$finish
```

### With Arguments

Arguments are passed after the command name:

```bash
# Start with a ticket ID
/start ENG-456

# Start with a Linear URL
/start https://linear.app/team/issue/ENG-456/add-feature

# Generate QA plan with custom base URL
/plan-qa PROJ-123 --url https://api.staging.example.com

# Run specific test file
/start-qa tests/qa/proj-123-test.yaml
```

### In conversation

You can reference commands naturally:

> "I just finished implementing the feature. Can you run /commit and then /finish?"

The active host can invoke the skills in sequence.

## Workflows

Commands are designed to work together in workflows:

### Standard PR Flow

```
/start → make changes → /commit → /finish → /review
```

1. `/start PROJ-123` - Create branch from ticket
2. Implement your changes
3. `/commit` - Stage and commit
4. `/finish` - Push and create PR
5. `/review` - Comprehensive code review on the PR

If CodeRabbit (or another bot reviewer) does not review the PR, the review is not skipped:
`pr-reviewer` and `silent-failure-hunter` review it (plus `pr-test-analyzer` when tests change).
A self-review of the diff does not count, and the PR gets a note that agents reviewed it. See
[agent review policy](skills/review/references/agent-review-policy.md).

### Migration numbers in parallel PRs

When several branches add database migrations at once, set `migrations.glob` in
`.git-workflow/config.yaml`. `/commit` checks staged migrations and `/finish` checks the branch
against the base and every other open PR, then suggests the next free number. Run it by hand with
`bash scripts/check-migration-numbers.sh --base origin/main`. See
[Configuration](CONFIGURATION.md#migrations).

### Bashisms in shell that runs under `sh`

`/review`, `/review-watch`, and the commit-review hook run
`skills/review/scripts/check-sh-portability.py` on changed `sh` scripts, CodeBuild buildspecs,
Dockerfile `RUN` instructions, and YAML shell blocks. It uses `shellcheck -s sh` when installed and
falls back with a warning otherwise. See [sh portability](skills/review/references/sh-portability.md).

### Stacked PR Flow

Prefer branching every PR from `main`. If a stack is unavoidable, land it with
`scripts/merge-chain.sh --dry-run <prs...>` and then `--merge`: it squash-merges the first PR,
rebases each next one onto `main`, retargets it, waits until it is mergeable, and merges it with
`--match-head-commit`. See [Stacked PRs](docs/STACKED_PRS.md).

### Review Automation Flow

Use Review Watch when you want a lightweight daemon to detect review requests and the active host
session to make the review decision:

```text
/review-watch --doctor          # Claude: validate the installation
/review-watch --daemon-command  # Claude: print the daemon command
/review-watch --drain           # Claude: process queued PRs

$review-watch --doctor          # Codex: validate the installation
$review-watch --daemon-command  # Codex: print the daemon command
$review-watch --drain           # Codex: process queued PRs
```

| Argument | Behavior |
| --- | --- |
| `<pr-number-or-url>` | Review one PR. |
| `--drain` or no argument | Process the local daemon queue, newest record per PR. |
| `--comment-only` | Never post `REQUEST_CHANGES` or `APPROVE`; use `COMMENT`. |
| `--doctor` | Check paths, dependencies, configuration, and `gh` authentication without querying PRs or changing GitHub. |
| `--daemon-command` | Print the absolute command to run in another terminal. |

The daemon notifies once per head SHA. Tier 1 runs project linters and deterministic known-issue
rules; Tier 2 fans out to the relevant review agents only when Tier 1 is clean. Blocking findings
produce `REQUEST_CHANGES`. A clean result produces `APPROVE` or policy-safe `COMMENT`, a
self-contained Change Brief, and a ready-for-merge notification.

Generate the HTML directly for any PR with `/change-brief <pr>` in Claude or
`$change-brief <pr>` in Codex. The artifact is written under
`.git-workflow/change-brief/pr-<n>/index.html` by default and includes business logic, diagrams,
conditional UI/mobile screenshots, API cURL evidence, focused before/after code, risks, and
verification in a sub-10-minute reading path.

See [Review Watch](docs/REVIEW_WATCH.md) and [Change Brief](docs/CHANGE_BRIEF.md) for the complete
behavior and visual examples.

### Notification flow

Enable either or both notification channels in `.git-workflow/config.yaml`, then use
`/notifications --doctor` in Claude or `$notifications --doctor` in Codex. Agent completion uses
the packaged `Stop` hook. PR activity uses the daemon printed by `--daemon-command`; the same daemon
also handles Review Watch requests, so enabling both does not duplicate polling.

The first PR-activity poll is a silent baseline. Later `APPROVED`, `CHANGES_REQUESTED`, and
`COMMENTED` reviews notify once per GitHub review ID. See [Notifications](docs/NOTIFICATIONS.md) for
formats, state, privacy, repository filtering, and troubleshooting.

### TDD Flow

```text
/start → /tdd → /commit → /finish
```

1. `/start PROJ-123` - Create branch from ticket
2. `/tdd PROJ-123` - Implement using TDD:
   - **RED**: Write failing tests based on acceptance criteria
   - **GREEN**: Implement minimum code to pass tests
   - **REFACTOR**: Clean up code while keeping tests green
3. `/commit` - Stage and commit
4. `/finish` - Push and create PR

### Release Flow

```
/release → review & merge → /release-notes → /sync
```

1. `/release` - Create release branch and PR
2. Review and merge the release PR
3. `/release-notes` - Generate detailed release notes
4. `/sync` - Back-merge to development branch

### QA Testing Flow

```
/plan-qa → review plan → /start-qa
```

1. `/plan-qa PROJ-123` - Generate test plan from ticket
2. Review and customize the generated YAML
3. `/start-qa` - Execute the test plan

## Creating Custom Commands

To add a custom command:

1. Create a skill file:

```bash
mkdir -p .claude/skills/my-skill
touch .claude/skills/my-skill/SKILL.md
```

2. Add command frontmatter and instructions:

```markdown
---
name: my-skill
description: Your command description
argument-hint: "[optional-arg]"
disable-model-invocation: true
---

Your command instructions here...
```

3. Use it with `/my-skill`

## Directory Structure

### Plugin Format (This Repo)

```text
skills/                 # Shared host-neutral skills
├── setup/SKILL.md
├── start/SKILL.md
├── tdd/SKILL.md
├── commit/SKILL.md
├── finish/SKILL.md
├── review/SKILL.md
├── release/SKILL.md
├── release-notes/SKILL.md
├── sync/SKILL.md
├── plan-qa/SKILL.md
├── start-qa/SKILL.md
├── rfc/SKILL.md
├── update/SKILL.md
├── clean-gone/SKILL.md
├── review-watch/SKILL.md
├── notifications/SKILL.md
├── change-brief/SKILL.md
├── evidence-grid/SKILL.md
├── ai-corrections/SKILL.md
└── status/SKILL.md

agents/                 # Canonical agent instructions
├── pr-reviewer.md
├── release-validator.md
└── qa-executor.md
```

### Project Installation (Manual Copy)

```text
.claude/
├── skills/             # Skills (each is an invocable slash command)
│   ├── start/SKILL.md
│   ├── commit/SKILL.md
│   └── ...
└── agents/             # Subagents
    ├── pr-reviewer.md
    └── ...
```

Codex plugins expose `skills/` directly. `$setup` installs generated project agents as `.codex/agents/*.toml`.

## Subagents

Agents are specialized assistants whose canonical instructions live in `agents/`. The committed `.codex/agents/*.toml` definitions are generated from those files.

### Agent Frontmatter

```yaml
---
name: agent-name
description: What this agent does and when to use it
tools: Read, Grep, Glob
model: sonnet
---
```

| Field | Type | Description |
|-------|------|-------------|
| `name` | string | Unique identifier for the agent |
| `description` | string | When to use this agent (enables auto-invocation) |
| `tools` | string | Comma-separated list of allowed tools |
| `model` | string | Model to use: `sonnet`, `opus`, or `haiku` |

See [docs/SUBAGENTS.md](docs/SUBAGENTS.md) for the user-facing catalog. `AGENTS.md` contains concise Codex contributor guidance.

## Configuration

Commands respect the project configuration in `.git-workflow/config.yaml`:

```yaml
# Affects /start, /commit, /finish
workflow:
  developmentBranch: staging
  productionBranch: main

branches:
  feature: "{type}/{ticket}-{description}"

commits:
  format: "[{type}] {message} ({ticket})"

# Affects /finish
pullRequests:
  reviewers:
    - your-team
```

See [CONFIGURATION.md](./CONFIGURATION.md) for all options.

## Troubleshooting

### Command Not Recognized

**For marketplace installation:**
- Use the prefixed command: `/git-workflow:start` instead of `/start`

**For manual installation:**
- Ensure the skill exists as `.claude/skills/{name}/SKILL.md`

### Arguments Not Passed

Arguments are passed after the command name:
- Correct: `/start PROJ-123`
- Incorrect: `/start ticket=PROJ-123`

### Command Conflicts

If a command conflicts with a built-in command, the built-in takes precedence. Rename your command to avoid conflicts.
