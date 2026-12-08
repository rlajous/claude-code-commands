#!/usr/bin/env python3
"""PreToolUse guard that blocks `rm` when a path argument expands an unguarded shell variable.

Why: `rm -rf $DIR/*` with an empty or unset DIR becomes `rm -rf /*`. Agents run many shell
commands with variables they set a few lines earlier, sometimes in another tool call where the
variable no longer exists. `"${DIR:?}"` makes the shell abort when DIR is empty or unset, so it is
the only variable form this guard accepts.

Contract (shared by Claude Code and Codex): read the hook JSON on stdin, inspect
`tool_input.command`, and exit 2 with the reason on stderr to block the call. Exit 0 allows it.
Malformed input exits 1, a non-blocking hook error, so a broken payload never silently passes
as "checked".

Opt out per project with `safe-rm: false` in `.git-workflow/git-workflow.local.md`, or per session
with `GIT_WORKFLOW_SAFE_RM=off`.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# Wrappers that run the next word as the command (`sudo rm`, `command rm`, `env X=1 rm`).
COMMAND_PREFIXES = {"sudo", "command", "builtin", "exec", "nice", "nohup", "time", "env", "doas"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]")
GUARDED_BRACE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*:?\?")
OPT_OUT = re.compile(r"^\s*safe-rm:\s*false\s*$", re.I | re.M)


class Token:
    """A shell word with its raw text, so quoting context survives tokenization."""

    def __init__(self) -> None:
        self.raw = ""
        # Indexes in `raw` of `$` characters that the shell would expand (not in single quotes,
        # not backslash-escaped).
        self.expansions: list[int] = []

    def __bool__(self) -> bool:
        return bool(self.raw)


def split_commands(command: str) -> list[list[Token]]:
    """Split a Bash command line into simple commands made of raw tokens.

    Splits on `;`, `&`, `|`, newlines, and parentheses outside quotes, skips comments, and skips
    heredoc bodies so text written into a file (`cat <<EOF ... rm $X ... EOF`) is not mistaken
    for a command. This is deliberately a small lexer, not a full parser: it only has to find
    the words of each `rm` invocation.
    """
    commands: list[list[Token]] = []
    current: list[Token] = []
    token = Token()
    pending_heredocs: list[tuple[str, bool]] = []
    i = 0
    n = len(command)

    def end_token() -> None:
        nonlocal token
        if token:
            current.append(token)
        token = Token()

    def end_command() -> None:
        nonlocal current
        end_token()
        if current:
            commands.append(current)
        current = []

    while i < n:
        ch = command[i]
        if ch == "\\" and i + 1 < n:
            if command[i + 1] == "\n":
                i += 2
                continue
            token.raw += command[i : i + 2]
            i += 2
            continue
        if ch == "'":
            end = command.find("'", i + 1)
            end = n if end == -1 else end
            token.raw += command[i : end + 1]
            i = end + 1
            continue
        if ch == '"':
            token.raw += ch
            i += 1
            while i < n and command[i] != '"':
                if command[i] == "\\" and i + 1 < n:
                    token.raw += command[i : i + 2]
                    i += 2
                    continue
                if command[i] == "$":
                    token.expansions.append(len(token.raw))
                token.raw += command[i]
                i += 1
            token.raw += '"' if i < n else ""
            i += 1
            continue
        if ch == "$":
            token.expansions.append(len(token.raw))
            # Keep `$(...)`, `${...}` and `$((...))` inside one word.
            if i + 1 < n and command[i + 1] in "({":
                close = ")" if command[i + 1] == "(" else "}"
                depth = 0
                j = i + 1
                while j < n:
                    if command[j] == command[i + 1]:
                        depth += 1
                    elif command[j] == close:
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                token.raw += command[i : j + 1]
                i = j + 1
                continue
            token.raw += ch
            i += 1
            continue
        if ch == "#" and not token:
            end = command.find("\n", i)
            i = n if end == -1 else end
            continue
        if ch == "<" and command.startswith("<<", i) and not command.startswith("<<<", i):
            end_token()
            j = i + 2
            strip_tabs = j < n and command[j] == "-"
            if strip_tabs:
                j += 1
            while j < n and command[j] in " \t":
                j += 1
            k = j
            while k < n and command[k] not in " \t\n;&|<>()":
                k += 1
            delimiter = command[j:k].strip("'\"").replace("\\", "")
            if delimiter:
                pending_heredocs.append((delimiter, strip_tabs))
            i = k
            continue
        if ch == "\n":
            end_command()
            i += 1
            # Skip heredoc bodies that start after this line.
            for delimiter, strip_tabs in pending_heredocs:
                while i < n:
                    end = command.find("\n", i)
                    line = command[i:] if end == -1 else command[i:end]
                    i = n if end == -1 else end + 1
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                        break
            pending_heredocs = []
            continue
        if ch in ";&|()":
            end_command()
            i += 1
            continue
        if ch in " \t":
            end_token()
            i += 1
            continue
        token.raw += ch
        i += 1
    end_command()
    return commands


def unguarded_expansions(token: Token) -> list[str]:
    """Return the variable expansions in `token` that are not `${NAME:?}` / `${NAME?}`."""
    problems = []
    for index in token.expansions:
        rest = token.raw[index + 1 :]
        if rest.startswith("(") or rest == "" or rest.startswith('"'):
            # Command substitution or a literal `$`: not a variable expansion.
            continue
        if rest.startswith("{"):
            close = rest.find("}")
            inner = rest[1:close] if close != -1 else rest[1:]
            if GUARDED_BRACE.match(inner):
                continue
            problems.append("${" + inner + "}")
            continue
        match = NAME.match(rest)
        # `$$` (the shell PID) is never empty, so `rm /tmp/x.$$` is safe.
        if match and match.group(0) != "$":
            problems.append("$" + match.group(0))
    return problems


def rm_arguments(words: list[Token]) -> list[Token] | None:
    """Return the words after `rm` when this simple command runs rm, else None."""
    index = 0
    while index < len(words):
        word = words[index].raw
        if ASSIGNMENT.match(word):
            index += 1
            continue
        if word in COMMAND_PREFIXES:
            index += 1
            # Skip wrapper options such as `sudo -n` or `nice -n 10`.
            while index < len(words) and words[index].raw.startswith("-"):
                index += 1
            continue
        break
    if index >= len(words):
        return None
    name = words[index].raw.strip("'\"")
    if name.startswith("\\"):
        name = name[1:]
    if os.path.basename(name) != "rm":
        return None
    return words[index + 1 :]


def find_violations(command: str) -> list[tuple[str, list[str]]]:
    """Return `(word, unguarded expansions)` for every risky rm argument in `command`."""
    violations = []
    for words in split_commands(command):
        arguments = rm_arguments(words)
        if arguments is None:
            continue
        end_of_options = False
        for word in arguments:
            if not end_of_options and word.raw == "--":
                end_of_options = True
                continue
            if not end_of_options and word.raw.startswith("-") and not word.expansions:
                continue
            problems = unguarded_expansions(word)
            if problems:
                violations.append((word.raw, problems))
    return violations


def opted_out(cwd: str) -> bool:
    if os.environ.get("GIT_WORKFLOW_SAFE_RM", "").lower() in {"off", "0", "false"}:
        return True
    for relative in (".git-workflow/git-workflow.local.md", ".claude/git-workflow.local.md"):
        path = Path(cwd or ".") / relative
        try:
            if path.is_file():
                return bool(OPT_OUT.search(path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return False


def suggestion(word: str, problems: list[str]) -> str:
    """Rewrite `word` with each unguarded expansion as `${NAME:?}`, quoting it if needed."""
    fixed = word
    quoted = '"' in word
    for problem in problems:
        name = problem.strip("${}")
        name = re.match(r"[A-Za-z_][A-Za-z0-9_]*|.", name).group(0)
        guarded = "${" + name + ":?}"
        fixed = fixed.replace(problem, guarded if quoted else f'"{guarded}"', 1)
    return fixed


def main() -> int:
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise TypeError("root must be an object")
        tool_input = data.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            raise TypeError("tool_input must be an object")
        command = tool_input.get("command", "")
        cwd = data.get("cwd", "") or ""
        if not isinstance(command, str) or not isinstance(cwd, str):
            raise TypeError("cwd and tool_input.command must be strings")
    except (json.JSONDecodeError, TypeError) as error:
        print(f"git-workflow safe-rm hook: invalid hook input: {error}", file=sys.stderr)
        return 1

    if "rm" not in command or opted_out(cwd):
        return 0
    violations = find_violations(command)
    if not violations:
        return 0

    lines = ["Blocked by git-workflow safe-rm: `rm` with an unguarded variable in its path."]
    for word, problems in violations:
        lines.append(f"  {word}  ->  {', '.join(problems)} may be empty or unset")
        lines.append(f"  use: {suggestion(word, problems)}")
    lines.append(
        'Use "${VAR:?}" so the shell aborts when VAR is empty or unset, or write the literal path. '
        "Opt out with `safe-rm: false` in .git-workflow/git-workflow.local.md."
    )
    print("\n".join(lines), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
