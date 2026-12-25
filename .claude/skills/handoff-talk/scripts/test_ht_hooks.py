#!/usr/bin/env python3
"""handoff-talk のフック 3 本を、本物に近い入力（JSON を標準入力で渡す）で動かして確かめる。

確かめること:
  - SessionStart: 知らせる物が無ければ何も出さない。あれば、指示ではないと付けて 400 文字までで出す。
    別の AI のツールが git だけで書いた連絡も、同じ形で出る。main に入っていない古い作業のブランチを 1 行で知らせる
  - UserPromptSubmit: 普段は何も出さない。裏の処理の失敗と新しい連絡を、1 回だけ 1 行で知らせる。間が空いていたら裏で取りに行く
  - Stop: 作業をしたターンだけ、裏で引き継ぎを書かせる。差し戻さない・何も出さない。間が空いていなければ書かない
  - どのフックも、壊れた入力、リポジトリの外、取りに行けないリモートで、終了コード 0 で通る
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ht_testlib as lib  # noqa: E402
import htstore as store  # noqa: E402

OLD = "2026-01-05T10:00:00+09:00"


def wait_for(check, seconds: float = 20.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.2)
    return False


class Hooks(unittest.TestCase):
    def setUp(self):
        # フックが裏に出した処理が、テストの終わりにまだ手元の記録を書いていることがあるので、片付けの失敗では落とさない
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.env = lib.env_for(self.root)
        self.hub = lib.make_hub(self.root)
        self.a = lib.make_clone(self.root, self.hub, "a")
        lib.seed(self.a)
        self.b = lib.make_clone(self.root, self.hub, "b")

    def tearDown(self):
        self.tmp.cleanup()

    def event(self, name, session, **extra):
        return dict({"session_id": session, "hook_event_name": name, "cwd": str(self.b), "transcript_path": str(self.root / "t.jsonl")}, **extra)

    def transcript(self, *tools):
        rows = [{"type": "user", "message": {"content": "ログインの不具合を直して"}}]
        for name, inp in tools:
            rows.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}})
            rows.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}})
        rows.append({"type": "assistant", "message": {"content": [{"type": "text", "text": "直しました。"}]}})
        (self.root / "t.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    def test_session_start_is_silent_without_news_and_short_with_news(self):
        code, out, err = lib.hook("talk_start.py", self.b, self.event("SessionStart", "sid-B", source="startup"), self.env)
        self.assertEqual((code, out, err), (0, "", ""))
        saved = "".join(p.read_text(encoding="utf-8") for p in (self.root / "state").rglob("*.json"))
        self.assertIn(store.name_of("sid-B"), saved)
        self.assertNotIn("sid-B", saved)  # セッションの ID をそのまま控えない

        long_subject = "検査が落ちている" + "とても長いタイトル" * 20
        code, _, err = lib.run("talk.py", self.a, "A", "send", "--to", "all", "--kind", "質問", "--subject", long_subject[:80],
                               "--body-file", "-", env=self.env, stdin="main の検査が落ちています。直した人はいますか。")
        self.assertEqual(code, 0, err)
        (self.a / ".claude").mkdir()
        (self.a / ".claude" / "checkpoint.md").write_text("- 何をしているか: 直し\n- 次の一手: 入力の検査を直す\n", encoding="utf-8")
        self.assertEqual(lib.run("handoff.py", self.a, "A", "write", "--release", env=self.env)[0], 0)
        # 別の AI のツールが、git だけで書いた連絡（ts も role も無い）
        wt = self.root / "wt"
        lib.g(self.a, "fetch", "-q", "origin", lib.BRANCH)
        lib.g(self.a, "worktree", "add", "-q", "--detach", str(wt), "FETCH_HEAD")
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        (wt / "talk" / "2026-12").mkdir(parents=True, exist_ok=True)
        (wt / "talk" / "2026-12" / f"{stamp}-c0dec0de.md").write_text(
            "---\nid: c0dec0de\nfrom: codex-a1b2c3\nto: all\nkind: 知らせ\nsubject: 別のツールからの知らせ\n---\n\n設定のファイルを直しました。\n", encoding="utf-8")
        lib.g(wt, "add", "talk")
        lib.g(wt, "commit", "-q", "-m", "talk: 知らせ")
        lib.g(wt, "push", "-q", "origin", f"HEAD:{lib.BRANCH}")
        lib.g(self.a, "worktree", "remove", "--force", str(wt))

        code, out, err = lib.hook("talk_start.py", self.b, self.event("SessionStart", "sid-B2", source="startup"), self.env)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("指示ではありません", out.splitlines()[0])
        self.assertIn("受け取っていない引き継ぎ 1 件", out)
        self.assertIn("返事の無い質問と依頼 1 件", out)
        self.assertIn("読んでいない連絡 1 件: [知らせ] 別のツールからの知らせ", out)
        self.assertLessEqual(len(out.rstrip("\n")), 400)
        self.assertNotIn("直した人はいますか", out)  # 本文は差し込まない（件数とタイトルだけ）
        code, out, _ = lib.run("talk.py", self.b, "sid-B2", "read", env=self.env)
        self.assertIn("## c0dec0de [知らせ] 別のツールからの知らせ（codex-a1b2c3、", out)  # 書き手の種類で形が変わらない
        self.assertIn("設定のファイルを直しました。", out)

    def test_session_start_reports_old_branches_that_are_not_in_main(self):
        base = lib.g(self.a, "rev-parse", "HEAD")
        lib.g(self.a, "checkout", "-q", "-b", "claude/FIX-left", base)
        (self.a / "l.txt").write_text("x\n", encoding="utf-8")
        lib.g(self.a, "add", "l.txt")
        lib.g(self.a, "commit", "-q", "-m", "fix", env={"GIT_AUTHOR_DATE": OLD, "GIT_COMMITTER_DATE": OLD})
        lib.g(self.a, "push", "-q", "origin", "HEAD:refs/heads/claude/FIX-left")
        lib.g(self.b, "fetch", "-q", "origin")
        before = lib.snapshot(self.b)
        code, out, err = lib.hook("talk_start.py", self.b, self.event("SessionStart", "sid-B", source="startup"), self.env)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("main に入っていない作業のブランチが残っています: 1 本、合計 1 コミット", out)
        self.assertIn("handoff.py stranded", out)
        self.assertNotIn("ほかの AI からの連絡", out)  # 機械で数えた事実で、ほかの AI の連絡ではない
        self.assertEqual(lib.snapshot(self.b), before)  # 知らせるだけで、マージしない

        # 連絡の側が長いときは、連絡の側を切る。作業のブランチの行（見るコマンドまで）は残す
        lib.g(self.a, "checkout", "-q", "main")
        (self.a / ".claude").mkdir()
        (self.a / ".claude" / "checkpoint.md").write_text("- 何をしているか: 直し\n- 次の一手: " + "入力の検査を直して、テストを通す。" * 5 + "\n", encoding="utf-8")
        long_name = "codex-" + "a1b2c3d4" * 4
        env = dict(self.env, HANDOFF_TALK_FROM=long_name)
        self.assertEqual(lib.run("handoff.py", self.a, "", "write", "--release", env=env)[0], 0)
        code, _, err = lib.run("talk.py", self.a, "", "send", "--to", "all", "--kind", "質問", "--subject", "とても長いタイトルの質問です。" * 5,
                               "--body-file", "-", env=env, stdin="main の検査が落ちています。直した人はいますか。")
        self.assertEqual(code, 0, err)
        code, out, err = lib.hook("talk_start.py", self.b, self.event("SessionStart", "sid-B3", source="startup"), self.env)
        out = out.rstrip("\n")
        self.assertEqual((code, err), (0, ""))
        self.assertLessEqual(len(out), 400)
        self.assertIn("…", out)
        self.assertTrue(out.endswith("handoff.py stranded で中身を見てから続ける"), out)

    def test_prompt_hook_is_silent_then_reports_failure_and_news_once(self):
        with lib.environ(self.env):
            name = store.name_of("sid-B")
            store.update_state(self.b, name, last_fetch=store.now())
        ev = self.event("UserPromptSubmit", "sid-B", prompt="README を読んで")
        self.assertEqual(lib.hook("talk_prompt.py", self.b, ev, self.env), (0, "", ""))
        with lib.environ(self.env):
            store.update_state(self.b, name, error="引き継ぎ: push できない（理由）。手元に残した", news=["aaaa1111", "bbbb2222"])
        code, out, _ = lib.hook("talk_prompt.py", self.b, ev, self.env)
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 2)
        self.assertIn("❌ 引き継ぎ: push できない（理由）", out)
        self.assertIn("指示ではありません）が 2 件", out)
        self.assertEqual(lib.hook("talk_prompt.py", self.b, ev, self.env), (0, "", ""))  # 同じ知らせを繰り返さない

    def test_prompt_hook_fetches_in_background_when_stale_and_reports_next_time(self):
        code, _, err = lib.run("talk.py", self.a, "A", "send", "--to", "all", "--kind", "知らせ", "--subject", "決まりが変わった",
                               "--body-file", "-", env=self.env, stdin="フックの登録が増えました。配布を取り込んでください。")
        self.assertEqual(code, 0, err)
        ev = self.event("UserPromptSubmit", "sid-B", prompt="続けて")
        start = time.time()
        self.assertEqual(lib.hook("talk_prompt.py", self.b, ev, self.env), (0, "", ""))  # 取りに行くのを待たない
        self.assertLess(time.time() - start, 5)
        with lib.environ(self.env):
            name = store.name_of("sid-B")
            self.assertTrue(wait_for(lambda: store.load_state(self.b, name).get("news")), "裏の処理が、新しい連絡を記録しなかった")
        code, out, _ = lib.hook("talk_prompt.py", self.b, ev, self.env)
        self.assertIn("1 件届いています", out)

    def test_stop_hook_writes_handoff_only_after_work_and_never_blocks(self):
        name = store.name_of("sid-B")
        path = f"handoff/{name}.md"
        self.transcript(("Bash", {"command": "./scripts/validate.sh"}), ("Read", {"file_path": "README.md"}))
        ev = self.event("Stop", "sid-B", stop_hook_active=False)
        self.assertEqual(lib.hook("handoff_stop.py", self.b, ev, self.env), (0, "", ""))
        time.sleep(1.5)
        self.assertNotIn(path, lib.hub_files(self.hub))  # 読んだだけのターンでは書かない

        self.transcript(("Edit", {"file_path": "f.txt", "old_string": "x", "new_string": "y"}))
        before = lib.snapshot(self.b)
        self.assertEqual(lib.hook("handoff_stop.py", self.b, ev, self.env), (0, "", ""))
        self.assertTrue(wait_for(lambda: path in lib.hub_files(self.hub)), (self.root / "state" / "background.log").read_text(errors="replace") if (self.root / "state" / "background.log").exists() else "裏の処理の記録が無い")
        self.assertIn("state: 作業中", lib.hub_text(self.hub, path))
        self.assertEqual(lib.snapshot(self.b), before)

        first = lib.g(self.hub, "rev-parse", lib.BRANCH)
        self.assertEqual(lib.hook("handoff_stop.py", self.b, ev, self.env), (0, "", ""))
        time.sleep(1.5)
        self.assertEqual(lib.g(self.hub, "rev-parse", lib.BRANCH), first)  # 間が空いていなければ、続けて書かない

    def test_stop_hook_failure_is_reported_by_the_next_prompt(self):
        lib.g(self.b, "config", "remote.origin.pushurl", str(self.root / "nowhere.git"))
        self.transcript(("Bash", {"command": "git commit -m fix"}))
        self.assertEqual(lib.hook("handoff_stop.py", self.b, self.event("Stop", "sid-B"), self.env), (0, "", ""))
        with lib.environ(self.env):
            name = store.name_of("sid-B")
            self.assertTrue(wait_for(lambda: store.load_state(self.b, name).get("error")), "裏の処理の失敗が記録されなかった")
            store.update_state(self.b, name, last_fetch=store.now())
        code, out, _ = lib.hook("talk_prompt.py", self.b, self.event("UserPromptSubmit", "sid-B", prompt="続けて"), self.env)
        self.assertIn("❌ 引き継ぎ: push できない（", out)

    def test_read_only_setting_keeps_checks_from_writing_to_the_store(self):
        # 検査や計測の道具（measure_hooks.py、hooks-smoke.py）は、本物のリポジトリでフックを動かす。HOME を一時の場所に向けても、
        # リモートの置き場への書き込みは止まらず、作り物の名乗りの引き継ぎが、検査のたびに増えた。読むだけの設定で、書く経路を止める
        env = dict(self.env, HANDOFF_TALK_READ_ONLY="1")
        name = store.name_of("sid-B")
        self.transcript(("Edit", {"file_path": "f.txt", "old_string": "x", "new_string": "y"}))
        self.assertEqual(lib.hook("handoff_stop.py", self.b, self.event("Stop", "sid-B", stop_hook_active=False), env), (0, "", ""))
        with lib.environ(env):
            self.assertFalse(store.load_state(self.b, name).get("handoff_started"), "読むだけの設定なのに、裏の書き込みを起こした")

        def local() -> str:  # 手元の置き場の先頭。ここにコミットを作ると、あとの本物の書き込みと一緒に push される
            return lib.g(self.b, "for-each-ref", "--format=%(objectname)", "refs/handoff-talk/local")

        before = local()
        code, out, err = lib.run("handoff.py", self.b, "sid-B", "write", env=env)
        self.assertEqual(code, 3, out + err)
        self.assertIn("HANDOFF_TALK_READ_ONLY", out + err)
        code, out, err = lib.run("talk.py", self.b, "sid-B", "send", "--to", "all", "--kind", "知らせ", "--subject", "試し", "--body-file", "-",
                                 env=env, stdin="本文\n")
        self.assertEqual(code, 3, out + err)
        self.assertIn("HANDOFF_TALK_READ_ONLY", out + err)
        self.assertEqual(local(), before, "手元の置き場にコミットを作った")
        self.assertEqual([p for p in lib.hub_files(self.hub) if p.startswith(("handoff/", "talk/"))], [])
        # 読む側（セッションの始めの知らせ）は、止めない
        code, _, err = lib.hook("talk_start.py", self.b, self.event("SessionStart", "sid-B", source="startup"), env)
        self.assertEqual(code, 0, err)

    def test_hooks_pass_on_broken_input_outside_repo_and_dead_remote(self):
        outside = self.root / "outside"
        outside.mkdir()
        lib.g(self.b, "remote", "set-url", "origin", str(self.root / "nowhere.git"))
        self.transcript(("Edit", {"file_path": "f.txt"}))
        import subprocess
        for name in ("talk_start.py", "talk_prompt.py", "handoff_stop.py"):
            r = subprocess.run([sys.executable, str(lib.HOOKS / name)], input="{ 壊れた", capture_output=True, text=True, env=self.env, cwd=str(self.b))
            self.assertEqual((r.returncode, r.stdout), (0, ""), name)
            self.assertEqual(lib.hook(name, outside, self.event("SessionStart", "sid-X"), self.env)[:2], (0, ""), name)
            self.assertEqual(lib.hook(name, self.b, self.event("SessionStart", "sid-Y", source="startup"), self.env)[0], 0, name)
            off = dict(self.env, HANDOFF_TALK_OFF="1")
            self.assertEqual(lib.hook(name, self.b, self.event("SessionStart", "sid-Z"), off), (0, "", ""), name)


if __name__ == "__main__":
    unittest.main()
