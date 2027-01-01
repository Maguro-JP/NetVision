#!/usr/bin/env python3
"""pending.py を、偽の gh（PATH の先頭に置く）で確かめる。ネットワークは使わない。

確かめること: 答えの無い項目を落とさない、読めないリポジトリを「無い」や 0 件に見せない、数が observe.py と合う。
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILLS = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SKILLS / "skill-upkeep" / "scripts"))
import observe  # noqa: E402
import pending  # noqa: E402

TEXT = """# 判断待ち

答えが付いたら「答え:」を足し、反映したら「反映済み」と書く。

## 2026-10-01 答えの行が無い
- 決めてほしいこと: 赤か青か
- 推す案: 赤

## 2026-10-02 日付の付いた答え
- 決めてほしいこと: 丸か四角か
- 答え（2026-10-02）: 丸

## 2026-10-03 空の答え
- 何を決めてほしいか: 縦か横か
- 答え:

## 2026-10-04 反映した
- 何: 設定を変える。反映済み

## 2026-10-05 手順の文に印の名前が出るだけ
- ユーザーにしかできないこと: 設定を変える。変えたら、この項目を「反映済み」にする

## 2026-10-06 元の形の答え
- 答え: A（2026-10-06、ユーザーの返答）
"""
OPEN = ["2026-10-01 答えの行が無い", "2026-10-03 空の答え", "2026-10-05 手順の文に印の名前が出るだけ"]

# o/ok は読める。o/none はリポジトリはあるがファイルが無い。ほかは API が断る
FAKE_GH = """#!{python}
import base64, json, sys
path = sys.argv[2]
if path == "repos/o/ok/contents/docs/reports/pending.md":
    print(json.dumps({{"encoding": "base64", "content": base64.b64encode({text!r}.encode()).decode()}}))
elif path in ("repos/o/ok", "repos/o/none"):
    print(sys.argv[4:] and "main" or json.dumps({{"default_branch": "main"}}))
elif path.startswith("repos/o/none/") or path.startswith("repos/o/hidden"):
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    sys.exit(1)
else:
    print("gh: access is not enabled (HTTP 403)", file=sys.stderr)
    sys.exit(1)
"""


class Cli(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        gh = Path(d.name) / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable, text=TEXT), encoding="utf-8")
        gh.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{d.name}{os.pathsep}{os.environ['PATH']}"}

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(HERE / "pending.py"), *args], capture_output=True, text=True, env=self.env)

    def test_list_shows_items_without_an_answer(self):
        r = self.run_cli("list", "o/ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("o/ok: 答え待ち 3 件", r.stdout)
        for title in OPEN:
            self.assertIn(title, r.stdout)
        self.assertIn("決めてほしいこと: 赤か青か", r.stdout)
        self.assertIn("何を決めてほしいか: 縦か横か", r.stdout)
        self.assertNotIn("日付の付いた答え", r.stdout)
        self.assertEqual(self.run_cli("list", "--count", "o/ok").stdout.strip(), "3")

    def test_missing_file_is_zero(self):
        r = self.run_cli("list", "o/none")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "o/none: pending.md が無い"))
        r = self.run_cli("list", "--count", "o/none")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "0"))

    def test_unreadable_is_not_missing_nor_zero(self):
        # 見えないリポジトリは、ファイルが無いときと同じ 404 を返す
        for repo, why in (("o/denied", "HTTP 403"), ("o/hidden", "HTTP 404")):
            r = self.run_cli("list", repo)
            self.assertEqual(r.returncode, 3, r.stdout)
            self.assertIn(f"{repo}: 読めない（", r.stdout)
            self.assertIn(why, r.stdout)
            r = self.run_cli("list", "--count", repo)
            self.assertEqual((r.returncode, r.stdout.strip()), (3, ""))
            self.assertIn(f"{repo}: 読めない（", r.stderr)
        r = self.run_cli("list", "--count", "o/ok", "o/denied")
        self.assertEqual((r.returncode, r.stdout.strip()), (3, "3"))

    def test_answer_on_unreadable_repo_says_so(self):
        r = self.run_cli("answer", "o/denied", "1", "A")
        self.assertEqual(r.returncode, 3)
        self.assertIn("o/denied: 読めない（", r.stderr)

    def test_patrol_reads_the_count(self):
        sh = SKILLS / "patrol" / "scripts" / "patrol.sh"
        r = subprocess.run(["bash", str(sh), "o/ok"], capture_output=True, text=True, env=self.env)
        self.assertIn("答え待ち: 3 件", r.stdout)


class Answer(unittest.TestCase):
    def put(self, n, answer="B"):
        return pending.with_answer(TEXT, pending.sections(TEXT)[n - 1], answer, "2026-11-01")

    def test_adds_a_line_when_there_is_none(self):
        self.assertEqual(self.put(1), TEXT.replace("- 推す案: 赤\n", "- 推す案: 赤\n- 答え: B（2026-11-01、ユーザーの返答）\n"))
        self.assertEqual(len(pending.open_items(self.put(1))), 2)

    def test_fills_an_empty_line_and_appends_to_an_answer(self):
        self.assertIn("縦か横か\n- 答え: B（2026-11-01、ユーザーの返答）\n", self.put(3))
        self.assertIn("- 答え（2026-10-02）: 丸 / B（2026-11-01、ユーザーの返答）\n", self.put(2))


class SameCount(unittest.TestCase):
    def test_observe_counts_the_same(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "r"
            (repo / "docs/reports").mkdir(parents=True)
            (repo / "docs/reports/pending.md").write_text(TEXT, encoding="utf-8")
            for a in (["init", "-q", "-b", "main"], ["add", "docs/reports/pending.md"],
                      ["-c", "user.name=t", "-c", "user.email=t@users.noreply.github.com", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "x"],
                      ["update-ref", "refs/remotes/origin/main", "HEAD"]):
                subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
            o = observe.observe(repo, "2000-01-01", set(), fetch=False)
        self.assertEqual(o["pending_open"], len(OPEN))
        self.assertEqual([s["title"] for s in pending.open_items(TEXT)], OPEN)


if __name__ == "__main__":
    unittest.main()
