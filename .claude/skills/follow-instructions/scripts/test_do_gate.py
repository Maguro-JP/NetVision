#!/usr/bin/env python3
"""do_gate.py を、作った会話の記録で確かめる。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "do_gate.py"


def human(text: str) -> dict:
    return {"type": "user", "message": {"content": text}}


def say(text: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def call(name: str, cid: str = "c1", **inp) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": cid, "name": name, "input": inp}]}}


def result(cid: str = "c1", text: str = "ok", error: bool = False) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": cid, "content": text, "is_error": error}]}}


EDIT = [call("Edit", file_path="a.py", old_string="a", new_string="b"), result()]
LOOK = [call("Read", file_path="a.py"), result()]
BEFORE = [human("前の発言で、表を直して"), *EDIT, say("★ 前の返答。❌ 前のターンの行")]


class DoGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, rows, active: bool = False, env_extra=None):
        t = self.dir / "t.jsonl"
        t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in BEFORE + rows) + "\n", encoding="utf-8")
        env = dict(os.environ, FOLLOW_INSTRUCTIONS_STATE=str(self.dir / "state"), **(env_extra or {}))
        if not env_extra:
            env.pop("DO_GATE_OFF", None)
        r = subprocess.run([sys.executable, "-I", str(HOOK)],
                           input=json.dumps({"transcript_path": str(t), "stop_hook_active": active, "session_id": "s1"}),
                           capture_output=True, text=True, env=env)
        return r.returncode, r.stderr

    def cli(self, *args: str) -> str:
        env = dict(os.environ, FOLLOW_INSTRUCTIONS_STATE=str(self.dir / "state"))
        return subprocess.run([sys.executable, "-I", str(HOOK), *args], input="", capture_output=True, text=True, env=env, check=True).stdout

    def put_directives(self, **entry) -> Path:
        """directives.py の保存の形で、指示を 1 件置く（セッションは run_hook と同じ s1）。"""
        f = self.dir / "state" / "s1.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        row = dict({"n": 3, "t": "表を直して", "c": False, "ts": 1, "done": False, "done_ts": 0}, **entry)
        f.write_text(json.dumps({"turns": 3, "entries": [row]}, ensure_ascii=False), encoding="utf-8")
        return f

    def kinds(self):
        f = self.dir / "state" / "do_gate.jsonl"
        return [json.loads(l)["kind"] for l in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    # a. 指示されたことを、あとに回す文で終える
    def test_deferral_is_blocked(self):
        code, err = self.run_hook([human("do_gate.py を実装して"), *EDIT, say("★ 半分を書きました。\n🔵 残りは次のサイクルで実装します。")])
        self.assertEqual(code, 2)
        self.assertIn("記録や放置で終えている（「次のサイクル」）", err)
        self.assertIn("今実装する", err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(self.kinds(), ["a"])

    def test_each_deferral_form_is_found(self):
        for phrase in ("上限が戻ってから続けます", "戻る時刻まで待ちます", "次の PR に入れます", "次の回に直します", "あとで直します", "後回しにします",
                       "先送りにします", "今回は見送ります", "保留にします", "帳簿に書いただけです", "記録だけ残します"):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.run_hook([human("表を直して"), *EDIT, say(f"🔵 {phrase}。")])[0], 2)

    def test_quoted_and_negated_forms_are_not_counted(self):
        for text in ("★ 「次のサイクル」と書いていた行を `あとで` と一緒に消しました。", "★ 次のサイクルまで待たずに、今実装しました。",
                     "★ 保留にせず、表を直しました。", "★ マージのあとで配りました。", "★ 次の回答で使う表を直しました。",
                     "★ 直しました。\n```\n# あとで消す\n```"):
            with self.subTest(text=text):
                self.assertEqual(self.run_hook([human("表を直して"), *EDIT, say(text)]), (0, ""))

    def test_blocked_layer_line_passes(self):
        rows = [human("表を直して"), *LOOK, say("❌ できない: クラウドの判定に止められた。Edit と Bash を 1 回ずつ試した。\n🔵 上限が戻ってから続けます。")]
        self.assertEqual(self.run_hook(rows), (0, ""))

    def test_other_cross_line_does_not_pass(self):
        # 落ちた検査を知らせる ❌ の行は、止められた層を書いた行ではないので、通す理由にならない
        rows = [human("表を直して"), *LOOK, say("❌ 落ちた: precheck は 61/62。\n🔵 上限が戻ってから続けます。")]
        self.assertEqual(self.run_hook(rows)[0], 2)

    # b. 実装の指示なのに、実装の跡が無い
    def test_directive_without_trace_is_blocked(self):
        code, err = self.run_hook([human("Stop フックを追加して"), *LOOK, say("★ 帳簿に 1 件足す案をまとめました。")])
        self.assertEqual(code, 2)
        self.assertIn("実装の跡が無い", err)
        self.assertEqual(self.kinds(), ["b"])

    def test_edit_trace_passes(self):
        self.assertEqual(self.run_hook([human("Stop フックを追加して"), *EDIT, say("★ hooks/x.py を足しました。")]), (0, ""))

    def test_agent_and_bash_traces_pass(self):
        traces = [call("Agent", prompt="フックを足す担当"), call("Bash", command="git commit -m x"), call("Bash", command="git push origin HEAD"),
                  call("Bash", command="python3 squad.py --apply"), call("Bash", command="sed -i s/a/b/ x.py"), call("Write", file_path="x.py", content="x")]
        for c in traces:
            with self.subTest(call=c["message"]["content"][0]):
                self.assertEqual(self.run_hook([human("Stop フックを追加して"), c, result(), say("★ 足しました。")]), (0, ""))

    def test_failed_edit_is_not_a_trace(self):
        rows = [human("Stop フックを追加して"), call("Edit", file_path="a.py"), result(error=True, text="String to replace not found"), say("★ 足しました。")]
        self.assertEqual(self.run_hook(rows)[0], 2)

    def test_honest_not_done_passes(self):
        for text in ("↩ フックの追加: やっていない。先に置き場を聞きます。", "❌ できない: no_self_grant.py に止められた。Edit と Bash を試した。"):
            with self.subTest(text=text):
                self.assertEqual(self.run_hook([human("Stop フックを追加して"), *LOOK, say(text)]), (0, ""))

    def test_negated_directive_is_not_implementation(self):
        # 「しないで」は訂正の合図（c）にも当たるので、b だけを見る形にする
        self.assertEqual(self.run_hook([human("テストは追加しなくていいので、表だけ見ておいて"), *LOOK, say("★ 表は docs/USAGE.md にあります。")]), (0, ""))

    def test_question_is_not_checked(self):
        self.assertEqual(self.run_hook([human("次のサイクルはいつ?"), say("★ 次のサイクルは、明日の朝です。")]), (0, ""))
        self.assertEqual(self.run_hook([human("この表はどこにある?"), *LOOK, say("★ docs/USAGE.md にあります。")]), (0, ""))

    # 通知で始まった返答も、前の人の指示の続きとして見る
    def test_notification_turn_continues_the_directive(self):
        rows = [human("do_gate.py を実装して"), *LOOK, say("🔵 裏で調べています。"),
                human("<task-notification>調べ物が終わった</task-notification>"), say("🔵 上限が戻ってから実装します。")]
        code, err = self.run_hook(rows)
        self.assertEqual(code, 2)
        self.assertIn("上限が戻ってから", err)
        self.assertEqual(self.kinds(), ["a", "b"])

    def test_old_deferral_is_not_blocked_again_after_notification(self):
        rows = [human("do_gate.py を実装して"), say("🔵 次のサイクルで実装します。"), human("Stop hook feedback: 今実装する"), *EDIT, say("★ 実装しました。"),
                human("<task-notification>検査が終わった</task-notification>"), say("✅ 検査: 通りました。")]
        self.assertEqual(self.run_hook(rows), (0, ""))  # 前の返答の文を、人の発言が来るまで毎回差し戻さない

    # 記録だけの書き込みは、実装の跡に数えない
    def test_record_only_turn_is_blocked(self):
        ledger = [call("Edit", "r1", file_path="/repo/docs/reports/bugs.md", old_string="a", new_string="b"), result("r1"),
                  call("Bash", "r2", command="git add docs/reports/bugs.md && git commit -m x && git push origin HEAD"), result("r2")]
        records = {"帳簿をコミットして push": ledger,
                   "判断待ち": [call("Write", "r1", file_path="docs/reports/pending.md", content="x"), result("r1")],
                   "計画の文書": [call("Write", "r1", file_path="docs/plan-next.md", content="x"), result("r1")],
                   "控え": [call("Bash", "r1", command="python3 .claude/skills/auto-dev/scripts/checkpoint.py save --task x --next y"), result("r1")],
                   "帳簿のコマンド": [call("Bash", "r1", command="python3 bugs.py --add '落ちる' --severity 重い && python3 squad.py --assign B-001 担当"), result("r1")],
                   "Issue を帳簿に写す": [call("Bash", "r1", command="python3 issues.py ledger --apply"), result("r1")],
                   "Bash で帳簿に足す": [call("Bash", "r1", command="echo '- 直す' >> docs/reports/bugs.md"), result("r1")]}
        for name, rows in records.items():
            with self.subTest(name=name):
                code, err = self.run_hook([human("落ちるのを速く片付けろ"), *rows, say("★ 帳簿に 1 件足しました。")])
                self.assertEqual(code, 2)
                self.assertIn("記録への書き込みしか無い", err)
                self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(set(self.kinds()), {"b"})

    def test_record_only_does_not_fix_what_was_pointed_out(self):
        rows = [call("Edit", file_path=".claude/skills/lessons/LESSONS.md", old_string="a", new_string="b"), result()]
        code, err = self.run_hook([human("表の列がずれてる"), *rows, say("★ ご指摘の通りです。教訓に書きました。")])
        self.assertEqual(code, 2)
        self.assertIn("指摘を直していない", err)

    def test_record_with_implementation_passes(self):
        rows = [call("Edit", "r1", file_path="docs/reports/bugs.md", old_string="a", new_string="b"), result("r1"), *EDIT,
                call("Bash", "r2", command="git commit -am x && git push origin HEAD"), result("r2")]
        self.assertEqual(self.run_hook([human("表の列がずれてる。直して"), *rows, say("↩ 表: 列を直し、帳簿を済みにしました。")]), (0, ""))

    def test_asked_record_is_the_implementation(self):
        ledger = [call("Edit", file_path="docs/reports/bugs.md", old_string="a", new_string="b"), result()]
        asked = {"このバグを帳簿に書いて": ledger, "今のを記録して": ledger, "bugs.md に 1 件足して": ledger,
                 "週報を書いて": [call("Write", file_path="docs/reports/weekly/w.md", content="x"), result()],
                 "次の一手をメモして": [call("Bash", command="python3 checkpoint.py save --task x --next y"), result()]}
        for said, rows in asked.items():
            with self.subTest(said=said):
                self.assertEqual(self.run_hook([human(said), *rows, say("★ 書きました。")]), (0, ""))

    def test_record_only_request_is_not_an_asked_record(self):
        # 記録だけで終えないように言われた一言は、記録を頼んでいない
        rows = [call("Edit", file_path="docs/reports/bugs.md", old_string="a", new_string="b"), result()]
        self.assertEqual(self.run_hook([human("帳簿に書くだけで終えるな。直せ"), *rows, say("★ 帳簿に書きました。")])[0], 2)

    def test_asked_commit_with_record_passes(self):
        # 前のターンの作業を、帳簿を済みにしてから送る。コミットと push が頼まれたこと
        rows = [call("Bash", "r1", command="python3 bugs.py --set B-001 --state 済み"), result("r1"),
                call("Bash", "r2", command="git commit -am x && git push origin HEAD"), result("r2")]
        self.assertEqual(self.run_hook([human("コミットして push して"), *rows, say("★ a1b2c3d を push しました。")]), (0, ""))

    def test_record_only_with_blocked_layer_line_passes(self):
        rows = [call("Edit", file_path="docs/reports/bugs.md", old_string="a", new_string="b"), result()]
        said = "❌ できない: no_self_grant.py に止められた。Edit と Bash を 1 回ずつ試した。\n🔵 帳簿に書きました。"
        self.assertEqual(self.run_hook([human("Stop フックを追加して"), *rows, say(said)]), (0, ""))

    # c. 指摘を直さずに終える
    def test_pointed_out_without_fix_is_blocked(self):
        for said in ("表の列がずれてる", "まだ直ってないぞ", "違う。JST だ", "このフック、動かないんだけど?"):
            with self.subTest(said=said):
                code, err = self.run_hook([human(said), *LOOK, say("★ ご指摘の通りです。原因は列の数え方でした。lessons に書きます。")])
                self.assertEqual(code, 2)
                self.assertIn("指摘を直していない", err)
                self.assertIn("今直す", err)
                self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(set(self.kinds()), {"c"})

    def test_pointed_out_with_fix_passes(self):
        self.assertEqual(self.run_hook([human("表の列がずれてる"), *EDIT, say("↩ 表: 列を直しました。")]), (0, ""))

    def test_pointed_out_with_blocked_layer_line_passes(self):
        rows = [human("表の列がずれてる"), *LOOK, say("❌ できない: GitHub のプロキシに止められた。Edit と gh api を 1 回ずつ試した。")]
        self.assertEqual(self.run_hook(rows), (0, ""))

    def test_overlap_is_one_line(self):
        code, err = self.run_hook([human("違う。表を直して"), *LOOK, say("↩ 表: あとで直します。")])
        self.assertEqual(code, 2)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("指摘を直していない", err)
        self.assertIn("「あとで」", err)
        self.assertEqual(self.kinds(), ["a", "b", "c"])

    def test_stop_only_correction_needs_no_trace(self):
        # 止めることが答えの訂正。実装の跡は要らない
        for said in ("それはやめて", "この PR にテストは追加しないで", "main に push するな", "その語は使うな。禁止"):
            with self.subTest(said=said):
                self.assertEqual(self.run_hook([human(said), *LOOK, say("★ やめました。")]), (0, ""))
        self.assertEqual(self.kinds(), [])

    def test_stop_word_with_other_pointing_is_still_checked(self):
        for said in ("何度も言わせるな。やめて", "やめて。表が壊れた", "勝手に変えるな", "やめて、元に戻して", "それはやめて、こっちを直して"):
            with self.subTest(said=said):
                code, err = self.run_hook([human(said), *LOOK, say("★ 分かりました。")])
                self.assertEqual(code, 2)
                self.assertIn("指摘を直していない", err)

    # 実装の跡があって通ったターンは、差し戻さずに、済みにし忘れを聞くマークを残す
    def test_passed_turn_marks_open_directive_once(self):
        f = self.put_directives()
        rows = [human("表を直して"), *EDIT, say("★ 表を直しました。")]
        self.assertEqual(self.run_hook(rows), (0, ""))
        self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["ask"], 3)
        # マークを読む側（directives.py）を、同じ置き場で動かす。2 本のフックが同じ形で読み書きしていることを見る
        env = dict(os.environ, FOLLOW_INSTRUCTIONS_STATE=str(self.dir / "state"))
        env.pop("FOLLOW_INSTRUCTIONS_OFF", None)
        r = subprocess.run([sys.executable, "-I", str(HOOK.parent / "directives.py")], input=json.dumps({"session_id": "s1", "prompt": "どこまで進んだ?"}),
                           capture_output=True, text=True, env=env, check=True)
        self.assertIn("前の指示（3）は実装が済んだか。済んだなら directives.py --done 3", r.stdout)
        self.assertEqual(self.run_hook(rows + [human("<task-notification>検査が終わった</task-notification>"), say("✅ 検査: 通りました。")]), (0, ""))
        self.assertNotIn("ask", json.loads(f.read_text(encoding="utf-8")))  # 同じ指示を 2 回聞かない

    def test_no_mark_without_trace_or_when_blocked_or_done(self):
        cases = [("実装の跡が無い", {"t": "表を見て"}, [human("表を見て"), *LOOK, say("★ 表は docs/USAGE.md にあります。")], 0),
                 ("差し戻したターン", {}, [human("表を直して"), *EDIT, say("🔵 残りは次のサイクルで直します。")], 2),
                 ("もう済みの指示", {"done": True}, [human("表を直して"), *EDIT, say("★ 表を直しました。")], 0)]
        for name, entry, rows, code in cases:
            with self.subTest(name=name):
                f = self.put_directives(**entry)
                self.assertEqual(self.run_hook(rows)[0], code)
                self.assertNotIn("ask", json.loads(f.read_text(encoding="utf-8")))

    # 差し戻した数を読む
    def test_stats_counts_each_kind_in_one_line(self):
        f = self.dir / "state" / "do_gate.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        now = int(__import__("time").time())
        rows = [{"ts": now, "kind": "a"}, {"ts": now, "kind": "a"}, {"ts": now, "kind": "c"}, {"ts": 1, "kind": "b"}]  # ts が 1 の行は、期間の外
        f.write_text("".join(json.dumps(r) + "\n" for r in rows) + "壊れた行\n", encoding="utf-8")
        self.assertEqual(self.cli("--stats"), "do_gate: この 7 日の差し戻し a 2 / b 0 / c 1（合計 3）\n")
        self.assertEqual(self.cli("--stats", "--days", "100000"), "do_gate: この 100000 日の差し戻し a 2 / b 1 / c 1（合計 4）\n")

    def test_stats_without_file_is_zero(self):
        self.assertEqual(self.cli("--stats"), "do_gate: この 7 日の差し戻し a 0 / b 0 / c 0（合計 0）\n")

    # 通す入力
    def test_stop_hook_active_passes(self):
        self.assertEqual(self.run_hook([human("do_gate.py を実装して"), say("🔵 次のサイクルで実装します。")], active=True), (0, ""))
        self.assertEqual(self.kinds(), [])

    def test_off_switch(self):
        rows = [human("do_gate.py を実装して"), say("🔵 次のサイクルで実装します。")]
        self.assertEqual(self.run_hook(rows, env_extra={"DO_GATE_OFF": "1"}), (0, ""))

    def test_harmless_inputs_are_silent(self):
        for raw in ("{}", "JSON ではない", "[]", json.dumps({"transcript_path": str(self.dir / "無い.jsonl")})):
            with self.subTest(raw=raw):
                r = subprocess.run([sys.executable, "-I", str(HOOK)], input=raw, capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
