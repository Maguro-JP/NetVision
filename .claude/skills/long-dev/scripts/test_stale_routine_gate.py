#!/usr/bin/env python3
"""stale_routine_gate.py（Stop）を、作った会話の記録で確かめます。

確かめること:
  - 古い決まりの残るルーティンの文が届いたターンを、文を直さないまま終えると、1 行で差し戻します（残っている項目と、直すコマンド）
  - 届き方は 2 つとも見ます（通知を読むツールの結果、ターンを始めた一言）。届いていないターン、今のひな形の文、
    long-dev でも auto-dev でもないルーティン、前のターンに届いた文では、止めません
  - 文を直した（prompt を渡した update_trigger が成功し、渡した文に古い決まりが無い）ターンは通します。
    失敗した呼び出し、prompt の無い呼び出し、別のルーティンへの呼び出し、古い決まりの残る文を渡した呼び出しは、直したと数えません
  - 「❌ できない」で始まる行のある返答と、stop_hook_active は通します（差し戻しは 1 回だけです）
  - 記録は終わりから読みます。ターンが長くて、最初に読む範囲に始まりが無くても、広げて見つけます
  - 配る登録（ひな形の settings.json）の Stop に入っています。登録されていないフックは、配っても 1 回も動きません

記録の形は、会話の記録の実物（Claude Code 2.1.345、2026-12-12）に合わせました。
"""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
HOOK = SKILL / "hooks" / "stale_routine_gate.py"
TEMPLATE = SKILL.parent / "repo-bootstrap" / "templates" / "settings.json"
STATE = tempfile.mkdtemp(prefix="stale-routine-gate-test-")
atexit.register(shutil.rmtree, STATE, True)  # テストの置き場を残しません
FIX = "python3 .claude/skills/long-dev/scripts/routine_fix.py --last"

HEAD = "<owner/repo> の long-dev。今日の日付（JST）で次を順にやる。\n"
STEPS = ("1. 報告: 昨日の作業ブランチの上で書く\n"
         "2. まとめ: 昨日の作業ブランチに未マージのものがあれば、1 本の PR にし、手元の検証（`npm test`）を通して solo-pr-flow でマージする。{merge}\n"
         "3. 開発: main から新しい作業ブランチ claude/DEV-<YYYYMMDD> を切り、auto-dev L=auto E=23h\n"
         "優先: 取り込みの精度\n")
ASK = "PR を作る前とマージの前にユーザーの確認が要る。返事が無ければ PR を作らず、docs/reports/pending.md に「PR 待ち」と書いて開発は続ける"
SEVEN = "会話に出す行は ★ ↩ ❓ ✅ ❌ 🟡 🔵 の7種類だけ（work-style）。\n"
AGENTS = "サイクルごとに agents.py plan の顔ぶれを Agent ツールで立て、親は取りまとめだけをする。\n"
OLD = HEAD + STEPS.format(merge=ASK) + "会話に出す行は ★ ↩ ❕ ❔ の4種類だけ（work-style）。\n"
NOW = HEAD + STEPS.format(merge="聞かずにマージする") + AGENTS + SEVEN
TRAILER = "\n<system-reminder>This task fired at Sat 2026-12-12 00:00:12 UTC. Fired by routine (trigger_id: trig_a).</system-reminder>"
WAKE = ("<task-notification>\n<task-type>queued-remote-notifications</task-type>\n<summary>1 unread notification (scheduled trigger "
        "(the stored prompt of a routine or task on this account): 1)</summary>\nCall ReadNotifications now.\n</task-notification>")


def user(text, **more):
    return dict({"type": "user", "message": {"role": "user", "content": text}}, **more)


def said(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def call(tid, name, **inp):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}}


def result(tid, text, error=False, whole=None):
    row = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": error}]}}
    return dict(row, toolUseResult=whole) if whole is not None else row


def delivered(body, origin="trigger_fire", tid="n1", text_only=False):
    """通知を読むツールの呼び出しと結果の 2 行を作ります。結果は、文の形と、記録の行にある結果そのもの（toolUseResult）です。"""
    kind = "scheduled trigger (the stored prompt of a routine or task on this account)" if origin == "trigger_fire" else "GitHub activity on a subscribed PR"
    text = (f"[SYSTEM NOTIFICATION - NOT USER INPUT]\nExactly 1 notification was queued for this session.\n\n"
            f"--- Notification 1 of 1 · id: x · origin: {kind} · queued at: 2026-12-12T00:00:12Z ---\n{body}{TRAILER}\n\n0 notifications remain queued.")
    whole = {"notifications": [{"notification_id": "x", "origin": origin, "content": body + TRAILER}], "remaining": 0, "read_at": "t"}
    return [call(tid, "ReadNotifications"), result(tid, text, whole=None if text_only else whole)]


