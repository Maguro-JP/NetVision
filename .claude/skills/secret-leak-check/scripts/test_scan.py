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

    def test_a_range_git_cannot_read_is_not_reported_as_clean(self):
        """git が失敗したら、読めていないと言って終了コード 3 で終わる。空の出力を「検出なし」に見せない。

        戻ると、範囲の名前を間違えた検査（無いブランチ、取っていない origin/main）が通り、鍵を見ないまま push される。
        """
        self.write("a.py", f'x = 1\nTOKEN = "{KEY}"\n')
        self.commit("key")
        for rng in ("no-such-ref", "no-such-ref..HEAD", "HEAD..no-such-ref"):
            with self.subTest(rng=rng):
                code, out = self.scan("--diff", rng)
                self.assertEqual(code, 3, out)
                self.assertIn("読めない", out)
                self.assertNotIn("検出なし", out)
        code, out = self.scan("--diff", "HEAD~1..HEAD")  # 読める範囲は、今までどおり見つける
        self.assertEqual(code, 1, out)

    def test_outside_a_repository_the_diff_and_the_history_are_not_reported_as_clean(self):
        """リポジトリの外では、差分と履歴は読めない。作業ツリーだけは、ファイルをじかに読む。"""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.py").write_text(f'TOKEN = "{KEY}"\n', encoding="utf-8")
            env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(Path(d).resolve().parent))  # 上のディレクトリのリポジトリを拾わせない
            for mode, want in (("--diff", 3), ("--history", 3), ("--tree", 1)):
                with self.subTest(mode=mode):
                    r = subprocess.run([sys.executable, "-I", str(SCAN), mode], cwd=d, capture_output=True, text=True, timeout=60, env=env)
                    self.assertEqual(r.returncode, want, r.stdout + r.stderr)
                    self.assertNotIn("検出なし", r.stdout)

    def test_a_staged_key_is_found_before_the_first_commit(self):
        """コミットがまだ無いリポジトリでも、git add した物を見る（HEAD が無くて差分が取れないことを、検出なしに見せない）。"""
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=d, check=True, capture_output=True, env=GIT_ENV)
            (Path(d) / "a.py").write_text(f'TOKEN = "{KEY}"\n', encoding="utf-8")
            subprocess.run(["git", "add", "a.py"], cwd=d, check=True, capture_output=True, env=GIT_ENV)
            r = subprocess.run([sys.executable, "-I", str(SCAN), "--diff"], cwd=d, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("a.py", r.stdout)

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
        self.git("add", "-A")  # 追跡している物として、木と HEAD からの差分の両方に出す（追跡していないままの物は、下のテストで見る）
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

    def test_a_key_in_an_untracked_file_is_found_before_it_is_added(self):
        # まだ git add していない新しいファイルは、次の git add でそのままコミットに入る。見ないと、鍵が検査を通って push される
        self.write("new.py", f'TOKEN = "{KEY}"\n')
        self.write("設定.txt", f"token: {KEY}\n")  # 日本語の名前は、git が引用符を付けて出す。読めずに飛ばさない
        for args in ((), ("--tree",), ("--diff",), ("--diff", "HEAD")):
            with self.subTest(args=args):
                code, out = self.scan(*args)
                self.assertEqual(code, 1, out)
                self.assertIn("new.py", out)
                self.assertIn("設定.txt", out)
                self.assertNotIn(KEY, out)

    def test_untracked_files_outside_the_question_are_not_reported(self):
        # .gitignore で外したファイルはコミットに入らない。手元の .env で毎回止めると、検査を外されてしまう
        self.write(".gitignore", "local.env\n")
        self.write("local.env", f"TOKEN={KEY}\n")
        for args in ((), ("--tree",), ("--diff",)):
            with self.subTest(args=args):
                code, out = self.scan(*args)
                self.assertEqual(code, 0, out)
        # コミットの範囲（PR の差分）を聞かれたときは、その範囲に無い手元のファイルを混ぜない
        self.write("new.py", f'TOKEN = "{KEY}"\n')
        code, out = self.scan("--diff", "HEAD..HEAD")
        self.assertEqual(code, 0, out)

    def keys_are_reported_under_their_own_names(self, names):
        # git は、日本語や引用符のある名前に引用符を付け、空白のある名前の後ろにタブを付けて出す。そのまま読むと、
        # ファイルを開けずに飛ばすか、直前のファイルの名前で出て、鍵のあるファイルが分からなくなる
        for n in names:
            try:
                self.write(n, f"token: {KEY}\n")
            except OSError:
                self.skipTest(f"この環境では {n!r} という名前のファイルを作れない")
        self.git("add", "-A")
        total = f"重大 {len(names)} / 注意 0"
        for mode in ("--tree", "--diff"):
            with self.subTest(mode=mode):
                code, out = self.scan(mode)
                self.assertEqual(code, 1, out)
                self.assertIn(total, out)
                for n in names:
                    self.assertIn(f" {n}:1\n", out)
        self.git("commit", "-q", "-m", "add keys")
        code, out = self.scan("--history")
        self.assertEqual(code, 1, out)
        self.assertIn(total, out)
        for n in names:
            self.assertIn(f":{n}\n", out)

    def test_a_key_in_a_file_with_a_japanese_name_or_a_space_is_reported_under_its_own_name(self):
        self.keys_are_reported_under_their_own_names(["設定.txt", "a b.py", "設定 2.txt"])

    def test_a_key_in_a_file_with_a_quote_a_backslash_or_a_newline_is_reported_under_its_own_name(self):
        self.keys_are_reported_under_their_own_names(['q"uote.txt', "back\\slash.txt", "new\nline.txt"])

    def test_an_added_line_that_looks_like_a_diff_header_is_read_as_content(self):
        # 足した行の中身が「++」で始まると、差分では「+++」で始まる。名前の行と取り違えると、その行の鍵を飛ばし、
        # 中身に書いた名前（検査から外れる .png など）で、続く行の鍵も見えなくなる
        cases = {"++ で始まる行": f'x = 1\n++ TOKEN = "{KEY}"\n',
                 "++ b/名前 の行": f'x = 1\n++ b/x.png\nTOKEN = "{KEY}"\n',
                 "CR で切った見出し": f'x = 1\ny\rdiff --git a/x.png b/x.png\r+++ b/x.png\r@@ -0,0 +1 @@\nTOKEN = "{KEY}"\n'}
        for what, text in cases.items():
            with self.subTest(what=what):
                self.tearDown()
                self.setUp()  # 履歴に前の場合の鍵を残さない
                (self.repo / "a.py").write_bytes(text.encode("utf-8"))
                code, out = self.scan("--diff")
                self.assertEqual(code, 1, out)
                self.assertIn(" a.py:", out)
                self.commit(what)
                code, out = self.scan("--history")
                self.assertEqual(code, 1, out)
                self.assertIn(":a.py\n", out)

    def test_a_key_in_a_file_whose_content_git_does_not_print_in_a_diff_is_found(self):
        # git は、NUL を含むファイルと、.gitattributes で binary にしたファイルの差分を「Binary files … differ」の 1 行にする。
        # 差分の行だけを読むと、--tree で見つかる鍵が、コミットの前の --diff と、公開の前の --history で見つからない
        self.write(".gitattributes", "*.pem binary\n")
        self.write("server.pem", f"token: {KEY}\n")
        for n in ("blob.bin", "設定 2.dat"):
            (self.repo / n).write_bytes(b"\x00\x01\n" + f"token: {KEY}\n".encode("utf-8") + b"\x00\n")
        self.git("add", "-A")
        code, out = self.scan("--diff")
        self.assertEqual(code, 1, out)
        for loc in (" server.pem:1\n", " blob.bin:2\n", " 設定 2.dat:2\n"):
            self.assertIn(loc, out)
        self.commit("add binaries")
        for args in (("--diff", "HEAD~1..HEAD"), ("--history",)):
            with self.subTest(args=args):
                code, out = self.scan(*args)
                self.assertEqual(code, 1, out)
                self.assertIn("重大 3 / 注意 0", out)
                for n in ("server.pem", "blob.bin", "設定 2.dat"):
                    self.assertIn(n, out)
        # 消したファイルは、その範囲で足された物ではないので出さない
        self.git("rm", "-q", "server.pem", "blob.bin", "設定 2.dat")
        self.commit("remove binaries")
        code, out = self.scan("--diff", "HEAD~1..HEAD")
        self.assertEqual(code, 0, out)

    def test_the_git_settings_of_the_user_do_not_change_what_is_read(self):
        # 差分の形は git の設定で変わる（名前の前の b/ が無い・別の字になる、色の記号が付く、外の diff に差し替わる）。
        # 設定のある人の手元でだけ、鍵が「検出なし」になったり、ファイルの名前が「?」になったりしない
        settings = (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("color.ui", "always"), ("diff.external", "true"))
        self.write("a.py", f'x = 1\nTOKEN = "{KEY}"\n')
        for name, value in settings:
            with self.subTest(mode="--diff", setting=name):
                self.git("config", name, value)
                code, out = self.scan("--diff")
                self.git("config", "--unset", name)
                self.assertEqual(code, 1, out)
                self.assertIn(" a.py:2\n", out)
        self.commit("add key")
        for name, value in settings:
            with self.subTest(mode="--history", setting=name):
                self.git("config", name, value)
                code, out = self.scan("--history")
                self.git("config", "--unset", name)
                self.assertEqual(code, 1, out)
                self.assertIn(":a.py\n", out)


if __name__ == "__main__":
    unittest.main()
