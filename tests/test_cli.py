from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


THREAD_ID = "019e871c-200c-7722-857e-b44efeb72082"


def make_codex_home(base: Path) -> Path:
    codex_home = base / ".codex"
    codex_home.mkdir()
    sessions_dir = codex_home / "sessions" / "2026" / "06" / "02"
    sessions_dir.mkdir(parents=True)
    rollout_file = sessions_dir / f"rollout-2026-06-02T14-53-47-{THREAD_ID}.jsonl"
    rollout_file.write_text('{"type":"session_meta"}\n', encoding="utf-8")

    db_path = codex_home / "state_5.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            create table threads (
                id text primary key,
                rollout_path text not null,
                created_at integer not null,
                updated_at integer not null,
                source text not null,
                model_provider text not null,
                cwd text not null,
                title text not null,
                sandbox_policy text not null,
                approval_mode text not null,
                archived integer not null default 0,
                archived_at integer,
                model text,
                preview text not null default '',
                created_at_ms integer,
                updated_at_ms integer,
                recency_at integer not null default 0,
                recency_at_ms integer not null default 0
            )
            """
        )
        conn.execute(
            """
            insert into threads (
                id, rollout_path, created_at, updated_at, source,
                model_provider, cwd, title, sandbox_policy, approval_mode,
                archived, archived_at, model, preview, created_at_ms, updated_at_ms
            ) values (?, ?, 1, 2, 'local', 'openrouter', ?, 'Test thread',
                      'danger-full-access', 'never', 1, 2, 'old-model', '', 1000, 2000)
            """,
            (THREAD_ID, "/missing/rollout.jsonl", str(base / "Project")),
        )
        conn.commit()
    finally:
        conn.close()

    (codex_home / ".codex-global-state.json").write_text("{}", encoding="utf-8")
    (codex_home / "auth.json").write_text('{"do_not_copy": true}', encoding="utf-8")
    return codex_home


class CliTest(unittest.TestCase):
    def run_cli(self, codex_home: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "codex_local_history_migrator",
                "--codex-home",
                str(codex_home),
                *args,
            ],
            cwd=ROOT,
            env={"PYTHONPATH": str(SRC)},
            text=True,
            capture_output=True,
            check=False,
        )

    def test_dry_run_does_not_modify_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            codex_home = make_codex_home(Path(tmp))
            proc = self.run_cli(codex_home)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("DRY RUN", proc.stdout)

            conn = sqlite3.connect(codex_home / "state_5.sqlite")
            try:
                provider, archived = conn.execute(
                    "select model_provider, archived from threads where id = ?",
                    (THREAD_ID,),
                ).fetchone()
            finally:
                conn.close()

            self.assertEqual(provider, "openrouter")
            self.assertEqual(archived, 1)

    def test_apply_migrates_provider_repairs_path_and_backs_up_without_auth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            codex_home = make_codex_home(base)
            backup_dir = base / "backup"

            proc = self.run_cli(
                codex_home,
                "--apply",
                "--target-provider",
                "openai",
                "--target-model",
                "gpt-5.5",
                "--backup-dir",
                str(backup_dir),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            conn = sqlite3.connect(codex_home / "state_5.sqlite")
            try:
                row = conn.execute(
                    "select model_provider, model, archived, rollout_path, preview "
                    "from threads where id = ?",
                    (THREAD_ID,),
                ).fetchone()
            finally:
                conn.close()

            self.assertEqual(row[0], "openai")
            self.assertEqual(row[1], "gpt-5.5")
            self.assertEqual(row[2], 0)
            self.assertTrue(Path(row[3]).exists())
            self.assertEqual(row[4], "Test thread")
            self.assertTrue((backup_dir / "migration_report.json").exists())
            self.assertFalse((backup_dir / "auth.json").exists())

            global_state = json.loads(
                (codex_home / ".codex-global-state.json").read_text(encoding="utf-8")
            )
            self.assertIn(THREAD_ID, global_state["pinned-thread-ids"])


if __name__ == "__main__":
    unittest.main()

