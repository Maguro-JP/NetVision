#!/usr/bin/env python3
"""tidy_report.py を、作ったリポジトリで確かめる。"""

import json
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

    def test_old_pending_counts_only_unanswered_sections(self):
        """30 日より古い判断待ちは、答えの無い節だけを数える。答えのある節の見出しと、節の中の日付のある行は数えない
        （答えのある節を足して、4 件を 7 件と出した）。空の「答え:」は、答えが無い物として数える。"""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True)
            g("init", "-q", "-b", "main")
            (repo / "docs" / "reports").mkdir(parents=True)
            (repo / "docs" / "reports" / "pending.md").write_text(
                "# 判断待ち\n\n"
                "## 2020-01-01 配布の Actions が始まらない\n- 決めてほしいこと: 支払いを直すか\n- 2020-01-02 に 3 回確かめた\n- 答え:\n\n"
                "## 2020-01-03 PR 待ち: 直し\n- 決めてほしいこと: マージするか\n- 答え（2020-01-04）: 進める。反映済み\n\n"
                "## 2999-01-01 新しい件\n- 決めてほしいこと: どちらにするか\n", encoding="utf-8")
            g("add", "-A")
            g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
            with tempfile.TemporaryDirectory() as bin_dir:
                (Path(bin_dir) / "git").symlink_to(shutil.which("git"))
                r = subprocess.run([sys.executable, "-I", str(SCRIPT)], cwd=str(repo), capture_output=True, text=True, env=dict(os.environ, PATH=bin_dir))
            self.assertEqual(r.returncode, 0, r.stderr)
            out = r.stdout.splitlines()
            line = out[out.index("### 判断待ち") + 1]
            self.assertIn("1 件", line)
            self.assertIn("配布の Actions", line)
            self.assertNotIn("PR 待ち", line)
            self.assertNotIn("確かめた", line)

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


# クラウドのセッションの gh の代わり。GraphQL を使う gh pr / gh issue は 403 で断り、gh api は answers.json の答えを返す
FAKE_GH = """#!{python}
import json, sys
from pathlib import Path
a = sys.argv[1:]
answers = json.loads((Path(__file__).resolve().parent / "answers.json").read_text(encoding="utf-8"))
if a[:1] != ["api"]:
    sys.exit("HTTP 403: GitHub GraphQL is not available")
path, _, query = a[1].partition("?")
q = dict(x.split("=", 1) for x in query.split("&"))
rows = answers.get(path.rsplit("/", 1)[-1] + ":" + q["state"])
if rows is None:
    print(json.dumps(dict(message="Forbidden")))
    sys.exit("gh: Forbidden (HTTP 403)")
n, page = int(q["per_page"]), int(q.get("page", 1))
print(json.dumps(rows[(page - 1) * n:page * n]))
"""
OLD = "2020-01-01T00:00:00Z"


def pr(number, head, merged_at=None, login="owner"):
    return {"number": number, "title": head, "created_at": OLD, "merged_at": merged_at, "draft": False, "user": {"login": "a"},
            "head": {"ref": head, "user": {"login": login}}, "base": {"ref": "main", "user": {"login": "owner"}}}


class PullsAndIssues(unittest.TestCase):
    """開いている PR と Issue を REST で読み、読めないときは読めないと出す。消せるブランチは PR の状態でも決める。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo, self.bin = root / "repo", root / "bin"
        self.bin.mkdir()
        (self.bin / "git").symlink_to(shutil.which("git"))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(root / "origin.git")], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.git("remote", "add", "origin", str(root / "origin.git"))
        self.commit("a")
        self.git("push", "-q", "origin", "main", "main:contained")
        for b in ("squashed", "opened", "closed", "forked", "nopr"):  # どれも main に無いコミットを持つ
            self.git("switch", "-q", "-c", b, "main")
            self.commit(b)
            self.git("push", "-q", "origin", b)
        self.git("switch", "-q", "main")
        self.answers = {
            "pulls:open": [pr(3, "opened")],
            # forked は、フォークの同じ名前のブランチの PR がマージされただけで、このリポジトリのブランチは未マージ
            "pulls:closed": [pr(1, "squashed", OLD), pr(2, "closed"), pr(5, "forked", OLD, login="other")],
            "issues:open": [{"number": 4, "title": "i", "created_at": OLD}, {"number": 3, "title": "opened", "created_at": OLD, "pull_request": {}}],
        }

    def git(self, *a):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *a], capture_output=True, text=True, check=True)

    def commit(self, name):
        (self.repo / name).write_text(name, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", name)

    def report(self, gh=True):
        if gh:
            (self.bin / "answers.json").write_text(json.dumps(self.answers), encoding="utf-8")
            (self.bin / "gh").write_text(FAKE_GH.replace("{python}", sys.executable), encoding="utf-8")
            (self.bin / "gh").chmod(0o755)
        r = subprocess.run([sys.executable, "-I", str(SCRIPT)], cwd=str(self.repo), capture_output=True, text=True, env=dict(os.environ, PATH=str(self.bin)))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def line(self, out, start):
        return next((x for x in out.splitlines() if x.startswith(start)), "")

    def test_reads_open_pulls_and_issues_by_rest(self):
        out = self.report()
        self.assertIn("### 開いている PR\n- 14 日より古いもの: #3（opened）\n", out)
        self.assertIn("### 開いている Issue\n- 90 日より古いもの: #4\n", out)  # PR の #3 は Issue に数えない
        self.assertNotIn("読め", out)

    def test_squash_merged_branch_is_deletable(self):
        out = self.report()
        drop, keep = self.line(out, "- 消せる"), self.line(out, "- 残す")
        for b in ("squashed", "contained"):
            self.assertIn(f"`{b}`", drop)
            self.assertNotIn(f"`{b}`", keep)
        for b in ("opened", "closed", "forked", "nopr"):
            self.assertIn(f"`{b}`", keep)
            self.assertNotIn(f"`{b}`", drop)

    def test_reads_past_the_first_page(self):
        # 101 件目の開いている PR を読み落とすと、そのブランチを「消せる」に並べてしまう
        self.answers["pulls:open"] = [pr(1000 + i, f"x{i}") for i in range(100)] + [pr(3, "contained")]
        self.assertNotIn("`contained`", self.line(self.report(), "- 消せる"))

    def assert_unreadable(self, out, reason):
        self.assertIn(f"### 開いている PR\n- 読めない（{reason}", out)
        self.assertIn(f"### 開いている Issue\n- 読めない（{reason}", out)
        self.assertIn("PR の状態は読めていない", out)
        self.assertNotIn("開いている PR は無い", out)
        drop = self.line(out, "- 消せる")
        self.assertIn("`contained`", drop)  # git だけで分かる物は出す
        self.assertNotIn("`squashed`", drop)

    def test_says_unreadable_when_api_fails(self):
        self.answers = {}
        self.assert_unreadable(self.report(), "gh: Forbidden (HTTP 403)")

    def test_says_unreadable_without_gh(self):
        self.assert_unreadable(self.report(gh=False), "gh が無い")


if __name__ == "__main__":
    unittest.main()
