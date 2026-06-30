"""CLI for best-effort local Codex thread history migration.

The tool only edits local files under a Codex home directory, usually
``~/.codex``. It never copies authentication files and never uploads data.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any


THREAD_ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)


def now_stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d_%H%M%S")


def die(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def expand_path(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def desktop_or_home() -> Path:
    desktop = Path.home() / "Desktop"
    return desktop if desktop.exists() else Path.home()


def has_threads_table(db_path: Path) -> bool:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "select 1 from sqlite_master where type='table' and name='threads'"
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def find_state_dbs(codex_home: Path) -> list[Path]:
    """Find plausible Codex state databases that contain a threads table."""

    candidates: list[Path] = []
    candidates.extend(codex_home.glob("state_*.sqlite"))
    sqlite_dir = codex_home / "sqlite"
    if sqlite_dir.exists():
        candidates.extend(sqlite_dir.glob("state_*.sqlite"))

    unique = sorted(
        {path.resolve() for path in candidates},
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    return [path for path in unique if has_threads_table(path)]


def backup_sqlite_db(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        dst_conn = sqlite3.connect(str(dst))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def copy_if_exists(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    if src.is_dir():
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def backup_codex_home(codex_home: Path, backup_dir: Path, state_dbs: list[Path]) -> None:
    backup_dir.mkdir(parents=True, exist_ok=False)
    (backup_dir / "README_BACKUP.txt").write_text(
        "Automatic backup made before Codex local history migration.\n"
        "This backup intentionally excludes auth.json and other credentials.\n",
        encoding="utf-8",
    )

    state_backup_root = backup_dir / "state_databases"
    for state_db in state_dbs:
        relative = state_db.relative_to(codex_home)
        backup_sqlite_db(state_db, state_backup_root / relative)

    for name in [
        ".codex-global-state.json",
        ".codex-global-state.json.bak",
        "session_index.jsonl",
        "sessions",
        "attachments",
        "shell_snapshots",
        "config.toml",
    ]:
        copy_if_exists(codex_home / name, backup_dir / name)


def connect_rw(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("pragma busy_timeout = 10000")
    return conn


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"pragma table_info({table})")}


def find_session_files(codex_home: Path) -> dict[str, Path]:
    result: dict[str, Path] = {}
    sessions_dir = codex_home / "sessions"
    if not sessions_dir.exists():
        return result

    for path in sessions_dir.rglob("*.jsonl"):
        match = THREAD_ID_RE.search(path.name)
        if match:
            result.setdefault(match.group(0), path.resolve())
    return result


def path_exists_maybe(path_value: Any) -> bool:
    if not path_value:
        return False
    try:
        return Path(str(path_value)).expanduser().exists()
    except OSError:
        return False


def row_get(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    return row[key] if key in row.keys() else default


def visible_preview(row: sqlite3.Row) -> str:
    for key in ["preview", "title", "first_user_message", "id"]:
        value = row_get(row, key)
        if value and str(value).strip():
            return str(value).strip()
    return "Recovered Codex thread"


def update_thread_row(
    conn: sqlite3.Connection,
    thread_id: str,
    updates: dict[str, Any],
    dry_run: bool,
) -> None:
    if not updates:
        return

    assignments = ", ".join(f"{key} = ?" for key in updates)
    values = list(updates.values()) + [thread_id]
    sql = f"update threads set {assignments} where id = ?"
    if not dry_run:
        conn.execute(sql, values)


def migrate_db(
    db_path: Path,
    codex_home: Path,
    args: argparse.Namespace,
    dry_run: bool,
) -> dict[str, Any]:
    session_files = find_session_files(codex_home)
    conn = connect_rw(db_path)
    try:
        columns = table_columns(conn, "threads")
        order_columns = [col for col in ["created_at_ms", "created_at", "id"] if col in columns]
        order_sql = f" order by {', '.join(order_columns)}" if order_columns else ""
        rows = list(conn.execute(f"select * from threads{order_sql}"))

        changed_provider = 0
        changed_model = 0
        repaired_rollout = 0
        unarchived = 0
        fixed_preview = 0
        touched = 0
        missing_rollouts_after: list[str] = []

        for row in rows:
            thread_id = row["id"]
            updates: dict[str, Any] = {}

            old_provider = row_get(row, "model_provider")
            provider_will_change = (
                "model_provider" in columns and old_provider != args.target_provider
            )
            if provider_will_change:
                updates["model_provider"] = args.target_provider
                changed_provider += 1

            if "model" in columns and args.target_model:
                if provider_will_change or args.force_model_all:
                    if row_get(row, "model") != args.target_model:
                        updates["model"] = args.target_model
                        changed_model += 1

            if (
                "rollout_path" in columns
                and not args.no_repair_rollout_paths
                and not path_exists_maybe(row_get(row, "rollout_path"))
                and thread_id in session_files
            ):
                updates["rollout_path"] = str(session_files[thread_id])
                repaired_rollout += 1

            if "archived" in columns and args.unarchive and row_get(row, "archived"):
                updates["archived"] = 0
                if "archived_at" in columns:
                    updates["archived_at"] = None
                unarchived += 1

            if "preview" in columns and not str(row_get(row, "preview", "") or "").strip():
                updates["preview"] = visible_preview(row)
                fixed_preview += 1

            if "recency_at_ms" in columns and "updated_at_ms" in columns:
                if not row_get(row, "recency_at_ms") and row_get(row, "updated_at_ms"):
                    updates["recency_at_ms"] = row_get(row, "updated_at_ms")
            if "recency_at" in columns and "updated_at" in columns:
                if not row_get(row, "recency_at") and row_get(row, "updated_at"):
                    updates["recency_at"] = row_get(row, "updated_at")

            if updates:
                touched += 1
                update_thread_row(conn, thread_id, updates, dry_run)

        if not dry_run:
            conn.commit()
            try:
                conn.execute("pragma wal_checkpoint(full)")
            except sqlite3.Error:
                pass

        provider_counts = provider_model_counts(conn, columns)

        if "rollout_path" in columns:
            for row in conn.execute("select id, rollout_path from threads"):
                if not path_exists_maybe(row["rollout_path"]):
                    missing_rollouts_after.append(row["id"])

        return {
            "db_path": str(db_path),
            "thread_count": len(rows),
            "touched_threads": touched,
            "changed_provider": changed_provider,
            "changed_model": changed_model,
            "repaired_rollout_paths": repaired_rollout,
            "unarchived_threads": unarchived,
            "fixed_empty_previews": fixed_preview,
            "provider_counts_current": provider_counts,
            "missing_rollout_thread_ids_after": missing_rollouts_after,
            "thread_ids": [row["id"] for row in rows],
            "cwd_values": sorted(
                {str(row_get(row, "cwd")) for row in rows if row_get(row, "cwd")}
            ),
        }
    finally:
        conn.close()


def provider_model_counts(conn: sqlite3.Connection, columns: set[str]) -> list[dict[str, Any]]:
    if "model_provider" in columns and "model" in columns:
        return [
            dict(row)
            for row in conn.execute(
                "select model_provider, coalesce(model, '') as model, count(*) as count "
                "from threads group by model_provider, model order by model_provider, model"
            )
        ]

    if "model_provider" in columns:
        return [
            dict(row)
            for row in conn.execute(
                "select model_provider, '' as model, count(*) as count "
                "from threads group by model_provider order by model_provider"
            )
        ]

    return []


def merge_unique(existing: Any, additions: list[str]) -> list[str]:
    result: list[str] = []
    for value in existing if isinstance(existing, list) else []:
        if isinstance(value, str) and value not in result:
            result.append(value)
    for value in additions:
        if value and value not in result:
            result.append(value)
    return result


def update_global_state(
    codex_home: Path,
    thread_ids: list[str],
    cwd_values: list[str],
    dry_run: bool,
) -> dict[str, Any]:
    global_state_path = codex_home / ".codex-global-state.json"
    if global_state_path.exists():
        try:
            data = json.loads(global_state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    else:
        data = {}

    if not isinstance(data, dict):
        data = {}

    existing_pinned = data.get("pinned-thread-ids", [])
    pinned = merge_unique(existing_pinned, thread_ids)
    roots = [root for root in cwd_values if root]

    data["pinned-thread-ids"] = pinned
    data["electron-saved-workspace-roots"] = merge_unique(
        data.get("electron-saved-workspace-roots", []), roots
    )
    data["project-order"] = merge_unique(data.get("project-order", []), roots)
    data["active-workspace-roots"] = merge_unique(data.get("active-workspace-roots", []), roots)

    atom = data.setdefault("electron-persisted-atom-state", {})
    if not isinstance(atom, dict):
        atom = {}
        data["electron-persisted-atom-state"] = atom

    collapsed = atom.setdefault("sidebar-collapsed-sections-v1", {})
    if isinstance(collapsed, dict):
        for key in ["chats", "cloud", "pinned", "threads"]:
            collapsed[key] = False

    for root in roots:
        atom[f"sidebar-project-expanded-v1-codex:{root}"] = True

    if not dry_run:
        global_state_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return {
        "global_state_path": str(global_state_path),
        "pinned_thread_count_after": len(pinned),
        "workspace_root_count_after": len(data.get("electron-saved-workspace-roots", [])),
    }


def run_codex_doctor(codex_home: Path) -> dict[str, Any]:
    codex_bin = shutil.which("codex")
    if not codex_bin:
        return {"ran": False, "reason": "codex command not found in PATH"}

    env = os.environ.copy()
    env["CODEX_HOME"] = str(codex_home)
    proc = subprocess.run(
        [codex_bin, "doctor", "--summary", "--ascii", "--no-color"],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    return {
        "ran": True,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-4000:],
        "stderr": proc.stderr[-4000:],
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Best-effort repair for local Codex conversation history after account/provider changes."
    )
    parser.add_argument(
        "--codex-home",
        default=os.environ.get("CODEX_HOME", "~/.codex"),
        help="Codex home directory on this machine. Default: ~/.codex",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually modify local Codex state. Without this flag, the tool only reports.",
    )
    parser.add_argument(
        "--target-provider",
        default="openai",
        help="Provider to use for recovered threads. Default: openai",
    )
    parser.add_argument(
        "--target-model",
        default=None,
        help="Optional model to set on migrated threads, for example gpt-5.5.",
    )
    parser.add_argument(
        "--force-model-all",
        action="store_true",
        help="Set --target-model on all threads, including threads already using the target provider.",
    )
    parser.add_argument(
        "--no-pin",
        action="store_true",
        help="Do not add recovered threads to pinned-thread-ids.",
    )
    parser.add_argument(
        "--no-unarchive",
        dest="unarchive",
        action="store_false",
        help="Keep archived threads archived. Default is to unarchive so they are visible.",
    )
    parser.set_defaults(unarchive=True)
    parser.add_argument(
        "--no-repair-rollout-paths",
        action="store_true",
        help="Do not repair rollout_path values from files under ~/.codex/sessions.",
    )
    parser.add_argument(
        "--backup-dir",
        default=None,
        help="Backup directory. Default: ~/Desktop/codex_history_migration_backup_<timestamp>",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Run `codex doctor --summary --ascii --no-color` after applying, if available.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    codex_home = expand_path(args.codex_home)
    dry_run = not args.apply

    if not codex_home.exists():
        die(f"Codex home does not exist: {codex_home}")

    state_dbs = find_state_dbs(codex_home)
    if not state_dbs:
        die(f"No state_*.sqlite database with a threads table was found in {codex_home}")

    print("Codex local history migrator")
    print(f"Codex home: {codex_home}")
    print(f"Mode: {'APPLY' if args.apply else 'DRY RUN'}")
    print("State DBs:")
    for db_path in state_dbs:
        print(f"  - {db_path}")

    backup_dir = None
    if args.apply:
        backup_dir = (
            expand_path(args.backup_dir)
            if args.backup_dir
            else desktop_or_home() / f"codex_history_migration_backup_{now_stamp()}"
        )
        print(f"Creating backup: {backup_dir}")
        backup_codex_home(codex_home, backup_dir, state_dbs)
    else:
        print("Dry run only. Add --apply to create a backup and modify local state.")

    db_reports = []
    all_thread_ids: list[str] = []
    all_cwd_values: list[str] = []

    for db_path in state_dbs:
        report = migrate_db(db_path, codex_home, args, dry_run)
        db_reports.append(report)
        all_thread_ids.extend(report["thread_ids"])
        all_cwd_values.extend(report["cwd_values"])

    global_report = {}
    if not args.no_pin:
        global_report = update_global_state(
            codex_home,
            merge_unique([], all_thread_ids),
            merge_unique([], all_cwd_values),
            dry_run,
        )

    doctor_report = None
    if args.doctor and args.apply:
        doctor_report = run_codex_doctor(codex_home)

    final_report = {
        "codex_home": str(codex_home),
        "mode": "apply" if args.apply else "dry_run",
        "backup_dir": str(backup_dir) if backup_dir else None,
        "target_provider": args.target_provider,
        "target_model": args.target_model,
        "db_reports": db_reports,
        "global_state_report": global_report,
        "doctor_report": doctor_report,
    }

    if backup_dir:
        report_path = backup_dir / "migration_report.json"
        report_path.write_text(
            json.dumps(final_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"Report written to: {report_path}")

    print_summary(db_reports, global_report, doctor_report)

    if dry_run:
        print("\nNo files were changed. Re-run with --apply when ready.")
    else:
        print("\nDone. Fully quit Codex if it is open, then reopen it and check the sidebar.")


def print_summary(
    db_reports: list[dict[str, Any]],
    global_report: dict[str, Any],
    doctor_report: dict[str, Any] | None,
) -> None:
    print("\nSummary:")
    for report in db_reports:
        print(f"- {report['db_path']}")
        print(f"  threads: {report['thread_count']}")
        print(f"  touched: {report['touched_threads']}")
        print(f"  provider changes: {report['changed_provider']}")
        print(f"  model changes: {report['changed_model']}")
        print(f"  rollout paths repaired: {report['repaired_rollout_paths']}")
        print(f"  unarchived: {report['unarchived_threads']}")
        print(f"  empty previews fixed: {report['fixed_empty_previews']}")
        if report["missing_rollout_thread_ids_after"]:
            print("  WARNING: missing rollout files after migration:")
            for thread_id in report["missing_rollout_thread_ids_after"]:
                print(f"    - {thread_id}")
        print("  current provider/model counts:")
        for item in report["provider_counts_current"]:
            print(
                f"    - {item['model_provider']} / {item['model'] or '(empty)'}: {item['count']}"
            )

    if global_report:
        print(f"- pinned threads after merge: {global_report['pinned_thread_count_after']}")
        print(f"- workspace roots after merge: {global_report['workspace_root_count_after']}")

    if doctor_report:
        print("- codex doctor:")
        if not doctor_report.get("ran"):
            print(f"  skipped: {doctor_report.get('reason')}")
        else:
            print(f"  return code: {doctor_report.get('returncode')}")
            stdout = doctor_report.get("stdout") or ""
            stderr = doctor_report.get("stderr") or ""
            if stdout.strip():
                print(stdout.strip())
            if stderr.strip():
                print(stderr.strip())


if __name__ == "__main__":
    main()