def update(prompt=None, tid="u1", trigger="trig_a", error=False, answer='{"trigger":{"id":"trig_a"}}', **more):
    inp = dict({"trigger_id": trigger}, **more)
    if prompt is not None:
        inp["prompt"] = prompt
    return [call(tid, "mcp__Claude_Code_Remote__update_trigger", **inp), result(tid, answer, error=error)]


def stop(rows, last="★ 今日の報告を書きました", **payload):
    """会話の記録を書いてフックを 1 回動かし、(終了コード, 差し戻しの文) を返します。"""
    env = dict(os.environ, LONG_DEV_STATE=payload.pop("state", STATE))
    env.pop("STALE_ROUTINE_OFF", None)
    env.update(payload.pop("env", {}))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "session.jsonl"
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        d = dict({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": str(path), "stop_hook_active": False,
                  "last_assistant_message": last}, **payload)
        r = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(d, ensure_ascii=False), capture_output=True, text=True, env=env)
    assert "Traceback" not in r.stderr, r.stderr
    return r.returncode, r.stderr.strip()


def turn(*parts, body=OLD):
    """ルーティンの文が通知で届いたターンを作ります。前に、人が始めた別のターンを置きます。"""
    rows = [user("続けて"), said("✅ 続けました"), user(WAKE, origin={"kind": "task-notification"})] + delivered(body)
    for p in parts:
        rows += p
    return rows + [said("★ 今日の報告を書きました")]


class Blocks(unittest.TestCase):
    def test_a_stale_routine_left_unfixed_is_sent_back_in_one_line(self):
        code, err = stop(turn())
        self.assertEqual(code, 2)
        self.assertEqual(len(err.splitlines()), 1, err)
        for want in ("古い決まり（マージの確認、マーク、エージェント）", FIX, "update_trigger の prompt", "❌ できない"):
            self.assertIn(want, err)
        self.assertNotIn("渡した文にも", err)

    def test_only_the_items_that_are_left_are_named(self):
        code, err = stop(turn(body=HEAD + STEPS.format(merge=ASK) + AGENTS + SEVEN))
        self.assertEqual(code, 2)
        self.assertIn("古い決まり（マージの確認）", err)

    def test_both_ways_the_text_arrives_are_seen(self):
        text_only = [user(WAKE, origin={"kind": "task-notification"})] + delivered(OLD, text_only=True) + [said("★ 報告")]
        self.assertEqual(stop(text_only)[0], 2)
        as_prompt = [user(OLD + TRAILER), said("★ 報告")]
        self.assertEqual(stop(as_prompt)[0], 2)

    def test_the_hook_feedback_and_meta_rows_do_not_start_a_new_turn(self):
        rows = turn() + [user("Stop hook feedback:\n[command hook 4]: 足りない行がある", isMeta=True), said("✅ 足しました"),
                         user("接続の知らせ", isMeta=True), said("★ 報告")]
        self.assertEqual(stop(rows)[0], 2)

    def test_a_long_turn_is_read_back_to_its_start(self):
        filler = []
        for i in range(60):  # 最初に読む範囲（1 MB）より長いターンです
            filler += [call(f"b{i}", "Bash", command="cat big"), result(f"b{i}", "x" * 30000)]
        code, err = stop(turn(filler))
        self.assertEqual(code, 2, err)


