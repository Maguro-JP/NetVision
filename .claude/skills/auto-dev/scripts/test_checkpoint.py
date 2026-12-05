#!/usr/bin/env python3
"""checkpoint.py（作業の控えと上限の状態）と、フック limit_gate.py のテスト。ネットワークは使わない。"""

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

    def test_rejected_limit_holds_until_the_reset_time(self):
        os.environ["AUTO_DEV_STATE"] = self.env["AUTO_DEV_STATE"]
        try:
            now = time.time()
            checkpoint.record_limit("rejected", now + 3600, now)
            self.assertEqual(checkpoint.limit_state(now + 60)["status"], "rejected")
            self.assertEqual(checkpoint.limit_state(now + 3601)["status"], "allowed")  # 戻る時刻を過ぎたら、立ててよい
            checkpoint.record_limit("rejected", 0, now)  # 戻る時刻が分からない記録は、決めた時間だけ信じる
            self.assertEqual(checkpoint.limit_state(now + 60)["status"], "rejected")
            self.assertEqual(checkpoint.limit_state(now + checkpoint.UNKNOWN_HOURS * 3600 + 1)["status"], "allowed")
        finally:
            os.environ.pop("AUTO_DEV_STATE", None)


class LimitGate(Base):
    def test_limit_notice_is_remembered_and_spawning_is_stopped(self):
        # 上限で止まった知らせを受けたら、エージェントとセッションを立てる呼び出しを止める。ほかのツールは止めない
        code, out, _ = self.hook({"hook_event_name": "UserPromptSubmit", "prompt": NOTICE})
        self.assertEqual(code, 0)
        self.assertIn("rejected", out)
        self.assertEqual(len(out.strip().splitlines()), 1)
        for tool in ("Agent", "mcp__Claude_Code_Remote__create_session"):
            code, _, err = self.hook({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {}})
            self.assertEqual(code, 2, tool)
            self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(self.hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}})[0], 0)
        self.run_script("limit", "allowed")  # get_session で allowed を見て書き戻したら、立ててよい
        self.assertEqual(self.hook({"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {}})[0], 0)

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
