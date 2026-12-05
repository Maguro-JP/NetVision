#!/usr/bin/env python3
"""Stop フックの .claude/hooks/lang-check.sh を、会話の記録を作って動かして確かめる。

この道具が守る決まりは、直前の応答に韓国語（ハングル）が混ざったら止めて、書き直させること。
戻ると、壊れて見える返答がそのままユーザーに出る。日本語だけの返答（中国語と重なる漢字を含む）を止めると
毎ターン止まって何も進まなくなるので、止めないことも見る。ハングルは、ソースにも書かないように、コードの番号で作る。
差し戻しの返答をまた止めない見分け（stop_hook_active）は、入力の JSON の書き方（空白、改行）で変わらないことも見る。
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[4] / ".claude" / "hooks" / "lang-check.sh"
HANGUL = chr(0xD55C) + chr(0xAE00)  # ハングルの 2 文字（ソースに文字そのものを書かない）
# 同じ入力の、JSON の書き方。JSON は区切りの前後に空白や改行を入れてよいので、フックはどの書き方でも同じに動く
WRITINGS = {
    "空白無し": lambda e: json.dumps(e, separators=(",", ":")),
    "コロンのあとに空白（json.dumps の既定）": json.dumps,
    "コロンの前後に空白": lambda e: json.dumps(e, separators=(" , ", " : ")),
    "改行と字下げ": lambda e: json.dumps(e, indent=2),
}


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

    def feed(self, raw):
        env = dict(os.environ, LANG_RULE_STATE=str(self.state))  # 書き直しの印は、ここに置かせる（手元の状態を汚さない）
        r = subprocess.run(["bash", str(HOOK)], input=raw, capture_output=True, text=True, env=env, timeout=30)
        return r.returncode, r.stderr

    def stop(self, lines, write=WRITINGS["空白無し"], **extra):
        path = self.dir / "t.jsonl"
        path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in lines) + "\n", encoding="utf-8")
        pad = extra.pop("pad", None)
        event = dict({"transcript_path": str(path)}, **extra)
        if pad is not None:
            event["last_assistant_message"] = pad  # 入力を大きくするだけの欄。フックは読まない
        return self.feed(write(event))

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
        # 差し戻しの返答を、また止めない。文字の並びで見分けると、空白の入った書き方で外れて、止めた直後にまた止める（B-028）
        for name, write in WRITINGS.items():
            with self.subTest(shape=name, stop_hook_active=True):
                code, err = self.stop([user("直して"), say(f"★ {HANGUL}")], write=write, stop_hook_active=True)
                self.assertEqual((code, err), (0, ""))
            with self.subTest(shape=name, stop_hook_active=False):
                code, _ = self.stop([user("直して"), say(f"★ {HANGUL}")], write=write, stop_hook_active=False)
                self.assertEqual(code, 2)

    def test_large_input_is_still_checked(self):
        # 入力の全体を引数で渡すと、1 つの引数の上限（約 128KB）を超えた入力で python3 が起動できず、126 で終わって検査が黙って外れる（B-029）
        pad = "あ" * 45000  # UTF-8 で約 135KB
        code, err = self.stop([user("直して"), say(f"★ {HANGUL}")], pad=pad)
        self.assertEqual(code, 2)
        self.assertIn(HANGUL, err)
        self.assertEqual(self.stop([user("直して"), say("★ 日本語です。")], pad=pad), (0, ""))
        # 再入のときは、大きい入力でも止めずに 0 で終わる
        self.assertEqual(self.stop([user("直して"), say(f"★ {HANGUL}")], pad=pad, stop_hook_active=True), (0, ""))

    def test_other_hooks_run_with_large_input(self):
        # 同じ渡し方をしていた lang-rule、pr-nudge、skill-nudge も、大きい入力で 126 にならない
        raw = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "PR " + "あ" * 45000,
                          "tool_name": "Bash", "tool_input": {"command": "git push"}}, ensure_ascii=False)
        for name in ("lang-rule", "pr-nudge", "skill-nudge"):
            with self.subTest(hook=name):
                r = subprocess.run(["bash", str(HOOK.with_name(name + ".sh"))], input=raw, capture_output=True, text=True,
                                   env=dict(os.environ, LANG_RULE_STATE=str(self.state)), timeout=30)
                self.assertEqual((r.returncode, r.stderr), (0, ""))
        r = subprocess.run(["bash", str(HOOK.with_name("skill-nudge.sh"))], input=raw, capture_output=True, text=True, timeout=30)
        self.assertIn("solo-pr-flow", r.stdout)  # 大きい入力でも、入力の語に合う行を出す

    def test_input_that_is_not_a_json_object_passes_silently(self):
        # 読めない入力では、止めず（2 を返さず）、Traceback も出さずに 0 で終わる。見分けを JSON の読み取りの側に移しても変えない
        for raw in ("", "JSON ではない文", "[1, 2]", '{"transcript_path": "t.jsonl", "stop_hook_active": true'):
            with self.subTest(raw=raw):
                self.assertEqual(self.feed(raw), (0, ""))


if __name__ == "__main__":
    unittest.main()
