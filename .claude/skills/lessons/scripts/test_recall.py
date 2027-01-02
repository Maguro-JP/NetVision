#!/usr/bin/env python3
"""recall.py（残した記録を、同じ場面で先に出すフック）のテスト。

確かめること（設計: 残した記録は、同じ場面に来たときに読まれる。同じ行を繰り返して流さない。作業を止めない）:
  - これからの呼び出しの場面に当たる教訓の「次から」を出す。当たった語の多い物、同じなら新しい物から出し、同じ教訓は、
    同じ文脈で 2 回出さない。1 つの語が連れてくる教訓は 1 件まで（よく当たる語で、数を使い切らない）。
    場面に当たらない呼び出しには黙る。始まりと圧縮のあとは、もう一度出す。エージェントは別に数える
  - ユーザーの一言からは、「場面」の語が 2 つ以上当たった教訓だけを出す。英数字の語は、語の途中には当たらない
  - 2 回以上差し戻したフックだけを、回数と、差し戻した理由（理由の無い記録なら、守らせる事）で出す。
    1 回だけの物、古い物、リポジトリに無いフックは出さない。
    新しい差し戻しが無ければ、繰り返して出さない。前に出してから時間がたてば、一言のときだけもう一度出す
  - 文書を書いた呼び出しのあとに、読み直しを知らせる（読み直しのフックに差し戻されているときだけ。1 つのファイルにつき 1 回）
  - 壊れた入力と、知らないイベントには黙る。いつも終了コード 0
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "recall.py"
LESSONS = """# 失敗の記録

## 2026-12-01 古い教訓
場面: push、配布
起きたこと: x
次から: 古いほうの手順

## 2026-12-10 新しい教訓
場面: 配布、一覧
起きたこと: x
次から: 配る相手は毎回出す

## 2026-12-11 マージの教訓
場面: PR、マージ
起きたこと: x
次から: チェックを読んでからマージする

