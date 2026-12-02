#!/usr/bin/env python3
"""Stop フックの gate.sh を、マークを置いた一時のディレクトリと会話の記録を作って動かして確かめる。

この道具が守る決まりは、マーク（.claude/feedback-session か .claude/quiet）のあるセッションで、会話に出す行を
★ ↩ 🔵 ❓ で始まる 3 行以内にすること。戻ると、了解や経過の文が会話に流れ続ける。
マークの無いセッションを止めると、関係の無い作業が止まるので、止めないことも見る。
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parent / "gate.sh"


def say(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def call(tid):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": "ls"}}]}}


def result(tid):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def mark(self, name="feedback-session"):
        (self.dir / ".claude").mkdir(exist_ok=True)
        (self.dir / ".claude" / name).write_text("検索\n", encoding="utf-8")

    def stop(self, lines, **extra):
        # Claude Code の入力は、空白の無い JSON（フックの入口は '"stop_hook_active":true' の文字で見る）
        path = self.dir / "t.jsonl"
        path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in lines) + "\n", encoding="utf-8")
        r = subprocess.run(["bash", str(GATE)], input=json.dumps(dict({"transcript_path": str(path)}, **extra), separators=(",", ":")), cwd=self.dir, capture_output=True, text=True, timeout=30)
        return r.returncode, r.stderr

    def test_stops_long_or_unmarked_replies_and_passes_short_marked_ones(self):
        self.mark()
        code, err = self.stop([user("検索を直して"), say("★ 検索: 直しました。\n↩ 並べ替え: 足しました。\n❌ 検索: 落ちた 0 件。\n❓ 配布: 配ってよいですか")])
        self.assertEqual(code, 2)
        self.assertIn("4 行", err)
        code, err = self.stop([user("検索を直して"), say("了解です。直します。")])
        self.assertEqual(code, 2)
        self.assertIn("例: 了解です", err)
        self.assertEqual(self.stop([user("検索を直して"), say("★ 検索: 直しました。\n❕ 検索: 落ちた 0 件。")]), (0, ""))
        self.assertEqual(self.stop([user("検索を直して"), say("了解です。")], stop_hook_active=True), (0, ""))  # 差し戻しの返答は、また止めない

    def test_texts_between_tool_calls_count_and_an_earlier_turn_does_not(self):
        self.mark("quiet")  # 自律の作業のマークでも同じ
        mid = [user("調べて"), say("★ 調べます。\n🔵 1 件目。"), call("t1"), result("t1"), say("🔵 2 件目。\n🔵 3 件目。")]
        code, _ = self.stop(mid)
        self.assertEqual(code, 2)  # ツールの結果は人の発言ではない。途中の文も合わせて 4 行
        code, _ = self.stop([user("前の依頼"), say("了解です。\n進めます。\n書きます。\n終わります。")] + [user("次の依頼"), say("★ 次: 終わりました。")])
        self.assertEqual(code, 0)  # 前のターンの行は数えない

    def test_without_a_mark_nothing_is_stopped(self):
        self.assertEqual(self.stop([user("直して"), say("了解です。\n進めます。\n書きます。\n終わります。")]), (0, ""))


if __name__ == "__main__":
    unittest.main()
