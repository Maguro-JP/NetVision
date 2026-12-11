#!/usr/bin/env python3
"""stale_routine.py（UserPromptSubmit と PostToolUse）を、作った入力で確かめる。登録も見る。

確かめること:
  - 古い決まりのままのルーティンの文には、当たった項目の今の決まりだけが、1 回の差し込み（400 文字以内）で出る
  - 今のひな形（long-dev の SKILL.md の「作るもの」と、scheduler の定型）の文には、何も出ない。ひな形とフックの表が食い違ったら、ここで落ちる
  - 人が書いた一言には、古い決まりと同じ語があっても、何も出ない（ユーザーの今の一言に、フックが言い返さない）
  - 通知として届いた文（ReadNotifications の結果）では、予約の起動の本文だけを見る。GitHub の通知とほかのツールの結果は見ない
  - 無害な入力と壊れた入力で落ちない。配る登録（ひな形）に、2 つのイベントで入っている
  - 差し込みに、文を直すコマンド（routine_fix.py --last）が入り、古い文の控え（保存されている文と同じ物）が残ります
  - 通知を読むツールの入力を受けるたびに、入力の形だけ（本文は書きません）が記録に残ります。実際の起動で動いたかを、あとで確かめるための物です

通知の形は、会話の記録の実物（2026-11-14 から 2026-12-04）に合わせた。フックに渡る tool_response の実物は見ていない。
"""

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
HOOK = SKILL / "hooks" / "stale_routine.py"
SCHEDULER = SKILL.parent / "scheduler" / "SKILL.md"
TEMPLATE = SKILL.parent / "repo-bootstrap" / "templates" / "settings.json"
LIMIT = 400
STATE = tempfile.mkdtemp(prefix="stale-routine-test-")  # 控えと記録の置き場です。本物の置き場（~/.claude/state）には書きません
atexit.register(shutil.rmtree, STATE, True)  # テストの置き場を残しません
FIX = "python3 .claude/skills/long-dev/scripts/routine_fix.py --last"

HEAD = "o/r の long-dev。今日の日付（JST）で次を順にやる。\n"
STEPS = ("1. 報告: 昨日の作業ブランチの上で書く。1日なら dev-report monthly、月曜なら dev-report weekly、それ以外は dev-report daily\n"
         "2. まとめ: 昨日の作業ブランチに未マージのものがあれば、報告と一緒に 1 本の PR にし、手元の検証（precheck）を通して solo-pr-flow でマージする。{merge}\n"
         "3. 開発: main から新しい作業ブランチ claude/DEV-<YYYYMMDD>（日付は JST）を切り、auto-dev L=auto E=23h（PR の出し方は区分で決まる）\n"
         "回っている auto-dev があれば止めて、この指定で回し直す。\n")
# 古い行。配った先のルーティンの文に残っていた言い方
ASK = "PR を作る前とマージの前にユーザーの確認が要る。返事が無ければ PR を作らず、docs/reports/pending.md に「PR 待ち」と書いて開発は続ける"
WHITE = "会話に出す行は ★ ↩ ❕ ❔ の4種類だけ（work-style）。長い報告は dev-report のファイルに書き、★ で URL を出す。\n"
# 今の行
SEVEN = "会話に出す行は ★ ↩ ❓ ✅ ❌ 🟡 🔵 の7種類だけ（work-style）。\n"
AGENTS = "サイクルごとに agents.py plan の顔ぶれを Agent ツールで立て、親は取りまとめだけをする。\n"
OLD = HEAD + STEPS.format(merge=ASK) + WHITE
FIRED = "\n<system-reminder>This task fired at Sat 2026-12-05 00:00:12 UTC. Fired by routine (trigger_id: x).</system-reminder>"

MERGE_NOW = "聞かずに PR を作りマージする"
MARK_NOW = "🔵 の 7 種類"
AGENT_NOW = "Agent ツールのエージェントを常に動かす"


def run(payload, **env):
    """フックを 1 回動かし、(終了コード, 差し込まれる文, 標準エラー) を返す。"""
    e = dict(os.environ, **dict({"LONG_DEV_STATE": STATE}, **env))
    if "STALE_ROUTINE_OFF" not in env:
        e.pop("STALE_ROUTINE_OFF", None)
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    r = subprocess.run([sys.executable, "-I", str(HOOK)], input=text, capture_output=True, text=True, env=e)
    out = r.stdout.strip()
    if not out:
        return r.returncode, "", r.stderr
    d = json.loads(out)  # 差し込みは、JSON の additionalContext の 1 つだけ
    return r.returncode, d["hookSpecificOutput"]["additionalContext"], r.stderr


