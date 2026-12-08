# Stacked pull requests and squash merges

A stack is a chain of PRs where each one targets the previous PR's branch instead of `main`:
`#1 → main`, `#2 → #1's branch`, `#3 → #2's branch`. It lets reviewers read a large change in
steps. With squash merges it also creates mechanical work after every merge.

## Prefer not to stack

Stack only when a later PR really needs code from an earlier one that is not merged yet. Most
parallel work does not:

- **Independent changes**: open each PR from `main`. They merge in any order, and a conflict shows
  up as a normal, small rebase.
- **Shared groundwork**: merge the groundwork PR first (keep it small so review is fast), then
  branch the rest from the updated `main`.
- **Many workers in parallel**: give each worker its own branch from `main` and its own files.
  Shared files (CHANGELOG, a registry, a migrations folder) are where parallel PRs collide.

A stack of three PRs means three CI runs per merge round and a force-push to every PR above the one
that merged. Use it deliberately.

## Why squash breaks the stack

Squash merging `#1` creates one new commit on `main` with `#1`'s changes. `#2` still contains
`#1`'s original commits, which are not on `main` by SHA. GitHub then shows `#1`'s changes again in
`#2`, and a plain rebase replays them, often with conflicts. The fix is to replay only `#2`'s own
commits:

```bash
git rebase --onto origin/main <#1's head SHA before the merge> <#2's branch>
git push --force-with-lease=<#2's branch>:<#2's old head SHA> origin <#2's branch>
gh pr edit 2 --base main
```

Then wait for CI and review on `#2`, merge it, and repeat for `#3` with `#2`'s original head.

## `scripts/merge-chain.sh`

The script automates that loop for an ordered list of PRs:

```bash
# Preview: prints every rebase, push, retarget, and merge. Changes nothing.
scripts/merge-chain.sh --dry-run 41 42 43

# Merge the chain. Nothing is merged without --merge.
scripts/merge-chain.sh --merge 41 42 43
```

For the first PR it waits until GitHub reports it mergeable and squash-merges it with
`--match-head-commit`. For each next PR it:

1. rebases only that PR's commits onto the updated base (`rebase --onto` with the previous PR's
   original head),
2. pushes with `--force-with-lease` pinned to the PR's old head,
3. changes the PR base to `main` (or `--base`),
4. waits until GitHub reports `MERGEABLE` with `CLEAN` or `HAS_HOOKS` (add `--allow-unstable` to
   accept failing non-required checks), and
5. squash-merges with `--match-head-commit`, so it never merges a head it did not push.

| Option | Default | Meaning |
| --- | --- | --- |
| `--dry-run` | | Print the plan only |
| `--merge` | | Required to merge anything |
| `--base` | `main` | Branch the chain lands on |
| `--timeout` | `1800` | Seconds to wait for each PR to become mergeable |
| `--interval` | `20` | Seconds between mergeability checks |
| `--allow-unstable` | off | Also merge when only non-required checks fail |

Safety properties:

- Validates first: every PR is open, the first targets the base, and each PR contains the previous
  PR's head. Otherwise it stops before changing anything.
- Works in a temporary worktree with a detached HEAD: it never creates or resets local branches, so
  your checkout, its uncommitted changes, and unpushed local commits are untouched.
- Does not delete branches. Delete them after the chain lands, so GitHub never closes a PR whose
  base branch disappeared.
- Stops on a rebase conflict, a `DIRTY` or `BEHIND` PR, a head that moved, or the timeout. When it
  stops, it prints the exact `rebase --onto` commands for the remaining PRs, because the original
  heads are needed and are hard to find after a squash.
- Required reviews still apply: a PR waiting on approval stays `BLOCKED` until the timeout.

Merging is a release decision. Agents in this workflow never run `--merge` on their own; a person
runs it, or explicitly asks for it.

Tests: `bash scripts/test-merge-chain.sh` runs the script against a local bare remote with a fake
`gh` that squash-merges real Git objects.