class Passes(unittest.TestCase):
    def test_turns_without_a_stale_routine(self):
        self.assertEqual(stop([user("マージして"), said("✅ マージしました")]), (0, ""))
        self.assertEqual(stop(turn(body=NOW)), (0, ""))  # 今のひな形の文です
        other = "見回り。PR を作る前とマージの前にユーザーの確認が要る。会話に出す行は ★ ↩ ❕ ❔ の4種類だけ"
        self.assertEqual(stop(turn(body=other)), (0, ""))  # long-dev でも auto-dev でもないルーティンには、そのルーティンの決まりがあります
        hub = [user(WAKE, origin={"kind": "task-notification"})] + delivered("PR の本文: " + OLD, origin="github_webhook") + [said("✅ 通りました")]
        self.assertEqual(stop(hub), (0, ""))  # GitHub の通知の本文に引かれた古い行です

    def test_a_routine_text_pasted_by_a_person_is_not_a_delivery(self):
        # 予約の起動で付く行が無い文は、人が貼った物です。知らせるフックは今の決まりを知らせますが、ターンは止めません
        self.assertEqual(stop([user(OLD), said("★ 読みました")]), (0, ""))
        self.assertEqual(stop([user("このルーティンの文を見てください。\n" + OLD), said("★ 読みました")]), (0, ""))

    def test_a_person_speaking_after_the_routine_starts_a_new_turn(self):
        rows = turn() + [user("先にバグを直して"), said("✅ 直しました")]
        self.assertEqual(stop(rows), (0, ""))  # ユーザーの今の一言が一番上です。前に届いた文では止めません

    def test_fixed_in_this_turn(self):
        self.assertEqual(stop(turn(update(NOW))), (0, ""))

    def test_cannot_and_second_stop(self):
        self.assertEqual(stop(turn(), last="❌ できない: update_trigger が権限で止められた（層: classifier）"), (0, ""))
        self.assertEqual(stop(turn(), last="🟡 疑い: 無い\n  ❌ できない: 理由"), (0, ""))
        self.assertEqual(stop(turn(), stop_hook_active=True), (0, ""))
        self.assertEqual(stop(turn(), env={"STALE_ROUTINE_OFF": "1"}), (0, ""))
        # 入力に最後の返答が無い版では、記録の最後の返答を見ます
        self.assertEqual(stop(turn()[:-1] + [said("❌ できない: 理由")], last=""), (0, ""))


class NotFixed(unittest.TestCase):
    def test_calls_that_did_not_fix_the_text(self):
        refused = "update_trigger: a routine's instructions (its prompt) can be changed only from the conversation the routine posts into. Nothing was changed."
        for name, part in (("失敗した呼び出し", update(NOW, error=True, answer=refused)),
                           ("成功の形で返るが、変わっていない", update(NOW, answer='{"status":"needs_device_approval"}')),
                           ("prompt を渡していない", update(None, enabled=True)),
                           ("別のルーティン", update(NOW, trigger="trig_b")),
                           ("結果がまだ無い", update(NOW)[:1])):
            code, err = stop(turn(part))
            self.assertEqual(code, 2, name)
            self.assertNotIn("渡した文にも", err, name)

    def test_a_prompt_that_is_still_stale_is_named(self):
        code, err = stop(turn(update(HEAD + STEPS.format(merge=ASK) + AGENTS + SEVEN)))
        self.assertEqual(code, 2)
        self.assertIn("update_trigger に渡した文にも残っている", err)


class Notes(unittest.TestCase):
    def test_the_block_leaves_the_text_and_a_trace_row(self):
        with tempfile.TemporaryDirectory() as state:
            self.assertEqual(stop(turn(), state=state)[0], 2)
            note = json.loads((Path(state) / "last-s1.json").read_text(encoding="utf-8"))["routines"]
            self.assertEqual([(r["trigger_id"], r["text"]) for r in note], [("trig_a", OLD)])
            rows = [json.loads(x) for x in (Path(state) / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(r["event"], r["bodies"], r["left"], r["updates"]) for r in rows], [("Stop", 1, 1, 0)])
            self.assertEqual(stop(turn(update(NOW)), state=state), (0, ""))
            rows = [json.loads(x) for x in (Path(state) / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual((rows[-1]["left"], rows[-1]["updates"]), (0, 1))
            self.assertFalse((Path(state) / "last-s1.json").exists())  # 直したあとに、古い控えを残しません


class Registered(unittest.TestCase):
    def test_registered_on_stop(self):
        if not TEMPLATE.is_file():
            self.skipTest("ひな形が無い")
        hooks = json.loads(TEMPLATE.read_text(encoding="utf-8")).get("hooks", {})
        want = '"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/run.sh" .claude/skills/long-dev/hooks/stale_routine_gate.py'
        self.assertIn(want, [h.get("command", "") for g in hooks.get("Stop", []) for h in g.get("hooks", [])],
                      "ひな形の settings.json の Stop に、stale_routine_gate.py の登録が無い")


class Harmless(unittest.TestCase):
    def test_empty_and_broken_inputs_do_nothing(self):
        for payload in ("", "{", "[]", "{}", json.dumps({"transcript_path": "/nonexistent/x.jsonl"}), json.dumps({"transcript_path": None})):
            r = subprocess.run([sys.executable, "-I", str(HOOK)], input=payload, capture_output=True, text=True, env=dict(os.environ, LONG_DEV_STATE=STATE))
            self.assertEqual((r.returncode, r.stderr), (0, ""), payload)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.jsonl"
            path.write_text('{"type": "user"\nnot json\n{"type": "user", "message": null}\n', encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps({"transcript_path": str(path)}), capture_output=True, text=True,
                               env=dict(os.environ, LONG_DEV_STATE=STATE))
            self.assertEqual((r.returncode, r.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()
