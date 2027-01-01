#!/usr/bin/env python3
"""tidy.py の、消してよいブランチと消してはいけないブランチの判定を確かめる。

この道具は API でリモートのブランチを消す。デフォルトブランチ、開いている PR のブランチ、未マージの変更があるブランチを
消すと戻せないので、判定の関数に表を渡して、残すべき物が残ることを見る（API は呼ばない）。
"""

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tidy  # noqa: E402

MERGED = {"number": 7, "merged_at": "2026-11-01T00:00:00Z"}
CLOSED_NOT_MERGED = {"number": 8, "merged_at": None}


def judge(branches, default="main", open_heads=(), contained=(), prs=None):
    prs = prs or {}
    asked = []

    def closed_prs(b):
        asked.append(b)
        return prs.get(b, [])

    keep, drop = tidy.judge(branches, default, set(open_heads), set(contained), closed_prs)
    return dict(keep), dict(drop), asked


class Judge(unittest.TestCase):
    def test_unreadable_pr_state_keeps_the_branch(self):
        # 閉じた PR の一覧が読めないとき（API の失敗）は、落ちずに残す。読めないことを「PR が無い」と同じ文にしない
        keep, drop = tidy.judge(["work/a"], "main", set(), set(), lambda b: None)
        self.assertEqual((keep, drop), ([("work/a", "PR の状態を読めない")], []))

    def test_lists_are_read_past_the_first_page(self):
        # 開いている PR が 100 本を超えても、101 本目を読み落とさない（読み落とすと、PR が開いているブランチを消す側に入れる）
        import json
        asked = []

        def fake(path, check=True):
            asked.append(path)
            return json.dumps([{"head": {"ref": f"b{len(asked)}-{i}"}} for i in range(100 if path.endswith("&page=1") else 1)])

        self.addCleanup(setattr, tidy, "gh", tidy.gh)
        tidy.gh = fake
        self.assertEqual(len(tidy.pages("repos/o/r/pulls?state=open")), 101)
        self.assertEqual(asked, ["repos/o/r/pulls?state=open&per_page=100&page=1", "repos/o/r/pulls?state=open&per_page=100&page=2"])

    def test_default_branch_is_never_dropped(self):
        # git branch --merged は、デフォルトブランチ自身も「含まれる」に入れて返す
        keep, drop, _ = judge(["main"], contained=["main"])
        self.assertEqual((keep, drop), ({}, {}))

    def test_open_pr_branch_is_kept_even_when_it_looks_merged(self):
        keep, drop, asked = judge(["feature/a"], open_heads=["feature/a"], contained=["feature/a"], prs={"feature/a": [MERGED]})
        self.assertEqual(list(keep), ["feature/a"])
        self.assertEqual(drop, {})
        self.assertEqual(asked, [])  # 開いている PR があれば、それ以上は調べない

    def test_branch_with_unmerged_changes_is_kept(self):
        keep, drop, _ = judge(["work/no-pr", "work/closed"], prs={"work/closed": [CLOSED_NOT_MERGED]})
        self.assertEqual(sorted(keep), ["work/closed", "work/no-pr"])  # PR が無い物も、閉じただけの物も残す
        self.assertEqual(drop, {})

    def test_branch_contained_in_default_or_with_merged_pr_is_dropped(self):
        keep, drop, _ = judge(["done/contained", "done/squashed", "work/other"], contained=["done/contained"], prs={"done/squashed": [CLOSED_NOT_MERGED, MERGED]})
        self.assertEqual(sorted(drop), ["done/contained", "done/squashed"])
        self.assertIn("#7", drop["done/squashed"])
        self.assertEqual(list(keep), ["work/other"])

    def test_handoff_talk_branch_is_kept_even_when_it_looks_finished(self):
        # 引き継ぎと会話の専用のブランチは、PR がマージ済みに見えても、main に含まれて見えても消さない（消すと、連絡と引き継ぎが全部消える）
        keep, drop, asked = judge(["claude/handoff-talk", "done/contained"], contained=["claude/handoff-talk", "done/contained"],
                                  prs={"claude/handoff-talk": [MERGED]})
        self.assertEqual(list(keep), ["claude/handoff-talk"])
        self.assertEqual(list(drop), ["done/contained"])
        self.assertEqual(asked, [])


if __name__ == "__main__":
    unittest.main()
