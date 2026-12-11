#!/usr/bin/env python3
"""tidy_report.py を、作ったリポジトリで確かめる。"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "tidy_report.py"


class TidyReport(unittest.TestCase):
    def test_lists_junk_and_empty_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True)
            g("init", "-q", "-b", "main")
            (repo / "a.py").write_text("x", encoding="utf-8")
            (repo / "cache" / "__pycache__").mkdir(parents=True)
            (repo / "cache" / "__pycache__" / "a.pyc").write_text("x", encoding="utf-8")
            (repo / "empty").mkdir()
            g("add", "-A")
            g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
            # gh の有無で結果が変わらないように、git だけを置いた PATH で動かす（gh が入っていても使えない状態にする）
            with tempfile.TemporaryDirectory() as bin_dir:
                (Path(bin_dir) / "git").symlink_to(shutil.which("git"))
                env = dict(os.environ, PATH=bin_dir)
                r = subprocess.run([sys.executable, "-I", str(SCRIPT)], cwd=str(repo), capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("余計なファイル", r.stdout)
            self.assertIn("a.pyc", r.stdout)
            self.assertIn("`empty`", r.stdout)
            self.assertIn("リモートブランチ", r.stdout)

    def test_lists_junk_and_big_files_with_japanese_names(self):
        # git は、日本語などの名前に引用符を付けて出す。そのまま読むと、名前の終わりが合わず、大きさも取れずに、片付ける物の一覧から黙って抜ける
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True)
            g("init", "-q", "-b", "main")
            (repo / "記録.log").write_text("x", encoding="utf-8")
            (repo / "大きい.bin").write_bytes(b"0" * (5 * 1024 * 1024 + 1))
            try:  # UTF-8 でない名前が 1 つあっても、そこで落ちずに、ほかのファイルを見る
                with open(os.path.join(os.fsencode(tmp), b"bad\xff.txt"), "wb") as f:
                    f.write(b"x")
            except (OSError, ValueError):
                pass  # この環境では、その名前のファイルを作れない
            g("add", "-A")
            g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
            with tempfile.TemporaryDirectory() as bin_dir:
                (Path(bin_dir) / "git").symlink_to(shutil.which("git"))
                r = subprocess.run([sys.executable, "-I", str(SCRIPT)], cwd=str(repo), capture_output=True, text=True, env=dict(os.environ, PATH=bin_dir))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("- 余計なファイル（キャッシュ、OS のごみ、ログ）: `記録.log`", r.stdout)
            self.assertIn("- 大きなファイル（5MB 超）: `大きい.bin`", r.stdout)


if __name__ == "__main__":
    unittest.main()