def prompt(text, **env) -> str:
    code, out, err = run({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": text}, **env)
    assert code == 0 and "Traceback" not in err, (code, err)
    return out


def notified(response, tool="ReadNotifications") -> str:
    code, out, err = run({"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": tool, "tool_input": {}, "tool_response": response})
    assert code == 0 and "Traceback" not in err, (code, err)
    return out


def notes(*rows) -> dict:
    """ReadNotifications の結果の形。rows は (origin, 本文)。"""
    return {"notifications": [{"notification_id": f"n{i}", "origin": o, "queued_at": "2026-12-05T00:00:12Z", "content": c} for i, (o, c) in enumerate(rows)],
            "remaining": 0, "read_at": "2026-12-05T00:00:14Z"}


class OldRoutine(unittest.TestCase):
    def test_all_three_items_in_one_short_injection(self):
        out = prompt(OLD)
        for want in ("古い決まりが残っている", "CLAUDE.md の「ユーザーの決めたこと」", MERGE_NOW, "「PR 待ち」と書いて止まらない", MARK_NOW, AGENT_NOW,
                     FIX, "update_trigger の prompt", "行は残す"):
            self.assertIn(want, out)
        self.assertLessEqual(len(out), LIMIT, out)

    def test_only_the_items_that_hit(self):
        marks = prompt(HEAD + STEPS.format(merge="") + WHITE + AGENTS)
        self.assertIn(MARK_NOW, marks)
        self.assertNotIn(MERGE_NOW, marks)
        self.assertNotIn(AGENT_NOW, marks)
        merge = prompt(HEAD + STEPS.format(merge=ASK) + SEVEN + AGENTS)
        self.assertIn(MERGE_NOW, merge)
        self.assertNotIn(MARK_NOW, merge)
        self.assertNotIn(AGENT_NOW, merge)
        agents = prompt(HEAD + STEPS.format(merge="") + SEVEN)
        self.assertIn(AGENT_NOW, agents)
        self.assertNotIn(MERGE_NOW, agents)
        self.assertNotIn(MARK_NOW, agents)

    def test_other_old_wordings_found_in_real_routines(self):
        for line in ("（前の作業ブランチが PR 待ちなら、切り直さずにそこへ積む）",
                     "確認の返事を得てから main へ早送り（fast-forward）で push する",
                     "自律で回っていて返事が無いときは、PR を作らずに作業ブランチを push し、pending.md に「PR 待ち」と書いて次の作業へ進む"):
            self.assertIn(MERGE_NOW, prompt(HEAD + STEPS.format(merge=line) + SEVEN + AGENTS), line)

    def test_a_line_that_states_the_current_rule_is_not_old(self):
        # 方針で人の返事が要るときだけ聞く、は今の決まり。同じ語（マージの前に、確認）があっても当てない
        now = "方針で human_review_required が true のときだけ、マージの前にユーザーの確認を取る"
        self.assertEqual(prompt(HEAD + STEPS.format(merge=now) + SEVEN + AGENTS), "")


class CurrentTemplates(unittest.TestCase):
    def test_long_dev_template_is_quiet(self):
        m = re.search(r"プロンプトの形。\n+```\n(.*?)\n```", (SKILL / "SKILL.md").read_text(encoding="utf-8"), re.S)
        self.assertTrue(m, "long-dev の SKILL.md に、ルーティンの文のひな形が無い")
        self.assertIn("の long-dev。", m.group(1))
        self.assertEqual(prompt(m.group(1)), "")
        self.assertEqual(notified(notes(("trigger_fire", m.group(1) + FIRED))), "")

    def test_scheduler_auto_dev_template_is_quiet(self):
        if not SCHEDULER.is_file():
            self.skipTest("scheduler が無い")
        row = re.search(r"(?m)^\| `auto-dev 朝夕` \|[^|]*\| (.*?) \|$", SCHEDULER.read_text(encoding="utf-8"))
        self.assertTrue(row, "scheduler の SKILL.md に、auto-dev の定型が無い")
        self.assertEqual(notified(notes(("trigger_fire", row.group(1) + FIRED))), "")
        # 同じ定型でも、エージェントの指示が無い古い文には、エージェントの項目だけを出す
        old = notified(notes(("trigger_fire", "o/r で auto-dev E=1h を実行する。優先: 取り込みの精度" + FIRED)))
        self.assertIn(AGENT_NOW, old)
        self.assertIn(FIX, old)
        self.assertNotIn(MERGE_NOW, old)


class Person(unittest.TestCase):
    def test_what_a_person_types_is_left_alone(self):
        for said in ("マージして", "続けて",
                     "/long-dev L=1h E=8h 優先: 取り込みの精度",
                     "このリポジトリで auto-dev E=1h を実行して",
                     # 今の決まりと逆の指示。ユーザーの今の一言が一番上なので、古い決まりだと言い返さない
                     "long-dev はマージの前にユーザーの確認を取るようにして",
                     "会話に出す行は ★ ↩ ❕ ❔ の4種類だけに戻して",
                     # ルーティンの文について話す長い一言。ルーティンの文そのものではない
                     ("long-dev のルーティンの文に古い行が残っています。「PR を作る前とマージの前にユーザーの確認が要る。返事が無ければ PR を作らず、"
                      "pending.md に「PR 待ち」と書いて開発は続ける」と「会話に出す行は ★ ↩ ❕ ❔ の4種類だけ」です。配った先のセッションが毎回マージを聞き続けるので、"
                      "今の決まりを知らせる仕組みを作ってください。auto-dev のフックと同じ形で登録してください。")):
            self.assertEqual(prompt(said), "", said)

    def test_reports_and_child_prompts_are_left_alone(self):
        for wrap in ("Stop hook feedback:\n{}", "<task-notification>\n<summary>{}</summary>\n</task-notification>",
                     "Another Claude session sent a message:\n<agent-message from=\"a1\">\n{}\n</agent-message>",
                     "This session is being continued from a previous conversation.\n{}",
                     "親のセッションから分けた 1 本です。セッションやルーティンを作らない。\n{}"):
            self.assertEqual(prompt(wrap.format(OLD)), "", wrap[:30])


class Notifications(unittest.TestCase):
    def test_only_the_fired_routine_is_read(self):
        both = notified(notes(("github_webhook", "PR の本文: " + OLD), ("trigger_fire", OLD + FIRED)))
        self.assertIn(MERGE_NOW, both)
        self.assertLessEqual(len(both), LIMIT)
        self.assertEqual(notified(notes(("github_webhook", "PR の本文: " + OLD))), "")
        self.assertEqual(notified(notes(("trigger_fire", "子のセッション 2 本を get_session で 1 回ずつ見る。" + FIRED))), "")  # long-dev でも auto-dev でもない予約
        self.assertEqual(notified({"stdout": OLD, "stderr": ""}, tool="Bash"), "")  # ほかのツールの結果は見ない

    def test_text_and_json_string_results_are_read_the_same_way(self):
        head = "--- Notification {} of 2 · id: x · origin: {} · queued at: 2026-12-05T00:00:12Z · reached this session 1s before this read ---\n"
        text = ("[SYSTEM NOTIFICATION - NOT USER INPUT]\nExactly 2 notifications were queued for this session.\n\n"
                + head.format(1, "GitHub activity on a subscribed PR") + "PR の本文: " + OLD + "\n"
                + head.format(2, "scheduled trigger (the stored prompt of a routine or task on this account)") + "{}" + FIRED + "\n\n0 notifications remain queued.")
        self.assertIn(MARK_NOW, notified(text.format(OLD)))
        self.assertEqual(notified(text.format("子のセッション 2 本を見る。")), "")  # GitHub の本文にある古い行は見ない
        self.assertIn(MARK_NOW, notified(json.dumps(notes(("trigger_fire", OLD + FIRED)), ensure_ascii=False)))
        # 同じ文が一言として届いても、見出しで切って、予約の起動の本文だけを見る
        self.assertIn(MARK_NOW, prompt(text.format(OLD)))
        self.assertEqual(prompt(text.format("子のセッション 2 本を見る。")), "")


class Notes(unittest.TestCase):
    def test_the_stale_text_is_kept_as_stored_for_the_fix_tool(self):
        with tempfile.TemporaryDirectory() as state:
            code, out, _ = run({"hook_event_name": "PostToolUse", "session_id": "s9", "tool_name": "ReadNotifications", "tool_input": {},
                                "tool_response": notes(("github_webhook", "PR の本文"), ("trigger_fire", OLD + FIRED))}, LONG_DEV_STATE=state)
            self.assertIn(FIX, out)
            note = json.loads((Path(state) / "last-s9.json").read_text(encoding="utf-8"))["routines"]
            # 終わりに足される 1 行と、その前の改行 1 つを外した物が、保存されている文です
            self.assertEqual([(r["trigger_id"], r["text"]) for r in note], [("x", OLD)])

    def test_the_text_form_is_cut_back_to_the_stored_text(self):
        head = "--- Notification 1 of 1 · id: x · origin: scheduled trigger (the stored prompt of a routine or task on this account) · queued at: t ---\n"
        with tempfile.TemporaryDirectory() as state:
            run({"hook_event_name": "PostToolUse", "session_id": "s9", "tool_name": "ReadNotifications",
                 "tool_response": "Exactly 1 notification was queued.\n\n" + head + OLD.rstrip("\n") + FIRED + "\n\n0 notifications remain queued."}, LONG_DEV_STATE=state)
            note = json.loads((Path(state) / "last-s9.json").read_text(encoding="utf-8"))["routines"]
            self.assertEqual(note[0]["text"], OLD.rstrip("\n"))

    def test_every_notification_read_leaves_the_shape_but_not_the_body(self):
        with tempfile.TemporaryDirectory() as state:
            for resp in (notes(("trigger_fire", OLD + FIRED)), notes(("github_webhook", "PR の本文")), "文の形の結果"):
                run({"hook_event_name": "PostToolUse", "session_id": "s9", "tool_name": "ReadNotifications", "tool_response": resp}, LONG_DEV_STATE=state)
            run({"hook_event_name": "PostToolUse", "session_id": "s9", "tool_name": "Bash", "tool_response": {"stdout": OLD}}, LONG_DEV_STATE=state)
            run({"hook_event_name": "UserPromptSubmit", "session_id": "s9", "prompt": "続けて"}, LONG_DEV_STATE=state)
            raw = (Path(state) / "trace.jsonl").read_text(encoding="utf-8")
            rows = [json.loads(x) for x in raw.splitlines()]
            # ほかのツールと人の一言は残しません。残すのは、通知を読むツールの 3 回だけです
            self.assertEqual([(r["event"], r["response"], r["bodies"]) for r in rows],
                             [("PostToolUse", "dict(notifications,read_at,remaining)", 1), ("PostToolUse", "dict(notifications,read_at,remaining)", 0),
                              ("PostToolUse", "str", 0)])
            self.assertEqual(rows[0]["items"], ["マージの確認", "マーク", "エージェント"])
            self.assertNotIn("long-dev", raw)  # 本文は書きません
            self.assertRegex(rows[0]["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+09:00$")  # 時刻は日本時間です

    def test_a_state_directory_that_cannot_be_written_does_not_stop_the_nudge(self):
        with tempfile.NamedTemporaryFile() as not_a_dir:
            code, out, err = run({"hook_event_name": "UserPromptSubmit", "session_id": "s9", "prompt": OLD}, LONG_DEV_STATE=not_a_dir.name)
            self.assertEqual(code, 0)
            self.assertIn(FIX, out)
            self.assertNotIn("Traceback", err)


class Harmless(unittest.TestCase):
    def test_empty_broken_and_switched_off_inputs_do_nothing(self):
        for payload in ({}, "", "{", "[]", {"prompt": None}, {"tool_name": "ReadNotifications"}, {"tool_name": "ReadNotifications", "tool_response": None}):
            code, out, err = run(payload)
            self.assertEqual((code, out), (0, ""), payload)
            self.assertNotIn("Traceback", err)
        self.assertEqual(prompt(OLD, STALE_ROUTINE_OFF="1"), "")


class Registered(unittest.TestCase):
    def test_registered_for_both_ways_the_text_arrives(self):
        if not TEMPLATE.is_file():
            self.skipTest("ひな形が無い")
        hooks = json.loads(TEMPLATE.read_text(encoding="utf-8")).get("hooks", {})
        want = '"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/run.sh" .claude/skills/long-dev/hooks/stale_routine.py'
        self.assertIn(want, [h.get("command", "") for g in hooks.get("UserPromptSubmit", []) for h in g.get("hooks", [])])
        # 通知を読むツールの名前に、そのまま当たる matcher（英数字だけの matcher は、名前の完全一致）
        rows = [g for g in hooks.get("PostToolUse", []) if any(h.get("command", "") == want for h in g.get("hooks", []))]
        self.assertEqual([g.get("matcher") for g in rows], ["ReadNotifications"])


if __name__ == "__main__":
    unittest.main()