## 2026-12-09 検査の教訓
場面: precheck、検査
起きたこと: x
次から: 検査は全部通す
"""


class Recall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".claude/skills/lessons").mkdir(parents=True)
        (self.root / ".claude/skills/lessons/LESSONS.md").write_text(LESSONS, encoding="utf-8")
        (self.root / ".claude/skills/x/hooks").mkdir(parents=True)
        (self.root / ".claude/skills/x/hooks/reread_check.py").write_text('"""Stop フック: 編集のあとに、文を読み直させる。\n\n詳しい説明。\n"""\n', encoding="utf-8")
        (self.root / ".claude/hooks").mkdir(parents=True)
        (self.root / ".claude/hooks/lang-check.sh").write_text("#!/bin/sh\n# 返答の言語を見る。\nexit 0\n", encoding="utf-8")
        self.env = dict(os.environ, LESSON_RECALL_STATE=str(self.root / "state"), CLAUDE_GATES_STATE=str(self.root / "gates"), HOME=str(self.root / "home"))
        self.env.pop("LESSON_RECALL_OFF", None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, payload, raw=None):
        r = subprocess.run([sys.executable, str(HOOK)], input=raw if raw is not None else json.dumps(payload, ensure_ascii=False),
                           capture_output=True, text=True, cwd=self.root, env=self.env, timeout=30)
        text = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else ""
        return r.returncode, text

    def rejected(self, rows):
        d = self.root / "gates"
        d.mkdir(exist_ok=True)
        lines = [dict({"t": int(time.time() - r[1]), "hook": r[0]}, **({"why": r[2]} if len(r) > 2 else {})) for r in rows]
        (d / "rejects.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines), encoding="utf-8")

    def shown_at(self, session, seconds_ago):
        """前に出した時刻を、昔にずらす（時間がたったあとの動きを見るため）。"""
        f = self.root / "state" / f"recall-{session}.json"
        st = json.loads(f.read_text(encoding="utf-8"))
        st["rej"]["at"] = time.time() - seconds_ago
        f.write_text(json.dumps(st), encoding="utf-8")

    def test_lesson_of_the_same_scene_is_shown_once(self):
        push = {"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": "Bash", "tool_input": {"command": "git push origin HEAD:claude/x"}}
        code, text = self.run_hook(push)
        self.assertEqual(code, 0)
        self.assertIn("古いほうの手順", text)  # 当たった語（push、配布）の多い教訓を先に出す
        self.assertEqual(self.run_hook(push)[1], "")  # 同じ教訓は 2 回出さない。push と 配布 は、もう 1 件ずつ連れてきた
        sync = dict(push, session_id="u", tool_input={"command": "python3 .claude/skills/skill-sync/scripts/sync.py --apply"})
        self.assertIn("配る相手は毎回出す", self.run_hook(sync)[1])  # 当たった語の数が同じなら、新しい教訓から出す
        self.assertIn("古いほうの手順", self.run_hook(dict(push, session_id="u"))[1])  # 配布 は使ったが、push がまだ 1 件連れてこられる
        merge = dict(push, tool_input={"command": "gh api -X PUT repos/o/r/pulls/3/merge -f sha=abc"})
        self.assertIn("チェックを読んでからマージする", self.run_hook(merge)[1])
        self.assertEqual(self.run_hook(dict(push, tool_input={"command": "ls -la"}))[1], "")  # 場面に当たらない
        self.assertIn("古いほうの手順", self.run_hook(dict(push, session_id="t"))[1])  # 別のセッションでは、また出す
        self.assertIn("古いほうの手順", self.run_hook(dict(push, agent_id="a1"))[1])  # エージェントの文脈には、親に出した行が無い
        self.assertEqual(self.run_hook({"hook_event_name": "SessionStart", "session_id": "s", "source": "compact"}), (0, ""))
        self.assertIn("古いほうの手順", self.run_hook(push)[1])  # 圧縮のあとは、前に出した行が文脈に無いので、もう一度出す
        self.run_hook({"hook_event_name": "SessionStart", "session_id": "s", "source": "resume"})
        self.assertEqual(self.run_hook(push)[1], "")  # 再開は文脈が残るので、出した控えを残す

    def test_installing_dependencies_recalls_where_to_install(self):
        # 配った先の依存を、検査の道具と同じ場所に入れて、道具を動かなくした（同じ場面の 2 回目だった）。入れる呼び出しの前に、教訓を出す
        f = next(self.root.rglob("LESSONS.md"))
        f.write_text(f.read_text(encoding="utf-8") + "\n## 2026-12-12 依存の教訓\n場面: 依存、pip、venv\n起きたこと: x\n次から: そのリポジトリだけの環境に入れる\n", encoding="utf-8")
        call = {"hook_event_name": "PreToolUse", "tool_name": "Bash"}
        for n, cmd in enumerate(("python3 -m pip install --user 'mcp>=2'", "pip3 install -q -r requirements.txt", "uv pip install mcp")):
            with self.subTest(cmd=cmd):
                self.assertIn("そのリポジトリだけの環境に入れる", self.run_hook(dict(call, session_id=f"p{n}", tool_input={"command": cmd}))[1])
        for n, cmd in enumerate(("pip --version", "python3 tools.py --install", "pip list; npm install", "pipx install ruff")):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.run_hook(dict(call, session_id=f"n{n}", tool_input={"command": cmd}))[1], "")

    def test_prompt_needs_two_scene_words_and_whole_words(self):
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": "配布して"}
        self.assertEqual(self.run_hook(prompt)[1], "")  # 1 語だけの当たりは出さない
        self.assertIn("配る相手は毎回出す", self.run_hook(dict(prompt, prompt="配布の一覧を出して"))[1])
        self.assertEqual(self.run_hook(dict(prompt, prompt="prompt をマージして"))[1], "")  # pr は prompt に当たらないので、当たりは 1 語だけ
        self.assertIn("チェックを読んでからマージする", self.run_hook(dict(prompt, prompt="PR をマージして"))[1])

    def test_repeated_rejections_are_named_once_until_something_new(self):
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": "続けて"}
        after = {"hook_event_name": "PostToolUse", "session_id": "s", "tool_name": "Bash", "tool_input": {"command": "ls"}}
        self.assertEqual(self.run_hook(prompt)[1], "")  # 記録が無ければ黙る
        rows = [("reread_check.py", 600), ("reread_check.py", 300), ("reread_check.py", 60), ("lang-check.sh", 500), ("lang-check.sh", 400),
                ("once.py", 30), ("old.py", 7 * 3600), ("old.py", 8 * 3600), ("stop.py", 50), ("stop.py", 40)]
        self.rejected(rows)
        code, text = self.run_hook(prompt)
        self.assertEqual(code, 0)
        self.assertIn("reread_check.py 3 回（編集のあとに、文を読み直させる。）", text)
        self.assertIn("lang-check.sh 2 回（返答の言語を見る。）", text)
        for name in ("once.py", "old.py", "stop.py"):  # 1 回だけ、6 時間より古い、リポジトリに無いフック
            self.assertNotIn(name, text)
        self.assertEqual(self.run_hook(prompt)[1], "")  # 新しい差し戻しが無ければ、繰り返さない
        self.assertEqual(self.run_hook(after)[1], "")
        self.shown_at("s", 31 * 60)
        self.assertEqual(self.run_hook(after)[1], "")  # 呼び出しのあとには、時間がたっただけでは出さない
        self.assertIn("reread_check.py 3 回", self.run_hook(prompt)[1])  # 一言のときは、時間がたてばもう一度出す
        self.rejected(rows + [("reread_check.py", 0)])
        self.assertIn("reread_check.py 4 回", self.run_hook(after)[1])  # 新しい差し戻しのあとは、最初の呼び出しで出す
        # 記録に理由があれば、守らせる事の代わりに、理由を多い順に出す（何を間違えたかが分かる）
        self.rejected([("reread_check.py", 50, "経過の行がある"), ("reread_check.py", 40, "経過の行がある"), ("reread_check.py", 30, "予定の行がある"), ("reread_check.py", 20)])
        self.assertIn("reread_check.py 4 回（経過の行がある 2 回、予定の行がある 1 回）", self.run_hook(dict(prompt, session_id="w"))[1])

    def test_writing_a_document_recalls_the_reread_only_after_a_rejection(self):
        wrote = {"hook_event_name": "PostToolUse", "session_id": "s", "tool_name": "Write", "tool_input": {"file_path": "docs/a.md"}}
        self.assertEqual(self.run_hook(wrote)[1], "")
        self.rejected([("reread_check.py", 120)])
        self.assertIn("その文を読む", self.run_hook(wrote)[1])
        self.assertEqual(self.run_hook(wrote)[1], "")  # 同じファイルには 1 回だけ
        self.assertIn("その文を読む", self.run_hook(dict(wrote, tool_name="Bash", tool_input={"command": "cat > docs/b.md <<'E'\nx\nE"}))[1])
        self.assertEqual(self.run_hook(dict(wrote, tool_input={"file_path": "a.py"}))[1], "")

    def test_broken_input_and_other_events_are_silent(self):
        self.assertEqual(self.run_hook(None, raw="{broken"), (0, ""))
        self.assertEqual(self.run_hook({"hook_event_name": "Stop"}), (0, ""))
        self.env["LESSON_RECALL_OFF"] = "1"
        self.assertEqual(self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git push"}}), (0, ""))


if __name__ == "__main__":
    unittest.main()
