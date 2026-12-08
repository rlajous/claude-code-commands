#!/usr/bin/env python3
"""Build a device x locale screenshot grid: a Markdown table for the PR body and an HTML page.

Why: a UI change that ships to several device sizes and languages needs evidence for each
combination, and reviewers need to compare them side by side. Loose screenshots in a PR body are
hard to scan and easy to leave incomplete; a grid makes a missing cell visible.

Input: a directory of PNG/JPEG/WebP files named `<device>__<locale>.png`, or with a state such as
before/after, `<device>__<locale>__<state>.png`. Device and locale names are free text
(`iphone-se`, `pixel-7`, `ipad-11`; `en`, `es-AR`, `pt-BR`).

Output (in the input directory unless --out is given):
- `grid.md`: one table per state, rows are devices and columns are locales. Cells reference images
  by relative path (`./iphone-se__es.png`), the form `gh pr edit --attach` rewrites to
  user-attachments URLs.
- `grid.html`: a self-contained page (images embedded as data URIs, restrictive CSP, no network).

Exit codes: 0 complete grid, 1 missing cells with --strict, 2 usage error (no images, bad names).
"""

from __future__ import annotations

import argparse
import base64
import html
import re
import sys
from pathlib import Path

EXTENSIONS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
NAME = re.compile(r"^(?P<device>[^_]+(?:_[^_]+)*?)__(?P<locale>[^_]+(?:_[^_]+)*?)(?:__(?P<state>[^_]+))?$")
STATE_ORDER = {"before": 0, "after": 1}


def ordered(values: set[str], preferred: list[str]) -> list[str]:
    """Keep the user's order first, then any remaining values alphabetically."""
    head = [value for value in preferred if value in values]
    return head + sorted(values - set(head))


def label(value: str) -> str:
    return value.replace("-", " ").replace("_", " ")


