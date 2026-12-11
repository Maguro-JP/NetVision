#!/usr/bin/env python3
"""handoff.py（引き継ぎと、main に入っていない作業のブランチ）を、一時の bare のリポジトリと clone で確かめる。

確かめること:
  - write が、控え・ブランチ・push していないコミット・フックの差し戻しの数を機械で集めて置き、作業の木・HEAD・index を変えない
  - 動いているセッションの引き継ぎ（作業中で新しい）は受け取らせない。引き継ぎ待ちは受け取れ、相手のファイルに書かれ、控えに写る
  - push できないときは終了コード 3 で、控えに写さない（受け取ったことを相手に知らせられていない）
  - public のリポジトリでは、鍵の形のある項目と、非公開の名前を検査できないユーザーの指示の文を載せない
  - main に入っていない作業のブランチを数える。main に入っている物、中身が入っている物（squash マージ）、
    専用のブランチ、配布のブランチは数えない。手元に中身の無い物は、数えられなかったと出し、--fetch で数える
  - 別の AI のツールが git だけで書いた引き継ぎも、同じ一覧に出て、同じに受け取れる
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ht_testlib as lib  # noqa: E402
import handoff  # noqa: E402
import htstore as store  # noqa: E402

OLD = "2026-01-05T10:00:00+09:00"


def commit(repo, name, text="x\n", date=None, message=None, email=None):
    (repo / name).write_text(text, encoding="utf-8")
    lib.g(repo, "add", name)
    env = {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else {}
    if email:
        env.update(GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email)
    lib.g(repo, "commit", "-q", "-m", message or f"add {name}", env=env or None)


class Handoff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = lib.env_for(self.root)
        self.hub = lib.make_hub(self.root)
        self.a = lib.make_clone(self.root, self.hub, "a")
        lib.seed(self.a)
        self.b = lib.make_clone(self.root, self.hub, "b")

    def tearDown(self):
        self.tmp.cleanup()

    def ho(self, repo, session, *args, env=None, stdin=""):
        return lib.run("handoff.py", repo, session, *args, env=env or self.env, stdin=stdin)

    def checkpoint(self, repo, **fields):
        lines = [f"- {label}: {fields[k]}" for k, label in handoff.PLACE if k in fields]
        (repo / ".claude").mkdir(exist_ok=True)
        (repo / ".claude" / "checkpoint.md").write_text("# 作業の控え\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
        with open(repo / ".git" / "info" / "exclude", "a", encoding="utf-8") as f:
            f.write(".claude/checkpoint.md\n")

    def test_write_collects_by_machine_and_leaves_worktree_alone(self):
        self.checkpoint(self.a, task="ログインの直し", done="再現のテスト", next="入力の検査を直す", where="fix/login")
        commit(self.a, "g.txt")  # push していないコミット
        gates = self.root / "gates"
        gates.mkdir()
        now = time.time()
        rows = [{"t": now, "hook": "do_gate.py"}, {"t": now, "hook": "do_gate.py"}, {"t": now, "hook": "guess_gate.py"},
                {"t": now - 30 * 86400, "hook": "old_gate.py"}]
        (gates / "rejects.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n壊れた行\n", encoding="utf-8")
        before = lib.snapshot(self.a)
        code, out, err = self.ho(self.a, "A", "write")
        self.assertEqual(code, 0, err)
        self.assertEqual(lib.snapshot(self.a), before)
        text = lib.hub_text(self.hub, f"handoff/{store.name_of('A')}.md")
        for want in ("state: 作業中", "- 次の一手: 入力の検査を直す", "- 何をしているか: ログインの直し", "- ブランチ: main",
                     "- push していないコミット: 1", "差し戻された数: 3（do_gate.py 2、guess_gate.py 1）", "left: 2"):
            self.assertIn(want, text)
        self.assertNotIn("old_gate.py", text)

    def test_take_refuses_live_work_and_copies_released_work_to_checkpoint(self):
        self.checkpoint(self.a, task="ログインの直し", next="入力の検査を直す")
        self.assertEqual(self.ho(self.a, "A", "write")[0], 0)
        name = store.name_of("A")
        code, _, err = self.ho(self.b, "B", "take", name)
        self.assertEqual(code, 2)
        self.assertIn("作業中", err)
        self.assertFalse((self.b / ".claude" / "checkpoint.md").exists())

        self.assertEqual(self.ho(self.a, "A", "write", "--release", "--note-file", "-", stdin="古い検査の関数は消さないこと。")[0], 0)
        code, out, _ = self.ho(self.b, "B", "list")
        self.assertIn("引き継ぎ待ち", out)
        self.assertIn("入力の検査を直す", out)
        before = lib.g(self.b, "rev-parse", "HEAD")
        code, out, err = self.ho(self.b, "B", "take", name)
        self.assertEqual(code, 0, err)
        self.assertIn("古い検査の関数は消さないこと。", out)
        text = lib.hub_text(self.hub, f"handoff/{name}.md")
        self.assertIn("state: 受け取り済み", text)
        self.assertIn(f"taken_by: {store.name_of('B')}", text)
        cp = (self.b / ".claude" / "checkpoint.md").read_text(encoding="utf-8")
        self.assertIn("- 次の一手: 入力の検査を直す", cp)
        self.assertIn(f"引き継ぎ元 {name}", cp)
        self.assertEqual(lib.g(self.b, "rev-parse", "HEAD"), before)
        code, _, err = self.ho(self.a, "C", "take", name)
        self.assertEqual(code, 2)  # ほかの AI が受け取り済みの物は、受け取らせない
        self.assertIn("受け取り済み", err)

    def test_take_without_push_exits_3_and_does_not_copy(self):
        self.checkpoint(self.a, task="t", next="n")
        self.assertEqual(self.ho(self.a, "A", "write", "--release")[0], 0)
        with lib.environ(self.env):
            store.fetch(self.b)
        lib.g(self.b, "config", "remote.origin.pushurl", str(self.root / "nowhere.git"))
        code, out, err = self.ho(self.b, "B", "take", store.name_of("A"))
        self.assertEqual(code, 3)
        self.assertIn("❌ 連絡: push できない（", err)
        self.assertNotIn("受け取りました", out)
        self.assertFalse((self.b / ".claude" / "checkpoint.md").exists())
        self.assertIn("state: 引き継ぎ待ち", lib.hub_text(self.hub, f"handoff/{store.name_of('A')}.md"))

    def directives(self, session, text):
        d = self.root / "directives"
        d.mkdir(exist_ok=True)
        (d / f"{session}.json").write_text(json.dumps({"turns": 3, "entries": [
            {"n": 3, "t": text, "c": False, "ts": 1, "done": False, "done_ts": 0}]}, ensure_ascii=False), encoding="utf-8")

    def private_neighbor(self, name="secret-proj"):
        """隣に、非公開のリポジトリの clone を作る。偽の gh が、その名前にだけ非公開と答える。"""
        hub = lib.make_hub(self.root, name)
        lib.make_clone(self.root, hub, name)
        table = self.root / "gh-table.txt"
        table.write_text(f"{name} true\n", encoding="utf-8")
        return dict(self.env, HT_FAKE_GH=str(table))

    def test_public_repo_drops_items_that_hit_and_keeps_the_rest(self):
        token = "ghp_" + "A1b2C3d4E5f6" * 3  # 検査に当たる形を、その場で組み立てる
        self.checkpoint(self.a, task=f"鍵 {token} を使う作業", next="入力の検査を直す")
        self.directives("A", "検査を通してから出して")
        code, out, err = self.ho(self.a, "A", "write")
        self.assertEqual(code, 0, err)
        text = lib.hub_text(self.hub, f"handoff/{store.name_of('A')}.md")
        self.assertNotIn(token, text)
        self.assertIn(f"- 何をしているか: {handoff.WITHHELD}", text)
        self.assertIn("- 次の一手: 入力の検査を直す", text)  # 当たらなかった項目は載せる
        self.assertIn("  - 3 検査を通してから出して", text)
        self.assertIn("🟡 検査に当たった項目は載せていません: 何をしているか", out)

    def test_public_repo_never_publishes_text_naming_a_private_neighbor(self):
        # 新しいコンテナには、非公開の名前の一覧のファイルが無い。隣の clone のうち非公開の物の名前を、機械で一覧にして検査する。
        # 公開のブランチに出た文は取り消せないので、名前に当たった項目は、伏せ字にせず、項目ごと外す
        env = self.private_neighbor()
        self.checkpoint(self.a, task="secret-proj の設定を写す", next="入力の検査を直す", where="ブランチ main")
        self.directives("A", "secret-proj と同じ形にして")
        code, out, err = self.ho(self.a, "A", "write", "--note-file", "-", env=env, stdin="Secret-Proj の鍵の置き場は変えないこと。")
        self.assertEqual(code, 0, err)
        text = lib.hub_text(self.hub, f"handoff/{store.name_of('A')}.md")
        self.assertNotIn("secret-proj", text.lower())
        self.assertNotIn("設定を写す", text)  # 伏せ字で残さない
        self.assertIn("- 次の一手: 入力の検査を直す", text)  # 名前を含まない項目は載る
        self.assertIn("- 場所: ブランチ main", text)
        self.assertIn("- 未実装の指示: 1 件", text)
        self.assertNotIn("同じ形にして", text)
        self.assertIn("🟡 検査に当たった項目は載せていません: 何をしているか、注意点、未実装の指示の文", out)
        # 非公開と分かっているリポジトリでは、今までどおり載せる（読めるのは、そのリポジトリを読める人だけ）
        private = dict(env, HANDOFF_TALK_VISIBILITY="private")
        self.assertEqual(self.ho(self.a, "A2", "write", env=private)[0], 0)
        self.assertIn("- 何をしているか: secret-proj の設定を写す", lib.hub_text(self.hub, f"handoff/{store.name_of('A2')}.md"))

    def test_public_repo_without_a_names_list_publishes_machine_items_only(self):
        # 名前の一覧のファイルも無く、隣の clone の公開の範囲も読めないときは、名前を検査できない。自由に書いた文は 1 つも載せない
        env = dict(self.env, HT_FAKE_GH="fail")
        self.checkpoint(self.a, task="ログインの直し", next="入力の検査を直す")
        self.directives("A", "検査を通してから出して")
        code, out, err = self.ho(self.a, "A", "write", "--note-file", "-", env=env, stdin="古い検査の関数は消さないこと。")
        self.assertEqual(code, 0, err)
        text = lib.hub_text(self.hub, f"handoff/{store.name_of('A')}.md")
        for hidden in ("ログインの直し", "入力の検査を直す", "古い検査の関数", "検査を通してから出して", " init"):
            self.assertNotIn(hidden, text)
        for machine in ("state: 作業中", "left: 2", "- ブランチ: main", "- push していないコミット: 0", "- 未実装の指示: 1 件", "は載せていません"):
            self.assertIn(machine, text)
        self.assertRegex(text, r"- 先頭のコミット: [0-9a-f]{7,}\n")
        self.assertIn("🟡 自由に書いた文は載せていません", out)
        self.assertIn("隣の clone の公開の範囲を gh で読めない", out)
        # 名前の一覧のファイルがあれば、検査できるので載せる
        names = self.root / "names.txt"
        names.write_text("# 非公開の名前\nanother-private\n", encoding="utf-8")
        with_file = dict(env, CONTENT_AUDIT_NAMES=str(names), HANDOFF_TALK_STATE=str(self.root / "state2"))
        self.assertEqual(self.ho(self.a, "A", "write", env=with_file)[0], 0)
        self.assertIn("- 次の一手: 入力の検査を直す", lib.hub_text(self.hub, f"handoff/{store.name_of('A')}.md"))

    def test_stranded_counts_only_work_that_is_not_in_main(self):
        base = lib.g(self.a, "rev-parse", "HEAD")
        for branch, files in (("claude/FIX-left", ["l1.txt", "l2.txt"]), ("claude/squashed", ["s.txt"]), ("claude/SYNC-20260105", ["y.txt"]),
                              ("claude/split", ["p1.txt", "p2.txt"]), ("team/other", ["o.txt"])):
            lib.g(self.a, "checkout", "-q", "-b", branch, base)
            for f in files:
                commit(self.a, f, date=OLD, email="someone@example.invalid" if branch == "team/other" else None)  # ほかの人の作業
            lib.g(self.a, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        lib.g(self.a, "checkout", "-q", "main")
        commit(self.a, "s.txt", date=OLD, message="squash: s")  # squashed の中身を、別のコミットで main に入れる
        commit(self.a, "s.txt", text="あとで変えた\n", date=OLD, message="s を変える")  # そのあとに main が同じ所を変えた（マージの木では見分けられない）
        commit(self.a, "p1.txt", date=OLD, message="p1 だけ")  # split の中身を、2 つのコミットに分けて main に入れる（同じ差分のコミットは無い）
        commit(self.a, "p2.txt", date=OLD, message="p2 だけ")
        lib.g(self.a, "push", "-q", "origin", "HEAD:main")
        lib.g(self.a, "push", "-q", "origin", f"{base}:refs/heads/claude/merged")  # main に入っている
        lib.g(self.a, "fetch", "-q", "origin")
        with lib.environ(self.env):
            store.publish(self.a, {"talk/2026-12/x.md": store.render({"id": "x", "ts": 1}, "x")}, "m")  # 専用のブランチ
            res = handoff.stranded(self.a)
            self.assertTrue(res["ok"])
            self.assertEqual([(r["name"], r["ahead"]) for r in res["rows"]], [("claude/FIX-left", 2)])
            self.assertEqual(sorted(r["name"] for r in res["inside"]), ["claude/split", "claude/squashed"])
            line = handoff.stranded_line(res)
            self.assertIn("1 本、合計 2 コミット", line)
            self.assertIn("2026-01-05 10:00", line)
            self.assertEqual(handoff.stranded_line(res, stale_hours=24 * 365 * 100), "")  # 新しい物は、知らせない
            # 自分が最後にコミットした物は、claude/ で始まらなくても数える（ほかの人の物は数えない）
            lib.g(self.a, "config", "user.email", "t@example.invalid")
            lib.g(self.a, "checkout", "-q", "-b", "work/mine", base)
            commit(self.a, "m.txt", date=OLD)
            lib.g(self.a, "push", "-q", "origin", "HEAD:refs/heads/work/mine")
            lib.g(self.a, "checkout", "-q", "main")
            lib.g(self.a, "fetch", "-q", "origin")
            lib.g(self.a, "config", "user.email", "other@example.invalid")
            self.assertNotIn("work/mine", [r["name"] for r in handoff.stranded(self.a)["rows"]])
            lib.g(self.a, "config", "user.email", "t@example.invalid")
            self.assertIn("work/mine", [r["name"] for r in handoff.stranded(self.a)["rows"]])

        code, out, _ = self.ho(self.a, "A", "stranded")
        self.assertEqual(code, 1)
        self.assertIn("claude/FIX-left  2  2026-01-05 10:00", out)
        self.assertIn("捨てない・黙って上書きしない", out)
        self.assertNotIn("claude/SYNC-20260105", out)
        self.assertNotIn(lib.BRANCH, out)
        self.assertNotIn("team/other", out)

        # 手元に中身の無い clone（main だけを取った物）では、数えられなかったと出し、--fetch で数える
        single = self.root / "single"
        # file:// で取ると、main に要る物だけが手元に来る（パスで clone すると、全部の中身が手元に入る）
        subprocess.run(["git", "clone", "-q", "--single-branch", "--branch", "main", f"file://{self.hub}", str(single)], check=True, capture_output=True)
        before = lib.snapshot(single)
        code, out, _ = self.ho(single, "S", "stranded")
        self.assertEqual(code, 0)
        self.assertIn("手元に中身が無く、数えられなかった物: ", out)
        code, out, _ = self.ho(single, "S", "stranded", "--fetch")
        self.assertEqual(code, 1)
        self.assertIn("claude/FIX-left  2", out)
        self.assertEqual(lib.snapshot(single), before)

    def left_branch(self, name="claude/FIX-left", files=("l1.txt",), text=None):
        base = lib.g(self.a, "rev-parse", "origin/main")
        lib.g(self.a, "checkout", "-q", "-B", name.replace("/", "-"), base)
        for f in files:
            commit(self.a, f, text=text or "x\n", date=OLD)
        lib.g(self.a, "push", "-q", "origin", f"HEAD:refs/heads/{name}")
        lib.g(self.a, "checkout", "-q", "main")
        lib.g(self.a, "fetch", "-q", "origin")

    def test_ack_removes_a_branch_from_the_count_until_its_tip_moves(self):
        self.left_branch()
        self.assertEqual(self.ho(self.a, "A", "stranded")[0], 1)
        code, _, err = self.ho(self.a, "A", "stranded", "--ack", "claude/FIX-left")
        self.assertEqual(code, 2)  # 根拠の無いマークは断る
        self.assertIn("根拠が無い", err)
        self.assertEqual(self.ho(self.a, "A", "stranded", "--ack", "claude/FIX-left", "--why", "ok")[0], 2)
        self.assertEqual(self.ho(self.a, "A", "stranded", "--ack", "claude/none", "--why", "中身は squash の PR で main に入っている")[0], 2)
        self.assertEqual([f for f in lib.hub_files(self.hub) if f.startswith("ack/")], [])
        before = lib.snapshot(self.a)
        code, out, err = self.ho(self.a, "A", "stranded", "--ack", "claude/FIX-left", "--why", "足した行は、今の main の木に全部ある。squash の PR で入った")
        self.assertEqual(code, 0, err)
        self.assertEqual(lib.snapshot(self.a), before)
        ack = [f for f in lib.hub_files(self.hub) if f.startswith("ack/")]
        self.assertEqual(len(ack), 1)
        text = lib.hub_text(self.hub, ack[0])
        for want in ("branch: claude/FIX-left", f"by: {store.name_of('A')}", "sha: " + lib.g(self.a, "rev-parse", "origin/claude/FIX-left"),
                     "at: ", "足した行は、今の main の木に全部ある"):
            self.assertIn(want, text)
        # マークは専用のブランチにあるので、ほかの clone の数からも外れる
        lib.g(self.b, "fetch", "-q", "origin")
        code, out, _ = self.ho(self.b, "B", "stranded")
        self.assertEqual(code, 0)
        self.assertIn("マークで数から外した物", out)
        self.assertNotIn("claude/FIX-left  1", out)
        with lib.environ(self.env):
            self.assertEqual(handoff.stranded_line(handoff.stranded(self.b)), "")
        # 先頭が進んだら、新しいコミットがあるので、また数える
        lib.g(self.a, "checkout", "-q", "claude-FIX-left")
        commit(self.a, "l2.txt", date=OLD)
        lib.g(self.a, "push", "-q", "origin", "HEAD:refs/heads/claude/FIX-left")
        lib.g(self.a, "checkout", "-q", "main")
        lib.g(self.b, "fetch", "-q", "origin")
        code, out, _ = self.ho(self.b, "B", "stranded")
        self.assertEqual(code, 1)
        self.assertIn("claude/FIX-left  2", out)

    def test_check_reports_how_many_added_lines_are_in_main_now(self):
        long = [f"これは、ブランチが足した {i} 行目の、三十文字より長い行です。" for i in range(1, 5)]
        plus = "++ プラスで始まる、三十文字より長い行です。差分の中では、ファイルの名前の行と同じ形で始まります。"
        self.left_branch(files=("doc.txt",), text="\n".join(long + [plus, "短い行"]) + "\n")
        # main には、別のコミットで 3 行とプラスの行が入り、そのあとに同じファイルが変わった（コミットの差分では見分けられない形）
        commit(self.a, "doc.txt", text="\n".join(long[:3] + [plus]) + "\n", date=OLD, message="squash のあとで main が進んだ")
        commit(self.a, "doc.txt", text="あとから足した、三十文字より長い、別の行をここに置きます。\n" + "\n".join(long[:3] + [plus]) + "\n", date=OLD, message="さらに変えた")
        lib.g(self.a, "push", "-q", "origin", "HEAD:main")
        lib.g(self.a, "fetch", "-q", "origin")
        code, out, err = self.ho(self.a, "A", "stranded", "--check", "claude/FIX-left")
        self.assertEqual(code, 0, err)
        self.assertIn("コミット 1 個が足した行（30 文字以上）5 行のうち、今の main の木にそのままある行は 4 行（80%）", out)
        self.assertIn("doc.txt  5 / 4", out)
        self.assertEqual([f for f in lib.hub_files(self.hub) if f.startswith("ack/")], [])  # 割合を出すだけで、マークは付けない
        self.assertEqual(self.ho(self.a, "A", "stranded", "--check", "claude/none")[0], 3)

    def test_handoff_written_by_another_tool_with_git_only_reads_the_same(self):
        with lib.environ(self.env):
            store.publish(self.a, {"talk/2026-12/x.md": store.render({"id": "x", "ts": 1}, "x")}, "m")
        # ブランチの README の手順のとおりに、git だけで書く（このスクリプトを使わない。ts と left と role は書かない）
        wt = self.root / "wt"
        lib.g(self.b, "fetch", "-q", "origin", lib.BRANCH)
        lib.g(self.b, "worktree", "add", "-q", "--detach", str(wt), "FETCH_HEAD")
        (wt / "handoff").mkdir()
        (wt / "handoff" / "codex-a1b2c3.md").write_text(
            "---\nname: codex-a1b2c3\nstate: 引き継ぎ待ち\nat: 2026-12-12 12:15（日本時間）\n---\n\n## 作業\n- 何をしているか: 画面の直し\n- 次の一手: ボタンの色を直す\n",
            encoding="utf-8")
        lib.g(wt, "add", "handoff")
        lib.g(wt, "commit", "-q", "-m", "handoff: codex-a1b2c3")
        lib.g(wt, "push", "-q", "origin", f"HEAD:{lib.BRANCH}")
        lib.g(self.b, "worktree", "remove", "--force", str(wt))

        code, out, _ = self.ho(self.a, "A", "list", "--all")
        self.assertIn("codex-a1b2c3", out)
        self.assertIn("ボタンの色を直す", out)
        with lib.environ(self.env):
            store.fetch(self.a)
            rows = store.handoffs(self.a)
            self.assertEqual(rows[0]["ts"], 1797045300.0)  # ts が無ければ、at（日本時間）から読む
        code, out, err = self.ho(self.a, "A", "take", "codex-a1b2c3")
        self.assertEqual(code, 0, err)
        self.assertIn("- 次の一手: ボタンの色を直す", (self.a / ".claude" / "checkpoint.md").read_text(encoding="utf-8"))
        self.assertIn("state: 受け取り済み", lib.hub_text(self.hub, "handoff/codex-a1b2c3.md"))

    def test_waiting_lists_released_and_stalled_work_only(self):
        # セッションの始めに「受け取っていない引き継ぎ」として出す物。動いているセッションの作業と、残りの無い終わった作業は出さない
        now = time.time()
        hour = 3600

        def h(name, state, age_hours, **extra):
            return dict({"name": name, "state": state, "ts": now - age_hours * hour, "body": ""}, **extra)
        rows = [h("released", "引き継ぎ待ち", 1, left="0"), h("live", "作業中", 1, left="2"), h("stalled", "作業中", 8, left="2"),
                h("finished", "作業中", 8, left="0"), h("byhand", "作業中", 8), h("old", "作業中", 24 * 30, left="2"),
                h("taken", "受け取り済み", 8, left="2"), h("me", "引き継ぎ待ち", 1, left="1")]
        with lib.environ(self.env):
            got = [x["name"] for x in handoff.waiting(self.a, {"name": "me", "role": "session"}, rows)]
        self.assertEqual(got, ["released", "stalled", "byhand"])

    def test_name_can_be_given_without_claude_code(self):
        env = dict(self.env, HANDOFF_TALK_FROM="codex-run1")
        code, out, err = self.ho(self.a, "", "write", env=env)
        self.assertEqual(code, 0, err)
        self.assertIn("handoff/codex-run1.md", lib.hub_files(self.hub))
        lib.g(self.a, "checkout", "-q", "-b", "codex/fix-login")
        code, out, _ = lib.run("talk.py", self.a, "", "whoami", env=self.env)
        self.assertRegex(out, r"名乗り codex-[0-9a-f]{6}、")  # 名乗りを渡さなければ、ツールの名前（ブランチの頭）と作業のブランチから作る
        code, _, err = self.ho(self.a, "", "--from", "悪い 名乗り", "list", env=self.env)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
