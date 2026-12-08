#!/usr/bin/env python3
"""Reduce Claude context overhead using local processes, never model/API requests."""

import argparse
import collections
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tempfile


HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def strip_heredocs(command):
    """Drop heredoc bodies: their lines are data written to a file or stdin, not commands."""
    kept, pending = [], []
    for line in command.split("\n"):
        if pending:
            if line.lstrip("\t") == pending[0]:
                pending.pop(0)
            continue
        kept.append(line)
        pending = [match.group(2) for match in HEREDOC.finditer(line)]
    return "\n".join(kept)


def foreground_segments(command):
    """Split a command into simple commands, leaving out those sent to the background with &.

    A segment ending in a lone `&`, or inside a `( ... ) &` group, returns at once and is skipped.
    """
    lexer = shlex.shlex(strip_heredocs(command), posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.commenters = "#"
    segments, segment, groups, background = [], [], [], set()
    closed_group = None
    for token in lexer:
        if not (token and set(token) <= set(";&|()\n")):
            segment.append(token)
            closed_group = None
            continue
        segments.append(segment)
        segment = []
        if token == "&":
            background.add(len(segments) - 1)
            if closed_group is not None:
                background.update(range(closed_group, len(segments)))
        closed_group = None
        if token == "(":
            groups.append(len(segments))
        elif token == ")" and groups:
            closed_group = groups.pop()
    segments.append(segment)
    return [tokens for index, tokens in enumerate(segments) if index not in background]


def polling_command(command):
    """Recognize foreground waiting commands without treating quoted prose as code.

    This is a conservative convenience check, not a complete shell parser or a security gate.
    """
    for tokens in foreground_segments(command):
        while tokens and (tokens[0] in {"do", "then", "command", "exec", "env"}
                          or ("=" in tokens[0] and tokens[0].split("=", 1)[0].isidentifier())):
            tokens = tokens[1:]
        if not tokens:
            continue
        name = Path(tokens[0]).name
        args = tokens[1:]
        if name in {"sleep", "watch"}:
            return True
        if name == "tail" and any(a.startswith("--follow") or
                                  (a.startswith("-") and not a.startswith("--") and
                                   any(c in a for c in "fF")) for a in args):
            return True
        if name == "gh" and "--watch" in args:
            return True
    return False


def guard():
    """Deny obvious foreground waits so Claude uses one background job instead of polling.

    Emit nothing on ordinary calls, avoiding extra context and leaving permissions unchanged.
    """
    if os.environ.get("CLAUDE_USAGE_GUARD_DISABLED") == "1":
        return 0
    try:
        event = json.load(sys.stdin)
        tool = event.get("tool_input", {})
        if event.get("tool_name") != "Bash" or tool.get("run_in_background") is True:
            return 0
        if polling_command(tool.get("command", "")):
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "claude-usage: foreground wait blocked. Use one background waiter and wait "
                    "for its completion notification (for PRs, e.g. `gh pr checks <n> --watch` "
                    "with run_in_background). "
                    "Do not retry with repeated sleep/tail/status calls. If no completion notification "
                    "is available, report the pending job and stop until resumed."
                ),
            }}))
    except (ValueError, TypeError, AttributeError) as error:
        print(f"claude-usage guard skipped malformed input: {type(error).__name__}", file=sys.stderr)
    return 0


def interrupt_run(signum, frame):
    """Route termination through process-group cleanup so child test processes do not linger."""
    raise KeyboardInterrupt


