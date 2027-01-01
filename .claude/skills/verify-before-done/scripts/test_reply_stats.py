#!/usr/bin/env python3
"""reply_stats.py を、作った記録で確かめる。"""
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "reply_stats.py"
NOW = int(time.time())


def stop(ago: int, lines: int, session: str = "s1", **row) -> dict:
    return dict({"ts": NOW - ago, "session": session, "lines": lines, "questions": 0, "outside_marks": 0}, **row)


class ReplyStats(unittest.TestCase):
    def stats(self, stops, prompts=(), *args) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            f, p = Path(tmp) / "metrics.jsonl", Path(tmp) / "prompts.jsonl"
            f.write_text("".join(json.dumps(r) + "\n" for r in stops), encoding="utf-8")
            if prompts is not None:
                p.write_text("".join(json.dumps(r) + "\n" for r in prompts), encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(SCRIPT), "--file", str(f), "--prompts", str(p), *args], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

    def test_one_turn_with_many_stops_is_counted_once(self):
        """1 つのターンの間に判定が 3 回動いても、同じマーク以外の行と同じ ❓ は、1 回だけ数える（行を足し合わせて、1 行を 17 と数えた）。"""
        out = self.stats([stop(300, 3, outside_marks=1, questions=1), stop(200, 5, outside_marks=1, questions=1), stop(100, 9, outside_marks=1, questions=1)])
        self.assertIn("ターン 1、ターンの終わりの判定 3 回", out)
        self.assertIn("マーク以外の行: 1（1 ターン）", out)
        self.assertIn("❓: 1（2 つ以上のターン 0）", out)

    def test_a_prompt_or_a_smaller_count_starts_a_new_turn(self):
        """人の発言が間にあれば、行数が増えていても別のターン。行数が減っていれば、人の発言の記録が無くても別のターン。別のセッションの発言では分けない。"""
        stops = [stop(500, 2, outside_marks=1), stop(300, 5, outside_marks=1), stop(100, 1, outside_marks=1)]
        out = self.stats(stops, [{"ts": NOW - 400, "session": "s1"}, {"ts": NOW - 200, "session": "other"}])
        self.assertIn("ターン 3、", out)
        self.assertIn("マーク以外の行: 3（3 ターン）", out)
        self.assertIn("ターン 2、", self.stats(stops, [{"ts": NOW - 200, "session": "other"}]))

    def test_lines_counted_since_the_last_stop_are_added(self):
        """予定の行と経過の行は、前の判定のあとに足された分だけが行に入るので、同じターンでも足し合わせる。❓ が 2 つ以上のターンを数える。"""
        out = self.stats([stop(300, 3, progress_lines=1, questions=1), stop(200, 6, progress_lines=1, plan_lines=2, questions=2)])
        self.assertIn("経過の行 2", out)
        self.assertIn("予定の行: 2、", out)
        self.assertIn("❓: 2（2 つ以上のターン 1）", out)

    def test_period_and_unreadable_records(self):
        """期間より前に終わったターンは数えない。判定の記録が読めないときは、0 件に見せず、終了コード 3 で終える。人の発言の記録が読めないときは、そのことを 1 行で出す。"""
        out = self.stats([stop(30 * 86400, 4, outside_marks=1), stop(100, 2)], None)
        self.assertIn("ターン 1、", out)
        self.assertIn("マーク以外の行: 0", out)
        self.assertIn("行数の減り方だけで分けた", out)
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), "--file", "/srv/x/none.jsonl"], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 3)
        self.assertIn("記録が読めない", r.stderr)


if __name__ == "__main__":
    unittest.main()
