#!/usr/bin/env python3
"""directives.py の動きを、一時ディレクトリの保持先で確かめる。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "directives.py"


def run(prompt: str, state: str, sid: str = "t1") -> str:
    env = dict(os.environ, FOLLOW_INSTRUCTIONS_STATE=state)
    env.pop("FOLLOW_INSTRUCTIONS_OFF", None)
    p = subprocess.run(
        [sys.executable, "-I", str(HOOK)],
        input=json.dumps({"session_id": sid, "prompt": prompt}),
        capture_output=True, text=True, env=env, check=True,
    )
    return p.stdout


def cli(state: str, *args: str, sid="t1"):
    """CLI として動かす。sid が None なら、セッションの ID を環境変数で渡さない（新しいファイルを選ぶ動きを見る）。"""
    env = dict(os.environ, FOLLOW_INSTRUCTIONS_STATE=state)
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    if sid:
        env["CLAUDE_CODE_SESSION_ID"] = sid
    p = subprocess.run([sys.executable, "-I", str(HOOK), *args], input="", capture_output=True, text=True, env=env)
    return p.returncode, p.stdout, p.stderr


class Directives(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_directive_is_kept_and_reinjected(self):
        self.assertIn("ブランチは claude/ で始めて", run("ブランチは claude/ で始めて", self.state))
        out = run("README を読んで", self.state)
        self.assertIn("ブランチは claude/ で始めて", out)

    def test_question_and_paste_are_not_kept(self):
        self.assertEqual("", run("どのブランチで作業してる?", self.state))
        self.assertEqual("", run("必ず " + "あ" * 500, self.state))

    def test_correction_injects_protocol_and_counts(self):
        out = run("違う。言った通りに JST で書いて", self.state)
        self.assertIn("訂正を受けた", out)
        self.assertIn("（訂正）違う。言った通りに JST で書いて", out)
        self.assertNotIn("回目", out)
        out = run("勝手に description を縮めるな", self.state)
        self.assertIn("訂正は 2 回目", out)
        self.assertIn("ユーザーの決めたこと", out)

    def test_system_prompt_is_ignored(self):
        self.assertEqual("", run("<wake reason=\"external-event\">必ず見ろ</wake>", self.state))

    def test_several_directives_are_counted(self):
        out = run("テストを足して スキルも配って CLAUDE.md にも書け", self.state)
        self.assertIn("指示が 3 個ある", out)
        self.assertNotIn("個ある", run("README を直して", self.state))

    def test_off_switch(self):
        env = dict(os.environ, FOLLOW_INSTRUCTIONS_STATE=self.state, FOLLOW_INSTRUCTIONS_OFF="1")
        p = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps({"session_id": "x", "prompt": "違う"}),
                           capture_output=True, text=True, env=env, check=True)
        self.assertEqual("", p.stdout)

    # 指示ごとの「実装が済んだか」
    def test_open_and_done_round_trip(self):
        run("do_gate.py を実装して", self.state)
        code, out, _ = cli(self.state, "--open")
        self.assertEqual(code, 0)
        self.assertEqual(out, "1 do_gate.py を実装して\n")
        code, out, _ = cli(self.state, "--done", "1")
        self.assertEqual(code, 0)
        self.assertIn("do_gate.py を実装して", out)
        self.assertEqual(cli(self.state, "--open")[:2], (1, ""))  # 無ければ何も出さず、終了コード 1
        code, out, _ = cli(self.state, "--list")
        self.assertEqual(code, 0)
        self.assertIn("1 済み do_gate.py を実装して", out)

    def test_done_by_head_of_text(self):
        run("README の表を直して", self.state)
        run("テストを足して", self.state)
        self.assertEqual(cli(self.state, "--done", "README", "の表")[0], 0)  # 空白の入った文の頭も、1 つの頭として読む
        self.assertEqual(cli(self.state, "--open")[1], "2 テストを足して\n")

    def test_done_refuses_unknown_and_ambiguous(self):
        run("テストを足して", self.state)
        run("テストを直して", self.state)
        code, out, err = cli(self.state, "--done", "テストを")
        self.assertEqual(code, 2)  # 2 件に当たる頭では、どれも済みにしない
        self.assertIn("1 テストを足して", err)
        self.assertEqual(cli(self.state, "--done", "無い指示")[0], 1)
        self.assertEqual(len(cli(self.state, "--open")[1].splitlines()), 2)

    def test_old_format_file_is_read_as_open(self):
        old = {"turns": 5, "entries": [{"n": 4, "t": "ブランチは claude/ で始めて", "c": False, "ts": 1}]}
        (Path(self.state) / "t1.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(cli(self.state, "--open")[1], "4 ブランチは claude/ で始めて\n")
        self.assertIn("- 4（未実装）ブランチは claude/ で始めて", run("README を読んで", self.state))

    def test_open_directives_are_injected_first(self):
        run("README の表を直して", self.state)
        run("テストを足して", self.state)
        cli(self.state, "--done", "2")
        out = run("どこまで進んだ?", self.state)
        self.assertIn("- 1（未実装）README の表を直して", out)
        self.assertIn("- 2（済み）テストを足して", out)
        self.assertLess(out.index("README の表を直して"), out.index("テストを足して"))  # 新しい順より、未実装が先

    def test_open_directives_are_kept_until_done(self):
        for i in range(5):
            run(f"スキル {i} を足して", self.state)
        self.assertEqual(len(cli(self.state, "--open")[1].splitlines()), 5)  # 差し込む件数を超えても、済むまで忘れない
        out = run("どこまで進んだ?", self.state)
        self.assertEqual(out.count("（未実装）"), 3)  # 差し込むのは 3 件まで。毎ターンの文字を増やさない
        self.assertIn("ほかに未実装が 2 件", out)

    def test_done_hint_is_injected_once_per_turn(self):
        for i in range(3):
            out = run(f"スキル {i} を足して", self.state)
        self.assertEqual(out.count("済んだら directives.py --done <番号>"), 1)  # 行ごとには付けない
        cli(self.state, "--done", "1")
        cli(self.state, "--done", "2")
        cli(self.state, "--done", "3")
        self.assertNotIn("--done", run("どこまで進んだ?", self.state))  # 未実装が無ければ付けない

    def set_ask(self, n: int) -> None:
        """do_gate.py が、実装の跡があって通ったターンに残すマーク。"""
        f = Path(self.state) / "t1.json"
        st = json.loads(f.read_text(encoding="utf-8"))
        st["ask"] = n
        f.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")

    def test_ask_mark_is_asked_once(self):
        run("表を直して", self.state)
        self.set_ask(1)
        self.assertIn("前の指示（1）は実装が済んだか。済んだなら directives.py --done 1", run("どこまで進んだ?", self.state))
        self.assertNotIn("前の指示", run("ほかには?", self.state))

    def test_ask_mark_waits_for_human_turn(self):
        run("表を直して", self.state)
        self.set_ask(1)
        self.assertEqual("", run("<task-notification>検査が終わった</task-notification>", self.state))  # 通知のターンでは消さない
        self.assertIn("前の指示（1）", run("どこまで進んだ?", self.state))

    def test_ask_mark_for_done_directive_is_dropped(self):
        run("表を直して", self.state)
        self.set_ask(1)
        cli(self.state, "--done", "1")
        self.assertNotIn("前の指示", run("どこまで進んだ?", self.state))

    def test_cli_without_session_id_reads_newest_file(self):
        run("古いセッションの指示で", self.state, sid="old")
        run("新しいセッションの指示で", self.state, sid="new")
        os.utime(Path(self.state) / "old.json", (1, 1))
        self.assertEqual(cli(self.state, "--open", sid=None)[1], "1 新しいセッションの指示で\n")
        self.assertEqual(cli(self.state, "--open", "--session", "old", sid=None)[1], "1 古いセッションの指示で\n")

    def test_cli_does_not_read_other_session(self):
        run("ほかのセッションの指示で", self.state, sid="other")
        self.assertEqual(cli(self.state, "--open", sid="mine")[:2], (1, ""))  # 自分のセッションに指示が無ければ、ほかを出さない


if __name__ == "__main__":
    unittest.main()
