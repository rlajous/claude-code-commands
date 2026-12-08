#!/usr/bin/env python3
"""Append one row to the AI corrections log, never rewriting what is already there.

Why: corrections to agent behavior ("it force-pushed without asking", "it invented a test
result") are only useful if they accumulate into prevention rules. Many agent sessions write to the
same log at once, so this script only ever appends, takes an exclusive lock while writing, and
writes the table header only when the file is new or empty.

Log file precedence: --file, then $AI_CORRECTIONS_FILE, then `aiCorrections.file` in
`.git-workflow/config.yaml` (legacy `.claude/config.yaml`), then
~/.local/share/ceibo-ceo/ai-corrections.md.

Exit codes: 0 appended, 2 usage error (missing field) or the file could not be written.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_FILE = "~/.local/share/ceibo-ceo/ai-corrections.md"
HEADER = (
    "# AI corrections log\n\n"
    "Append-only. One row per correction: what went wrong and how to prevent it next time.\n\n"
    "| Date | Who | What went wrong | Prevention |\n"
    "| --- | --- | --- | --- |\n"
)


class ConfigError(Exception):
    """The project config exists but cannot be read; never fall back to another log silently."""


def configured_file(start: Path) -> str:
    """Read `aiCorrections.file` from the project config without a YAML dependency.

    Tries `.git-workflow/config.yaml`, then the legacy `.claude/config.yaml`, using the first one
    that has an `aiCorrections:` section. Raises ConfigError when a file cannot be read, or when
    the section exists without a parsable `file:` (a typo would otherwise send rows elsewhere).
    """
    try:
        root = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"], capture_output=True, text=True
        ).stdout.strip()
    except OSError:
        root = ""
    base = Path(root) if root else start
    for relative in (".git-workflow/config.yaml", ".claude/config.yaml"):
        path = base / relative
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as error:
            raise ConfigError(f"could not read {path}: {error}") from error
        in_section = found_section = False
        for line in lines:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line.startswith((" ", "\t")):
                in_section = line.split("#", 1)[0].strip() == "aiCorrections:"
                found_section = found_section or in_section
                continue
            match = re.match(r"^\s+file:\s*(.+?)\s*$", line)
            if in_section and match:
                value = match.group(1)
                quoted = re.match(r"^(['\"])(.*?)\1(\s+#.*)?$", value)
                if quoted:
                    return quoted.group(2)
                return value.split(" #", 1)[0].strip()
        if found_section:
            raise ConfigError(f"{path} has an aiCorrections: section without a file: value")
    return ""


def cell(value: str) -> str:
    """Make a value safe for one Markdown table cell: no pipes or line breaks."""
    value = value.replace("\\", "\\\\").replace("|", "\\|")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\s*\n\s*", "<br>", value.strip())


def main() -> int:
    parser = argparse.ArgumentParser(description="Append a row to the AI corrections log.")
    parser.add_argument("--who", required=True, help="who made the mistake (agent, session, or person)")
    parser.add_argument("--what", required=True, help="what went wrong")
    parser.add_argument("--prevention", required=True, help="how to prevent it next time")
    parser.add_argument("--date", default=dt.date.today().isoformat(), help="YYYY-MM-DD (default: today)")
    parser.add_argument("--file", help="log file (overrides env and config)")
    args = parser.parse_args()

    for name in ("who", "what", "prevention"):
        if not getattr(args, name).strip():
            print(f"append-correction: --{name} must not be empty", file=sys.stderr)
            return 2
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        print("append-correction: --date must be YYYY-MM-DD", file=sys.stderr)
        return 2

    try:
        target = args.file or os.environ.get("AI_CORRECTIONS_FILE") or configured_file(Path.cwd()) or DEFAULT_FILE
    except ConfigError as error:
        print(f"append-correction: {error}", file=sys.stderr)
        return 2
    expanded = os.path.expandvars(target)
    if re.search(r"\$\{?[A-Za-z_]", expanded):
        print(f"append-correction: undefined variable in log path: {target}", file=sys.stderr)
        return 2
    path = Path(expanded).expanduser()
    row = f"| {args.date} | {cell(args.who)} | {cell(args.what)} | {cell(args.prevention)} |\n"
    try:
        row.encode("utf-8")  # fail before touching the file, not after writing the header
    except UnicodeEncodeError as error:
        print(f"append-correction: a field is not valid text: {error}", file=sys.stderr)
        return 2

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # "a" never truncates: existing rows cannot be lost even if this process dies mid-write.
        with open(path, "a", encoding="utf-8") as log:
            fcntl.flock(log, fcntl.LOCK_EX)
            try:
                log.seek(0, os.SEEK_END)
                if log.tell() == 0:
                    log.write(HEADER)
                else:
                    with open(path, "rb") as existing:
                        existing.seek(-1, os.SEEK_END)
                        if existing.read(1) != b"\n":
                            log.write("\n")
                log.write(row)
                log.flush()
                os.fsync(log.fileno())
            finally:
                fcntl.flock(log, fcntl.LOCK_UN)
    except (OSError, ValueError) as error:
        print(f"append-correction: could not write {path}: {error}", file=sys.stderr)
        return 2

    print(f"appended to {path}: {row.strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
