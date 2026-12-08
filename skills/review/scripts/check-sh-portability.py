#!/usr/bin/env python3
"""Flag bashisms in shell code that runs under POSIX `sh`.

Why: `sh` is dash on Debian/Ubuntu images and busybox on Alpine. Code written and tested in an
interactive bash (`[[ ]]`, `<<<`, arrays, `source`, `function f`) passes review and local runs,
then fails only in CI, in a container build, or in CodeBuild, where the interpreter is `sh`.

What counts as "runs under sh":
- files whose shebang is sh, dash, ash, or busybox sh (any extension);
- AWS CodeBuild buildspecs (`buildspec*.yml`), whose `commands` run with sh unless `env.shell: bash`;
- Dockerfile shell-form `RUN` instructions (`/bin/sh -c`) unless a `SHELL` switched to bash;
- GitHub Actions `run:` steps with `shell: sh` (or `defaults.run.shell: sh`);
- `sh -c '...'` strings inside any YAML file (Compose `command:`, Kubernetes args, CI scripts).

Engine: `shellcheck -s sh` (portability codes only), else `checkbashisms`, else a built-in regex
fallback. The fallback prints a warning so a reviewer knows the check was degraded.

Usage:
  check-sh-portability.py --range BASE HEAD [--repo DIR]   # changed files between two commits
  check-sh-portability.py FILE [FILE ...]                   # files on disk

Exit codes: 0 no findings, 1 findings, 2 usage or Git error.
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

SH_SHEBANG = re.compile(r"^#!\s*(/usr)?/bin/(env\s+)?(sh|dash|ash)\b|^#!\s*\S*busybox\s+sh\b")
PORTABILITY_CODES = {2039, 2112, 2113}
FALLBACK_RULES = [
    (re.compile(r"<<<"), "here-string (<<<) is not POSIX; use a heredoc or printf | cmd"),
    (re.compile(r"(^|[\s;&|!(])\[\[\s"), "[[ ]] is not POSIX; use [ ] or case"),
    (re.compile(r"(^|[\s;])[A-Za-z_][A-Za-z0-9_]*=\("), "arrays are not POSIX"),
    (re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\[|\bdeclare\s+-[aA]\b"), "arrays are not POSIX"),
    (re.compile(r"(^|[\s;])function\s+[A-Za-z_]"), "'function' keyword is not POSIX; use name() { ...; }"),
    (re.compile(r"(^|[\s;&|])source\s"), "'source' is not POSIX; use ."),
    (re.compile(r"(^|[\s=(])\$'"), "$'...' quoting is not POSIX"),
    (re.compile(r"&>"), "&> is not POSIX; use >file 2>&1"),
    (re.compile(r"\[\s[^]]*\s==\s"), "== in [ ] is not POSIX; use ="),
    (re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*(//?|:[0-9]|: -)"), "${var//...} and ${var:n} are not POSIX"),
    (re.compile(r"(^|[\s;])(pushd|popd)\b"), "pushd/popd are not POSIX"),
]


@dataclass
class Snippet:
    """Shell code extracted from a file; `lines[i]` is the source line of snippet line i+1."""

    path: str
    context: str
    code: str
    lines: list[int]


def leading_spaces(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def unquote_yaml(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        inner = value[1:-1]
        return inner.replace("''", "'") if value[0] == "'" else inner.replace('\\"', '"')
    return value


def yaml_block(lines: list[str], index: int, value: str, owner_indent: int) -> tuple[str, list[int], int]:
    """Read a YAML scalar that starts at `lines[index]` with text `value` after the key.

    Returns the code, the 1-based source line of each code line, and the next index to read.
    Block scalars (`|`, `>`, with chomping/indent indicators) take the following deeper lines.
    """
    if re.match(r"^[|>][+-]?[0-9]?\s*(#.*)?$", value.strip()):
        body: list[str] = []
        numbers: list[int] = []
        j = index + 1
        block_indent = None
        while j < len(lines):
            line = lines[j]
            if line.strip() == "":
                body.append("")
                numbers.append(j + 1)
                j += 1
                continue
            indent = leading_spaces(line)
            if indent <= owner_indent:
                break
            block_indent = indent if block_indent is None else block_indent
            body.append(line[block_indent:])
            numbers.append(j + 1)
            j += 1
        while body and body[-1] == "":
            body.pop()
            numbers.pop()
        return "\n".join(body), numbers, j
    return unquote_yaml(value), [index + 1], index + 1


def snippets_from_buildspec(path: str, text: str) -> list[Snippet]:
    if re.search(r"^\s+shell:\s*['\"]?(/bin/)?bash\b", text, re.M):
        return []
    lines = text.splitlines()
    snippets: list[Snippet] = []
    i = 0
    while i < len(lines):
        match = re.match(r"^(\s*)commands:\s*$", lines[i])
        if not match:
            i += 1
            continue
        key_indent = len(match.group(1))
        i += 1
        while i < len(lines):
            line = lines[i]
            if not line.strip() or line.lstrip().startswith("#"):
                i += 1
                continue
            item = re.match(r"^(\s*)-\s?(.*)$", line)
            if leading_spaces(line) < key_indent or (not item and leading_spaces(line) <= key_indent):
                break
            if not item:
                i += 1  # continuation of a multi-line plain scalar; keep scanning the list
                continue
            code, numbers, i = yaml_block(lines, i, item.group(2), len(item.group(1)))
            snippets.append(Snippet(path, "buildspec command", code, numbers))
    return snippets


def snippets_from_dockerfile(path: str, text: str) -> list[Snippet]:
    lines = text.splitlines()
    snippets: list[Snippet] = []
    shell_is_sh = True
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if re.match(r"^FROM\s", stripped, re.I):
            shell_is_sh = True  # each stage starts with the default /bin/sh -c
            i += 1
            continue
        shell = re.match(r"^SHELL\s+\[\s*\"([^\"]+)\"", stripped, re.I)
        if shell:
            shell_is_sh = bool(re.search(r"(^|/)(sh|dash|ash)$", shell.group(1)))
            i += 1
            continue
        run = re.match(r"^RUN\s+(.*)$", stripped, re.I)
        if not run:
            i += 1
            continue
        start = i
        body = run.group(1)
        parts = [body]
        numbers = [i + 1]
        while parts[-1].rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            if lines[i].strip().startswith("#"):
                continue
            parts.append(lines[i])
            numbers.append(i + 1)
        i += 1
        first = re.sub(r"^(--\S+\s+)+", "", parts[0])
        if re.match(r'^\[\s*"', first):
            continue  # exec form (JSON array) runs no shell
        heredoc = re.match(r"^<<-?\s*['\"]?(\w+)['\"]?\s*$", first)
        if heredoc:
            delimiter = heredoc.group(1)
            parts, numbers = [], []
            while i < len(lines) and lines[i].strip() != delimiter:
                parts.append(lines[i])
                numbers.append(i + 1)
                i += 1
            i += 1
        else:
            parts[0] = first
        if shell_is_sh:
            snippets.append(Snippet(path, f"Dockerfile RUN (line {start + 1})", "\n".join(parts), numbers))
    return snippets


def workflow_default_is_sh(lines: list[str]) -> bool:
    """True when the top-level `defaults.run.shell` is sh. Line-based: no backtracking regex."""
    in_defaults = in_run = False
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = leading_spaces(line)
        if indent == 0:
            in_defaults = line.split("#", 1)[0].strip() == "defaults:"
            in_run = False
            continue
        if not in_defaults:
            continue
        key = line.strip()
        if key.startswith("run:"):
            in_run = True
            continue
        match = re.match(r"^shell:\s*['\"]?([^'\"#]+)", key)
        if in_run and match:
            return match.group(1).strip() in {"sh", "sh -e {0}"}
    return False


def snippets_from_yaml(path: str, text: str) -> list[Snippet]:
    lines = text.splitlines()
    snippets: list[Snippet] = []
    workflow = "/.github/workflows/" in "/" + path
    default_sh = workflow_default_is_sh(lines)
    for i, line in enumerate(lines):
        # `sh -c "..."` / `sh -c '...'` on one line, in any YAML.
        for match in re.finditer(r"\bsh\s+-c\s+(\"(?:[^\"\\]|\\.)*\"|'[^']*')", line):
            snippets.append(Snippet(path, "sh -c string", unquote_yaml(match.group(1)), [i + 1]))
        if not workflow:
            continue
        run = re.match(r"^(\s*)(-\s+)?run:\s*(.*)$", line)
        if not run:
            continue
        key_indent = len(run.group(1)) + len(run.group(2) or "")
        # The step spans from its list item to the next line at or above the item's indent.
        step_start = i
        while step_start > 0 and not re.match(r"^\s*-\s", lines[step_start]):
            step_start -= 1
        item_indent = leading_spaces(lines[step_start])
        step_end = i + 1
        while step_end < len(lines) and (
            not lines[step_end].strip() or leading_spaces(lines[step_end]) > item_indent
        ):
            step_end += 1
        step = "\n".join(lines[step_start:step_end])
        shell = re.search(r"^\s*shell:\s*(\S+)", step, re.M)
        uses_sh = shell.group(1) in {"sh", "sh -e {0}"} if shell else default_sh
        if not uses_sh:
            continue
        code, numbers, _ = yaml_block(lines, i, run.group(3), key_indent)
        snippets.append(Snippet(path, "workflow run (shell: sh)", code, numbers))
    return snippets


def extract(path: str, text: str) -> list[Snippet]:
    name = PurePosixPath(path).name
    first_line = text.splitlines()[0] if text else ""
    if SH_SHEBANG.match(first_line):
        return [Snippet(path, "sh script", text, list(range(1, len(text.splitlines()) + 1)))]
    if fnmatch.fnmatch(name, "buildspec*.yml") or fnmatch.fnmatch(name, "buildspec*.yaml"):
        return snippets_from_buildspec(path, text)
    if name == "Dockerfile" or name.startswith("Dockerfile.") or name.lower().endswith(".dockerfile"):
        return snippets_from_dockerfile(path, text)
    if name.endswith((".yml", ".yaml")):
        return snippets_from_yaml(path, text)
    return []


def run_shellcheck(snippet: Snippet, file: Path) -> list[str]:
    result = subprocess.run(
        ["shellcheck", "-s", "sh", "-f", "gcc", "-S", "warning", str(file)], capture_output=True, text=True
    )
    # shellcheck: 0 clean, 1 issues found; anything else means it could not check the snippet.
    if result.returncode not in (0, 1):
        raise RuntimeError(f"shellcheck failed (exit {result.returncode}): {result.stderr.strip()[:300]}")
    findings = []
    for line in result.stdout.splitlines():
        match = re.match(r"^.*?:(\d+):\d+: \w+: (.*) \[SC(\d+)\]$", line)
        if not match:
            continue
        code = int(match.group(3))
        if 1000 <= code < 2000:
            # A parse error stops shellcheck from analyzing the rest of the snippet: say so.
            location = report(snippet, int(match.group(1)) - 1, f"SC{code}: {match.group(2)}")
            print(f"warning: could not fully check {location}; review it by hand", file=sys.stderr)
            continue
        if not (3000 <= code < 4000 or code in PORTABILITY_CODES):
            continue
        findings.append(report(snippet, int(match.group(1)) - 1, f"SC{code}: {match.group(2)}"))
    return findings


def run_checkbashisms(snippet: Snippet, file: Path) -> list[str]:
    result = subprocess.run(["checkbashisms", "-f", str(file)], capture_output=True, text=True)
    # checkbashisms: 0 clean, 1 bashisms found; anything else is a failure to check.
    if result.returncode not in (0, 1):
        raise RuntimeError(f"checkbashisms failed (exit {result.returncode}): {result.stderr.strip()[:300]}")
    findings = []
    for line in (result.stdout + result.stderr).splitlines():
        match = re.match(r"^possible bashism in .* line (\d+) \((.*)\):", line)
        if match:
            findings.append(report(snippet, int(match.group(1)) - 1, f"checkbashisms: {match.group(2)}"))
    return findings


def run_fallback(snippet: Snippet) -> list[str]:
    findings = []
    in_single_quote_heredoc = None
    for offset, line in enumerate(snippet.code.splitlines()):
        stripped = line.strip()
        if in_single_quote_heredoc:
            if stripped == in_single_quote_heredoc:
                in_single_quote_heredoc = None
            continue
        heredoc = re.search(r"<<-?\s*'(\w+)'", line)
        if heredoc:
            in_single_quote_heredoc = heredoc.group(1)
        if stripped.startswith("#"):
            continue
        for pattern, message in FALLBACK_RULES:
            if pattern.search(line):
                findings.append(report(snippet, offset, f"bashism: {message}"))
                break
    return findings


def report(snippet: Snippet, offset: int, message: str) -> str:
    line = snippet.lines[min(max(offset, 0), len(snippet.lines) - 1)] if snippet.lines else 1
    return f"{snippet.path}:{line}: {message} [{snippet.context}]"


def changed_files(repo: Path, base: str, head: str) -> tuple[list[tuple[str, str]], dict[str, set[int]]]:
    """Return `(path, content at head)` for files changed since the merge base, and added lines.

    Diffing from the merge base (three-dot semantics) keeps files changed only on the base branch
    out of the result. Added line numbers let findings be limited to lines this change touched,
    so editing one line of a legacy script does not report its old bashisms.
    """

    def run(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True)

    merge_base = run("merge-base", base, head)
    start = merge_base.stdout.decode().strip() if merge_base.returncode == 0 else base
    # --name-status -M pairs a rename with its old path, so only lines changed by the rename count.
    names = run("diff", "-z", "-M", "--name-status", "--diff-filter=ACMR", start, head)
    if names.returncode != 0:
        raise RuntimeError(names.stderr.decode(errors="replace").strip() or "git diff failed")
    entries = names.stdout.decode("utf-8", errors="replace").split("\0")
    pairs: list[tuple[str, str]] = []
    index = 0
    while index < len(entries) and entries[index]:
        status = entries[index]
        if status.startswith(("R", "C")):
            pairs.append((entries[index + 1], entries[index + 2]))
            index += 3
        else:
            pairs.append((entries[index + 1], entries[index + 1]))
            index += 2
    files = []
    added: dict[str, set[int]] = {}
    for old_name, name in pairs:
        shown = run("show", f"{head}:{name}")
        if shown.returncode != 0:
            raise RuntimeError(f"git show {head}:{name} failed: {shown.stderr.decode(errors='replace').strip()}")
        if b"\0" in shown.stdout[:8000]:
            continue  # binary file
        files.append((name, shown.stdout.decode("utf-8", errors="replace")))
        diff = run("diff", "-U0", "-M", start, head, "--", old_name, name)
        if diff.returncode != 0:
            raise RuntimeError(f"git diff for {name} failed: {diff.stderr.decode(errors='replace').strip()}")
        hunks = diff.stdout.decode("utf-8", errors="replace")
        lines: set[int] = set()
        for match in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", hunks, re.M):
            first, count = int(match.group(1)), int(match.group(2) or "1")
            lines.update(range(first, first + count))
        added[name] = lines
    return files, added


def run() -> int:
    parser = argparse.ArgumentParser(description="Flag bashisms in shell code that runs under POSIX sh.")
    parser.add_argument("--range", nargs=2, metavar=("BASE", "HEAD"), help="check files changed between two commits")
    parser.add_argument("--repo", default=".", help="repository for --range (default: current directory)")
    parser.add_argument("--engine", choices=["auto", "shellcheck", "checkbashisms", "builtin"], default="auto")
    parser.add_argument("--all-lines", action="store_true", help="with --range, report findings on unchanged lines too")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args()
    if bool(args.range) == bool(args.files):
        parser.error("pass either --range BASE HEAD or one or more files")

    try:
        added_lines: dict[str, set[int]] | None = None
        if args.range:
            sources, added_lines = changed_files(Path(args.repo), *args.range)
        else:
            sources = []
            for name in args.files:
                try:
                    sources.append((name, Path(name).read_text(encoding="utf-8", errors="replace")))
                except OSError as error:
                    print(f"check-sh-portability: cannot read {name}: {error}", file=sys.stderr)
                    return 2
    except RuntimeError as error:
        print(f"check-sh-portability: {error}", file=sys.stderr)
        return 2

    snippets = [snippet for name, text in sources for snippet in extract(name, text) if snippet.code.strip()]
    if not snippets:
        return 0

    engine = args.engine
    if engine == "auto":
        engine = "shellcheck" if shutil.which("shellcheck") else "checkbashisms" if shutil.which("checkbashisms") else "builtin"
        if engine == "builtin":
            print(
                "warning: shellcheck and checkbashisms are not installed; using the built-in bashism patterns "
                "(degraded: install shellcheck for a full check)",
                file=sys.stderr,
            )
    elif not shutil.which(engine) and engine != "builtin":
        print(f"check-sh-portability: {engine} is not installed", file=sys.stderr)
        return 2

    findings: list[str] = []
    with tempfile.TemporaryDirectory() as scratch:
        for index, snippet in enumerate(snippets):
            if engine == "builtin":
                findings.extend(run_fallback(snippet))
                continue
            code = snippet.code
            # A shebang keeps both engines in sh mode; the offset is removed from line numbers.
            if not SH_SHEBANG.match(code.splitlines()[0] if code else ""):
                snippet = Snippet(snippet.path, snippet.context, "#!/bin/sh\n" + code, [snippet.lines[0]] + snippet.lines)
            file = Path(scratch) / f"snippet-{index}.sh"
            file.write_text(snippet.code + "\n", encoding="utf-8")
            findings.extend(run_shellcheck(snippet, file) if engine == "shellcheck" else run_checkbashisms(snippet, file))

    if added_lines is not None and not args.all_lines:
        findings = [
            finding
            for finding in findings
            if int(finding.split(":", 2)[1]) in added_lines.get(finding.split(":", 2)[0], set())
        ]
    for finding in findings:
        print(finding)
    return 1 if findings else 0


def main() -> int:
    """Exit 2 on unexpected errors, so a crash is never reported as bashism findings (exit 1)."""
    try:
        return run()
    except Exception as error:  # noqa: BLE001 - every unexpected failure becomes exit 2
        print(f"check-sh-portability: unexpected error: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
