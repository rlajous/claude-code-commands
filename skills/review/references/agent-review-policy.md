# Agent review when the bot reviewer does not review

Automated bot reviewers (CodeRabbit and similar) are useful but not a blocker. When one does not
review a pull request, the review still happens: specialized review agents perform it. This policy
applies to `/review`, `/review-watch`, `/finish`, and any workflow that waits on a bot review.

## When the fallback applies

Treat the bot review as **missing** when any of these is true for the current head SHA:

| Signal | Example |
| ------ | ------- |
| Rate limit | A "Review limit reached", "rate limited", or "usage limit" comment |
| Skipped | "Review skipped", "Skipped review", ignored path/branch, draft PR not reviewed |
| Paused | The bot reports that reviews are paused for the PR or the repository |
| Silence | No bot review or review comments about 15 minutes after the PR was opened or the head SHA changed |
| Summary only | Only a walkthrough/summary comment with no review findings or explicit "no issues" verdict |

A summary-only comment is not a review. Check with:

```bash
gh pr view {PR} --json reviews,comments,headRefOid \
  --jq '{head: .headRefOid, reviews: [.reviews[] | {author: .author.login, state, submittedAt}],
         comments: [.comments[] | {author: .author.login, createdAt, body: (.body | .[0:200])}]}'
```

Do not sleep-poll in model turns while waiting for the 15 minutes. Use a shell waiter or come back
later; if the window already passed, apply the fallback immediately.

## Who reviews

Run these agents through the host's subagent mechanism against `BASE_SHA...HEAD_SHA`:

| Agent | When |
| ----- | ---- |
| `pr-reviewer` | Always |
| `silent-failure-hunter` | Always |
| `pr-test-analyzer` | When test files changed, or new behavior lacks tests |
| `type-design-analyzer`, `comment-analyzer` | When the `/review` file mapping selects them |

Give each agent the PR number and repository, `baseRefOid` as `BASE_SHA`, `headRefOid` as
`HEAD_SHA`, the changed-file list, and the diff. Wait for every agent before deciding.

## What does not count as a review

- **A self-review of the diff does not count.** The author or the authoring agent reading its own
  diff, or summarizing the change, is not a review. The fallback requires the named review agents
  to run on the diff and report findings.
- A bot summary or walkthrough without findings or a verdict.
- A review of an older head SHA. A new push needs a new review of the new head.

## After the agents report

1. Fix every real finding (confidence 80 or higher, not a false-positive class from `/review`),
   commit, and push. Re-run the agents on the new head when the fix is non-trivial.
2. Note in the PR that agents did the review, for example as a PR comment:

   ```markdown
   Reviewed by agents (pr-reviewer, silent-failure-hunter[, pr-test-analyzer]) at {HEAD_SHA}
   because CodeRabbit did not review ({reason: rate limit | skipped | paused | no review after 15 min}).
   {N} findings fixed in {commit SHAs}; {M} dismissed: {one line each}.
   ```

3. Human reviewers that the repository requires are still required. Agent review replaces only the
   missing bot review.
