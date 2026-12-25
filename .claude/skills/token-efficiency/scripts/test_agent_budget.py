#!/usr/bin/env python3
"""エージェントの予算（hooks/agent_budget.py と scripts/agent_cost.py）のテスト。

確かめること:
  - 同じ message.id の行を 1 回の往復に数え、時間の窓の外を数えない（数え方が狂うと、予算が全部狂う）
  - 立てる: 上限の中は通す。24 時間の数（子のセッションも入れる）、model か effort の無い呼び出し、決まり（opus の low か medium）から外れた値で
    ユーザーの指定（引用を会話の記録と照合する）の無い呼び出しを止める。道具の代わりの種類は数えない
  - 起こす: 終わっていて文脈の大きいエージェントだけを止める（動いている物、小さい物、名前で引けない相手は通す）
  - エージェントの中: 往復の上限で 1 回だけ知らせ、片付けの分を過ぎたら止める。報告は通す。中からは立てさせない
  - Workflow（1 回で何本でも立つ）: だれも頼んでいないターン（サイクル、ルーティンの回）では止め、ユーザーが指示した作業では、
    スクリプトの model と effort が決まりの中のときだけ通す。指定の 1 行（会話の記録と照合する）があれば、どちらも通す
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
HOOK = HERE.parent / "hooks" / "agent_budget.py"
sys.path.insert(0, str(HERE))
import agent_cost as cost  # noqa: E402


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def assistant(mid: str, ts: float, read: int = 0, out: int = 10, model: str = "claude-sonnet-5-5", blocks=None) -> dict:
    return {"type": "assistant", "timestamp": iso(ts),
            "message": {"id": mid, "model": model, "content": blocks or [{"type": "text", "text": "x"}],
                        "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": read, "output_tokens": out}}}


def launch(n: int, ts: float, model: str = "claude-sonnet-5-5", kind: str = "general-purpose", effort: str = "medium") -> list:
    """親の記録の 2 行: Agent の呼び出しと、立った結果。"""
    use = assistant(f"m{n}", ts, blocks=[{"type": "tool_use", "id": f"t{n}", "name": "Agent",
                                         "input": {"subagent_type": kind, "model": model, "effort": effort, "description": f"作業 {n}"}}])
    res = {"type": "user", "timestamp": iso(ts), "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": "ok"}]},
           "toolUseResult": {"status": "async_launched", "agentId": f"a{n}", "resolvedModel": model}}
    return [use, res]


class Budget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.tp = self.root / "s.jsonl"
        (self.root / "s" / "subagents").mkdir(parents=True)
        self.env = dict(os.environ, HOME=str(self.root / "home"), AGENT_BUDGET_MAX_DAY="3",
                        AGENT_BUDGET_MAX_ROUNDS="4", AGENT_BUDGET_GRACE="2", AGENT_BUDGET_MAX_CONTEXT="1000")
        self.env.pop("AGENT_BUDGET_OFF", None)
        self.now = time.time()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path: Path, rows: list) -> Path:
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        return path

    def agent(self, aid: str, rows: list, quiet: bool = False) -> Path:
        p = self.write(self.root / "s" / "subagents" / f"agent-{aid}.jsonl", rows)
        if quiet:  # しばらく書かれていない記録（終わったエージェント）
            os.utime(p, (self.now - 400, self.now - 400))
        return p

    def hook(self, tool: str, inp=None, agent_id: str = "") -> tuple:
        ev = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inp or {}, "transcript_path": str(self.tp)}
        if agent_id:
            ev["agent_id"] = agent_id
        r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(ev), capture_output=True, text=True, env=self.env, timeout=30)
        return r.returncode, r.stderr

    def test_counts_one_round_per_message_and_respects_window(self):
        self.write(self.tp, [assistant("m1", self.now - 7200, read=100, out=5), assistant("m1", self.now - 7200, read=100, out=40),
                             assistant("m2", self.now - 60, read=300, out=7),
                             {"type": "assistant", "timestamp": iso(self.now), "message": {"id": "s", "model": "<synthetic>", "usage": {"output_tokens": 9}}}])
        s = cost.summary(cost.rounds(self.tp))
        self.assertEqual((s["rounds"], s["read"], s["output"], s["context"]), (2, 400, 47, 301))
        self.assertEqual(cost.summary(cost.rounds(self.tp, self.now - 3600))["rounds"], 1)

    def test_spawn_is_limited_by_count_and_needs_the_decided_values(self):
        ok = {"subagent_type": "general-purpose", "model": "opus", "effort": "low", "prompt": "p"}
        self.write(self.tp, launch(1, self.now - 30 * 3600) + launch(2, self.now - 3600) + launch(9, self.now - 60, kind="web-fetch"))
        self.assertEqual(self.hook("Agent", ok)[0], 0)  # この 24 時間は 1 本（古い 1 本と、道具の代わりの 1 本は数えない）
        self.assertEqual(self.hook("Agent", dict(ok, effort="medium"))[0], 0)  # 標準（medium）以下は通す
        for missing in ({"prompt": "p"}, {"model": "opus", "prompt": "p"}, {"effort": "low", "prompt": "p"}):
            code, err = self.hook("Agent", dict(missing, subagent_type="general-purpose"))
            self.assertEqual(code, 2)  # 省くと、親と同じモデルと親のエフォートで動く
            self.assertIn("model か effort が無い", err)
        self.assertEqual(self.hook("Agent", {"subagent_type": "web-fetch", "prompt": "p"})[0], 0)

        # 決まり（opus の low か medium）から外れた値は、ユーザーがその作業に指定したときだけ。指定は、引用を会話の記録と照合する
        said = "この調査は fable の high でやって"
        human = {"type": "user", "timestamp": iso(self.now - 30), "message": {"role": "user", "content": said}}
        mine = assistant("mx", self.now - 20, blocks=[{"type": "text", "text": "ユーザーは 上のモデルでやって と言った"}])
        self.write(self.tp, launch(2, self.now - 3600) + [human, mine])
        for off in (dict(ok, model="haiku"), dict(ok, model="sonnet"), dict(ok, model="fable"), dict(ok, effort="high"), dict(ok, effort="max"),
                    {"subagent_type": "fork", "prompt": "p"}):
            code, err = self.hook("Agent", off)
            self.assertEqual(code, 2, off)
            self.assertIn("opus の low か medium", err)
        quoted = dict(ok, model="fable", effort="high", prompt=f"調査する。\nユーザーの指定: 「{said}」")
        self.assertEqual(self.hook("Agent", quoted)[0], 0)
        fake = dict(quoted, prompt="ユーザーの指定: 「上のモデルでやって」")  # AI の文の中にしか無い言葉は、指定にならない
        self.assertEqual(self.hook("Agent", fake)[0], 2)

        # 子のセッションも同じ決まりで、同じ数に入れる
        make = "mcp__Claude_Code_Remote__create_session"
        self.assertEqual(self.hook(make, {"prompt": "p"})[0], 2)
        self.assertEqual(self.hook(make, {"model": "claude-sonnet-5-5", "effort": "low", "prompt": "p"})[0], 2)
        self.assertEqual(self.hook(make, {"model": "claude-opus-5-5", "effort": "low", "prompt": "p"})[0], 0)
        child = assistant("ms", self.now - 10, blocks=[{"type": "tool_use", "id": "c1", "name": make,
                                                        "input": {"model": "claude-opus-5-5", "effort": "low", "title": "子"}}])
        self.write(self.tp, launch(1, self.now - 3600) + launch(2, self.now - 1800) + [child])
        code, err = self.hook("Agent", ok)
        self.assertEqual(code, 2)
        self.assertIn("3 本（上限 3）", err)
        self.assertEqual(err.count("\n"), 1)  # 差し戻しの文は 1 行

    def test_workflow_is_stopped_in_unasked_turns_and_needs_the_decided_values(self):
        def human(text):
            return {"type": "user", "origin": {"kind": "human"}, "timestamp": iso(self.now), "message": {"content": text}}

        def routine(body):  # ルーティンの文は、通知を読むツールの結果として届く（2026-12-25 の実物の記録の形）
            return [{"type": "user", "origin": {"kind": "task-notification"}, "message": {"content":
                     "<task-notification>\n<task-type>queued-remote-notifications</task-type>\n<status>pending</status>\n</task-notification>"}},
                    assistant("mn", self.now, blocks=[{"type": "tool_use", "id": "tn", "name": "ReadNotifications", "input": {}}]),
                    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "tn", "content": "x"}]},
                     "toolUseResult": {"notifications": [{"origin": "trigger_fire", "content": body}]}}]

        good = "export const meta = {name: 'x', description: 'y'}\nconst r = await agent('調べる', {model: 'opus', effort: 'low'})\nreturn r"
        bare = "export const meta = {name: 'x', description: 'y'}\nconst r = await agent('調べる')\nreturn r"
        top = "export const meta = {name: 'x', description: 'y'}\nconst r = await agent('調べる', {model: 'fable', effort: 'max'})\nreturn r"
        mixed = good + "\nawait agent('確かめる', {model: 'opus', effort: 'high'})"
        asked = "// ユーザーの指定: 「ワークフローで全部調べて」\n"

        # だれも頼んでいないターンでは、決まりの中の値でも止める（立つ数を数えられない）
        cycles = {"ルーティンのサイクル": [human("README の誤字を直して"), *routine("o/r の long-dev（毎時実行）。今の時刻で次を順にやる。")],
                  "long-dev でないルーティン": [human("README の誤字を直して"), *routine("週 1 回の見回りです。1. 読む 2. 報告")],
                  "起動の一言": [human("/long-dev")]}
        for name, rows in cycles.items():
            self.write(self.tp, rows)
            code, err = self.hook("Workflow", {"script": good})
            self.assertEqual(code, 2, name)
            self.assertIn("Workflow", err)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertEqual(self.hook("Workflow", {"name": "saved"})[0], 2, name)
            # 引用が AI の文やスクリプトにしか無いときは、指定にならない
            self.assertEqual(self.hook("Workflow", {"script": asked + good})[0], 2, name)
        # ユーザーが、その作業に Workflow を指定していれば、サイクルの中でも通す
        self.write(self.tp, [human("ワークフローで全部調べて"), *routine("o/r の long-dev。今日の日付で次を順にやる。")])
        self.assertEqual(self.hook("Workflow", {"script": asked + top})[0], 0)
        self.assertEqual(self.hook("Workflow", {"script": top})[0], 2)
        # 名前で呼ぶ保存済みのワークフローは、スクリプトが無いので、指定の 1 行を args で渡す
        self.assertEqual(self.hook("Workflow", {"name": "saved", "args": {"note": "ユーザーの指定: 「ワークフローで全部調べて」"}})[0], 0)
        self.assertEqual(self.hook("Workflow", {"name": "saved", "args": {"note": "ユーザーの指定: 「言っていない言葉を書いた」"}})[0], 2)

        # ユーザーが指示した作業（と、その続きの通知で起きたターン）では、止めない。model と effort の決まりだけを見る
        self.write(self.tp, [human("この不具合を調べて"), {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content":
                             "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n</task-notification>"}}])
        self.assertEqual(self.hook("Workflow", {"script": good})[0], 0)
        self.assertEqual(self.hook("Workflow", {"name": "saved"})[0], 0)  # 名前だけの呼び出しは、中身を読めない
        saved = self.root / "wf.js"
        saved.write_text(good, encoding="utf-8")
        self.assertEqual(self.hook("Workflow", {"scriptPath": str(saved)})[0], 0)
        for name, script in (("model も effort も無い", bare), ("親より上のモデルと最大のエフォート", top), ("1 つだけ決まりの外", mixed)):
            code, err = self.hook("Workflow", {"script": script})
            self.assertEqual(code, 2, name)
            self.assertIn("model", err)
            self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(self.hook("Workflow", {"script": good.replace("'opus'", "'claude-opus-5-6'")})[0], 0)  # モデルの ID で書いても同じ
        saved.write_text(top, encoding="utf-8")
        self.assertEqual(self.hook("Workflow", {"scriptPath": str(saved), "script": good})[0], 2)  # scriptPath が先
        self.write(self.tp, [human("この不具合を、ワークフローで全部調べて。サブも最大でいい")])
        self.assertEqual(self.hook("Workflow", {"script": asked + top})[0], 0)

        # エージェントの中からは立てさせない。止める設定と、記録の無い呼び出しは通す
        self.assertEqual(self.hook("Workflow", {"script": good}, agent_id="a1")[0], 2)
        self.env["AGENT_BUDGET_OFF"] = "1"
        self.assertEqual(self.hook("Workflow", {"script": top})[0], 0)

    def test_resume_is_refused_only_for_finished_agents_with_a_large_context(self):
        self.write(self.tp, [])
        handback = [{"type": "tool_use", "id": "h", "name": "SubagentHandback", "input": {}}]
        done = [assistant("m1", self.now - 600, read=5000), assistant("m2", self.now - 500, read=6000, blocks=handback),
                {"type": "user", "timestamp": iso(self.now - 499), "message": {"content": [{"type": "tool_result", "tool_use_id": "h", "content": "ok"}]}}]
        self.agent("big", done, quiet=True)
        code, err = self.hook("SendMessage", {"to": "big", "message": "続けて"})
        self.assertEqual(code, 2)
        self.assertIn("起こさずに", err)
        bash = [{"type": "tool_use", "id": "b", "name": "Bash", "input": {}}]
        self.agent("busy", [assistant("m1", self.now - 600, read=5000), assistant("m3", self.now - 5, read=6000, blocks=bash)])
        self.assertEqual(self.hook("SendMessage", {"to": "busy", "message": "x"})[0], 0)  # 動いている物に伝えるのは止めない
        self.agent("small", [assistant("m1", self.now - 600, read=500)], quiet=True)
        self.assertEqual(self.hook("SendMessage", {"to": "small", "message": "x"})[0], 0)  # 文脈が小さければ起こしてよい
        self.assertEqual(self.hook("SendMessage", {"to": "ほかのセッション", "message": "x"})[0], 0)

    def test_inside_an_agent_rounds_are_capped_and_reports_pass(self):
        self.write(self.tp, [])
        rows = [assistant(f"m{i}", self.now - 100 + i) for i in range(6)]
        self.agent("w", rows[:3])
        self.assertEqual(self.hook("Bash", {"command": "ls"}, agent_id="w")[0], 0)
        self.agent("w", rows[:4])
        code, err = self.hook("Bash", {"command": "ls"}, agent_id="w")
        self.assertEqual(code, 2)
        self.assertIn("あと 2 回", err)
        self.assertEqual(self.hook("Bash", {"command": "ls"}, agent_id="w")[0], 0)  # 知らせるのは 1 回だけ
        self.agent("w", rows)
        code, err = self.hook("Bash", {"command": "git push"}, agent_id="w")
        self.assertEqual(code, 2)
        self.assertIn("報告して終える", err)
        self.assertEqual(self.hook("SubagentHandback", {}, agent_id="w")[0], 0)  # 報告は、いつでも通す
        self.assertEqual(self.hook("Agent", {"model": "opus", "effort": "low", "prompt": "p"}, agent_id="w")[0], 2)  # 中からは立てない
        self.assertEqual(self.hook("Bash", {"command": "ls"})[0], 0)  # 親のほかの呼び出しは見ない


if __name__ == "__main__":
    unittest.main()
