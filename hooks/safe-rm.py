#!/usr/bin/env python3
"""PreToolUse guard that blocks `rm` when a path argument expands an unguarded shell variable.

Why: `rm -rf $DIR/*` with an empty or unset DIR becomes `rm -rf /*`. Agents run many shell
commands with variables they set a few lines earlier, sometimes in another tool call where the
variable no longer exists. `"${DIR:?}"` makes the shell abort when DIR is empty or unset, so it is
the guard this hook asks for. `${DIR:-/literal}` (a non-empty literal default) is also accepted,
because it can never expand to nothing.

Contract (shared by Claude Code and Codex): read the hook JSON on stdin, inspect
`tool_input.command`, and exit 2 with the reason on stderr to block the call. Exit 0 allows it.
A malformed payload exits 1: a non-blocking hook error, reported on stderr. That is deliberately
fail-open, so a host payload change cannot block every Bash call. An rm command that the guard
fails to analyze is blocked (fail-closed).

Opt out per project with `safe-rm: false` in `.git-workflow/git-workflow.local.md` (found from the
working directory upward), or per session with `GIT_WORKFLOW_SAFE_RM=off`.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# Words that run a later word as the command (`sudo -u root rm`, `timeout 5 rm`, `env X=1 rm`,
# `find . -exec rm`).
# Their options may take values, so the guard looks for the first later word that is `rm`.
WRAPPERS = {
    "sudo", "doas", "command", "builtin", "exec", "nice", "nohup", "time", "env", "timeout",
    "xargs", "ionice", "stdbuf", "busybox", "chrt", "setsid", "unbuffer", "find",
}
# Shell keywords that can precede a command in the same simple command after splitting on `;`.
KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}"}
SHELLS = {"sh", "bash", "zsh", "dash", "ash", "ksh"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]")
GUARDED_BRACE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*:\?")
LITERAL_DEFAULT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*:[-=]([^$`]+)$")
REDIRECT = re.compile(r"^[0-9]*(>>?|<<?|&>>?|>&|<&|>\|)")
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


def substitution_end(command: str, start: int) -> int:
    """Return the index of the `)` closing the `$(` at `start`.

    Skips quoted text and heredoc bodies inside the substitution, so the common
    `"$(cat <<'EOF' ... EOF\n)"` commit-message form is one word, whatever its body contains.
    """
    i = start + 2
    depth = 1
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "'":
            end = command.find("'", i + 1)
            i = n if end == -1 else end + 1
            continue
        if ch == '"':
            j = i + 1
            while j < n and command[j] != '"':
                j += 2 if command[j] == "\\" else 1
            i = j + 1
            continue
        heredoc = re.match(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n", command[i:])
        if heredoc:
            delimiter = heredoc.group(1)
            body_start = i + heredoc.end()
            end = re.search(r"^[ \t]*" + re.escape(delimiter) + r"[ \t]*$", command[body_start:], re.M)
            i = n if end is None else body_start + end.end()
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n - 1


def split_commands(command: str) -> tuple[list[list[Token]], list[str]]:
    """Split a Bash command line into simple commands made of raw tokens.

    Splits on `;`, `&`, `|`, newlines, and parentheses outside quotes and skips comments. Heredoc
    bodies are skipped (text written into a file is not a command) unless the heredoc feeds a
    shell (`bash <<EOF`), in which case the body is returned as a nested script to scan. This is
    deliberately a small lexer, not a full parser: it only has to find the words of each `rm`.
    """
    commands: list[list[Token]] = []
    nested: list[str] = []
    current: list[Token] = []
    token = Token()
    pending_heredocs: list[tuple[str, bool, bool]] = []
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
                if command.startswith("$(", i):
                    end = substitution_end(command, i)
                    nested.append(command[i + 2 : end])
                    token.raw += command[i : end + 1]
                    i = end + 1
                    continue
                if command[i] == "`":
                    end = command.find("`", i + 1)
                    end = n - 1 if end == -1 else end
                    nested.append(command[i + 1 : end])
                    token.raw += command[i : end + 1]
                    i = end + 1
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
            if command.startswith("$(", i):
                end = substitution_end(command, i)
                nested.append(command[i + 2 : end])
                token.raw += command[i : end + 1]
                i = end + 1
                continue
            if command.startswith("${", i):
                end = command.find("}", i)
                end = n - 1 if end == -1 else end
                token.raw += command[i : end + 1]
                i = end + 1
                continue
            token.raw += ch
            i += 1
            continue
        if ch == "`":
            end = command.find("`", i + 1)
            end = n - 1 if end == -1 else end
            nested.append(command[i + 1 : end])
            token.raw += command[i : end + 1]
            i = end + 1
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
            first = os.path.basename(current[0].raw.strip("'\"")) if current else ""
            if delimiter:
                pending_heredocs.append((delimiter, strip_tabs, first in SHELLS))
            i = k
            continue
        if ch == "\n":
            end_command()
            i += 1
            for delimiter, strip_tabs, feeds_shell in pending_heredocs:
                body: list[str] = []
                while i < n:
                    end = command.find("\n", i)
                    line = command[i:] if end == -1 else command[i:end]
                    i = n if end == -1 else end + 1
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                        break
                    body.append(line)
                if feeds_shell:
                    nested.append("\n".join(body))
            pending_heredocs = []
            continue
        if ch == "&" and token.raw.endswith((">", "<")):
            token.raw += ch  # `2>&1`, `<&3`: part of a redirect, not a separator.
            i += 1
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
    return commands, nested


def unguarded_expansions(token: Token) -> list[str]:
    """Return the variable expansions in `token` that can expand to nothing."""
    problems = []
    for index in token.expansions:
        rest = token.raw[index + 1 :]
        if rest.startswith("(") or rest == "" or rest.startswith('"'):
            # Command substitution or a literal `$`: not a variable expansion.
            continue
        if rest.startswith("{"):
            close = rest.find("}")
            inner = rest[1:close] if close != -1 else rest[1:]
            if GUARDED_BRACE.match(inner) or LITERAL_DEFAULT.match(inner):
                continue
            problems.append("${" + inner + "}")
            continue
        match = NAME.match(rest)
        # `$$` (the shell PID) is never empty, so `rm /tmp/x.$$` is safe.
        if match and match.group(0) != "$":
            problems.append("$" + match.group(0))
    return problems


def bare(word: Token) -> str:
    name = word.raw.strip("'\"")
    return os.path.basename(name[1:] if name.startswith("\\") else name)


def rm_arguments(words: list[Token]) -> list[Token] | None:
    """Return the words after `rm` when this simple command runs rm, else None."""
    index = 0
    while index < len(words) and (ASSIGNMENT.match(words[index].raw) or words[index].raw in KEYWORDS):
        index += 1
    if index >= len(words):
        return None
    if bare(words[index]) in WRAPPERS:
        for later in range(index + 1, len(words)):
            if bare(words[later]) == "rm":
                return words[later + 1 :]
        return None
    if bare(words[index]) != "rm":
        return None
    return words[index + 1 :]


def unquote(raw: str) -> str:
    """Remove one level of shell quoting and escaping, as the shell does before running a word."""
    out = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "'":
            end = raw.find("'", i + 1)
            end = n if end == -1 else end
            out.append(raw[i + 1 : end])
            i = end + 1
        elif ch == '"':
            i += 1
            while i < n and raw[i] != '"':
                if raw[i] == "\\" and i + 1 < n and raw[i + 1] in '$`"\\\n':
                    out.append(raw[i + 1])
                    i += 2
                    continue
                out.append(raw[i])
                i += 1
            i += 1
        elif ch == "\\" and i + 1 < n:
            out.append(raw[i + 1])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def nested_scripts(words: list[Token]) -> list[str]:
    """Return strings a command runs as shell code: `bash -c "..."`, `eval "..."`."""
    index = 0
    while index < len(words) and (ASSIGNMENT.match(words[index].raw) or words[index].raw in KEYWORDS):
        index += 1
    if index >= len(words):
        return []
    name = bare(words[index])
    if name == "eval":
        return [" ".join(unquote(word.raw) for word in words[index + 1 :])]
    if name in SHELLS:
        for position in range(index + 1, len(words) - 1):
            option = words[position].raw
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", option):
                return [unquote(words[position + 1].raw)]
    return []


MAX_DEPTH = 6


def find_violations(command: str, depth: int = 0) -> list[tuple[str, list[str]]]:
    """Return `(word, unguarded expansions)` for every risky rm argument in `command`.

    Nested code (`$(...)`, backticks, `bash -c`, `eval`, heredocs fed to a shell) is scanned
    recursively. Code nested deeper than MAX_DEPTH that mentions rm is reported rather than
    skipped, so deep nesting cannot be used to slip past the guard.
    """
    violations = []
    commands, nested = split_commands(command)
    for words in commands:
        nested.extend(nested_scripts(words))
        arguments = rm_arguments(words)
        if arguments is None:
            continue
        end_of_options = False
        skip_next = False
        for word in arguments:
            if skip_next:
                skip_next = False
                continue
            redirect = REDIRECT.match(word.raw)
            if redirect:
                # A redirect target is not a path rm deletes; `> file` may also be split.
                skip_next = redirect.end() == len(word.raw)
                continue
            if not end_of_options and word.raw == "--":
                end_of_options = True
                continue
            if not end_of_options and word.raw.startswith("-") and not word.expansions:
                continue
            problems = unguarded_expansions(word)
            if problems:
                violations.append((word.raw, problems))
    for script in nested:
        if "rm" not in script:
            continue
        if depth + 1 >= MAX_DEPTH:
            violations.append((script.strip()[:80], ["nesting too deep to check"]))
            continue
        violations.extend(find_violations(script, depth + 1))
    return violations


def opted_out(cwd: str) -> bool:
    if os.environ.get("GIT_WORKFLOW_SAFE_RM", "").lower() in {"off", "0", "false"}:
        return True
    directory = Path(cwd or ".").resolve()
    for candidate in (directory, *directory.parents):
        for relative in (".git-workflow/git-workflow.local.md", ".claude/git-workflow.local.md"):
            path = candidate / relative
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
        match = re.match(r"[A-Za-z_][A-Za-z0-9_]*|.", name)
        if not match:
            continue
        name = match.group(0)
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
    try:
        violations = find_violations(command)
        rendered = [(word, problems, suggestion(word, problems)) for word, problems in violations]
    except Exception as error:  # noqa: BLE001 - fail closed: an unanalyzable rm command is blocked
        print(
            f"Blocked by git-workflow safe-rm: could not analyze this rm command ({type(error).__name__}: {error}). "
            "Simplify it, or set GIT_WORKFLOW_SAFE_RM=off for this call if it is safe.",
            file=sys.stderr,
        )
        return 2
    if not rendered:
        return 0

    lines = ["Blocked by git-workflow safe-rm: `rm` with an unguarded variable in its path."]
    for word, problems, fixed in rendered:
        if problems == ["nesting too deep to check"]:
            lines.append(f"  {word}  ->  nested more than {MAX_DEPTH} levels deep; flatten it to let the guard check it")
            continue
        lines.append(f"  {word}  ->  {', '.join(problems)} may be empty or unset")
        lines.append(f"  use: {fixed}")
    lines.append(
        'Use "${VAR:?}" so the shell aborts when VAR is empty or unset, or write the literal path. '
        "Opt out with `safe-rm: false` in .git-workflow/git-workflow.local.md."
    )
    print("\n".join(lines), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
