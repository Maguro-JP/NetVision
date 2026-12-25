#!/usr/bin/env python3
"""htstore.py（専用のブランチの読み書き）を、一時の bare のリポジトリと clone で確かめる。

確かめること:
  - 片方の clone が置いた物を、もう片方が読める。最初のコミットに README.md と vercel.json が入る
  - 作業の木・HEAD・index・ブランチの一覧が変わらない（ユーザーの作業中のブランチを壊さない）
  - 同時に push しても、両方が残る（先を越された側が、取り直して積み直す）
  - 履歴のつながらない 2 つの最初のコミットでも、両方が残る（オフラインで別々に書き始めた場合）
  - push できないときは、できなかったと返し、手元に残る。リモートが戻れば、あとで送れる
  - リポジトリの pre-push が push を止めたら、止めたのが pre-push だと 1 行で言う。リモートの拒否と通信の失敗を、pre-push のせいにしない
  - 浅い clone でも読み書きできる
  - ヘッダに改行を入れて別の項目を足す形が作れない。名乗りにセッションの ID が出ない
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ht_testlib as lib  # noqa: E402
import htstore as store  # noqa: E402


def msg(ident: str, ts: int = 1) -> str:
    return store.render({"id": ident, "ts": ts}, "本文")


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = dict(os.environ)
        env = lib.env_for(self.root)
        os.environ.clear()
        os.environ.update(env)
        self.hub = lib.make_hub(self.root)
        self.a = lib.make_clone(self.root, self.hub, "a")
        lib.seed(self.a)
        self.b = lib.make_clone(self.root, self.hub, "b")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.tmp.cleanup()

    def test_other_clone_reads_and_worktree_head_index_are_untouched(self):
        before = lib.snapshot(self.a)
        _, ok, why = store.publish(self.a, {"talk/2026-12/x-1.md": msg("1")}, "talk: 1")
        self.assertTrue(ok, why)
        self.assertEqual(lib.snapshot(self.a), before)
        self.assertEqual(sorted(lib.hub_files(self.hub)), ["README.md", "talk/2026-12/x-1.md", "vercel.json"])
        self.assertIn('"deploymentEnabled": false', lib.hub_text(self.hub, "vercel.json"))
        # 専用のブランチは、main と履歴がつながっていない
        self.assertEqual(subprocess.run(["git", "-C", str(self.hub), "merge-base", "main", lib.BRANCH], capture_output=True).returncode, 1)
        before_b = lib.snapshot(self.b)
        self.assertEqual(store.fetch(self.b), ("ok", ""))
        self.assertEqual([m["id"] for m in store.messages(self.b)], ["1"])
        self.assertEqual(store.messages(self.b)[0]["body"], "本文")
        self.assertEqual(lib.snapshot(self.b), before_b)

    def test_both_survive_when_two_clones_push_from_the_same_base(self):
        store.publish(self.a, {"talk/2026-12/base.md": msg("base")}, "base")
        store.fetch(self.b)
        store.publish(self.a, {"talk/2026-12/from-a.md": msg("a", 2)}, "a", do_push=False)
        store.publish(self.b, {"talk/2026-12/from-b.md": msg("b", 3)}, "b", do_push=False)
        with store.lock(self.a):
            self.assertEqual(store.push(self.a), (True, ""))
        with store.lock(self.b):
            self.assertEqual(store.push(self.b), (True, ""))  # 先を越されて拒まれ、取り直して積み直す
        files = lib.hub_files(self.hub)
        self.assertIn("talk/2026-12/from-a.md", files)
        self.assertIn("talk/2026-12/from-b.md", files)
        self.assertEqual(store.unpushed(self.b), 0)

    def test_both_survive_when_two_processes_send_at_the_same_time(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import htstore as s\n"
                "for i in range(3):\n"
                "    _, ok, why = s.publish(sys.argv[2], {f'talk/2026-12/{sys.argv[3]}-{i}.md': s.render({'id': f'{sys.argv[3]}{i}', 'ts': i}, 'x')}, 'm')\n"
                "    assert ok, why\n")
        procs = [subprocess.Popen([sys.executable, "-c", code, str(HERE), str(repo), tag], stderr=subprocess.PIPE)
                 for repo, tag in ((self.a, "a"), (self.b, "b"))]
        for p in procs:
            _, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err.decode())
        talk = [f for f in lib.hub_files(self.hub) if f.startswith("talk/")]
        self.assertEqual(len(talk), 6, talk)

    def test_two_root_commits_without_common_history_are_restacked(self):
        store.publish(self.a, {"talk/2026-12/a.md": msg("a")}, "a", do_push=False)
        lib.g(self.b, "remote", "set-url", "origin", str(self.root / "nowhere.git"))
        store.publish(self.b, {"talk/2026-12/b.md": msg("b", 2)}, "b", do_push=False)
        lib.g(self.b, "remote", "set-url", "origin", str(self.hub))
        with store.lock(self.a):
            self.assertTrue(store.push(self.a)[0])
        with store.lock(self.b):
            self.assertEqual(store.push(self.b), (True, ""))
        self.assertEqual(sorted(lib.hub_files(self.hub)), ["README.md", "talk/2026-12/a.md", "talk/2026-12/b.md", "vercel.json"])

    def test_push_failure_is_reported_and_kept_locally_then_sent_later(self):
        lib.g(self.a, "remote", "set-url", "origin", str(self.root / "nowhere.git"))
        _, ok, why = store.publish(self.a, {"talk/2026-12/kept.md": msg("kept")}, "m")
        self.assertFalse(ok)
        self.assertTrue(why)
        self.assertEqual([m["id"] for m in store.messages(self.a)], ["kept"])  # 手元では読める
        self.assertEqual(store.unpushed(self.a), 1)
        self.assertEqual(lib.hub_files(self.hub), [])
        lib.g(self.a, "remote", "set-url", "origin", str(self.hub))
        with store.lock(self.a):
            self.assertEqual(store.push(self.a), (True, ""))
        self.assertIn("talk/2026-12/kept.md", lib.hub_files(self.hub))

    def hook(self, where, name: str, body: str) -> None:
        path = Path(where) / "hooks" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def test_push_stopped_by_pre_push_says_so_in_one_line(self):
        count = self.root / "count"
        cases = {
            "echo 'このブランチには push しない' >&2; echo two; exit 1": "リポジトリの pre-push が止めた: このブランチには push しない",
            "echo 標準出力だけ; exit 1": "リポジトリの pre-push が止めた: 標準出力だけ",
            "exit 3": "リポジトリの pre-push が止めた（フックの出力は無い）",
            # リモートの拒否に似た文を出すフックでも、先を越されたと読み違えてやり直さない
            "echo ' ! [rejected] main (fetch first)' >&2; echo 'error: x' >&2; exit 1": "リポジトリの pre-push が止めた: ! [rejected] main (fetch first)",
        }
        for i, (body, want) in enumerate(cases.items()):
            with self.subTest(body=body):
                count.write_text("", encoding="utf-8")
                self.hook(self.a / ".git", "pre-push", f"echo x >> '{count}'\n{body}\n")
                _, ok, why = store.publish(self.a, {f"talk/2026-12/h{i}.md": msg(f"h{i}", i)}, "m")
                self.assertEqual((ok, why), (False, want))
                self.assertEqual(count.read_text(encoding="utf-8"), "x\n")
        self.assertEqual(lib.hub_files(self.hub), [])
        self.assertEqual(store.unpushed(self.a), len(cases))  # 手元には残っている

    def test_other_results_are_not_blamed_on_a_passing_pre_push(self):
        self.hook(self.a / ".git", "pre-push", "echo 'フックの知らせ' >&2\nexit 0\n")
        _, ok, why = store.publish(self.a, {"talk/2026-12/1.md": msg("1")}, "m")
        self.assertEqual((ok, why), (True, ""))
        # 先を越されたときは、今まで通り、取り直して積み直す
        store.fetch(self.b)
        store.publish(self.b, {"talk/2026-12/2.md": msg("2", 2)}, "m")
        _, ok, why = store.publish(self.a, {"talk/2026-12/3.md": msg("3", 3)}, "m")
        self.assertEqual((ok, why), (True, ""))
        # リモートの側のフックが断った
        self.hook(self.hub, "pre-receive", "echo no >&2\nexit 1\n")
        _, ok, why = store.publish(self.a, {"talk/2026-12/4.md": msg("4", 4)}, "m")
        self.assertFalse(ok)
        self.assertNotIn("pre-push", why)
        # つながらない（pre-push が止める物でも、動く前に失敗している）
        self.hook(self.a / ".git", "pre-push", "exit 1\n")
        lib.g(self.a, "remote", "set-url", "origin", str(self.root / "nowhere.git"))
        with store.lock(self.a):
            ok, why = store.push(self.a)
        self.assertFalse(ok)
        self.assertNotIn("pre-push", why)
        self.assertIn("nowhere.git", why)

    def test_shallow_clone_can_read_and_write(self):
        store.publish(self.a, {"talk/2026-12/a.md": msg("a")}, "a")
        c = lib.make_clone(self.root, self.hub, "c", depth=1)
        self.assertEqual(lib.g(c, "rev-parse", "--is-shallow-repository"), "true")
        before = lib.snapshot(c)
        _, ok, why = store.publish(c, {"talk/2026-12/c.md": msg("c", 2)}, "c")
        self.assertTrue(ok, why)
        self.assertEqual([m["id"] for m in store.messages(c)], ["a", "c"])
        self.assertEqual(lib.snapshot(c), before)

    def test_branch_readme_follows_newer_rules_and_is_never_downgraded(self):
        # ブランチの README は、ほかの AI のツールが読む決まり。古い版のスキルが置いた README は、次の書き込みで新しくする。
        # 新しい版のスキルが置いた README を、古い版のスキルが戻さない（2 つの版が、README を書き換え合わない）
        store.publish(self.a, {"README.md": "# 古い決まり\n\n形の版: 0\n", "talk/2026-12/a.md": msg("a")}, "a")
        self.assertEqual(lib.hub_text(self.hub, "README.md"), "# 古い決まり\n\n形の版: 0")
        store.publish(self.a, {"talk/2026-12/b.md": msg("b", 2)}, "b")
        self.assertEqual(lib.hub_text(self.hub, "README.md"), store.protocol_text().strip())
        self.assertIn("git だけで書く", lib.hub_text(self.hub, "README.md"))
        newer = "# 先の版の決まり\n\n形の版: 99\n"
        store.publish(self.a, {"README.md": newer}, "newer")
        store.publish(self.a, {"talk/2026-12/c.md": msg("c", 3)}, "c")
        self.assertEqual(lib.hub_text(self.hub, "README.md"), newer.strip())

    def test_header_value_cannot_add_another_field(self):
        text = store.render({"id": "1", "subject": "タイトル\nto: all\n---\n本文のふり"}, "本文")
        meta, body = store.parse(text)
        self.assertEqual(meta["subject"], "タイトル to: all --- 本文のふり")
        self.assertNotIn("to", meta)
        self.assertEqual(body, "本文")
        self.assertEqual(store.parse("---\nid: 1\n閉じていない")[0], {})

    def test_name_hides_the_session_id_and_is_stable(self):
        sid = "session-id-that-must-not-appear"
        me = store.remember(sid, str(self.a))
        self.assertRegex(me["name"], r"^[0-9a-f]{6}$")
        self.assertEqual(store.whoami(self.a, session=sid)["name"], me["name"])
        self.assertEqual(store.whoami(self.a)["name"], me["name"])  # session を渡さなくても、今の場所の控えから分かる
        saved = "".join(p.read_text(encoding="utf-8") for p in (self.root / "state").rglob("*.json"))
        self.assertNotIn(sid, saved)


if __name__ == "__main__":
    unittest.main()
