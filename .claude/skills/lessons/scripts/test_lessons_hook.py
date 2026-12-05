#!/usr/bin/env python3
"""SessionStart フックの .claude/hooks/lessons.sh を、作った LESSONS.md で動かして確かめる。

この道具が守る決まりは、セッションの始めに差し込む教訓が「新しい 12 件」であること。
足した場所（ファイルの上から）で選ぶと、末尾に足された新しい教訓が出ず、上に残った古い「次から」
（あとで変わった決まり）が、全部のセッションの始めに差し込まれ続ける。見出しの日付で選ぶことを見る。
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[4] / ".claude" / "hooks" / "lessons.sh"
HEAD = "# 失敗の記録\n\n新しいものを上に足す。\n\n"


def entry(date: str, name: str) -> str:
    return f"## {date} {name}のこと\n場面: {name}の場面\n起きたこと: x\n判定の誤り: y\n次から: {name}の次\n\n"


def line(name: str) -> str:
    return f"- {name}の場面 → {name}の次"


class LessonsHook(unittest.TestCase):
    def inject(self, text: str) -> list:
        """LESSONS.md だけを置いた一時のリポジトリでフックを動かし、差し込む行を返す。"""
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / ".claude" / "skills" / "lessons" / "LESSONS.md"
            f.parent.mkdir(parents=True)
            f.write_text(text, encoding="utf-8")
            r = subprocess.run(["bash", str(HOOK)], cwd=d, input="{}", capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout.splitlines()

    def test_newest_twelve_are_chosen_by_the_date_in_the_heading_not_by_position(self):
        # 実際に起きた並び: 古い教訓が上に 13 件あり、新しい 2 件が末尾に足されている
        old = "".join(entry(f"2026-09-{i:02d}", f"古い{i}") for i in range(1, 14))
        out = self.inject(HEAD + old + entry("2026-12-01", "新しいA") + entry("2026-12-02", "新しいB"))
        self.assertEqual(out[0], "失敗の記録（場面 → 次から。新しい 12 件）:")
        self.assertEqual(out[1:3], [line("新しいB"), line("新しいA")])  # 末尾に足した物が、新しい順で先に出る
        self.assertEqual(out[3:13], [line(f"古い{i}") for i in range(13, 3, -1)])  # 残りの 10 件も日付の新しい順
        self.assertEqual(out[13:], ["- ほか 3 件は LESSONS.md にある"])  # 15 件のうち、古い 3 件は件数だけ

    def test_same_date_keeps_file_order_and_headings_without_a_day_or_a_date_come_last(self):
        # 同じ日付の教訓は時刻が無いので、ファイルの並びのまま。月だけの見出しはその月のどの日よりも古く、
        # 日付の形でない見出し（配った先のリポジトリが自分の形で書いた物）は一番古い物として扱い、落とさない
        text = HEAD + entry("まとめ", "日付なし") + entry("2026-10", "月だけ") + entry("2026-10-01", "月初") + entry("2026-11-28", "同日1") + entry("2026-11-28", "同日2")
        out = self.inject(text)
        self.assertEqual(out[1:], [line("同日1"), line("同日2"), line("月初"), line("月だけ"), line("日付なし")])  # 12 件以下なら「ほか」の行は出ない


if __name__ == "__main__":
    unittest.main()
