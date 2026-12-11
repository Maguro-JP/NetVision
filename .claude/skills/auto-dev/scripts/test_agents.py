#!/usr/bin/env python3
"""agent_gate.py（Stop）と agents.py plan を、作った会話の記録と仮のリポジトリで確かめる。

確かめること:
  - long-dev・auto-dev のサイクルで、動いているエージェントが 0 本のまま終えるターンを差し戻し、1 本でも動いていれば通す
  - 人がほかの話をしたターン、マーカーの無いリポジトリ、決まった理由の「立てない」の行では通す
  - ユーザーの指示から続く作業は、通知で起きたターンでも見ない。サイクルの起動から続くターンは差し戻す
  - 理由が上限の「立てない」の行は、そのターンに親が実装した跡（編集、commit、push）か、止められた層を書いた ❌ の行があるときだけ通す
  - squad.py --check が 1 なら、エージェントが動いていても差し戻す（理由が停止のときと、上限で親が引き取って直したときは通す）
  - 顔ぶれに、バグ探しと改善と、担当の無い各件に 1 本ずつの担当が入り、どれも裏（run_in_background）と worktree で立つ形になっている。上限に当たっていれば 0 本で、親が自分で実装を続けると出す。上限に近いときは本数を絞るが、開発の 1 本を残す
  - バグ探しに渡す文に、open の Issue を読む手順（読む、帳簿に写す、Issue には書かない、読んだ記録は親が残す）が入っている
"""

import json
import os
import subprocess
from datetime import datetime, timezone
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GATE = HERE.parent / "hooks" / "agent_gate.py"
AGENTS = HERE / "agents.py"
ROUTINE = "o/r の long-dev。今日の日付（JST）で次を順にやる。\n1. 報告\n2. まとめ\n3. 開発"
SQUAD_FAKE = """import json, sys
if "--check" in sys.argv:
    print("B-007 重い 保存で落ちる に担当が無い"); sys.exit(1)
if "--prompts" in sys.argv:
    print(json.dumps({"id": "B-007", "重さ": "重い", "題": "保存で落ちる", "prompt": "B-007 を直す。git push origin HEAD:claude/DEV-1"}, ensure_ascii=False))
    print(json.dumps({"id": "B-009", "重さ": "軽い", "題": "文言", "prompt": "B-009 を直す"}, ensure_ascii=False))
"""


def human(text):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"content": text}}


def launch(i):
    return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"toolu_{i}", "name": "Agent",
                                                           "input": {"description": "バグ探し", "prompt": "…", "run_in_background": True, "isolation": "worktree"}}]}},
            {"type": "user", "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": f"a{i}"},
             "message": {"content": [{"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": f"Async agent launched successfully.\nagentId: a{i}"}]}}]


def finished(i, status="completed"):
    return {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content":
            f"<task-notification>\n<task-id>a{i}</task-id>\n<tool-use-id>toolu_{i}</tool-use-id>\n<status>{status}</status>\n<summary>終わった</summary>\n</task-notification>"}}


def say(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def used(i, name, **inp):
    """親が自分でツールを使った 1 回（呼び出しと、その結果）。"""
    return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"toolu_u{i}", "name": name, "input": inp}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"toolu_u{i}", "content": "ok"}]}}]


