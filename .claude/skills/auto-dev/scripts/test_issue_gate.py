#!/usr/bin/env python3
"""issue_gate.py（Stop）を、作った会話の記録と一時のリポジトリで確かめる（ネットワークは使わない）。

確かめること:
  - long-dev・auto-dev のサイクルで作業（編集、commit、push）をしたターンを、Issue を読んだ記録が無いか 24 時間より古いときに差し戻し、新しければ通す
  - ユーザーの指示から続く作業は、通知で起きたターンでも通す
  - 人がほかの話をしたターン、マーカーの無いリポジトリ、子のセッション、読むだけのターン、止められた commit、origin の無いリポジトリでは通す
  - 読もうとして読めなかったターン（issues.py が終了コード 3）、読めなかった記録が新しいとき、理由の 1 行、全体を止めた行では通す
  - stop_hook_active を JSON の値で読む（空白の入った形でも通し、別の欄にある同じ語では通さない）
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
GATE = HERE.parent / "hooks" / "issue_gate.py"
sys.path.insert(0, str(HERE))
import issues  # noqa: E402

ROUTINE = "o/r の long-dev。今日の日付（JST）で次を順にやる。\n1. 報告\n2. まとめ\n3. 開発"
COMMIT = "git commit -q -F /tmp/msg.txt"


def human(text):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"content": text}}


def notice():
    return {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content":
            "<task-notification>\n<task-id>a1</task-id>\n<tool-use-id>toolu_a1</tool-use-id>\n<status>completed</status>\n</task-notification>"}}


def call(i, name, **inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": inp}]}}


def result(i, text="", error=False):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": text, "is_error": error}]}}


def bash(i, command, text="", error=False):
    return [call(i, "Bash", command=command), result(i, text, error)]


def say(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / ".claude").mkdir(parents=True)
        (self.root / ".claude" / "quiet").write_text("long-dev\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/o/r"], cwd=self.root, check=True)
        self.state = Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, read_hours=None, failed_hours=None):
        """読んだ記録（と、読めなかった記録）を、今から何時間前の物として置く。"""
        data = {}
        if read_hours is not None:
            data["read"] = {"at": issues.iso(issues.now_utc() - timedelta(hours=read_hours)), "issues": {}}
        if failed_hours is not None:
            data["failed"] = {"at": issues.iso(issues.now_utc() - timedelta(hours=failed_hours)), "why": "gh が無い"}
        with mock.patch.dict(os.environ, {"AUTO_DEV_STATE": str(self.state)}):
            self.assertTrue(issues.save_state("o/r", data))

    def gate(self, rows, payload=None, **env):
        t = Path(self.tmp.name) / "t.jsonl"
        t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        base = {k: v for k, v in os.environ.items() if k not in ("ISSUE_GATE_OFF", "ISSUE_GATE_HOURS")}  # 呼んだ側の設定で結果が変わらないようにする
        e = dict(base, AUTO_DEV_STATE=str(self.state), HOME=self.tmp.name, **env)
        text = payload(str(t)) if payload else json.dumps({"transcript_path": str(t), "stop_hook_active": False})
        r = subprocess.run([sys.executable, "-I", str(GATE)], input=text, capture_output=True, text=True, cwd=self.root, env=e)
        self.assertNotIn("Traceback", r.stderr)
        return r.returncode, r.stderr

    def test_work_in_the_cycle_without_a_record_is_sent_back(self):
        code, err = self.gate([human(ROUTINE), *bash(1, COMMIT), say("★ 取り込みました")])
        self.assertEqual(code, 2)
        self.assertEqual(len(err.strip().splitlines()), 1)
        for word in ("Issue", "issues.py list", "ledger --apply", "issues.py mark", "読んだ記録が無い"):
            self.assertIn(word, err)
        # 通知で起きたターンも、サイクルのターン。編集と push も作業に数える
        self.assertEqual(self.gate([human(ROUTINE), say("🔵"), notice(), *bash(1, "git push origin HEAD:claude/DEV-1")])[0], 2)
        edit = [call(1, "Edit", file_path=str(self.root / "a.py"), old_string="a", new_string="b"), result(1, "updated")]
        self.assertEqual(self.gate([human("/auto-dev E=1d"), *edit])[0], 2)

    def test_a_fresh_record_passes_and_an_old_one_does_not(self):
        rows = [human(ROUTINE), *bash(1, COMMIT)]
        self.record(read_hours=1)
        self.assertEqual(self.gate(rows), (0, ""))
        self.record(read_hours=25)
        code, err = self.gate(rows)
        self.assertEqual(code, 2)
        self.assertIn("25 時間前", err)
        self.assertEqual(self.gate(rows, ISSUE_GATE_HOURS="48")[0], 0)
        self.assertEqual(self.gate(rows, ISSUE_GATE_OFF="1")[0], 0)

    def test_turns_outside_the_cycle_and_turns_without_work_pass(self):
        self.assertEqual(self.gate([human(ROUTINE), notice(), human("README の誤字を直して"), *bash(1, COMMIT)])[0], 0)  # 人が普通に頼んだ作業
        # 頼まれた作業の続きは、通知で起きたターンでも見ない
        self.assertEqual(self.gate([human(ROUTINE), notice(), human("README の誤字を直して"), say("🔵 裏で直しています"), notice(), *bash(1, COMMIT)])[0], 0)
        self.assertEqual(self.gate([human("親のセッションから分けた 1 本です。" + ROUTINE), *bash(1, COMMIT)])[0], 0)  # 子
        self.assertEqual(self.gate([human(ROUTINE), call(1, "Read", file_path=str(self.root / "a.py")), result(1, "…"), *bash(2, "git status")])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, COMMIT, "PreToolUse:Bash hook error: [command hook 1]: 止めた", error=True)])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, COMMIT, "PreToolUse:Bash hook error: [command hook 1]: 止めた")])[0], 0)  # is_error の付かない形
        outside = [call(1, "Write", file_path=str(Path(self.tmp.name) / "note.md"), content="x"), result(1, "created")]
        self.assertEqual(self.gate([human(ROUTINE), *outside])[0], 0)  # リポジトリの外への書き込み
        subprocess.run(["git", "remote", "remove", "origin"], cwd=self.root, check=True)
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, COMMIT)])[0], 0)  # Issue を読めない場所
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/o/r"], cwd=self.root, check=True)
        (self.root / ".claude" / "quiet").unlink()
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, COMMIT)])[0], 0)  # サイクルが始まっていない

    def test_trying_and_failing_to_read_passes(self):
        failed = f"{issues.FAILED_LINE}: gh が無い（issues.py。終了コード 3。0 件という意味ではない）"
        run = "python3 .claude/skills/auto-dev/scripts/issues.py list"
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, run, "Exit code 3\n" + failed, error=True), *bash(2, COMMIT)])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, run + "; echo exit=$?", failed + "\nexit=3"), *bash(2, COMMIT)])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, run, "Exit code 3", error=True), *bash(2, COMMIT)])[0], 0)  # 理由の行が記録に無くても、終了コードで分かる
        # Issue を作る側（file）が 3 で終わったのは、読もうとして読めなかったのとは違う。読んだ記録が無ければ差し戻す
        make = "python3 .claude/skills/auto-dev/scripts/issues.py file --all"
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, make, "Exit code 3\n❌ Issue: 作れない（gh api が失敗した）", error=True), *bash(2, COMMIT)])[0], 2)
        # 終了コード 1 は、読めて、手の要る物があったという意味。読んだ記録（mark）が無ければ差し戻す
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, run, "Exit code 1\nopen の Issue（o/r）: 3 件。手の要る物 3 件", error=True), *bash(2, COMMIT)])[0], 2)
        self.record(failed_hours=1)
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, COMMIT)])[0], 0)
        self.record(failed_hours=7)
        self.assertEqual(self.gate([human(ROUTINE), *bash(1, COMMIT)])[0], 2)

    def test_a_reason_line_or_a_full_stop_passes(self):
        rows = [human(ROUTINE), *bash(1, COMMIT)]
        self.assertEqual(self.gate(rows + [say("❌ Issue: 読めない（gh api が 403 を返す）")])[0], 0)
        self.assertEqual(self.gate(rows + [say("🔵 Issue: 読めない（）")])[0], 2)
        self.assertEqual(self.gate(rows + [say("Issue は読めないと思います")])[0], 2)
        self.assertEqual(self.gate(rows + [say("❌ auto-dev 停止: 期限に達した")])[0], 0)

    def test_stop_hook_active_is_read_as_a_json_value(self):
        rows = [human(ROUTINE), *bash(1, COMMIT)]
        for text in ('{{"transcript_path": {p}, "stop_hook_active": true}}', '{{\n  "stop_hook_active" : true,\n  "transcript_path": {p}\n}}',
                     '{{"stop_hook_active":true,"transcript_path":{p}}}'):
            self.assertEqual(self.gate(rows, payload=lambda t, text=text: text.format(p=json.dumps(t)))[0], 0, text)
        # 値が false なら、別の欄に同じ語があっても差し戻す
        self.assertEqual(self.gate(rows, payload=lambda t: json.dumps(
            {"transcript_path": t, "stop_hook_active": False, "note": '"stop_hook_active":true'}))[0], 2)
        self.assertEqual(self.gate(rows, payload=lambda t: "JSON ではない")[0], 0)


if __name__ == "__main__":
    unittest.main()
