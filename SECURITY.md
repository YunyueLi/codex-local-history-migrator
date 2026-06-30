# Security

This is an unofficial, local-only utility.

## Data handling

- The tool reads and edits files under a local Codex home directory, usually `~/.codex`.
- It does not upload local state, conversations, attachments, or logs.
- It does not copy or modify `auth.json`.
- It creates a backup before any write when `--apply` is used.

## Safe usage

Before running with `--apply`:

1. Fully quit Codex.
2. Run a dry run first.
3. Review the detected state databases and thread counts.
4. Keep the generated backup directory until you have verified the result.

## Reporting issues

Please do not include secrets, access tokens, `auth.json`, or private conversation
contents in GitHub issues. Redact local paths and thread text if needed.

