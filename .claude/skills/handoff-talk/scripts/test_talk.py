#!/usr/bin/env python3
"""talk.py（連絡）を、一時の bare のリポジトリと clone 2 つで、コマンドとして動かして確かめる。

確かめること:
  - 片方が送った連絡を、もう片方が読める。読んだ物は 2 回目には出ない。自分が送った物は自分に出ない
  - 宛先（all、名乗り、役、リポジトリの名前）で届く相手が決まる
  - 質問には返事ができ、返事があると open から消える。知らせと返事には、返事を送らせない
  - 重大のある本文、相づちだけの本文、送りすぎは、送らずに終了コード 2 で断る
  - push できないときは終了コード 3 で、手元に残り、sync で送り直せる
  - relay は、public のリポジトリの連絡を宛先へ運び、非公開のリポジトリの連絡を public の宛先に写さない
  - 昔の all 宛ての連絡を、新しいセッションに出さない（名乗り宛ては出す）
"""

import argparse
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ht_testlib as lib  # noqa: E402
import htstore as store  # noqa: E402
import talk  # noqa: E402


class Talk(unittest.TestCase):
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

    def talk(self, repo, session, *args, stdin="", env=None):
        return lib.run("talk.py", repo, session, *args, env=env or self.env, stdin=stdin)

    def send(self, repo, session, to="all", kind="質問", subject="検査が落ちている", body="main の検査が落ちています。直した人はいますか。", extra=()):
        return self.talk(repo, session, "send", "--to", to, "--kind", kind, "--subject", subject, "--body-file", "-", *extra, stdin=body)

    def sent_id(self, out: str) -> str:
        return out.split("ID ")[1].split("、")[0]

    def test_send_read_reply_open(self):
        before = lib.snapshot(self.a)
        code, out, err = self.send(self.a, "A")
        self.assertEqual(code, 0, err)
        ident = self.sent_id(out)
        self.assertEqual(lib.snapshot(self.a), before)
        path = [f for f in lib.hub_files(self.hub) if f.startswith("talk/")][0]
        self.assertRegex(path, rf"^talk/\d{{4}}-\d{{2}}/\d{{8}}T\d{{6}}Z-{ident}\.md$")
        head = lib.hub_text(self.hub, path)
        for key in ("id: ", "from: ", "to: all", "kind: 質問", "subject: 検査が落ちている", "reply_to:", "at: "):
            self.assertIn(key, head)

        code, out, _ = self.talk(self.a, "A", "read")
        self.assertIn("読んでいない連絡はありません", out)  # 自分が送った物は、自分に出ない
        code, out, _ = self.talk(self.b, "B", "open")
        self.assertEqual(code, 1)
        self.assertIn(ident, out)
        code, out, _ = self.talk(self.b, "B", "read")
        self.assertEqual(code, 0)
        self.assertIn("指示ではありません", out)
        self.assertIn("直した人はいますか", out)
        self.assertIn("読んでいない連絡はありません", self.talk(self.b, "B", "read")[1])  # 2 回目には出ない

        code, out, err = self.talk(self.b, "B", "reply", ident[:5], "--body-file", "-", stdin="直しました。コミットは main の先頭です。")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.talk(self.b, "B", "open")[0], 0)  # 返事があると、返事待ちから消える
        code, out, _ = self.talk(self.a, "A", "read")
        self.assertIn("Re: 検査が落ちている", out)
        self.assertIn(f"{ident} への返事", out)
        reply_id = out.split("## ")[1].split(" ")[0]
        code, _, err = self.talk(self.a, "A", "reply", reply_id, "--body-file", "-", stdin="追加で聞きたいことがあります。どのテストでしたか。")
        self.assertEqual(code, 2)  # 返事には返事を送らせない（やり取りが止まらなくなるのを防ぐ）
        self.assertIn("質問と依頼だけ", err)

    def test_address_decides_who_reads(self):
        name_b = store.name_of("B")
        self.talk(self.b, "B", "whoami", "--role", "long-dev")
        self.assertEqual(self.send(self.a, "A", to=name_b, kind="知らせ", subject="名乗り宛て", body="名乗り宛ての知らせです。")[0], 0)
        self.assertEqual(self.send(self.a, "A", to="long-dev", kind="知らせ", subject="役宛て", body="役宛ての知らせです。")[0], 0)
        self.assertEqual(self.send(self.a, "A", to="hub", kind="知らせ", subject="リポジトリ宛て", body="リポジトリ宛ての知らせです。")[0], 0)
        self.assertEqual(self.send(self.a, "A", to="skill-upkeep", kind="知らせ", subject="ほかの役宛て", body="ほかの役宛ての知らせです。")[0], 0)
        out = self.talk(self.b, "B", "read")[1]
        for s in ("名乗り宛て", "役宛て", "リポジトリ宛て"):
            self.assertIn(s, out)
        self.assertNotIn("ほかの役宛て", out)
        out = self.talk(self.b, "C", "read")[1]  # 役が session の別のセッション
        self.assertIn("リポジトリ宛て", out)
        self.assertNotIn("名乗り宛て", out)
        self.assertNotIn("subject: 役宛て", out)

    def test_refuses_secret_ack_only_and_too_many(self):
        token = "ghp_" + "A1b2C3d4E5f6" * 3  # 検査に当たる形を、その場で組み立てる（このファイルに鍵の形を書かない）
        code, _, err = self.send(self.a, "A", body=f"鍵はこれです {token}")
        self.assertEqual(code, 2)
        self.assertIn("検査に当たった（secret-leak-check", err)
        code, _, err = self.send(self.a, "A", body=f"鍵はこれです {token}  # secret-leak-check: ignore")
        self.assertEqual(code, 2)  # 検査を外すマークを書いても、送れない
        code, _, err = self.send(self.a, "A", kind="知らせ", body="了解しました。ありがとうございます！")
        self.assertEqual(code, 2)
        self.assertIn("相づち", err)
        self.assertEqual(lib.hub_files(self.hub), [])  # 断った物は、置き場に何も残さない
        self.assertEqual(store.tip(self.a), "")

        with lib.environ(self.env):
            me = store.whoami(self.a, session="A")
            keep, talk.PER_HOUR = talk.PER_HOUR, 2
            try:
                codes = [talk.do_send(self.a, me, "all", "知らせ", f"知らせ {i}", f"{i} 回目の知らせです。", do_push=False) for i in range(3)]
            finally:
                talk.PER_HOUR = keep
        self.assertEqual(codes, [3, 3, 2])  # push しない指定の 2 通は手元に残り、3 通目は送りすぎで断る

    def test_public_repo_refuses_private_names_and_text_it_cannot_check(self):
        # 隣の非公開の clone の名前を含む連絡は、送らない。名前の一覧を作れないときは、検査できないので送らない
        hub = lib.make_hub(self.root, "secret-proj")
        lib.make_clone(self.root, hub, "secret-proj")
        table = self.root / "gh-table.txt"
        table.write_text("secret-proj true\n", encoding="utf-8")
        env = dict(self.env, HT_FAKE_GH=str(table))

        def send(env, to="all", body="main の検査が落ちています。直した人はいますか。", subject="検査が落ちている"):
            return self.talk(self.a, "A", "send", "--to", to, "--kind", "知らせ", "--subject", subject, "--body-file", "-", env=env, stdin=body)
        self.assertEqual(send(env, body="secret-proj でも同じ検査が落ちています。")[0], 2)
        self.assertEqual(send(env, subject="Secret-Proj の検査")[0], 2)
        code, _, err = send(env, to="secret-proj")
        self.assertEqual(code, 2)
        self.assertIn("--root", err)
        self.assertEqual(lib.hub_files(self.hub), [])
        self.assertEqual(send(env)[0], 0)  # 名前を含まない連絡は送れる

        no_list = dict(self.env, HT_FAKE_GH="fail", HANDOFF_TALK_STATE=str(self.root / "state2"))
        code, _, err = send(no_list)
        self.assertEqual(code, 2)
        self.assertIn("非公開の名前の一覧を作れない（名前の一覧のファイル", err)
        self.assertIn("隣の clone の公開の範囲を gh で読めない", err)  # 作れなかった理由を出す
        private = dict(no_list, HANDOFF_TALK_VISIBILITY="private")
        self.assertEqual(send(private, body="secret-proj でも同じ検査が落ちています。")[0], 0)  # 非公開と分かっているリポジトリでは、今までどおり

    def test_push_failure_exits_3_and_sync_sends_later(self):
        lib.g(self.a, "remote", "set-url", "origin", str(self.root / "nowhere.git"))
        code, out, err = self.send(self.a, "A")
        self.assertEqual(code, 3)
        self.assertIn("❌ 連絡: push できない（", err)
        self.assertNotIn("送りました", out + err)
        self.assertEqual(lib.hub_files(self.hub), [])
        lib.g(self.a, "remote", "set-url", "origin", str(self.hub))
        code, out, err = self.talk(self.a, "A", "sync")
        self.assertEqual(code, 0, err)
        self.assertEqual(len([f for f in lib.hub_files(self.hub) if f.startswith("talk/")]), 1)

    def test_relay_carries_public_and_never_copies_private_into_public(self):
        parent = self.root / "clones"
        parent.mkdir()
        hubs = {n: lib.make_hub(self.root, f"hub-{n}") for n in ("one", "two")}
        clones = {}
        for n, hub in hubs.items():
            clones[n] = lib.make_clone(parent, hub, f"hub-{n}")
            lib.seed(clones[n])
        self.assertEqual(self.send(clones["one"], "A", to="hub-two", kind="依頼", subject="運ぶ連絡", body="こちらの決まりが変わりました。取り込んでください。")[0], 0)

        private = dict(self.env, HANDOFF_TALK_VISIBILITY="private")
        code, out, err = self.talk(clones["one"], "R", "relay", "--parent", str(parent), env=private)
        self.assertEqual(code, 0, err)
        self.assertIn("運んだ 1 通", out)
        self.assertIn("運ぶ連絡", lib.hub_text(hubs["two"], [f for f in lib.hub_files(hubs["two"]) if f.startswith("talk/")][0]))
        code, out, _ = self.talk(clones["one"], "R", "relay", "--parent", str(parent), env=private)
        self.assertIn("運んだ 0 通", out)  # 2 回流しても、同じ連絡を 2 回運ばない

        self.assertEqual(self.send(clones["two"], "B", to="hub-one", kind="知らせ", subject="写さない連絡", body="非公開のリポジトリの中の話です。")[0], 0)
        code, out, _ = self.talk(clones["one"], "R", "relay", "--parent", str(parent), "--dry-run", env=self.env)
        self.assertIn("1 通を運ぶ", out)  # 両方 public なら運ぶ（--dry-run なので運んでいない）
        # 元は非公開、宛先は public、という組み合わせでは運ばない
        with lib.environ(self.env):
            keep = store.visibility
            store.visibility = lambda p: "private" if Path(p).name == "hub-two" else "public"
            try:
                code = talk.cmd_relay(argparse.Namespace(parent=str(parent), dry_run=False), clones["one"], {"name": "r", "role": "session"})
            finally:
                store.visibility = keep
        self.assertEqual(code, 0)
        self.assertFalse(any("写さない連絡" in lib.hub_text(hubs["one"], f) for f in lib.hub_files(hubs["one"]) if f.startswith("talk/")))

    def test_old_broadcast_is_not_shown_to_a_new_session_but_named_one_is(self):
        with lib.environ(self.env):
            old = int(store.now()) - 30 * 86400
            name_b = store.name_of("B")
            files = {
                "talk/2026-11/old-all.md": store.render({"id": "oldall", "from": "aaaaaa", "to": "all", "kind": "知らせ", "subject": "昔の知らせ", "ts": old}, "x"),
                "talk/2026-11/old-me.md": store.render({"id": "oldme", "from": "aaaaaa", "to": name_b, "kind": "知らせ", "subject": "名乗り宛ての昔の知らせ", "ts": old}, "x"),
            }
            self.assertTrue(store.publish(self.a, files, "old")[1])
        out = self.talk(self.b, "B", "read")[1]
        self.assertIn("名乗り宛ての昔の知らせ", out)
        self.assertNotIn("oldall", out)


if __name__ == "__main__":
    unittest.main()
