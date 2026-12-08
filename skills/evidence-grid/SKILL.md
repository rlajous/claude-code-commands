---
name: evidence-grid
description: Build a screenshot grid for a PR that ships to several devices and languages - N device models or sizes x M locales (optionally before/after) - as a Markdown table for the PR description and a self-contained HTML grid page. Use when a UI change needs evidence on multiple phones/tablets/viewports and languages, or the user says "evidence grid", "screenshots for every device", "capturas en todos los idiomas", "grilla de capturas", "device x locale screenshots", "pr-evidence for several devices".
argument-hint: "[pr-number-or-url] [--devices a,b] [--locales x,y]"
allowed-tools: Read, Grep, Glob, Bash
user-invocable: true
---

> Cross-runtime: follow [runtime compatibility](../../references/runtime-compatibility.md) for invocation, delegation, configuration precedence, state paths, and permissions.

Turn real screenshots of a UI change on **N devices x M locales** into a reviewable grid: a
Markdown table in the PR description (rows are devices, columns are locales) and a self-contained
HTML page with the same grid. It extends single before/after evidence (for example a personal
`pr-evidence` skill) to many combinations; the evidence rules stay the same.

## Rules

- Screenshots must be **real** runs of the changed code. Never fabricate, mock up, or edit them.
- **Never commit screenshots** to the repository. Upload them into the PR with
  `gh pr edit --attach` (GitHub user-attachments), or hand over the HTML page privately.
- Editing the PR description is an outward change: do it only for the PR you were asked about.
- Keep captures outside the repo, for example `~/Desktop/pr-evidence/pr-<n>-grid/`.

## Step 1: Decide the matrix

Resolve the PR (`gh pr view {PR} --json number,title,url,files`) and choose:

- **Devices**: the models or sizes the change affects, e.g. `iphone-se`, `iphone-15-pro-max`,
  `pixel-7`, `ipad-11`, or viewports `360`, `768`, `1440`. Include the smallest supported screen.
- **Locales**: the languages the app ships, e.g. `en`, `es`, `pt-BR`. Include the longest
  translation (German, Portuguese) and any right-to-left locale the product supports.
- **States** (optional): `before` and `after` when the visual change matters.

Name every file `<device>__<locale>.png`, or `<device>__<locale>__<state>.png`. Use a double
underscore between parts; single underscores and dashes inside a part are fine.

## Step 2: Capture

Use the project's own E2E tooling when it has one. With Playwright, device descriptors and the
browser locale cover most web apps:

```js
// capture-grid.mjs - run from the app, with its dev server up. Not committed.
import { chromium, devices } from 'playwright';
const DEVICES = { 'iphone-se': devices['iPhone SE'], 'pixel-7': devices['Pixel 7'], 'ipad-11': devices['iPad Pro 11'] };
const LOCALES = ['en', 'es', 'pt-BR'];
const OUT = process.env.OUT; // e.g. ~/Desktop/pr-evidence/pr-123-grid
const browser = await chromium.launch();
for (const [name, device] of Object.entries(DEVICES)) {
  for (const locale of LOCALES) {
    const context = await browser.newContext({ ...device, locale });
    const page = await context.newPage();
    await page.goto(`http://localhost:3000/checkout?lang=${locale}`); // the screen that changed
    await page.screenshot({ path: `${OUT}/${name}__${locale}.png`, fullPage: true });
    await context.close();
  }
}
await browser.close();
```

For native apps, use the project's simulator/emulator tooling (for example `xcrun simctl io
booted screenshot` per simulator after switching the app language) and save with the same names.
Delete any throwaway capture scaffolding before committing; `git status` must show only the change.

## Step 3: Build the grid

```bash
python3 "{SKILL_DIR}/scripts/build-grid.py" ~/Desktop/pr-evidence/pr-123-grid \
  --devices iphone-se,pixel-7,ipad-11 --locales en,es,pt-BR --title "PR 123 checkout" --strict
```

It writes `grid.md` and `grid.html` next to the images. `--devices` and `--locales` set the order
and the expected set; with `--strict` a missing combination exits `1` and is listed, so capture it
before uploading. Without `--strict` the cell says `missing` and the grid lists it.

## Step 4: Put it in the PR

1. `gh pr edit --body-file` **replaces the whole description**, so start from the current one and
   stop if it could not be read:

   ```bash
   cd ~/Desktop/pr-evidence/pr-123-grid
   gh pr view 123 --json body -q .body > body.md || exit 1
   [ -s body.md ] || { echo "empty PR body read; not editing" >&2; exit 1; }
   ```

   Insert the contents of `grid.md` where the evidence belongs (for example the `UI` section) and
   keep the `./file` references.
2. Attach every image the table references (PNG, JPEG, WebP, any letter case; names must not
   contain spaces), and check that the count matches before editing:

   ```bash
   set --
   for f in *__*; do
     case "$(printf '%s' "$f" | tr 'A-Z' 'a-z')" in
       *.png|*.jpg|*.jpeg|*.webp) [ -f "$f" ] && set -- "$@" --attach "./$f" ;;
     esac
   done
   refs="$(grep -o '](\./[^)]*)' body.md | sort -u | wc -l | tr -d ' ')"
   [ "$(( $# / 2 ))" -eq "$refs" ] || { echo "attachments ($(( $# / 2 ))) != image references ($refs)" >&2; exit 1; }
   gh pr edit 123 --body-file body.md "$@"
   ```

   gh (2.101 or newer) uploads each file and rewrites `./file.png` to a user-attachments URL. It
   accepts up to 50 files per command: for bigger grids, split the table into one section per
   state or device group and run one `gh pr edit` per section.
3. Verify: `gh pr view 123 --json body -q .body` has no `./` image references left and one
   `user-attachments/assets/` URL per image.
4. Share `grid.html` when reviewers want the whole grid on one page: it embeds the images, makes
   no network requests, and can be published as a private artifact or sent as a file. Check it
   with `python3 "{SKILL_DIR}/../change-brief/scripts/validate-self-contained-html.py" grid.html`.

If `--attach` is unavailable, give the user `grid.html` and the table with placeholders, and say
which image goes in which cell.

## Error Handling

| Scenario | Action |
| -------- | ------ |
| File not named `<device>__<locale>[__<state>]`, or with spaces | Script exits `2` listing the files; rename them |
| Missing combination | Listed in output and in the grid; `--strict` exits `1` |
| More than 50 images | Split the table and attach per section |
| gh older than 2.101 | Hand over `grid.html` and placeholders; never commit the images |
