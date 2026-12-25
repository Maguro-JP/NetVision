#!/usr/bin/env python3
"""checkpoint.py（作業の控えと上限の状態）と、フック limit_gate.py のテスト。ネットワークは使わない。

確かめること:
  - 控えは、消すまで見せ続け、コミットに入らない。次の一手の無い控えは書けない
  - 上限の記録は、しばらくのあいだだけ信じる。上限の知らせを覚え、自律のサイクルの、立てる呼び出しだけを止める
  - ユーザーが指示した作業は止めない。古い記録では止めない。待つ・実装を止める、とは言わない
  - 戻る時刻を、知らせから読む。人の発言の中の語では止めない
  - セッションの始めに控えを見せる。害の無い入力と壊れた入力には黙る
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "hooks"))
import checkpoint  # noqa: E402
import limit_gate  # noqa: E402

SCRIPT = HERE / "checkpoint.py"
HOOK = HERE.parent / "hooks" / "limit_gate.py"
# 上限で担当が止まったときに、親のターンを始めた知らせの文（本物の形。ID は伏せた）
NOTICE = ("<task-notification><status>failed</status><summary>Agent \"担当\" failed: Agent terminated early due to an API error: "
          "You've hit your weekly limit · resets Dec 11, 3pm (UTC) (error type rate_limit, HTTP 429)</summary></task-notification>")


def live_notice():
    """戻る時刻が、いまから 3 日先の知らせ。見本の日付のままだと、その日を過ぎたあとに「戻った」と読まれてテストが落ちる。"""
    when = datetime.fromtimestamp(time.time() + 3 * 86400, timezone.utc)
    return NOTICE.replace("Dec 11, 3pm (UTC)", f"{when:%b} {when.day}, 3pm (UTC)")


ROUTINE = "o/r の long-dev。今日の日付（JST）で次を順にやる。\n1. 報告\n2. まとめ\n3. 開発"


def human(text):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"content": text}}


def notified():
    return {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content":
            "<task-notification>\n<task-id>a1</task-id>\n<tool-use-id>toolu_a1</tool-use-id>\n<status>completed</status>\n</task-notification>"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.env = {**os.environ, "AUTO_DEV_STATE": str(Path(self.tmp.name) / "state"), "CLAUDE_PROJECT_DIR": str(self.root)}
        self.env.pop("LIMIT_GATE_OFF", None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args):
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), *args, "--root", str(self.root)], capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout

    def hook(self, payload):
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        r = subprocess.run([sys.executable, "-I", str(HOOK)], input=text, capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout, r.stderr

    def spawn(self, rows, tool="Agent", marker=True):
        """会話の記録（rows）の続きで、エージェントかセッションを立てる呼び出しをフックに通す。marker は、自律のサイクルのマーカー（.claude/quiet）。"""
        quiet = self.root / ".claude" / "quiet"
        if marker:
            quiet.parent.mkdir(exist_ok=True)
            quiet.write_text("long-dev\n", encoding="utf-8")
        elif quiet.exists():
            quiet.unlink()
        t = Path(self.tmp.name) / "t.jsonl"
        t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        return self.hook({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {}, "transcript_path": str(t)})


class Checkpoint(Base):
    def test_saved_note_is_shown_until_cleared_and_never_committed(self):
        # 控えは、続きを始める側が 5 行で読めて、コミットには入らない
        self.assertEqual(self.run_script("show")[0], 1)
        self.run_script("save", "--task", "配布の直し", "--done", "12 本のうち 8 本", "--next", "残り 4 本に\npush する", "--where", "claude/X の abc1234")
        code, out = self.run_script("show")
        self.assertEqual(code, 0)
        self.assertIn("- 何をしているか: 配布の直し", out)
        self.assertIn("- 次の一手: 残り 4 本に push する", out)  # 1 項目は 1 行にする
        self.run_script("save", "--task", "配布の直し", "--next", "報告を書く")
        exclude = (self.root / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
        self.assertEqual(exclude.count(checkpoint.NAME), 1)
        self.assertEqual(subprocess.run(["git", "-C", str(self.root), "status", "--porcelain"], capture_output=True, text=True).stdout, "")
        self.run_script("clear")
        self.assertEqual(self.run_script("show")[0], 1)

    def test_save_needs_the_next_step(self):
        # 次の一手の無い控えは、続きを始められないので書かせない
        self.assertNotEqual(self.run_script("save", "--task", "何か")[0], 0)
        self.assertFalse((self.root / checkpoint.NAME).exists())

    def test_rejected_limit_is_trusted_for_a_while_only(self):
        # 上限の状態は、戻る時刻より前に戻ることがある。古い記録を戻る時刻まで信じると、戻ったあとも立てる呼び出しを止め続ける
        os.environ["AUTO_DEV_STATE"] = self.env["AUTO_DEV_STATE"]
        try:
            now = time.time()
            trust = checkpoint.TRUST_MINUTES * 60
            checkpoint.record_limit("rejected", now + 600, now)
            self.assertEqual(checkpoint.limit_state(now + 60)["status"], "rejected")
            self.assertEqual(checkpoint.limit_state(now + 601)["status"], "allowed")  # 戻る時刻を過ぎたら、立ててよい
            for reset in (now + 7 * 86400, 0):  # 戻る時刻が 7 日先でも、分からなくても、信じるのは書いてから決めた時間だけ
                checkpoint.record_limit("rejected", reset, now)
                self.assertEqual(checkpoint.limit_state(now + trust - 60)["status"], "rejected")
                stale = checkpoint.limit_state(now + trust + 1)
                self.assertEqual(stale["status"], "allowed")
                self.assertIn("get_session", stale["note"])  # 古い記録は、読み直すように言う
        finally:
            os.environ.pop("AUTO_DEV_STATE", None)


class LimitGate(Base):
    def test_limit_notice_is_remembered_and_spawning_is_stopped_in_the_cycle(self):
        # 上限で止まった知らせを受けたら、自律のサイクルの、エージェントとセッションを立てる呼び出しを止める。ほかのツールは止めない
        code, out, _ = self.hook({"hook_event_name": "UserPromptSubmit", "prompt": live_notice()})
        self.assertEqual(code, 0)
        self.assertIn("rejected", out)
        self.assertEqual(len(out.strip().splitlines()), 1)
        cycle = [human(ROUTINE), notified()]
        for tool in ("Agent", "mcp__Claude_Code_Remote__create_session"):
            code, out, err = self.spawn(cycle, tool)
            self.assertEqual((code, out), (2, ""), tool)
            self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(self.hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}})[0], 0)
        self.run_script("limit", "allowed_warning")  # get_session で戻ったのを見て書き戻したら、立ててよい
        self.assertEqual(self.spawn(cycle), (0, "", ""))

    def test_work_the_user_asked_for_is_not_stopped(self):
        # 節約の決まりは、ユーザーが指示した作業を止める理由にならない。注意を 1 行出して通す
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": live_notice()})
        asked = [human(ROUTINE), notified(), human("B-048 を直して。担当を着けて"), notified()]  # 通知で起きたターンも、前の区切りが人の一言
        for rows, marker in ((asked, True), (asked[2:3], True), ([human(ROUTINE)], False), ([notified()], True)):
            code, out, err = self.spawn(rows, marker=marker)
            self.assertEqual((code, err), (0, ""), rows)
            note = json.loads(out)["hookSpecificOutput"]
            self.assertEqual(note["hookEventName"], "PreToolUse")
            self.assertIn("rejected", note["additionalContext"])
            self.assertEqual(len(note["additionalContext"].strip().splitlines()), 1)
        # 会話の記録が渡らないときも、止めない（自律のサイクルと分かったときだけ止める）
        code, out, _ = self.hook({"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {}})
        self.assertEqual(code, 0)
        self.assertIn("additionalContext", out)
        # 人がスラッシュコマンドでサイクルを起動したあとは、自律のサイクル
        slash = {"type": "user", "message": {"content": "<command-message>auto-dev</command-message>\n<command-name>/auto-dev</command-name>\n<command-args>E=1d</command-args>"}}
        self.assertEqual(self.spawn([human("README を直して"), slash, notified()])[0], 2)

    def test_stale_record_does_not_stop_the_cycle(self):
        # 戻る時刻が 7 日先の記録でも、書いてから決めた時間を過ぎたら、自律のサイクルの呼び出しを止めない
        now = time.time()
        state = Path(self.env["AUTO_DEV_STATE"])
        state.mkdir(parents=True)
        record = {"status": "rejected", "reset": now + 7 * 86400, "at": now - checkpoint.TRUST_MINUTES * 60 + 120}
        (state / "limit.json").write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(self.spawn([human(ROUTINE)])[0], 2)
        record["at"] = now - checkpoint.TRUST_MINUTES * 60 - 1
        (state / "limit.json").write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(self.spawn([human(ROUTINE)]), (0, "", ""))

    def test_no_line_tells_to_wait_or_to_stop_implementing(self):
        # 上限は、待つ理由にも、実装を止める理由にもならない。立てられないあいだは、親が自分で実装を続ける
        _, prompt, _ = self.hook({"hook_event_name": "UserPromptSubmit", "prompt": live_notice()})
        _, _, block = self.spawn([human(ROUTINE)])
        _, start, _ = self.hook({"hook_event_name": "SessionStart", "source": "resume"})
        for line in (prompt, block, start):
            self.assertEqual(len(line.strip().splitlines()), 1, line)
            self.assertIn("親が自分で実装を続ける", line)
            self.assertIn("get_session", line)
            for word in ("待つ", "戻る時刻まで", "立てない"):
                self.assertNotIn(word, line)

    def test_reset_time_is_read_from_the_notice(self):
        now = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(limit_gate.reset_epoch(limit_gate.HIT.search(NOTICE).group(1), now), datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc).timestamp())
        self.assertEqual(limit_gate.reset_epoch("3pm (UTC)", now), datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc).timestamp())
        self.assertEqual(limit_gate.reset_epoch("2am (UTC)", now), datetime(2026, 12, 6, 2, 0, tzinfo=timezone.utc).timestamp())  # 過ぎた時刻は次の日
        self.assertEqual(limit_gate.reset_epoch("あとで", now), 0.0)

    def test_words_in_a_person_message_do_not_stop_spawning(self):
        # 人が上限や rate_limit の話をしただけでは、覚えない
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "rate_limit の扱いを直して。429 のときは待つ形にして"})
        self.assertEqual(self.hook({"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {}})[0], 0)

    def test_a_quoted_notice_of_another_session_is_not_this_sessions_limit(self):
        # エージェントの報告が、ほかのセッションの古い知らせを引用しただけで、このセッションの上限を rejected と覚え、立てる呼び出しを 1 時間止めた
        quote = "5 本とも「You've hit your weekly limit · resets 3pm (UTC)」です。"
        report = ('<system-reminder>Another Claude session sent a message while you were working:\n<agent-message from="a1">\n'
                  f"[Subagent hand-back] The report follows:\n  5. 上限で止まった。get_session の status_detail は {quote}\n</agent-message>\n</system-reminder>\n")
        done = f"<task-notification><status>completed</status><summary>Agent \"観察\" finished</summary><result>{quote}</result></task-notification>"
        for name, prompt in {"エージェントの報告の中の引用": report + done, "終わったエージェントの結果の中の引用": done,
                             "人が写した文（機械の印が無い）": f"ほかのセッションが止まっている。{quote} 直して"}.items():
            with self.subTest(name):
                self.assertEqual(self.hook({"hook_event_name": "UserPromptSubmit", "prompt": prompt}), (0, "", ""))
                self.assertEqual(self.hook({"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {}})[0], 0)
        # ハーネスが書いた形は、今までどおり覚える: 落ちた担当の知らせ、前に報告が付いた知らせ、機械の印のある行
        head = "[SYSTEM NOTIFICATION - NOT USER INPUT]\nThis is an automated background-task event.\n\n"
        when = datetime.fromtimestamp(time.time() + 3 * 86400, timezone.utc)
        line = f"API Error: You've hit your weekly limit · resets {when:%b} {when.day}, 3pm (UTC) (error type rate_limit, HTTP 429)"
        for name, prompt in {"落ちた担当の知らせ": head + live_notice(), "報告のあとの知らせ": report + live_notice(), "機械の印のある行": line}.items():
            with self.subTest(name):
                self.run_script("limit", "allowed")
                self.assertIn("rejected", self.hook({"hook_event_name": "UserPromptSubmit", "prompt": prompt})[1])

    def test_session_start_shows_the_note_once_it_exists(self):
        self.assertEqual(self.hook({"hook_event_name": "SessionStart", "source": "resume"}), (0, "", ""))
        self.run_script("save", "--task", "配布の直し", "--next", "残り 4 本に push する")
        code, out, _ = self.hook({"hook_event_name": "SessionStart", "source": "resume"})
        self.assertEqual(code, 0)
        self.assertIn("- 次の一手: 残り 4 本に push する", out)
        self.assertLessEqual(len(out.strip().splitlines()), 6)

    def test_harmless_and_broken_input_is_silent(self):
        for payload in ("", "{}", "[]", "{broken", {"hook_event_name": "Stop"}):
            self.assertEqual(self.hook(payload), (0, "", ""), payload)


if __name__ == "__main__":
    unittest.main()
