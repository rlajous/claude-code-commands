# Migration number check (`/finish`)

Run this before pushing when `migrations.glob` is set in `.git-workflow/config.yaml` (see
`CONFIGURATION.md#migrations`). It compares the branch's new numbered migrations with
`${TARGET_BRANCH}` and with every other open PR.

```bash
git fetch origin "${TARGET_BRANCH}"
python3 "{SKILL_DIR}/scripts/check-migration-numbers.py" --base "origin/${TARGET_BRANCH}"
```

`{SKILL_DIR}` is the `finish` skill directory.

- Exit `0`: continue.
- Exit `1`: a collision with the base or an open PR. Show the clashes and the suggested next free
  number, renumber with the user's confirmation, and commit before pushing. Mention any
  renumbering in the PR description.
- Exit `2`: bad config, a pattern that matches no new migration, or a missing base ref. Report it,
  and never treat it as a pass.

Without `gh`, only the base is checked, and the output says "open PRs were NOT checked": tell the
user.