def stop_process(process):
    """Terminate the command's process group, escalating if children ignore SIGTERM."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    # The leader can exit while descendants continue; still clean up its isolated group.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def quiet_run(args):
    """Capture complete command output privately and return a bounded excerpt plus real status.

    Commands execute directly without a shell. Tests must still be wrapped in run-capped.
    """
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise ValueError("run requires a command after --")
    log_dir = Path.home() / ".local/state/claude-usage/logs"
    log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, name = tempfile.mkstemp(prefix="run-", suffix=".log", dir=log_dir)
    previous_handler = signal.signal(signal.SIGTERM, interrupt_run)
    try:
        with os.fdopen(descriptor, "wb") as output:
            try:
                process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT,
                                           start_new_session=True)
            except (FileNotFoundError, PermissionError) as error:
                # Match shell conventions: 127 not found, 126 not executable.
                os.unlink(name)
                print(f"claude-usage: {error}", file=sys.stderr)
                return 127 if isinstance(error, FileNotFoundError) else 126
            try:
                code = process.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                stop_process(process)
                code = 124
            except KeyboardInterrupt:
                stop_process(process)
                code = 130
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    code = code if code >= 0 else 128 - code
    limit = 2048 if code == 0 else 8192
    with open(name, "rb") as output:
        output.seek(0, os.SEEK_END)
        size = output.tell()
        output.seek(max(0, size - limit))
        excerpt = output.read().decode("utf-8", errors="replace")
    lines = excerpt.splitlines()[-(10 if code == 0 else 40):]
    print(f"exit={code}; bytes={size}; complete log: {name}")
    if size > limit or len(excerpt.splitlines()) > len(lines):
        print("[excerpt only; read the complete log when needed]")
    print("\n".join(lines))
    return code


def usage_report(args):
    """Aggregate local usage metadata, deduplicating streamed/inherited messages by ID.

    Keep the last usage record for each ID; never print prompts, tool arguments, or credentials.
    """
    cutoff = dt.datetime.combine(args.since, dt.time(), tzinfo=dt.timezone.utc)
    messages, skipped = {}, 0
    for path in sorted(args.projects.rglob("*.jsonl")):
        try:
            if path.stat().st_mtime < cutoff.timestamp():
                continue
            with path.open(errors="replace") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        message = row.get("message") or {}
                        if not message.get("id") or not message.get("usage"):
                            continue  # System/progress rows are normal, not corrupt usage records.
                        timestamp = dt.datetime.fromisoformat(row.get("timestamp", "").replace("Z", "+00:00"))
                        if timestamp < cutoff:
                            continue
                        usage = message.get("usage") or {}
                        if message.get("id") and usage:
                            if not isinstance(usage, dict) or any(
                                not isinstance(usage.get(key, 0), int) or usage.get(key, 0) < 0
                                for key in ("input_tokens", "cache_creation_input_tokens",
                                            "cache_read_input_tokens", "output_tokens")
                            ):
                                raise ValueError("invalid usage counters")
                            rank = (timestamp, usage.get("output_tokens", 0))
                            previous = messages.get(message["id"])
                            if previous is None or rank >= previous[3]:
                                messages[message["id"]] = (path, message["model"], usage, rank)
                    except (ValueError, TypeError, KeyError, AttributeError):
                        skipped += 1
        except OSError:
            skipped += 1
    totals, models = collections.Counter(), collections.Counter()
    projects = collections.defaultdict(collections.Counter)
    contexts = []
    fields = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    for path, model, usage, rank in messages.values():
        if model == "<synthetic>":
            continue
        project = path.relative_to(args.projects).parts[0]
        totals["requests"] += 1
        models[model] += 1
        projects[project]["requests"] += 1
        for key in fields:
            value = usage.get(key, 0)
            totals[key] += value
            projects[project][key] += value
        contexts.append(sum(usage.get(key, 0) for key in fields[:3]))
    contexts.sort()
    result = {
        "since_utc": cutoff.isoformat(), "totals": dict(totals), "requests_by_model": dict(models),
        "context_tokens": {label: contexts[int((len(contexts) - 1) * q)] if contexts else 0
                           for label, q in (("median", .5), ("p90", .9), ("max", 1))},
        "top_projects": dict(sorted(projects.items(), key=lambda item: item[1]["requests"], reverse=True)[:10]),
        "skipped_records_or_files": skipped,
        "note": "Local recorded requests, not billing/quota. Cache reads are not full-price input.",
    }
    print(json.dumps(result, indent=2))
    return 0


def main():
    """Expose opt-in log capture, offline usage reports, and the registered Bash hook."""
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("guard", help="PreToolUse hook; reads JSON from stdin")
    run = subs.add_parser("run", help="save full output and return a small excerpt")
    run.add_argument("--timeout", type=float, default=1800, help="seconds; default 1800")
    run.add_argument("command", nargs=argparse.REMAINDER)
    report = subs.add_parser("report", help="offline local token report, no API calls")
    report.add_argument("--since", type=dt.date.fromisoformat, default=dt.datetime.now(dt.timezone.utc).date())
    report.add_argument("--projects", type=Path, default=Path.home() / ".claude/projects")
    args = parser.parse_args()
    try:
        if args.action == "guard":
            return guard()
        if args.action == "run":
            if not math.isfinite(args.timeout) or args.timeout <= 0:
                raise ValueError("timeout must be positive")
            return quiet_run(args)
        if not args.projects.is_dir():
            raise ValueError(f"projects directory does not exist: {args.projects}")
        return usage_report(args)
    except (ValueError, OSError) as error:
        print(f"claude-usage: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
