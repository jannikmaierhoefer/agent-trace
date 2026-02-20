# langfuse-cli

CLI for enabling git-linked Langfuse traces in Claude Code repositories.

## What it does

`langfuse` sets up repo-local hooks so that after a `git commit`:

- Langfuse receives a `git-commit` observation/span for the active session trace.
- A small manifest is written to `.langfuse/traces/<session-id>.json`.
- You can inspect setup health with `langfuse status` and browse manifests with `langfuse traces`.

## Install and run

From this repository:

```bash
python3 -m pip install -e .
```

Then run:

```bash
langfuse --help
```

Or without installing:

```bash
PYTHONPATH=src python3 -m langfuse_cli.cli --help
```

## Quick start

1. Go to your git repository root.
2. Export credentials (recommended for non-interactive setup):

```bash
export LANGFUSE_PUBLIC_KEY=pk_...
export LANGFUSE_SECRET_KEY=sk_...
export LANGFUSE_HOST=https://cloud.langfuse.com
```

3. Enable hooks:

```bash
langfuse enable --yes --non-interactive
```

4. Start/use Claude Code, then commit changes:

```bash
git commit -m "My change"
```

5. Check health and trace manifests:

```bash
langfuse status
langfuse traces
```

## Commands

### `langfuse enable`

Installs/updates repo-local setup:

- Creates `.langfuse/`, `.langfuse/traces/`, `.langfuse/hooks/`, `.langfuse/logs/`.
- Writes hook scripts:
  - `.langfuse/hooks/write_session_state.py` (Stop hook)
  - `.langfuse/hooks/link_git_commit.py` (PostToolUse hook)
- Merges hook entries into `.claude/settings.local.json` without duplicating existing entries.
- Writes `.langfuse/config.json` with host/keys/project.

Useful options:

- `--yes` / `--non-interactive`: no prompts, requires config from flags/env.
- `--host <url>`
- `--project <id>`
- `--write-gitignore`: appends recommended ignore entries for session/log/config files.
- `--dry-run`: print planned changes only.

Exit codes:

- `0`: success
- `1`: generic failure
- `2`: missing config in non-interactive mode
- `3`: unsupported environment (for example: not in a git repo)
- `4`: Claude settings JSON could not be modified

### `langfuse disable`

Removes only the managed hook commands from `.claude/settings.local.json`.

- Keeps trace manifests by default.
- `--remove-files`: removes `.langfuse/hooks/`.
- `--purge`: deletes `.langfuse/traces/`.

### `langfuse status`

Shows setup health:

- git repo detection
- hook config presence
- hook file executability
- Langfuse config availability
- last session and manifest timestamps
- last trace URL (if available)

Use `--json` for machine-readable output.

### `langfuse traces`

Lists manifests from `.langfuse/traces/*.json` newest-first.

Each row includes:

- timestamp
- session id
- commit SHA (short)
- branch
- commit message
- trace URL
- commit URL

Options:

- `--limit N` (default `20`)
- `--since <duration|iso-date>` (examples: `24h`, `7d`, `2026-02-20T10:00:00Z`)
- `--open <idx>` opens the selected trace URL in a browser
- `--json`

## Files written by the CLI

- `.claude/settings.local.json` (merged hooks)
- `.langfuse/config.json` (host/credentials/project)
- `.langfuse/current-session.json` (latest session state)
- `.langfuse/traces/<session-id>.json` (commit-to-trace manifest)
- `.langfuse/hooks/*.py` (hook scripts)
- `.langfuse/logs/langfuse-hook.log` (best-effort hook logs)

## Notes

- The hooks are best-effort and do not block normal git commit flow on errors.
- `.langfuse/traces/` is intentionally not ignored by default, so PRs can include trace-link manifests.