LIMIT_LINE = "🔵 エージェント: 立てない（上限。親が自分で実装を続ける）"


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "quiet").write_text("long-dev\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def gate(self, rows, **env):
        t = self.root / "t.jsonl"
        t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        e = dict(os.environ, **env)
        e.pop("AGENT_GATE_OFF", None)
        r = subprocess.run([sys.executable, "-I", str(GATE)], input=json.dumps({"transcript_path": str(t), "stop_hook_active": False}),
                           capture_output=True, text=True, cwd=self.root, env=e)
        self.assertNotIn("Traceback", r.stderr)
        return r.returncode, r.stderr

    def test_no_running_agent_in_the_cycle_is_sent_back(self):
        code, err = self.gate([human(ROUTINE), *launch(1), say("🔵 エージェント: バグ探しを裏で動かしています"), finished(1), say("★ 取り込みました")])
        self.assertEqual(code, 2)
        self.assertIn("0 本", err)
        self.assertEqual(len(err.strip().splitlines()), 1)

    def test_a_running_agent_passes(self):
        code, _ = self.gate([human(ROUTINE), *launch(1), *launch(2), finished(1), say("★ 1 本を取り込みました")])
        self.assertEqual(code, 0)

    def test_failed_launch_and_old_launch_do_not_count(self):
        rows = [human(ROUTINE), *launch(1), finished(0), say("★")]
        rows[1]["timestamp"] = "2020-01-01T00:00:00Z"
        self.assertEqual(self.gate(rows)[0], 2)

    def test_human_talk_and_no_marker_pass(self):
        self.assertEqual(self.gate([human(ROUTINE), finished(9), human("README の誤字を直して"), say("★ 直しました")])[0], 0)
        self.assertEqual(self.gate([human("/auto-dev E=1d"), say("★ 始めました")])[0], 2)
        (self.root / ".claude" / "quiet").unlink()
        self.assertEqual(self.gate([human(ROUTINE), say("★")])[0], 0)

    def test_turns_that_continue_what_the_user_asked_pass(self):
        # ユーザーの指示から続く作業は、通知で起きたターンでも見ない（ユーザーの一言が先）
        asked = [human(ROUTINE), finished(9), human("B-048 を直して。担当を着けて"), say("🔵 担当を裏で動かしています"), finished(8), say("★ 取り込みました")]
        self.assertEqual(self.gate(asked)[0], 0)
        # サイクルの起動から続くターンは、通知で起きても、今まで通り差し戻す。区切りの無い記録も同じ
        self.assertEqual(self.gate([human("B-048 を直して"), human(ROUTINE), say("🔵"), finished(8), say("★ 取り込みました")])[0], 2)
        self.assertEqual(self.gate([finished(8), say("★ 取り込みました")])[0], 2)

    def test_limit_reason_needs_the_parent_to_implement(self):
        # 上限は、実装を止める理由にならない。立てないなら、親がそのターンに自分で実装している
        code, err = self.gate([human(ROUTINE), say(LIMIT_LINE)])
        self.assertEqual(code, 2)
        self.assertEqual(len(err.strip().splitlines()), 1)
        for word in ("親が自分で実装", "❌ できない"):
            self.assertIn(word, err)
        self.assertEqual(self.gate([human(ROUTINE), *used(1, "Read", file_path="a.py"), *used(2, "Bash", command="git status"), say(LIMIT_LINE)])[0], 2)
        self.assertEqual(self.gate([human(ROUTINE), *used(1, "Edit", file_path="a.py", old_string="a", new_string="b"), say(LIMIT_LINE)])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), *used(1, "Bash", command="git commit -q -F /tmp/msg.txt"), say(LIMIT_LINE)])[0], 0)
        # 止められて実装できなかったターンは、止められた層を書いた行で通す
        self.assertEqual(self.gate([human(ROUTINE), say(LIMIT_LINE + "\n❌ できない: classifier。Edit と Bash を 1 回ずつ試した")])[0], 0)
        # 落ちた検査を知らせる ❌ の行は、止められた層を書いた行ではないので通さない
        self.assertEqual(self.gate([human(ROUTINE), say(LIMIT_LINE + "\n❌ 落ちた: precheck は 61/62")])[0], 2)
        # サイクルの終わりの行は、今まで通り、それだけで通る
        self.assertEqual(self.gate([human(ROUTINE), say("🔵 エージェント: 立てない（サイクルの終わり。残りは無い）")])[0], 0)

    def test_escape_needs_a_known_reason(self):
        self.assertEqual(self.gate([human(ROUTINE), say("🔵 エージェント: 立てない（サイクルの終わり。残りは無い）")])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), say("❌ auto-dev 停止: 期限に達した")])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), say("🔵 エージェント: 立てない（面倒）")])[0], 2)
        # 変わりが無いことは、立てない理由にならない（常にエージェントを稼働させる）
        self.assertEqual(self.gate([human(ROUTINE), say("🔵 エージェント: 立てない（変わりなし）")])[0], 2)

    def test_unassigned_bug_is_sent_back_even_with_agents(self):
        squad = self.root / ".claude" / "skills" / "bug-squad" / "scripts"
        squad.mkdir(parents=True)
        (squad / "squad.py").write_text(SQUAD_FAKE, encoding="utf-8")
        code, err = self.gate([human(ROUTINE), *launch(1), say("★")])
        self.assertEqual(code, 2)
        self.assertIn("B-007", err)
        self.assertEqual(self.gate([human(ROUTINE), *launch(1), say(LIMIT_LINE)])[0], 2)  # 上限でも、親が引き取って直す
        self.assertEqual(self.gate([human(ROUTINE), *launch(1), *used(1, "Write", file_path="test_save.py", content="…"), say(LIMIT_LINE)])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), *launch(1), say("🔵 担当: ユーザーが B-007 は後でよいと言った")])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), *launch(1), say("🔵 エージェント: 立てない（サイクルの終わり）")])[0], 2)
        # bug-squad の squad_gate.py が同じターンを差し戻すなら、こちらは黙る（同じターンに 2 行出さない）
        hooks = self.root / ".claude" / "skills" / "bug-squad" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "squad_gate.py").write_text("import sys\nprint('担当の無い重いバグ', file=sys.stderr)\nsys.exit(2)\n", encoding="utf-8")
        self.assertEqual(self.gate([human(ROUTINE), say("★")]), (0, ""))


