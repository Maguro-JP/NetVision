#!/usr/bin/env python3
"""token-efficiency のフック 3 本（efficiency_core.py、trajectory_guard.py、session_report.py）と _state.py を確かめる。

フックは会話を止めてはいけない。状態のファイルが無い・壊れている・書けないときは、黙って続ける。
一方で、フックの中の予期しない例外まで黙って捨てると、壊れたフックが一度も動いていないことに気づけない。
終了コードは 0 のまま、何が起きたかを標準エラーと metrics.jsonl に残すことを見る。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
NAMES = ("efficiency_core", "trajectory_guard", "session_report")
EVENTS = {"efficiency_core": {"hook_event_name": "UserPromptSubmit", "prompt": "README の表を直して"},
          "trajectory_guard": {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {"stdout": "a"}},
          "session_report": {"hook_event_name": "Stop"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.homedir = Path(self.tmp.name) / "home"
        self.homedir.mkdir()
        self.state = self.homedir / ".claude" / "state" / "token-efficiency"

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, name, hooks=HOOKS, session="s1", **env):
        payload = dict(EVENTS[name], session_id=session)
        e = dict(os.environ, HOME=str(self.homedir), **env)
        for k in ("TOKEN_EFFICIENCY_OFF", "TOKEN_EFFICIENCY_STATE"):
            if k not in env:
                e.pop(k, None)
        return subprocess.run([sys.executable, "-I", str(Path(hooks) / f"{name}.py")], input=json.dumps(payload, ensure_ascii=False),
                              capture_output=True, text=True, timeout=60, env=e)

    def metrics(self):
        f = self.state / "metrics.jsonl"
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.exists() else []


class StateFile(Base):
    def test_first_run_without_a_state_file(self):
        r = self.run_hook("efficiency_core")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("additionalContext", r.stdout)
        self.assertEqual(json.loads((self.state / "s1.json").read_text(encoding="utf-8"))["turn"], 1)
        self.assertEqual(r.stderr, "")

    def test_broken_state_file_starts_over_quietly(self):
        self.state.mkdir(parents=True)
        for broken in ("{ これは JSON ではない", "[1, 2, 3]", ""):
            (self.state / "s1.json").write_text(broken, encoding="utf-8")
            r = self.run_hook("efficiency_core")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("additionalContext", r.stdout, broken)
            self.assertEqual(r.stderr, "", broken)  # 状態は目安なので、壊れていたら黙って最初から
            self.assertEqual(json.loads((self.state / "s1.json").read_text(encoding="utf-8"))["turn"], 1)

    def test_unwritable_state_directory_does_not_stop_the_hook(self):
        self.state.parent.mkdir(parents=True)
        self.state.write_text("ディレクトリの場所にファイルがある", encoding="utf-8")
        for name in NAMES:
            r = self.run_hook(name)
            self.assertEqual(r.returncode, 0, name + r.stderr)
            self.assertEqual(r.stderr, "", name)
        self.assertIn("additionalContext", self.run_hook("efficiency_core").stdout)


class AgentState(Base):
    """エージェントは親と別の文脈で動くので、親が編集・読み込みした記録を、エージェントの無駄として数えない。"""

    def tool(self, tool, path="src/a.py", name="trajectory_guard", **extra):
        payload = {"session_id": "s1", "prompt_id": "p1", "hook_event_name": "PostToolUse", "tool_name": tool,
                   "tool_input": {"file_path": path}, "tool_response": {}, **extra}
        e = {k: v for k, v in os.environ.items() if not k.startswith("TOKEN_EFFICIENCY_")}
        r = subprocess.run([sys.executable, "-I", str(HOOKS / f"{name}.py")], input=json.dumps(payload), capture_output=True,
                           text=True, timeout=60, env=dict(e, HOME=str(self.homedir)))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout and json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_first_read_by_an_agent_is_not_a_reread_of_the_parents_work(self):
        self.tool("Write")
        self.assertEqual(self.tool("Read", agent_id="a1"), "")  # 親が書いたファイルを、初めて読む
        self.assertEqual(self.tool("Read", agent_id="a2"), "")  # 別のエージェントも、初めて読む
        self.assertIn("編集したばかり", self.tool("Read"))  # 親の読み直しは、今まで通り知らせる

    def test_an_agents_own_reread_is_still_reported(self):
        self.run_hook("efficiency_core")
        self.tool("Read", agent_id="a1")
        self.assertIn("1 ターン目に読んで", self.tool("Read", agent_id="a1"))  # ターンの番号は親のもの
        self.assertEqual(self.tool("Read"), "")  # エージェントが読んだだけで、親は読んでいない
        self.tool("Write", agent_id="a1")
        self.assertIn("編集したばかり", self.tool("Read", agent_id="a1"))

    def test_an_edit_in_one_context_makes_a_read_in_the_others_legitimate(self):
        for reader, editor in (({}, {"agent_id": "a1"}), ({"agent_id": "a1"}, {}), ({"agent_id": "a1"}, {"agent_id": "a2"})):
            self.tool("Write", **reader, path="other.py")
            self.tool("Read", **reader, prompt_id="p2")
            self.tool("Edit", **editor)
            self.assertEqual(self.tool("Read", **reader, prompt_id="p2"), "", (reader, editor))  # 中身が変わったので、読み直してよい
            self.tool("Edit", **reader)  # 次の組のために、読み込みの記録を外す

    def test_long_session_id_does_not_drop_the_agent(self):
        self.tool("Write", session_id="s" * 80)
        self.assertEqual(self.tool("Read", session_id="s" * 80, agent_id="a1"), "")

    def test_parent_file_stays_and_agents_get_their_own_in_every_hook(self):
        for name in NAMES:
            self.tool("Read", name=name, prompt="x", agent_id="a1", path="agent.py")
        self.assertFalse((self.state / "s1.json").exists())  # エージェントの入力では、親の置き場に書かない
        self.tool("Read", path="parent.py")
        self.assertEqual(list(json.loads((self.state / "s1.json").read_text(encoding="utf-8"))["reads"]), ["parent.py"])


class Crash(Base):
    def broken_copy(self):
        """入力を読む所で必ず落ちる _state.py を持つ、フックのコピー。"""
        d = Path(self.tmp.name) / "hooks"
        shutil.copytree(HOOKS, d, ignore=shutil.ignore_patterns("__pycache__"))
        with (d / "_state.py").open("a", encoding="utf-8") as fh:
            fh.write('\n\ndef read_event() -> dict:\n    raise RuntimeError("入力が読めない")\n')
        return d

    def test_unexpected_error_is_recorded_and_the_hook_still_exits_zero(self):
        d = self.broken_copy()
        for name in NAMES:
            r = self.run_hook(name, hooks=d)
            self.assertEqual(r.returncode, 0, name)  # 会話は止めない
            self.assertIn(name, r.stderr)
            self.assertIn("RuntimeError: 入力が読めない", r.stderr, name)
            self.assertNotIn("additionalContext", r.stdout, name)
        rows = [m for m in self.metrics() if m.get("event") == "hook_error"]
        self.assertEqual([m["hook"] for m in rows], list(NAMES))
        self.assertTrue(all("RuntimeError" in m["error"] and m.get("ts") for m in rows))

    def test_ordinary_runs_leave_no_error_record(self):
        for name in NAMES:
            r = self.run_hook(name)
            self.assertEqual(r.returncode, 0, name + r.stderr)
            self.assertEqual(r.stderr, "", name)
        self.assertEqual([m for m in self.metrics() if m.get("event") == "hook_error"], [])

    def test_depth_request_in_prompt_field_is_recognized(self):
        """UserPromptSubmit の入力のプロンプトは prompt の欄にある。その欄の深さの依頼で、深さの分岐に入る。"""
        payload = {"hook_event_name": "UserPromptSubmit", "session_id": "depth", "prompt": "explain this in detail"}
        e = dict(os.environ, HOME=str(self.homedir))
        e.pop("TOKEN_EFFICIENCY_OFF", None)
        r = subprocess.run([sys.executable, "-I", str(HOOKS / "efficiency_core.py")], input=json.dumps(payload),
                           capture_output=True, text=True, timeout=60, env=e)
        ctx = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("詳しさを求めている", ctx)

    def test_off_switch(self):
        for name in NAMES:
            r = self.run_hook(name, TOKEN_EFFICIENCY_OFF="1")
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""), name)


class DepthRequestJapanese(unittest.TestCase):
    """日本語の深さの依頼は拾い、深さを頼んでいない文と打ち消しの文は拾わない。"""

    def setUp(self):
        sys.path.insert(0, str(HOOKS))
        import efficiency_core
        self.rx = efficiency_core.DEPTH_REQUEST

    def test_explicit_requests_are_recognized(self):
        for s in ("詳しく説明して", "詳細に書いて", "くわしく教えて", "徹底的にやって", "網羅的に調べて",
                  "一つずつ説明して", "ステップごとに見せて", "深掘りして", "全部説明して"):
            self.assertTrue(self.rx.search(s), s)

    def test_non_human_prompts_are_not_depth_requests(self):
        """通知や担当の報告の文は人の一言ではない。中に「詳しく」があっても深さの依頼にしない。"""
        for s in ("<task-notification>\n<summary>詳しく調べた</summary>", "[SYSTEM NOTIFICATION - NOT USER INPUT]\n詳しく",
                  "<system-reminder>詳しく説明して</system-reminder>", "Another Claude session sent a message:\n詳しく",
                  "Stop hook feedback:\n詳しく説明して", "あとで\n<task-notification>詳しく</task-notification>"):
            self.assertFalse(self.depth(s), s)
        self.assertTrue(self.depth("詳しく説明して"))

    def depth(self, prompt):
        with tempfile.TemporaryDirectory() as home:
            e = dict(os.environ, HOME=home)
            e.pop("TOKEN_EFFICIENCY_OFF", None)
            r = subprocess.run([sys.executable, "-I", str(HOOKS / "efficiency_core.py")], capture_output=True, text=True, timeout=60, env=e,
                               input=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "d", "prompt": prompt}))
        return "詳しさを求めている" in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_ordinary_and_negated_sentences_are_not(self):
        for s in ("これ直して", "詳細は不要", "詳しくなくていい", "詳しく書かないで", "詳細を貼って"):
            self.assertFalse(self.rx.search(s), s)


if __name__ == "__main__":
    unittest.main()
