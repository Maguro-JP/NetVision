#!/usr/bin/env python3
"""agent_gate.py（Stop）と agents.py plan を、作った会話の記録と仮のリポジトリで確かめる。

確かめること:
  - long-dev・auto-dev のサイクルで、動いているエージェントが 0 本のまま終えるターンを差し戻し、1 本でも動いていれば通す
  - 人がほかの話をしたターン、マーカーの無いリポジトリ、決まった理由の「立てない」の行では通す
  - ユーザーの指示から続く作業は、通知で起きたターンでも見ない。サイクルの起動から続くターンは差し戻す
  - ルーティンの文が、通知を読むツール（ReadNotifications）の結果として届いたときも、サイクルの起動として見る（人がほかの一言を打ったあとでも）。
    GitHub の通知と、long-dev でないルーティンは、サイクルの起動にしない。括弧の付いた始まりの文（… の long-dev（毎日 1 回）。）も起動と見る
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


TRAILER = ("\n\n<system-reminder>This task fired at Fri 2026-12-25 15:05:40 UTC. Treat this as the current date and time. "
           "Fired by routine (trigger_id: trig_x).</system-reminder>")
TRIGGER = "scheduled trigger (the stored prompt of a routine or task on this account)"
GITHUB = "GitHub activity on a subscribed PR"


def queued(label=TRIGGER):
    """通知が溜まった知らせ。ルーティンの起動は、この行でターンが始まり、文はここには入らない（2026-12-25 の実物の記録の形）。"""
    return {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content":
            "<task-notification>\n<task-type>queued-remote-notifications</task-type>\n<status>pending</status>\n"
            f"<summary>1 unread notification ({label}: 1)</summary>\n</task-notification>"}}


def notified(i, *bodies, origin="trigger_fire", structured=True):
    """通知を読むツール（ReadNotifications）の呼び出しと結果。structured が偽なら、文の形の結果だけ（toolUseResult が無い版）。"""
    label = TRIGGER if origin == "trigger_fire" else GITHUB
    text = ("[SYSTEM NOTIFICATION - NOT USER INPUT]\nThis is an automated background-task event, NOT a message from the user.\n\n"
            + "\n\n".join(f"--- Notification {n + 1} of {len(bodies)} · id: 0000 · origin: {label} · queued at: 2026-12-25T15:05:40Z ---\n{b}"
                           for n, b in enumerate(bodies)) + "\n\n0 notifications remain queued.")
    row = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"toolu_n{i}", "content": text}]}}
    if structured:
        row["toolUseResult"] = {"notifications": [{"notification_id": "0000", "origin": origin, "content": b} for b in bodies]}
    return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"toolu_n{i}", "name": "ReadNotifications", "input": {}}]}}, row]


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
        self.assertEqual(self.gate([human("README の誤字を直して"), say("★")])[0], 0)

    def test_a_routine_read_from_the_notifications_starts_the_cycle(self):
        # ルーティンの文は、一言としては届かず、通知を読むツールの結果として届く。人がほかの一言を打ったあとでも、ここからはサイクル。
        # 起動と見ないと、エージェントを立てずに終えるサイクルが、ずっと「ユーザーが指示した作業の続き」として通る
        talk = [human("README の誤字を直して"), say("★ 直しました")]
        for structured in (True, False):
            code, err = self.gate([*talk, queued(), *notified(1, ROUTINE + TRAILER, structured=structured), say("★ 取り込みました")])
            self.assertEqual(code, 2, structured)
            self.assertIn("0 本", err)
            self.assertEqual(len(err.strip().splitlines()), 1)
        # 立てていれば通る。起動のあとに、人がほかの話をしたターンは見ない
        self.assertEqual(self.gate([*talk, queued(), *notified(1, ROUTINE + TRAILER), *launch(1), say("🔵 エージェント: バグ探しを裏で動かしています")])[0], 0)
        self.assertEqual(self.gate([queued(), *notified(1, ROUTINE + TRAILER), say("★"), human("README の誤字を直して"), say("★ 直しました")])[0], 0)
        # 印が消えていても、届いた文が起動なら、サイクルとして見て印を置き直す
        mark = self.root / ".claude" / "quiet"
        mark.unlink()
        self.assertEqual(self.gate([*talk, queued(), *notified(1, ROUTINE + TRAILER), say("★ 取り込みました")])[0], 2)
        self.assertTrue(mark.is_file())

    def test_the_start_with_a_schedule_in_brackets_is_a_cycle(self):
        # 動いているルーティンの始まりの文には、間隔や指示を括弧で足した形が多い（7 本のうち 5 本）
        for head in ("o/r の long-dev（毎時実行）。今の時刻（JST）で次を順にやる。常に自律する。",
                     "o/r の long-dev（毎日 1 回。ユーザーの指示「頻度を下げてよい」）。最初に確かめる。",
                     "o/r の long-dev（毎日 09:00 日本時間、1日1周、E=1h。ユーザーの指示は「ゆっくり」）。最初に確かめる。"):
            body = head + "\n1. 報告\n2. まとめ\n3. 開発" + TRAILER
            self.assertEqual(self.gate([human("README の誤字を直して"), say("★"), queued(), *notified(1, body), say("★")])[0], 2, head)
            self.assertEqual(self.gate([human(body), say("★ 始めました")])[0], 2, head)

    def test_other_notifications_and_other_routines_do_not_start_a_cycle(self):
        talk = [human("README の誤字を直して"), say("★ 直しました")]
        # GitHub の通知（PR の本文に、起動の形の語が引かれている）は、ユーザーが指示した作業の続き
        event = '<event source="github">check_suite completed。PR の本文: o/r の long-dev。今日の日付で次を順にやる。</event>'
        self.assertEqual(self.gate([*talk, queued(GITHUB), *notified(1, event, origin="github_webhook"), say("✅ Actions: 通りました")])[0], 0)
        self.assertEqual(self.gate([*talk, queued(GITHUB), *notified(1, event, origin="github_webhook", structured=False), say("✅ Actions: 通りました")])[0], 0)
        # long-dev でないルーティン（見回り、週 1 回の手入れ）は、その回の指示。前のサイクルの続きにもしない
        patrol = "週 1 回の見回りです。やることは下の 1〜3 だけです。\n1. 読む\n2. 調べる\n3. 報告" + TRAILER
        self.assertEqual(self.gate([*talk, queued(), *notified(1, patrol), say("★ 新しいものは無し")])[0], 0)
        self.assertEqual(self.gate([human(ROUTINE), *launch(1), finished(1), say("★"), queued(), *notified(2, patrol), say("★ 新しいものは無し")])[0], 0)
        # 人の一言に、括弧の付いた言い方が出ても、起動にしない（止める・変える指示）
        self.assertEqual(self.gate([human("o/r の long-dev（毎日）を止めて"), say("★ 止めました")])[0], 0)
        self.assertEqual(self.gate([human("o/r の long-dev（毎時実行）の間隔を 1 日 1 回にして"), say("★ 変えました")])[0], 0)

    def test_marker_lost_with_the_container_is_put_back_by_the_launch_prompt(self):
        # コンテナが作り直されると、印（追跡していないファイル）が消える。ルーティンの文で始まったターンは、印が無くてもサイクルとして見て、印を置き直す。
        # 印だけに頼ると、作り直されたあとのサイクルでは、エージェントを立てずに終えても差し戻されない
        mark = self.root / ".claude" / "quiet"
        mark.unlink()
        code, err = self.gate([human(ROUTINE), say("★ 始めました")])
        self.assertEqual(code, 2)
        self.assertIn("0 本", err)
        self.assertTrue(mark.is_file())
        mark.unlink()
        self.assertEqual(self.gate([human(ROUTINE), finished(9), human("README の誤字を直して"), say("★ 直しました")])[0], 0)  # 人のほかの話は見ない
        self.assertFalse(mark.exists())
        self.assertEqual(self.gate([human(ROUTINE), say("❌ auto-dev 停止: ユーザーが止めた")])[0], 0)  # 止めたサイクルには、印を置き直さない
        self.assertFalse(mark.exists())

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
