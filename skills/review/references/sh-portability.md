# Bashisms in shell code that runs under `sh`

`sh` is dash on Debian and Ubuntu images and busybox on Alpine. Shell written in an interactive
bash passes local runs and then fails only in CI, a container build, or AWS CodeBuild. The review
skill, Review Watch, and the commit-review hook run
`skills/review/scripts/check-sh-portability.py` to catch this before merge.

## What is checked

| Source | Treated as `sh` when |
| --- | --- |
| Any file with a shebang | `#!/bin/sh`, `#!/usr/bin/env sh`, dash, ash, or `busybox sh` |
| `buildspec*.yml` (CodeBuild) | Always, unless `env.shell: bash` |
| Dockerfile `RUN` (shell form) | Until a `SHELL ["/bin/bash", ...]` instruction, reset by each `FROM`; exec form `RUN ["..."]` is skipped |
| `.github/workflows/*.yml` `run:` | The step has `shell: sh`, or `defaults.run.shell: sh` (the default is bash) |
| Any YAML | Inline `sh -c "..."` or `sh -c '...'` strings (Compose `command:`, Kubernetes args) |

Bash scripts (`#!/usr/bin/env bash`), files without a shebang, and bash workflow steps are not
checked as `sh`.

## Engines

1. `shellcheck -s sh`: only portability findings are kept (SC3xxx, SC2039, SC2112, SC2113).
2. `checkbashisms -f` when shellcheck is missing.
3. Built-in patterns (`<<<`, `[[`, arrays, `function`, `source`, `$'...'`, `&>`, `==` in `[ ]`,
   `${var//...}`, `pushd`). The script prints
   `warning: shellcheck and checkbashisms are not installed ... (degraded ...)`. Keep the findings and
   mention in the review that the check was degraded.

Findings print as `path:line: message [context]` with the line in the original file, not in the
extracted snippet. With `--range`, files are diffed from the merge base (files changed only on the
base are ignored) and only findings on lines the change added are reported; pass `--all-lines` to
report the whole file. Findings from the built-in engine are advisory (MEDIUM), because the patterns
are approximate.

## Usage

```bash
# Files changed between two commits (contents read from HEAD)
python3 skills/review/scripts/check-sh-portability.py --range "$BASE_SHA" "$HEAD_SHA"

# Files on disk
python3 skills/review/scripts/check-sh-portability.py buildspec.yml Dockerfile scripts/deploy.sh
```

Exit codes: `0` no findings, `1` findings, `2` usage or Git error. `--engine` forces
`shellcheck`, `checkbashisms`, or `builtin`.

## Fixes

| Bashism | POSIX form |
| --- | --- |
| `[[ -n $x ]]` | `[ -n "$x" ]` |
| `cmd <<< "$x"` | `printf '%s\n' "$x" \| cmd` |
| `arr=(a b)` | `set -- a b` and `"$@"`, or separate variables |
| `source file` | `. file` |
| `function f { ...; }` | `f() { ...; }` |
| `&> file` | `> file 2>&1` |

Or make the interpreter explicit: `#!/usr/bin/env bash`, `env: shell: bash` in the buildspec,
`SHELL ["/bin/bash", "-o", "pipefail", "-c"]` in the Dockerfile.
