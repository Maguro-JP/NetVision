#!/usr/bin/env python3
"""defer_gate.py（Stop）が、先延ばしの形で終える返答を、原因の行が無いときだけ差し戻すことを確かめる。

確かめること: (1) 先延ばしの形の行があり原因の行が無いと止まる (2) 原因の行があれば通る (3) 先延ばしの形の行が無ければ通る
(4) 人の発言が先延ばしを指示していれば通る (5) コードの囲み・引用・行の中のコードの中の語では止まらない
(6) 通知とフックの差し戻しの文は人の発言に数えない (7) 同じ返答を 2 回続けて差し戻さない (8) 壊れた入力と止める指定では止めない
(9) 人の「任せる」は先延ばしの指示に数えない (10) 打ち消しの形・担当に出した形・「」で挙げた語では止まらない
(11) 同じ行の別の所の打ち消しでは通さない。
状態の置き場は COMMON_SENSE_STATE で一時の場所にし、本物の ~/.claude を読み書きしない。
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gates import HOOKS, feedback, notices, say, user  # noqa: E402


def run(lines, active=False, last=None, state=None, raw=None, **env):
    d = tempfile.mkdtemp()
    p = Path(d) / "t.jsonl"
    p.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")
    payload = {"session_id": "s", "transcript_path": str(p), "stop_hook_active": active, "hook_event_name": "Stop"}
    if last is not None:
        payload["last_assistant_message"] = last
    e = dict(os.environ, COMMON_SENSE_STATE=state or tempfile.mkdtemp(), **env)
    if "COMMON_SENSE_OFF" not in env:
        e.pop("COMMON_SENSE_OFF", None)
    inp = raw if raw is not None else json.dumps(payload, ensure_ascii=False)
    r = subprocess.run([sys.executable, "-I", str(HOOKS / "defer_gate.py")], input=inp, capture_output=True, text=True, timeout=60, env=e)
    return r.returncode, r.stderr


DEFER = "★ 配布が遅れているリポジトリは、その経路に任せます。"
CAUSE = "🔵 原因: 配布の PR が draft のままで、ready にする操作をツールの権限が止める。新しい PR に置き換えた"


class DeferGate(unittest.TestCase):
    def test_1_defer_without_cause_blocks_with_one_line(self):
        code, out = run([user("週の回をして"), say(DEFER)])
        self.assertEqual(code, 2)
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("1 行", out)
        self.assertIn("🔵 原因:", out)

    def test_2_cause_line_passes(self):
        self.assertEqual(run([user("週の回をして"), say(DEFER + "\n" + CAUSE)])[0], 0)
        self.assertEqual(run([user("週の回をして"), say(DEFER + "\n🔵 原因: 短い")])[0], 2)  # 10 文字に満たない

    def test_3_no_defer_passes(self):
        self.assertEqual(run([user("直して"), say("★ 直しました。")])[0], 0)

    def test_4_user_asked_to_defer_passes(self):
        for w in ("あとでいい", "次でいい", "見送って"):
            with self.subTest(w=w):
                self.assertEqual(run([user(f"それは{w}"), say("★ 次の回に回します。")])[0], 0)

    def test_9_leave_it_to_you_is_not_a_permission_to_defer(self):
        # 「任せる」は、自分で最後までやれという指示。先延ばしの許しに数えると、自律で回る回の全部でフックが外れる
        self.assertEqual(run([user("あとは任せる"), say(DEFER)])[0], 2)

    def test_10_negated_delegated_and_mentioned_words_pass(self):
        # 止めてはいけない、いつもの文: 先延ばしをしないと書いた行、担当に出した行、語を「」で挙げた行
        for t in ("★ バグは放置しません。その回で直しました。", "★ 後回しにせず、原因を調べて直しました。", "★ 見送らずに直しました。",
                  "★ 次の回に回しません。今の回で直しました。", "★ B-102 は担当に任せ、親が差分を読みました。",
                  "★ 「任せています」と書いていた所を、原因から直しました。"):
            with self.subTest(t=t):
                self.assertEqual(run([user("直して"), say(t)])[0], 0)

    def test_11_negation_elsewhere_in_the_line_does_not_excuse(self):
        for t in ("★ 配布は次の回にします。今回は直せません。", "★ 持ち主に任せたので、見ていません。", "★ 放置します。直しません。"):
            with self.subTest(t=t):
                self.assertEqual(run([user("週の回をして"), say(t)])[0], 2)

    def test_5_code_quote_inline_are_ignored(self):
        for t in ("★ 書きました。\n```\n見送る\n```", "★ 見ました。\n> 次の回に任せる", "★ `defer-words.txt` に `見送` を足しました。"):
            with self.subTest(t=t):
                self.assertEqual(run([user("作って"), say(t)])[0], 0)

    def test_6_notice_and_feedback_are_not_human(self):
        lines = [user("週の回をして"), say("★ 進めます。"), notices(1), feedback("見送って"), say(DEFER)]
        self.assertEqual(run(lines)[0], 2)

    def test_7_same_reply_is_not_blocked_twice(self):
        st = tempfile.mkdtemp()
        lines = [user("週の回をして"), say(DEFER)]
        self.assertEqual(run(lines, state=st)[0], 2)
        self.assertEqual(run(lines, state=st)[0], 0)
        self.assertEqual(run(lines, active=True)[0], 0)

    def test_8_broken_input_and_off(self):
        self.assertEqual(run([], raw="{")[0], 0)
        self.assertEqual(run([], raw="{}")[0], 0)
        self.assertEqual(run([user("x"), say(DEFER)], COMMON_SENSE_OFF="1")[0], 0)

    def test_last_message_is_read_first(self):
        self.assertEqual(run([user("週の回をして"), say("★ 進めます。")], last=DEFER)[0], 2)


if __name__ == "__main__":
    unittest.main()
