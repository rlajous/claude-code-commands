# Claude usage controls

These local Python scripts make no model/API calls. They reduce output sent to Claude and
discourage foreground waiting. They do not change account limits or promise fixed savings.

## Commands

From this checkout, use `python3 scripts/claude-usage.py`; you can also link it
onto your `PATH` (e.g. `~/.local/bin/claude-usage`).

```bash
# Store full stdout/stderr privately; return the last 10 lines (at most 2 KiB) on success.
# On failure, return the last 40 lines (at most 8 KiB) and preserve the exit status.
claude-usage run --timeout 1800 -- run-capped npx jest --maxWorkers=2 path/to/test

# No network or Claude calls. Read local JSONL usage, not prompts or tool arguments.
claude-usage report --since 2026-10-22
```

`run` executes argv directly, without a shell. A missing command exits 127 and a non-executable
one 126, as in a shell. Use `bash -lc '...'` explicitly if shell syntax is
needed. It prints the log path, exit code, and original byte count, and labels truncated output.
Always inspect the complete log when the excerpt is insufficient. Logs live under
`~/.local/state/claude-usage/logs`, with mode 600; they may contain command secrets. Nothing uploads
them or deletes them automatically. Delete old logs manually when no longer needed.
Timeout returns 124; cancellation returns 130. Both terminate the isolated process group. Existing
test worker caps (and a memory wrapper such as `run-capped`, a local script not shipped here) still apply. This wrapper does not background a command;
Claude must use the host's background option for long work and wait for completion notification.

`report` defaults to today in UTC, reports the ten busiest projects, and deduplicates messages by
ID, preferring the latest timestamp and greatest output count at equal timestamps. Partial JSONL
records are skipped and counted. Cached reads are reported separately from fresh input and output.
This is recorded local usage, not account billing, subscription quota, or a dollar estimate.

## Foreground wait guard

Register a Claude-only `PreToolUse` command hook for `Bash`:

```json
{
  "matcher": "Bash",
  "hooks": [{
    "type": "command",
    "command": "python3 /absolute/path/to/scripts/claude-usage.py guard",
    "timeout": 5
  }]
}
```

Merge into existing hooks; do not replace them. The guard denies obvious foreground `sleep`,
`watch`, `tail -f`/`-F`/`--follow`, and `gh ... --watch`. Calls with `run_in_background: true` are
untouched, and so are segments sent to the background with `&` (including `( ... ) &`) and the
bodies of heredocs, which are data, not commands. Ordinary commands emit nothing and keep existing permission checks. It never
auto-approves or rewrites commands, drops tool output, or logs command arguments.

For PR/CI waiting, run one waiter in the background (`gh pr checks <n> --watch`, or a dedicated
waiter script such as a review-process skill's `scripts/pr-wait.sh` if you have one). The guard uses
conservative shell tokenization, not a complete parser: scripts, nested shell strings, other tools,
and repeated ordinary status commands are outside its coverage. Malformed input reports a short
stderr diagnostic and allows execution. This is a cost convenience, not a security boundary.
Remove this hook to disable it persistently; `CLAUDE_USAGE_GUARD_DISABLED=1` disables one launch.

## Native limits and verification

Claude Code 2.1.308 supports these user-settings environment values:

```json
{
  "CLAUDE_CODE_SUBAGENT_MODEL": "sonnet",
  "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1",
  "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "2",
  "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1"
}
```

Keep `model: opus` and `autoCompactWindow: 200000` (raised from 150000 on 2026-10-25 after repeated compactions) in user settings. Depth 1 prevents nested
workers. The concurrency limit covers new Agent-tool spawns, with documented exceptions for
forks, resumed agents, ultracode, and agents launched by other features. Keep the no-forks,
no-teams, and two-worker instructions too. User model flags and higher-priority settings can
override defaults. New settings must be checked in a fresh session with `/tasks` and `/context`.

Run offline checks with `run-capped python3 scripts/test-claude-usage.py` and the repository
validator with `run-capped bash scripts/validate.sh`. Compare usage reports for similar completed
work before claiming savings. No test needs a paid Claude request.

Official guidance checked on 2026-10-22:

- [Manage costs](https://code.claude.com/docs/en/costs): small contexts, focused delegation,
  and local preprocessing rather than feeding entire logs to the model.
- [Subagent limits](https://code.claude.com/docs/en/sub-agents): model forcing, concurrency,
  nesting limits, and exceptions.
- [PreToolUse hooks](https://code.claude.com/docs/en/hooks#pretooluse-decision-control):
  deterministic local decisions without a prompt or agent hook.

Keep prompt caching enabled. Avoid changing model/tool configuration repeatedly during a task.
Do not blindly strip errors, disable relevant MCP servers, or start periodic model jobs to monitor
consumption. These controls are local tooling; no application bundle or secret configuration ships.
