---
name: ai-corrections
description: Record a correction to an AI agent's behavior as one appended row (date, who, what went wrong, prevention) in the AI corrections log, never overwriting earlier entries. Use when the user says "anotá la corrección", "anotalo en el log de correcciones", "registrá este error de la IA", "log this AI mistake", "add this to the AI corrections log", "note this correction", or corrects an agent and asks to keep a record of it.
argument-hint: "[what went wrong]"
allowed-tools: Read, Bash
user-invocable: true
---

> Cross-runtime: follow [runtime compatibility](../../references/runtime-compatibility.md) for invocation, delegation, configuration precedence, state paths, and permissions.

Keep a running log of mistakes AI agents made and how to prevent them. Each correction becomes
**one appended table row**. The log is append-only: never edit, reorder, deduplicate, or rewrite
existing rows, and never write the file with an editor or a redirect that truncates (`>`).

## Step 1: Fill the four fields

| Field | What to write |
| ----- | ------------- |
| Date | Today, `YYYY-MM-DD` (the script defaults to today) |
| Who | The agent that made the mistake: session name, agent name, or tool (e.g. `claude-code sablefish`, `codex worker`, `pr-reviewer`) |
| What went wrong | One or two factual sentences: what the agent did and the consequence. No blame, no speculation |
| Prevention | A concrete rule or check that would have stopped it (e.g. "Run `gh pr checks` before saying CI is green") |

Take the facts from the user's words and the conversation. If "what went wrong" or "prevention" is
unclear, ask one short question before writing. Do not invent a prevention the user did not agree
with; propose one and let the user confirm or adjust it.

## Step 2: Append the row

```bash
python3 "{SKILL_DIR}/scripts/append-correction.py" \
  --who "<who>" \
  --what "<what went wrong>" \
  --prevention "<prevention>"
```

The script:

- resolves the log file from `--file`, then `$AI_CORRECTIONS_FILE`, then `aiCorrections.file` in
  `.git-workflow/config.yaml` (legacy `.claude/config.yaml`), then the default
  `~/.local/share/ceibo-ceo/ai-corrections.md`;
- creates the file with a table header only when it is new or empty;
- opens it in append mode under an exclusive lock, so concurrent sessions cannot interleave or
  overwrite rows;
- escapes `|` and turns line breaks into `<br>` so each correction stays one table row.

Exit `0` means appended; exit `2` means a missing field, a bad date, or an unwritable file. Report
any failure as-is; never fall back to rewriting the file another way.

## Step 3: Confirm

Show the user the appended row and the file path from the script output. If the prevention is a
standing rule for future sessions, offer to add it where agents will read it (project `CLAUDE.md`
or `AGENTS.md`, or agent memory). Do not add it without the user's confirmation.

## Configuration

```yaml
# .git-workflow/config.yaml
aiCorrections:
  file: ~/.local/share/ceibo-ceo/ai-corrections.md
```

## Error Handling

| Scenario | Action |
| -------- | ------ |
| Missing field | Ask for it; the script refuses empty fields |
| File not writable | Report the path and error; do not write elsewhere silently |
| User asks to fix an old row | Append a new row that corrects it (say which date it amends); never edit history |
