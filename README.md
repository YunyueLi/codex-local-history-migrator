# codex-local-history-migrator

Unofficial best-effort repair tool for local Codex conversation history after
switching accounts, changing model providers, or moving local state between
Codex configurations.

It is designed for cases like:

- Old local threads appear in the sidebar but fail with `Model provider ... not found`.
- Local threads exist under `~/.codex/sessions`, but the sidebar does not surface them.
- `rollout_path` values point at stale locations.
- You switched Codex accounts on the same computer and want the computer's own old local threads to remain visible.

> This project is not affiliated with OpenAI. Codex local state is not a public
> stability contract; use this as a cautious repair tool, not as a guaranteed
> recovery system.

## Safety model

- Dry-run by default.
- Writes only when `--apply` is provided.
- Creates a backup before applying changes.
- Does not copy, read for output, or modify `auth.json`.
- Does not upload data.
- Uses only the Python standard library.

## Install

From a clone:

```bash
git clone https://github.com/YunyueLi/codex-local-history-migrator.git
cd codex-local-history-migrator
python3 -m pip install --user .
```

Or run directly from the source tree:

```bash
PYTHONPATH=src python3 -m codex_local_history_migrator
```

## Quick start

First, fully quit Codex.

Run a dry run:

```bash
codex-local-history-migrator
```

Apply a provider migration to `openai`:

```bash
codex-local-history-migrator --apply --target-provider openai
```

If the old thread model strings are also invalid for the target provider, set a
model explicitly:

```bash
codex-local-history-migrator --apply --target-provider openai --target-model gpt-5.5
```

After it finishes, reopen Codex and check the sidebar.

## What it changes

The tool looks for Codex state databases such as:

```text
~/.codex/state_*.sqlite
~/.codex/sqlite/state_*.sqlite
```

For each database with a `threads` table, it can:

- update `threads.model_provider`;
- optionally update `threads.model`;
- repair missing `threads.rollout_path` values by matching local JSONL files under `~/.codex/sessions`;
- unarchive threads by default so they are visible;
- fill empty `preview` values;
- merge thread IDs into `.codex-global-state.json` pinned threads;
- expand known sidebar/project sections in local app state.

## What it does not do

- It does not restore deleted JSONL conversation files.
- It does not decrypt, copy, or move credentials.
- It does not migrate data through any cloud API.
- It does not guarantee compatibility with future Codex app state formats.

## Options

```text
--codex-home PATH              Codex home directory. Default: ~/.codex
--apply                        Actually modify local state.
--target-provider PROVIDER     Provider to set on recovered threads. Default: openai
--target-model MODEL           Optional model to set on migrated threads.
--force-model-all              Apply --target-model to all threads.
--no-pin                       Do not add threads to pinned-thread-ids.
--no-unarchive                 Keep archived threads archived.
--no-repair-rollout-paths      Do not repair rollout_path values.
--backup-dir PATH              Custom backup directory.
--doctor                       Run codex doctor after applying, if available.
```

## Recovery workflow for account switching

Use this on the computer that already contains the old local conversations.

1. Sign out of the old Codex account.
2. Sign in to the new Codex account.
3. Do not delete `~/.codex`.
4. Fully quit Codex.
5. Run a dry run:

```bash
codex-local-history-migrator
```

6. Apply:

```bash
codex-local-history-migrator --apply --target-provider openai --target-model gpt-5.5 --doctor
```

7. Reopen Codex.
8. Check `Pinned`, `Threads`, and project groups in the sidebar.

## Backups and rollback

When `--apply` is used, a backup is created before changes are made. By default
it is placed on the Desktop or in the home directory:

```text
codex_history_migration_backup_YYYYMMDD_HHMMSS
```

The backup intentionally excludes `auth.json`.

To roll back, fully quit Codex and copy the backed-up state files back into
their original locations under `~/.codex`.

## Missing rollout files

If the report lists `missing_rollout_thread_ids_after`, the SQLite index refers
to threads whose JSONL rollout files are missing. This tool cannot recreate
deleted conversation files. Look for the missing files in Time Machine, disk
backups, or an older copy of `~/.codex/sessions`.

## Development

Run tests:

```bash
python3 -m unittest discover -s tests -v
```

Run the CLI from source:

```bash
PYTHONPATH=src python3 -m codex_local_history_migrator --help
```