def run() -> int:
    parser = argparse.ArgumentParser(description="Build a device x locale screenshot grid for a PR.")
    parser.add_argument("directory", help="directory with <device>__<locale>[__<state>].png files")
    parser.add_argument("--devices", default="", help="comma-separated device order (also the expected set)")
    parser.add_argument("--locales", default="", help="comma-separated locale order (also the expected set)")
    parser.add_argument("--title", default="Screenshot grid", help="title for the HTML page and Markdown")
    parser.add_argument("--out", help="output directory (default: the input directory)")
    parser.add_argument("--strict", action="store_true", help="exit 1 when any device x locale cell is missing")
    args = parser.parse_args()

    source = Path(args.directory)
    if not source.is_dir():
        print(f"build-grid: {source} is not a directory", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else source
    out.mkdir(parents=True, exist_ok=True)  # OSError here is mapped to exit 2 by main()

    cells: dict[tuple[str, str, str], Path] = {}
    bad_names = []
    for path in sorted(source.iterdir()):
        if path.suffix.lower() not in EXTENSIONS or not path.is_file():
            # A capture saved as .heic/.gif, or a broken link, would otherwise just look "missing".
            if "__" in path.name:
                print(f"warning: skipped {path.name} (not a readable PNG, JPEG, or WebP file)", file=sys.stderr)
            continue
        match = NAME.match(path.stem)
        # Spaces would break both the Markdown image link and the `--attach` loop.
        if not match or " " in path.name:
            bad_names.append(path.name)
            continue
        cells[(match["device"], match["locale"], match["state"] or "")] = path
    if bad_names:
        print(
            "build-grid: these files do not follow <device>__<locale>[__<state>]: " + ", ".join(bad_names),
            file=sys.stderr,
        )
        return 2
    if not cells:
        print(f"build-grid: no images in {source}", file=sys.stderr)
        return 2

    wanted_devices = [value.strip() for value in args.devices.split(",") if value.strip()]
    wanted_locales = [value.strip() for value in args.locales.split(",") if value.strip()]
    devices = ordered({key[0] for key in cells} | set(wanted_devices), wanted_devices)
    locales = ordered({key[1] for key in cells} | set(wanted_locales), wanted_locales)
    states = sorted({key[2] for key in cells}, key=lambda value: (STATE_ORDER.get(value, 2), value))

    missing = [
        f"{device} x {locale}" + (f" ({state})" if state else "")
        for state in states
        for device in devices
        for locale in locales
        if (device, locale, state) not in cells
    ]

    # Markdown: relative paths, resolved by `gh pr edit --attach` when run from the image directory.
    # Paths stay relative to the image directory: run `gh pr edit --attach` from there.
    relative_prefix = "./"
    lines = [f"### {args.title}", ""]
    for state in states:
        if state:
            lines += [f"**{label(state).capitalize()}**", ""]
        lines.append("| Device | " + " | ".join(locales) + " |")
        lines.append("| --- | " + " | ".join("---" for _ in locales) + " |")
        for device in devices:
            row = []
            for locale in locales:
                path = cells.get((device, locale, state))
                alt = f"{label(device)}, {locale}" + (f", {state}" if state else "")
                row.append(f"![{alt}]({relative_prefix}{path.name})" if path else "missing")
            lines.append(f"| {label(device)} | " + " | ".join(row) + " |")
        lines.append("")
    if missing:
        lines += ["Missing: " + ", ".join(missing), ""]
    markdown = "\n".join(lines)

    # HTML: everything inline so the page works offline and as a private artifact.
    sections = []
    for state in states:
        heading = f"<h2>{html.escape(label(state).capitalize())}</h2>" if state else ""
        header = "".join(f"<th scope=\"col\">{html.escape(locale)}</th>" for locale in locales)
        rows = []
        for device in devices:
            tds = []
            for locale in locales:
                path = cells.get((device, locale, state))
                if path:
                    data = base64.b64encode(path.read_bytes()).decode("ascii")
                    mime = EXTENSIONS[path.suffix.lower()]
                    alt = html.escape(f"{label(device)}, {locale}" + (f", {state}" if state else ""))
                    tds.append(
                        f"<td><figure><img src=\"data:{mime};base64,{data}\" alt=\"{alt}\" loading=\"lazy\">"
                        f"<figcaption>{html.escape(path.name)}</figcaption></figure></td>"
                    )
                else:
                    tds.append("<td class=\"missing\">missing</td>")
            rows.append(f"<tr><th scope=\"row\">{html.escape(label(device))}</th>{''.join(tds)}</tr>")
        sections.append(
            f"<section>{heading}<div class=\"scroll\"><table><thead><tr><th scope=\"col\">Device</th>{header}"
            f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div></section>"
        )
    missing_note = (
        f"<p class=\"warn\" role=\"status\">Missing: {html.escape(', '.join(missing))}</p>" if missing else ""
    )
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<title>{html.escape(args.title)}</title>
<style>
:root {{ color-scheme: light dark; --line: #8884; --muted: #888; }}
body {{ font: 15px/1.5 system-ui, sans-serif; margin: 24px; }}
h1 {{ font-size: 1.4rem; margin: 0 0 4px; }}
.meta {{ color: var(--muted); margin: 0 0 20px; }}
.scroll {{ overflow-x: auto; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid var(--line); padding: 8px; vertical-align: top; text-align: left; }}
thead th {{ position: sticky; top: 0; background: Canvas; }}
figure {{ margin: 0; }}
img {{ display: block; max-width: 320px; max-height: 640px; height: auto; }}
figcaption {{ color: var(--muted); font-size: 12px; margin-top: 4px; }}
.missing {{ color: var(--muted); font-style: italic; }}
.warn {{ border-left: 3px solid #d97706; padding-left: 8px; }}
</style>
</head>
<body>
<h1>{html.escape(args.title)}</h1>
<p class="meta">{len(devices)} devices &times; {len(locales)} locales{f" &times; {len(states)} states" if states != [""] else ""}</p>
{missing_note}
{''.join(sections)}
</body>
</html>
"""
    # Write both to temporary files, then move them into place, so a failure never leaves a
    # new grid.md next to an old or missing grid.html.
    pending = [(out / "grid.md", markdown), (out / "grid.html", page)]
    temporary = []
    try:
        for target, content in pending:
            staged = target.with_name(f".{target.name}.tmp")
            staged.write_text(content, encoding="utf-8")
            temporary.append((staged, target))
        for staged, target in temporary:
            if target.is_dir():
                raise IsADirectoryError(f"{target} is a directory")
        for staged, target in temporary:
            staged.replace(target)
    finally:
        for staged, _ in temporary:
            staged.unlink(missing_ok=True)

    print(f"wrote {out / 'grid.md'} and {out / 'grid.html'} ({len(cells)} images)")
    if missing:
        print("missing cells: " + ", ".join(missing), file=sys.stderr)
        return 1 if args.strict else 0
    return 0


def main() -> int:
    """Map I/O failures to exit 2, so they are never read as "missing cells" (exit 1)."""
    try:
        return run()
    except OSError as error:
        print(f"build-grid: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
