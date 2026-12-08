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
    (re.compile(r"\[\["), "[[ ]] is not POSIX; use [ ] or case"),
    (re.compile(r"(^|[\s;])[A-Za-z_][A-Za-z0-9_]*=\("), "arrays are not POSIX"),
    (re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\[|\bdeclare\s+-[aA]\b"), "arrays are not POSIX"),
    (re.compile(r"(^|[\s;])function\s+[A-Za-z_]"), "'function' keyword is not POSIX; use name() { ...; }"),
    (re.compile(r"(^|[\s;&|])source\s"), "'source' is not POSIX; use ."),
    (re.compile(r"\$'"), "$'...' quoting is not POSIX"),
    (re.compile(r"&>"), "&> is not POSIX; use >file 2>&1"),
    (re.compile(r"\[\s[^]]*\s==\s"), "== in [ ] is not POSIX; use ="),
    (re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*(//?|:[0-9-])"), "${var//...} and ${var:n} are not POSIX"),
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
            if leading_spaces(line) < key_indent or not item:
                break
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
        if first.startswith("["):
            continue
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


def snippets_from_yaml(path: str, text: str) -> list[Snippet]:
    lines = text.splitlines()
    snippets: list[Snippet] = []
    workflow = "/.github/workflows/" in "/" + path
    default_sh = bool(re.search(r"^defaults:\s*\n\s+run:\s*\n(\s+.*\n)*?\s+shell:\s*sh\b", text, re.M))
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
    findings = []
    for line in result.stdout.splitlines():
        match = re.match(r"^.*?:(\d+):\d+: \w+: (.*) \[SC(\d+)\]$", line)
        if not match:
            continue
        code = int(match.group(3))
        if not (3000 <= code < 4000 or code in PORTABILITY_CODES):
            continue
        findings.append(report(snippet, int(match.group(1)) - 1, f"SC{code}: {match.group(2)}"))
    return findings


def run_checkbashisms(snippet: Snippet, file: Path) -> list[str]:
    result = subprocess.run(["checkbashisms", "-f", str(file)], capture_output=True, text=True)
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


def changed_files(repo: Path, base: str, head: str) -> list[tuple[str, str]]:
    names = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", "--diff-filter=ACMR", base, head],
        capture_output=True,
        text=True,
    )
    if names.returncode != 0:
        raise RuntimeError(names.stderr.strip() or "git diff failed")
    files = []
    for name in names.stdout.splitlines():
        shown = subprocess.run(["git", "-C", str(repo), "show", f"{head}:{name}"], capture_output=True)
        if shown.returncode == 0 and b"\0" not in shown.stdout[:8000]:
            files.append((name, shown.stdout.decode("utf-8", errors="replace")))
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description="Flag bashisms in shell code that runs under POSIX sh.")
    parser.add_argument("--range", nargs=2, metavar=("BASE", "HEAD"), help="check files changed between two commits")
    parser.add_argument("--repo", default=".", help="repository for --range (default: current directory)")
    parser.add_argument("--engine", choices=["auto", "shellcheck", "checkbashisms", "builtin"], default="auto")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args()
    if bool(args.range) == bool(args.files):
        parser.error("pass either --range BASE HEAD or one or more files")

    try:
        if args.range:
            sources = changed_files(Path(args.repo), *args.range)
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

    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
