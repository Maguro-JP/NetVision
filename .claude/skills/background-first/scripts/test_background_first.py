#!/usr/bin/env python3
"""background_first.py を、作ったツール入力と transcript で確かめる。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "hooks"))
from background_first import calls_this_turn, long_segments  # noqa: E402

HOOK = HERE.parent / "hooks" / "background_first.py"


def run(tool, inp, transcript=None, env_extra=None, cwd=None):
    env = dict(os.environ)
    env.pop("BACKGROUND_FIRST_OFF", None)
    env.update(env_extra or {})
    d = {"tool_name": tool, "tool_input": inp}
    if transcript:
        d["transcript_path"] = transcript
    if cwd:
        d["cwd"] = cwd  # 印（.claude/quiet）は cwd で見る。試験は一時の場所を渡して、動かしている場所の印に寄らない
    r = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(d), capture_output=True, text=True, env=env)
    return r.returncode, r.stdout, r.stderr


class BackgroundFirst(unittest.TestCase):
    def test_long_segments(self):
        self.assertTrue(long_segments("python3 -I .claude/skills/verify-before-done/scripts/precheck.py > p.log 2>&1"))
        self.assertTrue(long_segments("cd /r && ./scripts/validate.sh"))
        self.assertTrue(long_segments("git add -A && git commit -q -m x && python3 -m pytest -q"))
        self.assertTrue(long_segments("npm ci && npm run build"))
        self.assertTrue(long_segments("for i in 1 2; do git clone x; done"))
        self.assertEqual(long_segments("python3 -I .claude/skills/ui-design/scripts/test_ui_check.py"), [])  # 1 本のテストは速い
        self.assertEqual(long_segments("grep -n precheck.py docs/USAGE.md; cat scripts/validate.sh"), [])  # 名前が出るだけ
        self.assertEqual(long_segments("git status -sb && git diff --stat"), [])
        self.assertEqual(long_segments("sed -n 1,5p Makefile"), [])
        # スキルのテストを全部回す道具（validate と precheck が中で呼ぶ物）は、じかに呼んでも長い（B-135）
        self.assertTrue(long_segments("python3 scripts/run-tests.py"))
        self.assertTrue(long_segments("cd /r && ./scripts/run-tests.py --timeout 600 > t.log 2>&1"))
        self.assertEqual(long_segments("python3 scripts/run-tests.py --list"), [])
        self.assertEqual(long_segments("grep -n timeout scripts/run-tests.py"), [])
        self.assertEqual(long_segments("python3 -I .claude/skills/secret-leak-check/scripts/scan.py --diff"), [])  # 速い scan.py は止めない
        self.assertTrue(long_segments("python3 -I .claude/skills/vuln-watch/scripts/scan.py --inventory i.json"))
        # 配布（sync.py --apply）は長い。決まりを写すだけの rules_sync.py と、変えない比較（--apply 無し）は 1 秒で終わるので止めない
        self.assertTrue(long_segments("python3 .claude/skills/skill-sync/scripts/sync.py /home/user/x --apply"))
        self.assertTrue(long_segments("cd /home/user/Ciel && python3 -I sync.py /home/user/x --apply"))
        self.assertEqual(long_segments("python3 .claude/skills/skill-sync/scripts/rules_sync.py /home/user/x --apply"), [])
        self.assertEqual(long_segments("python3 -I rules_sync.py /home/user/x --apply; git -C /home/user/x diff --stat"), [])
        self.assertEqual(long_segments("python3 .claude/skills/skill-sync/scripts/sync.py /home/user/x"), [])

    def test_text_in_heredoc_and_quotes_is_not_a_command(self):
        # コミットメッセージや PR の本文の中の語は、改行やセミコロンのすぐあとにあってもコマンドではない（B-020）
        msg = "git commit -q -F - <<'EOF'\nFIX x: y\n\npytest は 511 passed / 4 skipped、ruff は All checks passed! を手元で確かめました。\nEOF\ngit show --stat HEAD"
        self.assertEqual(long_segments(msg), [])
        self.assertEqual(long_segments('gh api repos/o/r/issues/1/comments -f body="結果です。\npytest は 511 passed でした。"'), [])
        self.assertEqual(long_segments('git commit -m "直した; pytest は通った" && git push'), [])
        self.assertEqual(run("Bash", {"command": msg})[0], 0)

    def test_real_long_commands_still_stop(self):
        # 文章を外す直しで、本物の長いコマンドの止めを弱めていない（heredoc のあと、引用したパス、シェルに渡す引用と heredoc、$( ) の中、コメントのあと）
        for cmd in ["git commit -q -F - <<'EOF'\nmake の説明\nEOF\npython3 -m pytest -q",
                    'python3 -I "$R/.claude/skills/verify-before-done/scripts/precheck.py"',
                    'bash -c "cd /r && python3 -m pytest -q"',
                    "bash <<'EOF'\npython3 -m pytest -q\nEOF",
                    'bash <<< "cd /r && python3 -m pytest -q"',
                    'x="$(cd /r && python3 -m pytest -q)"',
                    "# it's the suite\npython3 -m pytest -q\necho 'done'"]:
            self.assertTrue(long_segments(cmd), cmd)

    def test_foreground_long_is_blocked_and_background_passes(self):
        code, _, err = run("Bash", {"command": "./scripts/validate.sh", "run_in_background": False})
        self.assertEqual(code, 2)
        self.assertIn("run_in_background", err)
        self.assertEqual(run("Bash", {"command": "./scripts/validate.sh > v.log 2>&1", "run_in_background": True})[0], 0)
        self.assertEqual(run("Bash", {"command": "git status"})[0], 0)
        self.assertEqual(run("Bash", {"command": "./scripts/validate.sh"}, env_extra={"BACKGROUND_FIRST_OFF": "1"})[0], 0)
        self.assertEqual(run("Read", {"file_path": "a.md"})[0], 0)

    def test_turn_count_reminder(self):
        def user(t):
            return {"type": "user", "message": {"content": t}}

        def use():
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}}

        def result():
            return {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}

        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / "t.jsonl"
            rows = [user("前のターン")] + [use(), result()] * 5 + [user("今のターン")] + [use(), result()] * 12
            t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
            self.assertEqual(calls_this_turn(str(t)), 12)
            code, out, _ = run("Read", {"file_path": "a.md"}, transcript=str(t), cwd=d)
            self.assertEqual(code, 0)
            self.assertIn("12 回", json.loads(out)["hookSpecificOutput"]["additionalContext"])
            rows.append(use())
            t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
            self.assertEqual(run("Read", {"file_path": "a.md"}, transcript=str(t), cwd=d)[1], "")  # 13 回目は黙る
            rows += [result()] + [use(), result()] * 11
            t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
            text = json.loads(run("Read", {"file_path": "a.md"}, transcript=str(t), cwd=d)[1])["hookSpecificOutput"]["additionalContext"]
            self.assertIn("24 回", text)  # 24 回からは、裏に出すだけでなく子のセッションに分ける
            self.assertIn("fanout.py plan", text)
            self.assertIn("難易度でモデル", text)
            self.assertNotIn("fanout", out)  # 12 回目は今までの文

    def test_no_turn_count_reminder_when_no_one_waits(self):
        # 自律のサイクルでは、待っている人がいない。回数でターンを終えさせると、long-dev と auto-dev のサイクルが 12 回ごとに止まる
        def user(t):
            return {"type": "user", "message": {"content": t}}

        def use():
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}}

        def result():
            return {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}

        def write(t, start):
            rows = [user(start)] + [use(), result()] * 12
            t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / "t.jsonl"
            for start in ("<task-notification>\n<task-id>x</task-id>\n</task-notification>", "Owner/Repo の long-dev。毎日 07:00", "/auto-dev E=1d"):
                with self.subTest(start=start):
                    write(t, start)
                    self.assertEqual(run("Read", {"file_path": "a.md"}, transcript=str(t), cwd=d)[1], "")
            write(t, "画面を直して")
            (Path(d) / ".claude").mkdir()
            (Path(d) / ".claude" / "quiet").write_text("long-dev\n", encoding="utf-8")
            self.assertEqual(run("Read", {"file_path": "a.md"}, transcript=str(t), cwd=d)[1], "")  # サイクルの印がある
            (Path(d) / ".claude" / "quiet").unlink()
            self.assertIn("12 回", run("Read", {"file_path": "a.md"}, transcript=str(t), cwd=d)[1])  # 人の一言で始まったターンは、今までどおり知らせる

    def test_a_turn_continued_by_a_summary_keeps_its_start(self):
        # 文脈の要約で続いたターンは、記録の上では「This session is being continued」の行のあとに続く。その行を始まりと読むと、
        # 通知で始まったターンが、人が待っているターンに見える（2026-12-25 の実物の記録の形: 要約の行にも、そのターンの起点が入っている）
        def use():
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}}

        def result():
            return {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}

        def summary(origin):
            return {"type": "user", "isCompactSummary": True, "turnOrigin": origin,
                    "message": {"content": "This session is being continued from a previous conversation that ran out of context."}}

        meta = {"type": "user", "isMeta": True, "message": {"content": "<system-reminder>\nMCP の接続が切れました\n</system-reminder>"}}
        queued = {"type": "user", "origin": {"kind": "task-notification"}, "turnOrigin": "task_notification", "message": {"content":
                  "<task-notification>\n<task-type>queued-remote-notifications</task-type>\n</task-notification>"}}
        asked = {"type": "user", "origin": {"kind": "human"}, "turnOrigin": "human", "message": {"content": "画面を直して"}}
        big = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x" * 450_000}]}}
        cases = {"通知で始まり、要約で続いた": ([queued] + [use(), result()] * 5 + [summary("task_notification")] + [use(), result()] * 7, False),
                 "通知で始まり、始まりの行が読む範囲の外": ([summary("task_notification")] + [use(), result()] * 12, False),
                 "通知で始まり、途中に差し込みの行": ([queued] + [use(), result()] * 5 + [meta] + [use(), result()] * 7, False),
                 "人の一言で始まり、要約で続いた": ([asked] + [use(), result()] * 5 + [summary("human")] + [use(), result()] * 7, True),
                 "人の一言で始まり、途中に差し込みの行": ([asked] + [use(), result()] * 5 + [meta] + [use(), result()] * 7, True),
                 "切れたターンの続き（元の一言が分からない）": ([summary("auto_continuation")] + [use(), result()] * 12, True),
                 # 長いターンでは、始まりの行が、最初に読む範囲（末尾の 400KB）に入らない。届くまで広げて読む
                 "通知で始まり、始まりが最初に読む範囲の外": ([queued, use(), big] + [use(), result()] * 11, False),
                 "人の一言で始まり、始まりが最初に読む範囲の外": ([asked, use(), big] + [use(), result()] * 11, True)}
        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / "t.jsonl"
            for name, (rows, reminded) in cases.items():
                with self.subTest(name=name):
                    t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
                    self.assertEqual(calls_this_turn(str(t)), 12)
                    out = run("Read", {"file_path": "a.md"}, transcript=str(t), cwd=d)[1]
                    self.assertEqual("12 回" in out, reminded, out)


if __name__ == "__main__":
    unittest.main()
