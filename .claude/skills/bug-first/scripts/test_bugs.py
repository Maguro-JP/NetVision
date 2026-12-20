#!/usr/bin/env python3
"""bugs.py（バグの帳簿の読み書き）を、一時ディレクトリの帳簿で確かめる。

帳簿が違うことを言うと、フックが「直していない致命的は無い」と通してしまう。足す・書き換える・数える、の 3 つを実際のファイルで見る。
Issue の欄は、Issue を作るツール（auto-dev の issues.py）とフックが「Issue に残っているか」を決める元なので、読み方（欄が先、知った所があと）を見る。
--add が Issue を作る所は、偽の gh が要るので、auto-dev の test_issues.py で見る。
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bugs  # noqa: E402


# --add は Issue も作る。このテストは origin の無い一時ディレクトリで動かすので、作る所までは行かない。
# 一時ディレクトリが、origin のあるリポジトリの中に置かれた場合に備えて、PATH の先頭に、必ず失敗する偽の gh を置く（本物の GitHub に作らない）
_BIN = tempfile.TemporaryDirectory()
(Path(_BIN.name) / "gh").write_text("#!/bin/sh\necho 'gh: テストでは使わない (HTTP 403)' >&2\nexit 1\n", encoding="utf-8")
(Path(_BIN.name) / "gh").chmod(0o755)


def run(root, *args):
    env = dict(os.environ, PATH=f"{_BIN.name}{os.pathsep}{os.environ.get('PATH', '')}")
    r = subprocess.run([sys.executable, str(HERE / "bugs.py"), "--root", str(root), *args], capture_output=True, text=True, timeout=60, env=env)
    return r.returncode, r.stdout + r.stderr


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def text(self):
        return (self.root / bugs.FILE).read_text(encoding="utf-8")


class Judge(unittest.TestCase):
    def test_fatal_words(self):
        for s in ("保存するとクラッシュする", "起動しない", "画面が固まって操作できない", "設定のファイルが破損する", "保存したデータが消えた",
                  "API の鍵がログに漏洩している", "Traceback (most recent call last) が出て終わる", "ウィンドウが真っ白のまま"):
            self.assertEqual(bugs.judge(s), "致命的", s)

    def test_light_words(self):
        for s in ("ボタンの文言が古い", "見出しの余白が広い", "説明に誤字がある"):
            self.assertEqual(bugs.judge(s), "軽い", s)

    def test_unsure_is_heavy(self):
        # 迷ったら重い側。語で決められない物を、軽いにしない
        for s in ("検索の結果が 1 件足りない", "並べ替えが効かない"):
            self.assertEqual(bugs.judge(s), "重い", s)

    def test_failed_test_is_not_a_crash(self):
        # テストや Actions が「落ちた」は、アプリが落ちたのとは違う
        self.assertEqual(bugs.judge("main のテストが落ちている"), "重い")
        self.assertEqual(bugs.judge("Actions が落ちた"), "重い")
        self.assertEqual(bugs.judge("アプリが落ちる"), "致命的")

    def test_fatal_wins_over_light(self):
        self.assertEqual(bugs.judge("文言を変えるとクラッシュする"), "致命的")


class AddAndSet(Base):
    def test_add_creates_ledger_from_template(self):
        b = bugs.add(self.root, "保存のあとに起動しない", repro="保存して閉じ、起動する", source="ユーザーの発言")
        self.assertEqual(b["id"], "B-001")
        self.assertEqual(b["重さ"], "致命的")
        self.assertIn("# バグの帳簿", self.text())
        got = bugs.load(self.root)
        self.assertEqual(len(got), 1)  # ひな形の見本の節（コメントの中）は数えない
        self.assertEqual(got[0]["再現の手順"], "保存して閉じ、起動する")
        self.assertEqual(got[0]["状態"], "未修正")
        self.assertRegex(got[0]["見つけた日"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")

    def test_ids_count_up(self):
        ids = [bugs.add(self.root, f"不具合 {i}")["id"] for i in range(3)]
        self.assertEqual(ids, ["B-001", "B-002", "B-003"])

    def test_id_skips_numbers_taken_on_other_branches(self):
        # 同時に作業するほかの AI や人が、別のブランチで取った番号を、もう一度取らない
        def g(*a):
            subprocess.run(["git", "-C", str(self.root), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *a], check=True, capture_output=True)
        g("init", "-q", "-b", "main")
        self.assertEqual(bugs.add(self.root, "main の不具合")["id"], "B-001")
        g("add", "-A"), g("commit", "-q", "-m", "1"), g("checkout", "-q", "-b", "other")
        self.assertEqual([bugs.add(self.root, f"ほかのブランチの不具合 {i}")["id"] for i in range(3)], ["B-002", "B-003", "B-004"])
        g("add", "-A"), g("commit", "-q", "-m", "2"), g("checkout", "-q", "main")
        self.assertEqual(bugs.add(self.root, "main に戻って足した不具合")["id"], "B-005")  # main の帳簿には B-001 しか無い

    def test_explicit_severity_is_kept(self):
        self.assertEqual(bugs.add(self.root, "ボタンの文言が古い", severity="重い")["重さ"], "重い")

    def test_newline_in_value_stays_in_one_field(self):
        bugs.add(self.root, "起動しない", repro="1 行目\n- 状態: 修正済み")
        got = bugs.load(self.root)[0]
        self.assertEqual(got["状態"], "未修正")
        self.assertIn("1 行目", got["再現の手順"])

    def test_sample_does_not_share_an_id_with_real_sections(self):
        # 見本は帳簿にそのまま写る。見本が B-001 だと、1 件目の本物と同じ番号が 2 つ並ぶ（B-016）
        bugs.add(self.root, "保存のあとに起動しない")
        self.assertEqual(self.text().count("## B-001"), 1)

    def test_set_changes_the_real_section_not_the_sample(self):
        # 前のひな形から作った帳簿には、コメントの中に「## B-001」の見本が残っている。書き換えるのは、コメントの外の節
        (self.root / bugs.FILE).parent.mkdir(parents=True)
        (self.root / bugs.FILE).write_text("# バグの帳簿\n\n<!-- 節の形\n\n## B-001 保存のあとに起動しない\n- 重さ: 致命的\n- 状態: 未修正\n-->\n", encoding="utf-8")
        bugs.add(self.root, "保存のあとに起動しない")
        b = bugs.set_fields(self.root, "B-001", {"状態": "修正済み", "直したコミット": "abc1234", "修正版": "v1.2.4"})
        self.assertEqual(b["状態"], "修正済み")
        self.assertEqual(b["修正版"], "v1.2.4")
        self.assertTrue(b["直した日"])
        sample = self.text().split("-->")[0]
        self.assertIn("- 状態: 未修正", sample)
        self.assertEqual(bugs.open_fatal(bugs.load(self.root)), [])

    def test_set_only_touches_that_section(self):
        bugs.add(self.root, "起動しない")
        bugs.add(self.root, "クラッシュする")
        bugs.set_fields(self.root, "B-002", {"状態": "修正中"})
        got = {b["id"]: b["状態"] for b in bugs.load(self.root)}
        self.assertEqual(got, {"B-001": "未修正", "B-002": "修正中"})

    def test_set_adds_missing_field(self):
        p = self.root / bugs.FILE
        p.parent.mkdir(parents=True)
        p.write_text("# バグの帳簿\n\n## B-001 起動しない\n- 重さ: 致命的\n- 状態: 未修正\n\n## B-002 文言\n- 重さ: 軽い\n- 状態: 未修正\n", encoding="utf-8")
        bugs.set_fields(self.root, "B-001", {"修正版": "v0.1.1"})
        got = bugs.load(self.root)
        self.assertEqual(got[0]["修正版"], "v0.1.1")
        self.assertEqual([b["id"] for b in got], ["B-001", "B-002"])

    def test_set_unknown_id(self):
        bugs.add(self.root, "起動しない")
        self.assertIsNone(bugs.set_fields(self.root, "B-009", {"状態": "修正中"}))
        self.assertIsNone(bugs.set_fields(self.root / "none", "B-001", {"状態": "修正中"}))


class IssueField(Base):
    def test_issue_of_reads_the_field_first_then_the_source(self):
        for b, want in (({"Issue": "#12", "知った所": "Issue #5"}, (12, "")), ({"Issue": "", "知った所": "Issue #102 の報告"}, (102, "")),
                        ({"Issue": "", "知った所": "Issue #103 の 2"}, (103, "2")),  # 入れ物の項目。Issue はあるが、項目だけは閉じられない
                        # 項目の番号は、英字で始まることがある。Issue そのものと読むと、直したときの Fixes #103 が入れ物ごと閉じる
                        ({"Issue": "", "知った所": "Issue #103 の B2"}, (103, "B2")), ({"Issue": "", "知った所": "Issue #103 の S-outside"}, (103, "S-outside")),
                        ({"Issue": "", "知った所": "ユーザーの発言"}, (0, "")), ({}, (0, ""))):
            self.assertEqual(bugs.issue_of(b), want, b)

    def test_add_writes_the_field_and_fills_it_when_the_bug_came_from_an_issue(self):
        bugs.add(self.root, "並びが逆", source="ユーザーの発言")
        bugs.add(self.root, "取り込みが止まる", source="Issue #105")
        bugs.add(self.root, "止めた直後にもう一度止める", source="Issue #103 の 2")
        self.assertEqual([b["Issue"] for b in bugs.load(self.root)], ["", "#105", ""])
        self.assertEqual(self.text().count("\n- Issue:"), 4)  # 3 節と、ひな形の見本の 1 つ。手で足す人にも、欄があると分かる

    def test_set_writes_the_issue_number_and_the_evidence(self):
        code, out = run(self.root, "--add", "並びが逆")
        self.assertEqual(code, 0, out)
        self.assertEqual(run(self.root, "--set", "B-001", "--issue", "#12", "--state", "確認待ち", "--evidence", "pytest -q は 3 passed")[0], 0)
        b = bugs.load(self.root)[0]
        self.assertEqual((b["Issue"], b["根拠"], b["状態"]), ("#12", "pytest -q は 3 passed", "確認待ち"))
        code, out = run(self.root, "--set", "B-001", "--issue", "十二")
        self.assertEqual(code, 2)
        self.assertEqual(bugs.load(self.root)[0]["Issue"], "#12")

    def test_add_in_a_place_without_origin_says_no_issue_was_made(self):
        # origin の無い場所には、Issue を作る先が無い。帳簿には足し、作っていないことを 1 行で言う（作ったように見せない）
        code, out = run(self.root, "--add", "並びが逆")
        self.assertEqual(code, 0, out)
        self.assertIn("B-001 を足しました", out)
        self.assertIn("Issue は作っていない（origin が無いリポジトリ）", out)


class OpenFatal(Base):
    def test_open_states(self):
        # (状態, 直していない致命的の数, ほかの開発より先に直す数)。確認待ちは、残りには数えるが、ほかの開発は止めない
        for state, n, block in (("未修正", 1, 1), ("修正中", 1, 1), ("確認待ち", 1, 0), ("修正済み", 0, 0), ("対象外", 0, 0), ("", 1, 1)):
            text = f"## B-001 起動しない\n- 重さ: 致命的\n- 状態: {state}\n"
            self.assertEqual(len(bugs.open_fatal(bugs.parse(text))), n, state)
            self.assertEqual(len(bugs.blocking_fatal(bugs.parse(text))), block, state)

    def test_only_fatal(self):
        text = "## B-001 文言\n- 重さ: 軽い\n- 状態: 未修正\n\n## B-002 検索\n- 重さ: 重い\n- 状態: 未修正\n"
        self.assertEqual(bugs.open_fatal(bugs.parse(text)), [])

    def test_no_ledger(self):
        self.assertEqual(bugs.load(self.root), [])


class Stats(unittest.TestCase):
    TEXT = ("## B-001 起動しない\n- 重さ: 致命的\n- 状態: 修正済み\n- 見つけた日: 2026-11-10 09:00\n- 直した日: 2026-11-10 10:35\n\n"
            "## B-002 クラッシュ\n- 重さ: 致命的\n- 状態: 未修正\n- 見つけた日: 2026-11-12 09:00\n\n"
            "## B-003 文言\n- 重さ: 軽い\n- 状態: 修正済み\n- 見つけた日: 2026-11-01 09:00\n- 直した日: 2026-11-02 09:00\n")

    def test_line(self):
        self.assertEqual(bugs.stats(bugs.parse(self.TEXT)), "バグ: 見つけた 3、直した 2、残り 1（致命的 1）、致命的を直すまで 中央 1 時間 35 分・最長 1 時間 35 分")

    def test_since(self):
        self.assertEqual(bugs.stats(bugs.parse(self.TEXT), "2026-11-09"), "バグ: 見つけた 2、直した 1、残り 1（致命的 1）、致命的を直すまで 中央 1 時間 35 分・最長 1 時間 35 分")

    def test_none(self):
        self.assertEqual(bugs.stats([]), "バグ: 見つけた 0、直した 0、残り 0（致命的 0）、致命的を直すまで 該当なし")


class Cli(Base):
    def test_flow(self):
        code, out = run(self.root, "--list")
        self.assertEqual(code, 0)
        self.assertIn("まだありません", out)
        code, out = run(self.root, "--add", "保存するとクラッシュする", "--repro", "保存を押す")
        self.assertEqual(code, 0)
        self.assertIn("B-001 を足しました（致命的）", out)
        self.assertIn("今の作業を止めて", out)
        code, out = run(self.root, "--count", "--strict")
        self.assertEqual(code, 1)
        self.assertIn("直していない致命的: 1 件", out)
        self.assertEqual(run(self.root, "--count")[0], 0)  # --strict が無ければ、数えるだけ
        code, out = run(self.root, "--set", "B-001", "--state", "修正済み", "--commit", "abc1234")
        self.assertEqual(code, 0)
        self.assertIn("修正版の欄が空", out)
        code, out = run(self.root, "--count", "--strict")
        self.assertEqual(code, 0)
        self.assertIn("直していない致命的: 0 件", out)
        code, out = run(self.root, "--list", "--open", "--json")
        self.assertEqual(json.loads(out), [])
        code, out = run(self.root, "--stats")
        self.assertIn("見つけた 1、直した 1、残り 0", out)

    def test_list_survives_closed_pipe(self):
        """| head のように読む側が先に閉じても、Traceback を出さずに終わる（B-039）。"""
        run(self.root, "--add", "起動しない")
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        p = subprocess.Popen([sys.executable, str(HERE / "bugs.py"), "--root", str(self.root), "--list"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        p.stdout.close()  # 読む側が先に閉じた状態
        err = p.stderr.read()
        p.stderr.close()
        p.wait(timeout=60)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("BrokenPipeError", err)

    def test_errors(self):
        self.assertEqual(run(self.root, "--set", "B-001", "--state", "修正中")[0], 1)
        run(self.root, "--add", "起動しない")
        self.assertEqual(run(self.root, "--set", "B-001")[0], 2)


class Settle(Base):
    """--settle が、main に入った直しだけを修正済みにし、入っていない・確かめられない件を変えないことを確かめる。
    直っているのに「確認待ち」のまま残ると、直っていない件に見える。逆に、入っていない件を修正済みにすると、バグを見落とす。
    一時のリポジトリの origin/main（update-ref で置く）を使い、PR の問い合わせ（merged_pr）は差し替えて、本物の GitHub に触らない。"""

    def git(self, *args):
        r = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, timeout=30,
                           env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def commit(self, name):
        (self.root / name).write_text(name, encoding="utf-8")
        self.git("add", name)
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        super().setUp()
        self.git("init", "-q", "-b", "main")
        self.on_main = self.commit("a")
        self.git("update-ref", "refs/remotes/origin/main", self.on_main)
        self.git("switch", "-q", "-c", "work")
        self.squashed = self.commit("b")  # main には squash で入った（祖先ではない）
        self.not_merged = self.commit("c")
        self.failing = self.commit("d")
        for t in ("祖先の直し", "squash の直し", "コミットの無い直し", "入っていない直し", "確かめられない直し"):
            bugs.add(self.root, t, severity="重い")
        for bid, sha in (("B-001", self.on_main), ("B-002", self.squashed), ("B-003", ""), ("B-004", self.not_merged), ("B-005", self.failing)):
            vals = {"状態": "確認待ち", "根拠": "テストを通した"}
            if sha:
                vals["直したコミット"] = sha[:7]
            bugs.set_fields(self.root, bid, vals)

        def fake(root, sha):
            if self.squashed.startswith(sha):
                return {"number": 12, "merge_commit_sha": "abcdef0123456789"}
            if self.failing.startswith(sha):
                raise RuntimeError("gh が無い")
            return None
        orig = bugs.merged_pr
        bugs.merged_pr = fake
        self.addCleanup(setattr, bugs, "merged_pr", orig)

    def test_settle(self):
        lines = bugs.settle(self.root)
        got = {b["id"]: b for b in bugs.load(self.root)}
        # (1) 祖先のコミットはそのまま、修正済みにする
        self.assertEqual(got["B-001"]["状態"], "修正済み")
        self.assertEqual(got["B-001"]["直したコミット"], self.on_main[:7])
        self.assertTrue(got["B-001"]["直した日"])
        self.assertEqual(got["B-001"]["根拠"], "テストを通した。コミットが main に入っている")
        # (2) squash の PR は、マージのコミットに替える
        self.assertEqual(got["B-002"]["状態"], "修正済み")
        self.assertEqual(got["B-002"]["直したコミット"], "abcdef0")
        self.assertIn("PR #12 が main に入った", got["B-002"]["根拠"])
        # (3) コミットが無い・入っていない・確かめられない件は変えない
        for bid in ("B-003", "B-004", "B-005"):
            self.assertEqual(got[bid]["状態"], "確認待ち", bid)
            self.assertFalse(got[bid]["直した日"], bid)
        self.assertEqual(got["B-004"]["直したコミット"], self.not_merged[:7])
        self.assertIn("確認待ち 5 件: 修正済みにした 2、残した 3（コミットが無い 1、main に入っていない 1、確かめられない 1）", lines[-1])
        self.assertTrue(any("B-002" in s and "PR #12" in s and "abcdef0" in s for s in lines))
        self.assertTrue(any("B-001" in s and "祖先" in s for s in lines))

    def test_dry_run_does_not_write(self):
        before = self.text()
        lines = bugs.settle(self.root, dry_run=True)
        self.assertEqual(self.text(), before)
        self.assertIn("修正済みにした 2", lines[-1])



class Pending(Settle):
    """--pending が、この PR に入っている直し（確認待ちのまま main に入れてはいけない物）だけを出すことを確かめる。
    main に入り済みの遅れ（settle が片付ける物）と、取り込んでいない別のブランチの直しは出さない。出しすぎると、ほかの件で PR が止まる。"""

    def test_pending(self):
        self.git("switch", "-q", "-c", "side", self.on_main)
        picked = self.commit("e")
        waiting = self.commit("f")
        self.git("switch", "-q", "work")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "cherry-pick", picked)
        for title in ("取り込んだ直し", "取り込んでいない直し", "この木に無いコミットの直し"):
            bugs.add(self.root, title, severity="重い")
        for bid, sha in (("B-006", picked[:7]), ("B-007", waiting[:7]), ("B-008", "0123abc")):
            bugs.set_fields(self.root, bid, {"状態": "確認待ち", "直したコミット": sha})
        # B-001 は main に入り済み（settle の仕事）、B-003 はコミットが無い、B-007 は取り込んでいない、B-008 は確かめられない
        self.assertEqual({row.split()[0] for row in bugs.pending(self.root)}, {"B-002", "B-004", "B-005", "B-006"})
        r = subprocess.run([sys.executable, bugs.__file__, "--pending", "--root", str(self.root)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for bid in ("B-002", "B-004", "B-005", "B-006"):
            bugs.set_fields(self.root, bid, {"状態": "修正済み"})
        r = subprocess.run([sys.executable, bugs.__file__, "--pending", "--root", str(self.root)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
