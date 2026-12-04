#!/usr/bin/env python3
"""rules_sync.py を、作った CLAUDE.md で確かめる。"""

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from rules_sync import apply, key, plan, token  # noqa: E402

CIEL = "# Ciel\n\n## ユーザーの決めたこと\n\n前書き。\n\n- 時刻は日本時間で書く\n- 脆弱性は週に 1 回見る（vuln-watch）。毎日は見ない\n- 新しい決まり。中身\n\n## 応答の言語\n\n- 日本語で書く\n"


class RulesSync(unittest.TestCase):
    def test_key(self):
        self.assertEqual(key("- 脆弱性は週に 1 回見る（vuln-watch）。毎日は見ない"), "脆弱性は週に 1 回見る")
        self.assertEqual(key("- 時刻は日本時間で書く"), "時刻は日本時間で書く")
        self.assertEqual(token("- 脆弱性は毎日見る（vuln-watch）。全部"), "vuln-watch")
        self.assertIsNone(token("- 時刻は日本時間で書く"))

    def test_plan_and_apply_with_following_section(self):
        target = "# App\n\n## ユーザーの決めたこと\n\n- 時刻は日本時間で書く\n- 脆弱性は毎日見る（vuln-watch）。全部\n- このアプリだけの決まり\n\n## 次の節\n\n本文\n"
        add, replace = plan(CIEL, target)
        self.assertEqual([key(l) for l in add], ["新しい決まり"])
        self.assertEqual([(key(o), key(n)) for o, n in replace], [("脆弱性は毎日見る", "脆弱性は週に 1 回見る")])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "CLAUDE.md"
            p.write_text(target, encoding="utf-8")
            s = apply(p, add, replace)
            self.assertIn("- 脆弱性は週に 1 回見る（vuln-watch）。毎日は見ない\n- このアプリだけの決まり\n- 新しい決まり。中身\n\n## 次の節\n", s)
            self.assertNotIn("\n\n\n", s)
            self.assertEqual(plan(CIEL, s), ([], []))

    def test_apply_when_section_is_last(self):
        target = "# App\n\n## ユーザーの決めたこと\n\n- 時刻は日本時間で書く\n"
        add, replace = plan(CIEL, target)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "CLAUDE.md"
            p.write_text(target, encoding="utf-8")
            s = apply(p, add, replace)
            self.assertTrue(s.endswith("- 新しい決まり。中身\n"))  # 末尾に余分な空行を作らない（precheck の diff --check で落ちる）
            self.assertEqual(plan(CIEL, s), ([], []))

    def test_local_line_that_only_mentions_a_skill_name_is_kept(self):
        # 本文に long-dev と書いてあるだけの固有の行を、先頭が long-dev で始まる Ciel の行で上書きしない
        ciel = "## ユーザーの決めたこと\n\n- long-dev のルーティンは、紐づける（今のセッション）\n"
        target = "## ユーザーの決めたこと\n\n- 100% は一時的な物として扱う。long-dev の回でも測り直す\n"
        add, replace = plan(ciel, target)
        self.assertEqual(replace, [])
        self.assertEqual([key(l) for l in add], ["long-dev のルーティンは、紐づける"])

    def test_replace_stays_inside_the_section(self):
        # 対象節より前の節に同文の行があっても、書き換えるのは節の中だけ（節の外は触らない）
        target = ("# App\n\n## 別の節\n\n- 脆弱性は毎日見る（vuln-watch）。全部\n\n"
                  "## ユーザーの決めたこと\n\n- 脆弱性は毎日見る（vuln-watch）。全部\n")
        add, replace = plan(CIEL, target)
        self.assertEqual(len(replace), 1)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "CLAUDE.md"
            p.write_text(target, encoding="utf-8")
            s = apply(p, add, replace)
            self.assertIn("## 別の節\n\n- 脆弱性は毎日見る（vuln-watch）。全部\n", s)
            self.assertIn("## ユーザーの決めたこと\n\n- 脆弱性は週に 1 回見る（vuln-watch）。毎日は見ない\n", s)
            self.assertEqual(plan(CIEL, s), ([], []))

    def test_no_section(self):
        self.assertEqual(plan(CIEL, "# App\n\n本文だけ\n"), (None, None))

    RETIRED = {"脆弱性は毎日見る": "脆弱性は週に 1 回見る", "古い決まり": "新しい決まり", "無くなった決まり": ""}

    def test_retired_line_is_replaced_where_it_was(self):
        # 先頭の語ごと書き換えた決まり: 古い行の場所で新しい行に替える。末尾に足して古い行を残すと、逆の決まりが 2 つ並ぶ
        target = "# App\n\n## ユーザーの決めたこと\n\n- 時刻は日本時間で書く\n- 古い決まり。前の中身\n- このアプリだけの決まり\n- 脆弱性は週に 1 回見る（vuln-watch）。毎日は見ない\n\n## 次の節\n"
        add, replace = plan(CIEL, target, self.RETIRED)
        self.assertEqual(add, [])
        self.assertEqual(replace, [("- 古い決まり。前の中身", "- 新しい決まり。中身")])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "CLAUDE.md"
            p.write_text(target, encoding="utf-8")
            s = apply(p, add, replace)
        self.assertIn("- 時刻は日本時間で書く\n- 新しい決まり。中身\n- このアプリだけの決まり\n", s)
        self.assertEqual(plan(CIEL, s, self.RETIRED), ([], []))

    def test_retired_line_is_removed_when_the_new_line_is_already_there(self):
        # 前の配布で新しい行が末尾に足されている形: 古い行だけを消す。後継の無い古い行も消す。そのリポジトリ固有の行は残す
        target = "# App\n\n## ユーザーの決めたこと\n\n- 時刻は日本時間で書く\n- 古い決まり。前の中身\n- 無くなった決まり（消えた）\n- このアプリだけの決まり\n- 脆弱性は週に 1 回見る（vuln-watch）。毎日は見ない\n- 新しい決まり。中身\n"
        add, replace = plan(CIEL, target, self.RETIRED)
        self.assertEqual(add, [])
        self.assertEqual(replace, [("- 古い決まり。前の中身", ""), ("- 無くなった決まり（消えた）", "")])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "CLAUDE.md"
            p.write_text(target, encoding="utf-8")
            s = apply(p, add, replace)
        self.assertNotIn("古い決まり", s)
        self.assertNotIn("無くなった決まり", s)
        self.assertIn("- 時刻は日本時間で書く\n- このアプリだけの決まり\n", s)
        self.assertEqual(s.count("- 新しい決まり。中身"), 1)
        self.assertEqual(plan(CIEL, s, self.RETIRED), ([], []))

    def test_every_reworded_rule_in_history_is_listed_as_retired(self):
        # Ciel の決まりの履歴で消えた鍵が、retired-rules.txt に全部あること。足し忘れると、配り先に古い行が残る
        import subprocess
        root = HERE.parents[3]
        md = root / "CLAUDE.md"
        if not md.exists() or not md.read_text(encoding="utf-8").startswith("# Ciel"):
            self.skipTest("Ciel の中でだけ見る")
        from rules_sync import load_retired, section
        r = subprocess.run(["git", "-C", str(root), "log", "--format=%h", "--", "CLAUDE.md"], capture_output=True, text=True)
        commits = r.stdout.split()
        if r.returncode != 0 or len(commits) < 2:
            self.skipTest("履歴が無い（浅い clone）")
        now = {key(l) for l in section(md.read_text(encoding="utf-8"))[1]}
        gone = set()
        for c in commits:
            t = subprocess.run(["git", "-C", str(root), "show", f"{c}:CLAUDE.md"], capture_output=True, text=True).stdout
            gone |= {key(l) for l in section(t)[1]} - now
        retired = load_retired(root)
        self.assertEqual(sorted(gone - set(retired)), [])
        self.assertEqual(sorted(v for v in retired.values() if v and v not in now), [])


if __name__ == "__main__":
    unittest.main()
