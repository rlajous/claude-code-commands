#!/usr/bin/env python3
"""Detect numbered migrations that collide with the base branch or other open pull requests.

Why: parallel branches (often one per agent worker) each add "the next" migration number. Every
branch passes CI on its own, and the clash shows up only after the second merge, as two `0042_*`
files or a migration that never runs. This check compares the migrations a branch adds with the
base branch and with the files of every other open PR, and suggests the next free number.

Configuration (`.git-workflow/config.yaml`, legacy `.claude/config.yaml`):

    migrations:
      glob: "db/migrations/*.sql"        # or a list: ["a/*.sql", "b/*.ts"]
      numberPattern: "^(\\d+)_"           # regex on the file name; group 1 is the number

CLI flags override the file. With no glob configured the check is a no-op (exit 0).

Exit codes: 0 no collision (or nothing to check), 1 collision found, 2 usage or Git error.
When `gh` is missing or fails, open PRs are skipped with a warning and only the base is checked.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

DEFAULT_PATTERN = r"^(\d+)"


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def read_config(root: Path) -> dict[str, object]:
    """Read the `migrations:` section with a minimal YAML subset (no PyYAML dependency)."""
    for relative in (".git-workflow/config.yaml", ".claude/config.yaml"):
        path = root / relative
        if not path.is_file():
            continue
        values: dict[str, object] = {}
        in_section = False
        list_key = ""
        for raw in path.read_text(encoding="utf-8").splitlines():
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            if not raw.startswith((" ", "\t")):
                in_section = raw.split("#", 1)[0].strip() == "migrations:"
                list_key = ""
                continue
            if not in_section:
                continue
            line = raw.strip()
            if line.startswith("- ") and list_key:
                values.setdefault(list_key, [])
                values[list_key].append(unquote(strip_comment(line[2:])))  # type: ignore[union-attr]
                continue
            key, _, value = line.partition(":")
            value = strip_comment(value)
            if not value:
                list_key = key.strip()
                continue
            list_key = ""
            if value.startswith("[") and value.endswith("]"):
                values[key.strip()] = [unquote(item.strip()) for item in value[1:-1].split(",") if item.strip()]
            else:
                values[key.strip()] = unquote(value)
        return values
    return {}


def strip_comment(value: str) -> str:
    """Drop a trailing `# comment` that is outside quotes."""
    quote = ""
    for index, char in enumerate(value):
        if char in "'\"" and (not quote or quote == char):
            quote = "" if quote else char
        elif char == "#" and not quote and (index == 0 or value[index - 1] in " \t"):
            return value[:index].strip()
    return value.strip()


def unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        if value[0] == '"':
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value[1:-1]
        return value[1:-1]
    return value


def matches(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in globs)


def number_of(path: str, pattern: re.Pattern[str]) -> str | None:
    match = pattern.search(PurePosixPath(path).name)
    if not match:
        return None
    return match.group(1) if match.groups() else match.group(0)


def open_pr_migrations(root: Path, branch: str, globs: list[str], base_paths: set[str]) -> tuple[list[tuple[int, str, str]], str]:
    """Return `(pr number, head branch, path)` for migrations in other open PRs, plus a warning."""
    try:
        result = subprocess.run(
            ["gh", "pr", "list", "--state", "open", "--limit", "200", "--json", "number,headRefName,files"],
            cwd=root,
            capture_output=True,
            text=True,
        )
    except OSError:
        return [], "gh is not installed; open PRs were not checked"
    if result.returncode != 0:
        return [], f"gh pr list failed ({result.stderr.strip() or result.returncode}); open PRs were not checked"
    try:
        prs = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        return [], "gh pr list returned invalid JSON; open PRs were not checked"
    found = []
    for pr in prs:
        if pr.get("headRefName") == branch:
            continue
        for file in pr.get("files") or []:
            path = file.get("path", "")
            if path and path not in base_paths and matches(path, globs):
                found.append((int(pr.get("number", 0)), pr.get("headRefName", ""), path))
    return found, ""


def next_free(numbers: set[str]) -> str:
    """Return max+1, keeping the zero padding of the widest existing number."""
    if not numbers:
        return "1"
    width = max(len(value) for value in numbers)
    return str(max(int(value) for value in numbers) + 1).zfill(width)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", help="base branch or ref (default: origin/<target> or main)")
    parser.add_argument("--glob", action="append", help="migration glob, repeatable (overrides config)")
    parser.add_argument("--pattern", help="regex on the file name; group 1 is the number")
    parser.add_argument("--staged", action="store_true", help="check staged additions instead of BASE...HEAD")
    parser.add_argument("--no-prs", action="store_true", help="skip open pull requests")
    parser.add_argument("--repo", default=".", help="repository path (default: current directory)")
    args = parser.parse_args()

    try:
        root = Path(git(Path(args.repo), "rev-parse", "--show-toplevel").strip())
    except RuntimeError as error:
        print(f"check-migration-numbers: {error}", file=sys.stderr)
        return 2

    config = read_config(root)
    globs = args.glob or config.get("glob") or []
    if isinstance(globs, str):
        globs = [globs]
    disabled = str(config.get("enabled", "true")).lower() == "false" and not args.glob
    if not globs or disabled:
        print("check-migration-numbers: no migrations.glob configured; nothing to check")
        return 0
    try:
        pattern = re.compile(args.pattern or str(config.get("numberPattern") or DEFAULT_PATTERN))
    except re.error as error:
        print(f"check-migration-numbers: invalid numberPattern: {error}", file=sys.stderr)
        return 2

    try:
        base = args.base
        if not base:
            for candidate in ("origin/main", "main", "origin/master", "master"):
                if subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "-q", candidate + "^{commit}"], capture_output=True).returncode == 0:
                    base = candidate
                    break
        if not base:
            print("check-migration-numbers: could not find a base branch; pass --base", file=sys.stderr)
            return 2
        branch = git(root, "branch", "--show-current").strip()
        if args.staged:
            added_output = git(root, "diff", "--cached", "--name-only", "--diff-filter=A")
        else:
            added_output = git(root, "diff", "--name-only", "--diff-filter=A", f"{base}...HEAD")
        base_paths = set(git(root, "ls-tree", "-r", "--name-only", base).splitlines())
    except RuntimeError as error:
        print(f"check-migration-numbers: {error}", file=sys.stderr)
        return 2

    added = [path for path in added_output.splitlines() if matches(path, globs)]
    unnumbered = [path for path in added if number_of(path, pattern) is None]
    added = [path for path in added if path not in unnumbered]
    for path in unnumbered:
        print(f"warning: {path} matches the migration glob but not numberPattern; skipped")
    if not added:
        print("check-migration-numbers: no new numbered migrations")
        return 0

    # number (as int string, so 0042 == 42) -> labels of files that already use it
    taken: dict[str, list[str]] = {}
    raw_numbers: set[str] = set()

    def claim(path: str, label: str) -> None:
        number = number_of(path, pattern)
        if number is not None:
            raw_numbers.add(number)
            taken.setdefault(str(int(number)), []).append(f"{label}: {path}")

    for path in sorted(base_paths):
        if matches(path, globs):
            claim(path, base)

    if not args.no_prs:
        others, warning = open_pr_migrations(root, branch, globs, base_paths)
        if warning:
            print(f"warning: {warning}", file=sys.stderr)
        for pr_number, head, path in others:
            claim(path, f"PR #{pr_number} ({head})")

    mine: dict[str, list[str]] = {}
    for path in added:
        number = number_of(path, pattern) or "0"
        raw_numbers.add(number)
        mine.setdefault(str(int(number)), []).append(path)

    collisions = 0
    for path in added:
        number = str(int(number_of(path, pattern) or "0"))
        clashes = taken.get(number, []) + [f"this branch: {other}" for other in mine[number] if other != path]
        if not clashes:
            print(f"ok: {path} (number {number_of(path, pattern)} is free)")
            continue
        collisions += 1
        free = next_free(raw_numbers)
        raw_numbers.add(free)
        print(f"COLLISION: {path} uses number {number_of(path, pattern)}, also used by:")
        for clash in clashes:
            print(f"  - {clash}")
        print(f"  next free number: {free}")
    if collisions:
        print(f"\n{collisions} migration number collision(s). Renumber before merging.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
