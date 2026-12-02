#!/usr/bin/env python3
"""Stop フックの .claude/hooks/lang-check.sh を、会話の記録を作って動かして確かめる。

この道具が守る決まりは、直前の応答に韓国語（ハングル）が混ざったら止めて、書き直させること。
戻ると、壊れて見える返答がそのままユーザーに出る。日本語だけの返答（中国語と重なる漢字を含む）を止めると
毎ターン止まって何も進まなくなるので、止めないことも見る。ハングルは、ソースにも書かないように、コードの番号で作る。
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[4] / ".claude" / "hooks" / "lang-check.sh"
HANGUL = chr(0xD55C) + chr(0xAE00)  # ハングルの 2 文字（ソースに文字そのものを書かない）


def say(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


class LangCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def stop(self, lines, **extra):
        # Claude Code の入力は、空白の無い JSON（フックの入口は '"stop_hook_active":true' の文字で見る）
        path = self.dir / "t.jsonl"
        path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in lines) + "\n", encoding="utf-8")
        event = dict({"transcript_path": str(path)}, **extra)
        env = dict(os.environ, LANG_RULE_STATE=str(self.state))  # 書き直しの印は、ここに置かせる（手元の状態を汚さない）
        r = subprocess.run(["bash", str(HOOK)], input=json.dumps(event, separators=(",", ":")), capture_output=True, text=True, env=env, timeout=30)
        return r.returncode, r.stderr

    def test_stops_when_the_last_reply_has_hangul_and_names_it(self):
        code, err = self.stop([user("直して"), say(f"★ 直しました。{HANGUL} です。")])
        self.assertEqual(code, 2)
        self.assertIn(HANGUL, err)
        self.assertIn("日本語で書き直す", err)
        self.assertTrue(list(self.state.glob("*.again")), "次のターンに知らせる印が置かれる")

    def test_japanese_only_passes_and_only_the_last_reply_is_judged(self):
        code, err = self.stop([user("直して"), say("★ 漢字は日本語と中国語で重なります。簡体字ではなく、日本語の漢字です。")])
        self.assertEqual((code, err), (0, ""))
        # 前の返答にハングルがあっても、書き直した最後の返答が日本語だけなら通す
        code, err = self.stop([user("直して"), say(f"★ {HANGUL}"), user("書き直して"), say("★ 日本語で書き直しました。")])
        self.assertEqual((code, err), (0, ""))
        self.assertFalse(self.state.exists())

    def test_does_not_stop_again_while_the_stop_hook_is_active(self):
        # 差し戻しの返答を、また差し戻すと終わらない
        code, err = self.stop([user("直して"), say(f"★ {HANGUL}")], stop_hook_active=True)
        self.assertEqual((code, err), (0, ""))
        code, _ = self.stop([user("直して"), say(f"★ {HANGUL}")], stop_hook_active=False)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