class Plan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for rel, body in ((".claude/skills/bug-squad/scripts/squad.py", SQUAD_FAKE), (".claude/skills/bug-first/scripts/bugs.py", "")):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(body, encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, *args):
        out = self.root / "plan.json"
        r = subprocess.run([sys.executable, str(AGENTS), "plan", "--root", str(self.root), "--repo", "o/r", "--branch", "claude/DEV-1",
                            "--parent-model", "claude-opus-5-5", "--json", str(out), *args], capture_output=True, text=True,
                           env=dict(os.environ, HOME=self.tmp.name))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(out.read_text(encoding="utf-8"))

    def test_lineup_has_hunt_improve_and_one_agent_per_bug(self):
        p = self.plan("--max", "8")
        roles = [m["役"] for m in p["start"] + p["later"]]
        self.assertEqual(roles.count("バグ探し"), 1)
        self.assertEqual(roles.count("改善"), 1)
        ids = [m["id"] for m in p["start"] + p["later"] if m["役"] == "バグ修正"]
        self.assertEqual(ids, ["B-007", "B-009"])
        self.assertEqual(roles[:2], ["バグ探し", "バグ修正"])  # 重いの担当は改善より先
        for m in p["start"]:
            self.assertTrue(m["agent"]["run_in_background"])
            self.assertEqual(m["agent"]["isolation"], "worktree")
            self.assertIn("git push origin HEAD:claude/DEV-1", m["agent"]["prompt"])
        # サブのエフォートは、どの役も最低の low（親のエフォートも、バグの重さも、入らない）
        effort = {m.get("id") or m["役"]: m["agent"].get("effort") for m in p["start"] + p["later"]}
        self.assertEqual((effort["バグ探し"], effort["改善"], effort["B-007"], effort["B-009"]), ("low", "low", "low", "low"))
        self.assertIn("squad.py --assign B-007", next(m["after"] for m in p["start"] if m.get("id") == "B-007"))

    def test_hunt_prompt_reads_the_open_issues(self):
        hunt = next(m for m in self.plan("--max", "8")["start"] if m["役"] == "バグ探し")["agent"]["prompt"]
        for words in ("issues.py list --all", "issues.py ledger --apply", "issues.py show <番号>", "Issue #<番号> の <項目の番号>",
                      "Issue にコメントしない・閉じない", "issues.py mark は流さない", "2〜6 を全部見て"):
            self.assertIn(words, hunt)

    def test_limit_and_running(self):
        task = ("--task", "保存の画面 | app/save.py | 12 | 保存の画面を作る")
        rejected = self.plan("--limit", "rejected", *task)
        self.assertEqual(rejected["start"], [])
        notes = "\n".join(rejected["notes"])
        self.assertIn("親が自分で実装を続ける", notes)  # 立てられないあいだも、実装は止めない
        for word in ("待つ", "予約"):
            self.assertNotIn(word, notes)
        # 上限に近いあいだも、開発（実装）を落とさない。バグの担当の次に、開発の 1 本を残す
        warn = self.plan("--limit", "allowed_warning", "--max", "8", *task)
        self.assertEqual([m["役"] for m in warn["start"]], ["バグ修正", "開発"])
        self.assertEqual(warn["start"][0]["id"], "B-007")
        self.assertEqual([m.get("id") or m["役"] for m in warn["later"]], ["B-009", "改善", "バグ探し"])
        self.assertEqual(len(self.plan("--max", "3", "--running", "2")["start"]), 1)
        # エージェントの予算（24 時間に立てる数）を使い切っていれば、立てずに、親が実装を続ける
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        rows = []
        for i in range(6):
            rows.append({"type": "assistant", "timestamp": stamp, "message": {"content": [
                {"type": "tool_use", "id": f"t{i}", "name": "Agent", "input": {"model": "opus", "effort": "low"}}]}})
            rows.append({"type": "user", "timestamp": stamp, "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": "ok"}]},
                         "toolUseResult": {"agentId": f"a{i}", "resolvedModel": "claude-opus-5-5"}})
        spent = Path(self.tmp.name) / "spent.jsonl"
        spent.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        os.environ["AGENT_BUDGET_TRANSCRIPT"] = str(spent)
        try:
            used_up = self.plan("--max", "8", *task)
        finally:
            del os.environ["AGENT_BUDGET_TRANSCRIPT"]
        self.assertEqual(used_up["start"], [])
        self.assertIn("エージェントの予算", "\n".join(used_up["notes"]))
        skipped = self.plan("--max", "8", "--skip", "バグ探し,改善")
        self.assertNotIn("バグ探し", [m["役"] for m in skipped["start"]])


if __name__ == "__main__":
    unittest.main()
