#!/usr/bin/env python3
"""routine_fix.py を、作ったルーティンの文で確かめます。

確かめること:
  - 古い決まりの文だけが今のひな形の文に替わり、ユーザーがそのリポジトリ用に書いた行（優先、守ること、検証のコマンド、作業の順）は 1 文字も変わりません
  - 替える文は、long-dev の SKILL.md のひな形（と scheduler の定型）にある文です。表とひな形が食い違ったら、ここで落ちます
  - 直した文に、フック stale_routine.py は何も言いません。もう 1 回かけても同じ結果になります
  - 今の決まりを書いている文は替えずに「=」で見せます。1 文の中に古い決まりとそのリポジトリ用の指示が混ざった文は、直さずに「!」で出し、終了コード 1 で終わります
  - long-dev でも auto-dev でもないルーティンの文は替えません（そのルーティンの決まりがあります）
  - --last は、フックが残した控え（無ければ会話の記録）の文を直します。24 時間より古い控えは使いません
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
TOOL = SKILL / "scripts" / "routine_fix.py"
HOOK = SKILL / "hooks" / "stale_routine.py"
SCHEDULER = SKILL.parent / "scheduler" / "SKILL.md"
sys.path.insert(0, str(SKILL / "hooks"))
import stale_routine as sr  # noqa: E402

# ユーザーがそのリポジトリ用に書いた行です。直したあとも、このままの形で残ります
FIRST = "<owner/repo> の long-dev（毎日 09:00 日本時間、1日1周）。最初に `git remote -v` で確かめる。今日の日付（日本時間）で次を順にやる。"
REPORT = "1. 報告: 前回の作業ブランチの上で書く。1日なら dev-report monthly、それ以外は dev-report daily（短く）"
MERGE = "2. まとめ: 前回の作業ブランチに未マージのものがあれば、1 本の PR にし、手元の検証（`bash scripts/verify.sh`、precheck）を通して solo-pr-flow でマージする。"
DEV = "3. 開発: main から新しい作業ブランチ claude/DEV-<YYYYMMDD>（日付は日本時間）を切り、auto-dev L=1d E=1h で 1 周だけ回して終わる"
FIRST_GOAL = "優先（ユーザーの指示「ゆっくり気長にね」）: 急がない。1日に進めるのは 1 つだけにする。"
KEEP = "守ること（CLAUDE.md）: コードを変えたら `bash scripts/verify.sh` を通す。費用が発生することは自分で決めず docs/reports/pending.md に書く。"
LAST = "長い報告は dev-report のファイルに書き、★ で URL を出す。報告はすべて日本語で書く。"
# 古い決まりの文です
ASK = "PR を作る前とマージの前にユーザーの確認が要る。"
WAIT = "返事が無ければ PR を作らず、docs/reports/pending.md に「PR 待ち」と書いて開発は続ける。"
PUSH = "このセッションから PR を作れないときは、確認の返事を得てから main へ早送りで push する形でまとめる"
STACK = "（前の作業ブランチが PR 待ちなら、切り直さずにそこへ積む）"
WHITE = "会話に出す行は ★ ↩ ❕ ❔ の4種類だけ（work-style）。"
OLD = "\n".join([FIRST, REPORT, MERGE + ASK + WAIT + PUSH, DEV + STACK, FIRST_GOAL, KEEP, WHITE + LAST])
USER_LINES = (FIRST, REPORT, FIRST_GOAL, KEEP)


def tool(*args, text=None, **env):
    """ツールを 1 回動かし、(終了コード, 標準出力, 標準エラー) を返します。"""
    e = dict(os.environ, **env)
    r = subprocess.run([sys.executable, "-I", str(TOOL), *args], input=text, capture_output=True, text=True, env=e)
    assert "Traceback" not in r.stderr, r.stderr
    return r.returncode, r.stdout, r.stderr


def hook_says(text) -> str:
    """直した文を一言として受けたフックの差し込みを返します（空なら、古い決まりは残っていません）。"""
    with tempfile.TemporaryDirectory() as state:
        r = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": text}),
                           capture_output=True, text=True, env=dict(os.environ, LONG_DEV_STATE=state))
    return r.stdout.strip()


class Fix(unittest.TestCase):
    def test_only_the_old_sentences_change(self):
        code, out, err = tool("-", text=OLD)
        self.assertEqual(code, 0, err)
        lines = out.split("\n")
        for line in USER_LINES:
            self.assertIn(line, lines)  # 行ごと、1 文字も変わりません
        # 古い文のあった行は、古い文だけが替わり、同じ行のほかの所はそのままです
        self.assertIn(MERGE + sr.MERGE_DO + "。" + sr.MERGE_ASK + "。" + "このセッションから PR を作れないときは、聞かずに main へ早送りで push する形でまとめる", lines)
        self.assertIn(DEV + "（前の作業ブランチが方針で人の返事を待っているなら、切り直さずにそこへ積む）", lines)
        self.assertIn("会話に出す行は ★ ↩ ❓ ✅ ❌ 🟡 🔵 の7種類だけ（work-style）。" + LAST, lines)
        # エージェントの行は、「会話に出す行は」の行の前に、1 行で足します
        self.assertEqual(lines[-2], sr.AGENT_LINES[True])
        self.assertEqual(len(lines), len(OLD.split("\n")) + 1)
        for old in ("確認が要る", "PR 待ち", "確認の返事", "❕", "❔", "4種類"):
            self.assertNotIn(old, out)
        self.assertEqual(hook_says(out), "")
        for want in ("- PR を作る前とマージの前にユーザーの確認が要る", "+ " + sr.MERGE_DO, "+ 足した行: ", "✅ 替えた文 5、足した行 1", "update_trigger の prompt"):
            self.assertIn(want, err)

    def test_a_second_pass_changes_nothing(self):
        once = tool("-", text=OLD)[1]
        code, twice, err = tool("-", text=once)
        self.assertEqual((code, twice), (0, once))
        self.assertIn("✅ 替える所は無い", err)

    def test_the_same_current_sentence_is_not_written_twice(self):
        text = "\n".join([FIRST, MERGE + ASK + "マージの前に人に確認を取る。" + WAIT, sr.AGENT_LINES[True]])
        code, out, err = tool("-", text=text)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count(sr.MERGE_DO), 1)
        self.assertIn(MERGE + sr.MERGE_DO + "。" + sr.MERGE_ASK + "。", out.split("\n"))
        self.assertIn("（消した。今の文が前にある）", err)
        self.assertEqual(tool("-", text=out)[1], out)

    def test_the_replacements_are_sentences_of_the_current_templates(self):
        m = re.search(r"プロンプトの形。\n+```\n(.*?)\n```", (SKILL / "SKILL.md").read_text(encoding="utf-8"), re.S)
        self.assertTrue(m, "long-dev の SKILL.md に、ルーティンの文のひな形が無い")
        template = m.group(1)
        for sentence in [sr.MERGE_DO, sr.MERGE_ASK, sr.FIXES["マーク"][0][1]] + [s for s in sr.AGENT_LINES[True].split("。") if s]:
            self.assertIn(sentence, template)
        if SCHEDULER.is_file():
            self.assertIn(sr.AGENT_LINES[False].rstrip("。"), SCHEDULER.read_text(encoding="utf-8"))

    def test_an_auto_dev_routine_gets_the_scheduler_line(self):
        code, out, _ = tool("-", text="<owner/repo> で auto-dev E=1h を実行する。優先: 取り込みの精度")
        self.assertEqual((code, out), (0, "<owner/repo> で auto-dev E=1h を実行する。優先: 取り込みの精度\n" + sr.AGENT_LINES[False]))


class Left(unittest.TestCase):
    def test_a_sentence_that_states_the_current_rule_is_shown_and_kept(self):
        now = "方針で human_review_required が true のときだけ、マージの前にユーザーの確認を取る"
        text = "\n".join([FIRST, MERGE + now, sr.AGENT_LINES[True]])
        code, out, err = tool("-", text=text)
        self.assertEqual((code, out), (0, text))
        self.assertIn("= 当てない文（今の決まりを書いている）: " + now, err)

    def test_a_mixed_sentence_is_left_and_reported(self):
        mixed = "手元の検証（`npm test`）を通し、マージの前にユーザーの確認を取ってから solo-pr-flow でマージする"
        white = "Actions の完了は ❕ で結果を 1 行書く"
        text = "\n".join([FIRST, "2. まとめ: " + mixed + "。" + WAIT, white, WHITE, sr.AGENT_LINES[True]])
        code, out, err = tool("-", text=text)
        self.assertEqual(code, 1)
        self.assertIn(mixed, out)  # 途中で切れない文は、1 文字も変えません
        self.assertIn(white, out)  # 白い ❕ は、今のどのマークになるかが文で決まるので、機械で替えません
        self.assertIn(sr.MERGE_ASK, out)  # 直せる文は直してあります
        self.assertIn("の7種類だけ", out)
        self.assertIn("! 直せない文（マージの確認）: 2. まとめ: " + mixed, err)
        self.assertIn("! 直せない文（マーク）: " + white, err)
        self.assertIn("❌ 直せない文が 2 つ残った", err)
        self.assertEqual(tool("-", text=out)[1], out)

    def test_other_routines_are_not_touched(self):
        patrol = "週 1 回の見回り（vuln-watch）。PR を作る前とマージの前にユーザーの確認が要る。会話に出す行は ★ ↩ ❕ ❔ の4種類だけ"
        code, out, err = tool("-", text=patrol)
        self.assertEqual((code, out), (0, patrol))
        self.assertIn("替えていない", err)

    def test_no_input_is_an_error(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(tool("/nonexistent/routine.txt")[0], 2)
            self.assertEqual(tool()[0], 2)
            code, out, err = tool("--last", "--transcript", str(Path(empty) / "none.jsonl"), LONG_DEV_STATE=empty)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("見つからない", err)


class Outputs(unittest.TestCase):
    def test_out_writes_the_text_and_prints_the_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "routine.txt", Path(tmp) / "fixed.txt"
            src.write_text(OLD, encoding="utf-8")
            code, out, err = tool(str(src), "--out", str(dst))
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(dst.read_text(encoding="utf-8"), tool("-", text=OLD)[1])
            self.assertIn("+ " + sr.MERGE_ASK, out)
            self.assertIn(f"全文: {dst}", out)
            code, out, err = tool(str(src), "--check")
            self.assertEqual(code, 0)
            self.assertNotIn(FIRST, out)  # 全文は出しません
            self.assertIn("✅ 替えた文 5", out)


class Last(unittest.TestCase):
    TRAILER = "\n<system-reminder>This task fired at Sat 2026-12-12 00:00:12 UTC. Fired by routine (trigger_id: trig_a).</system-reminder>"

    def nudge(self, state):
        resp = {"notifications": [{"notification_id": "n", "origin": "trigger_fire", "content": OLD + self.TRAILER}], "remaining": 0, "read_at": "t"}
        subprocess.run([sys.executable, "-I", str(HOOK)], capture_output=True, text=True, env=dict(os.environ, LONG_DEV_STATE=state),
                       input=json.dumps({"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "ReadNotifications", "tool_response": resp}))

    def test_the_text_the_hook_kept_is_fixed(self):
        with tempfile.TemporaryDirectory() as state:
            self.nudge(state)
            code, out, err = tool("--last", LONG_DEV_STATE=state)
            self.assertEqual((code, out), (0, tool("-", text=OLD)[1]))
            self.assertIn("読んだ文: フックの控え", err)
            self.assertIn("（trigger_id: trig_a）", err)

    def test_a_note_older_than_a_day_is_not_used(self):
        with tempfile.TemporaryDirectory() as state:
            self.nudge(state)
            old = time.time() - 25 * 3600
            os.utime(Path(state) / "last-s1.json", (old, old))
            code, out, err = tool("--last", "--transcript", "", LONG_DEV_STATE=state, HOME=state, CLAUDE_PROJECT_DIR=state)
            self.assertEqual((code, out), (2, ""))

    def test_without_a_note_the_transcript_of_this_turn_is_read(self):
        rows = [{"type": "user", "message": {"role": "user", "content": "<task-notification>通知</task-notification>"}},
                {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "n1", "name": "ReadNotifications", "input": {}}]}},
                {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "n1", "content": "通知 1 件"}]},
                 "toolUseResult": {"notifications": [{"origin": "trigger_fire", "content": OLD + self.TRAILER}]}}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            code, out, err = tool("--last", "--transcript", str(path), LONG_DEV_STATE=tmp)
            self.assertEqual((code, out), (0, tool("-", text=OLD)[1]))
            self.assertIn("読んだ文: 会話の記録", err)


if __name__ == "__main__":
    unittest.main()
