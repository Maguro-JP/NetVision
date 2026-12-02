#!/usr/bin/env python3
"""scan.py を、鍵を置いた一時のリポジトリに当てて確かめる。

この道具が守る決まりは、public に出す前に鍵の混入を機械で止めること。戻ると、鍵が見つからないまま push され、
ローテートするしかなくなる。だから、鍵があれば終了コード 1、無ければ 0、見つけた鍵は出力に全文を出さない、
消した鍵も履歴からは見つかる、を本物のリポジトリで見る。

作り物の鍵は文字列を分けて書く（この検査自身にこのファイルが拾われないようにするため）。
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCAN = Path(__file__).resolve().parent / "scan.py"
KEY = "gh" + "p_" + "A1b2C3d4E5" * 4
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@users.noreply.github.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@users.noreply.github.com")


class Scan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.write("a.py", "x = 1\n")
        self.commit("base")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True, env=GIT_ENV)

    def write(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8")

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def scan(self, *args):
        r = subprocess.run([sys.executable, "-I", str(SCAN), *args], cwd=self.repo, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_a_key_is_found_in_the_tree_and_in_the_diff_and_is_not_printed_in_full(self):
        self.write("a.py", f'x = 1\nTOKEN = "{KEY}"\n')
        for mode in ("--tree", "--diff"):
            with self.subTest(mode=mode):
                code, out = self.scan(mode)
                self.assertEqual(code, 1, out)
                self.assertIn("a.py", out)
                self.assertIn("GitHub token", out)
                self.assertNotIn(KEY, out)  # 見つけた鍵の全文を、ログに写さない

    def test_files_without_a_key_pass_including_samples_and_ignored_lines(self):
        self.write("a.py", "x = 2\n")
        self.write("README.md", "接続先の例: DATABASE_URL=postgres://user:password@localhost:5432/app\n")  # 書き方の例示
        self.write("keep.py", f'TOKEN = "{KEY}"  # secret-leak-check: ignore\n')
        self.git("add", "-A")  # 道具は追跡しているファイルと、HEAD からの差分だけを見る。入れておかないと、見ないので通ってしまう
        for mode in ("--tree", "--diff"):
            with self.subTest(mode=mode):
                code, out = self.scan(mode)
                self.assertEqual(code, 0, out)
                self.assertIn("検出なし", out)

    def test_a_key_removed_later_is_still_found_in_the_history_only(self):
        self.write("a.py", f'x = 1\nTOKEN = "{KEY}"\n')
        self.commit("add key")
        self.write("a.py", "x = 1\n")
        self.commit("remove key")
        self.assertEqual(self.scan("--tree")[0], 0)  # 今の木には無い
        code, out = self.scan("--history")
        self.assertEqual(code, 1, out)  # 消しても履歴に残る。公開前に見つけて、ローテートさせる
        self.assertIn("GitHub token", out)


if __name__ == "__main__":
    unittest.main()
