#!/usr/bin/env python3
"""issues.py を、偽の gh と一時のリポジトリで確かめる（ネットワークは使わない。PATH の先頭に置いた偽の gh が、用意した JSON を返す）。

確かめること:
  - open の一覧から PR を除き、種類を、実際の Issue の形（1 件 1 バグの報告、ツールが書き足す入れ物、依頼）で決める
  - 帳簿の「知った所」の Issue #N と突き合わせ、帳簿に無いバグだけを「写す」と出す
  - ledger --apply が、一時のリポジトリの帳簿に、知った所を Issue #N として足し、2 回目は足さない
  - mark のあとに増えたコメントを、新しい物（増えた +N）と数える。list を流していなければ、mark は読んだ記録を書かない
  - 読めなかった（API の失敗、gh が無い、リポジトリが分からない）ときに、3 で終わり、0 件と言わない
  - 7 日より古い、ほかの人やボットが出した PR だけを、2 つ目の表に出す
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ISSUES = HERE / "issues.py"
sys.path.insert(0, str(HERE))
import issues  # noqa: E402

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, re, sys
from urllib.parse import urlsplit, parse_qs
d = json.load(open(os.environ["FAKE_GH_DATA"], encoding="utf-8"))
if sys.argv[1:2] != ["api"] or d.get("fail"):
    sys.stderr.write((d.get("fail") or "gh: unknown command") + "\n")
    sys.exit(1)
u = urlsplit(sys.argv[2])
q = parse_qs(u.query)
m = re.fullmatch(r"repos/o/r/issues(?:/(\d+)(/comments)?)?", u.path)
if not m:
    sys.stderr.write("gh: Not Found (HTTP 404)\n")
    sys.exit(1)
if m.group(1) and not m.group(2):
    print(json.dumps(next(i for i in d["items"] if str(i["number"]) == m.group(1))))
    sys.exit(0)
rows = d["items"] if not m.group(1) else [c for c in d["comments"].get(m.group(1), []) if c["updated_at"] >= q.get("since", [""])[0]]
page, per = int(q.get("page", ["1"])[0]), int(q.get("per_page", ["30"])[0])
print(json.dumps(rows[(page - 1) * per: page * per]))
'''

REPORT = "\n## 症状\n\n変数を渡す形は注意で止まり、重大にならない。\n\n## 根拠\n\n- vuln_scan.py の判定\n"
LEDGER = """# バグの帳簿

## B-027 shell=True の判定が、変数で組み立てたコマンドを見逃す
- 重さ: 重い
- 状態: 未修正
- 見つけた日: 2026-12-05 13:14
- 知った所: Issue #102
- 症状: 変数を渡す形が重大にならない

## B-028 Stop の再入の見分けが、空白の入った JSON で外れる
- 重さ: 重い
- 状態: 未修正
- 見つけた日: 2026-12-05 13:14
- 知った所: Issue #103 の 2
- 症状: 止めた直後にもう一度止める
"""


def ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def issue(number, title, body="", comments=0, labels=(), who="OWNER", bot=False, pr=False, days=1.0):
    d = {"number": number, "title": title, "body": body, "comments": comments, "created_at": ago(days), "updated_at": ago(days),
         "labels": [{"name": l} for l in labels], "user": {"login": "someone", "type": "Bot" if bot else "User"}, "author_association": who}
    if pr:
        d["pull_request"] = {"url": "https://api.github.invalid/pulls/%d" % number}
    return d


# 実際の Issue の形。102〜104 は、このリポジトリに立った Issue のタイトル
REAL = [
    issue(102, "code-check の shell=True 判定が、変数で組み立てたコマンドを見逃す", REPORT),
    issue(103, "日次バグレポート（自動）", "## 2026-12-05\n\n1. 【バグ】…\n2. 【バグ】…\n"),
    issue(104, "アイデア（自動）", "各コメントが 1 件のアイデアです。", comments=1),
]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "docs" / "reports").mkdir(parents=True)
        self.ledger = self.root / "docs" / "reports" / "bugs.md"
        self.ledger.write_text(LEDGER, encoding="utf-8")
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir()
        (self.bin / "gh").write_text(FAKE_GH, encoding="utf-8")
        (self.bin / "gh").chmod(0o755)
        self.data = Path(self.tmp.name) / "gh.json"
        self.state = Path(self.tmp.name) / "state"
        self.serve(REAL)

    def tearDown(self):
        self.tmp.cleanup()

    def serve(self, items, comments=None, fail=""):
        self.data.write_text(json.dumps({"items": items, "comments": comments or {}, "fail": fail}, ensure_ascii=False), encoding="utf-8")

    def env(self, path=None) -> dict:
        return dict(os.environ, PATH=path if path is not None else f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
                    FAKE_GH_DATA=str(self.data), AUTO_DEV_STATE=str(self.state), HOME=self.tmp.name)

    def run_issues(self, *args, path=None, repo=("--repo", "o/r")):
        r = subprocess.run([sys.executable, str(ISSUES), *args, "--root", str(self.root), *repo], capture_output=True, text=True, env=self.env(path))
        self.assertNotIn("Traceback", r.stderr)
        return r.returncode, r.stdout, r.stderr

    def listed(self, *args) -> dict:
        code, out, _ = self.run_issues("list", "--json", *args)
        d = json.loads(out)
        return dict(d, code=code, by={i["number"]: i for i in d["issues"]})


class Kinds(Base):
    def test_real_shapes_are_bug_container_and_other(self):
        kinds = {t: issues.kind_of(issue(1, t, body, labels=labels))[0] for t, body, labels in (
            ("code-check の shell=True 判定が、変数で組み立てたコマンドを見逃す", REPORT, ()),
            ("日次バグレポート（自動）", "1. 【バグ】…", ()),
            ("アイデア（自動）", "", ()),
            ("[BUG] 設定を保存すると次の起動で開かない", "", ()),
            ("[P0] 取り込みが途中で止まる", "", ()),
            ("[P1][TRACKER] 画面まわりの未解決", "", ()),
            ("一覧の並びがおかしい", "", ("bug",)),
            ("紹介用の画面の画像を撮る", "手順: 起動して撮る", ()),
            ("バグ探しの手順に Issue を足す", "", ()),
            # 症状の文のあとに、太字の「期待:」の行が続く報告（見出しが無く、タイトルに起きた形の語も無い）
            ("長い図が画面に収まらない", "倍率を変えると、図の右側が切れる。\n\n**期待:** 図の全体が見える倍率に縮む。", ()),
            ("予定を入れ直すと、音が早く止まる", "古い予定の終わりで音が止まる。\n期待: 新しい予定の終わりまで鳴る。", ()),
            ("不完全な設定を読むと、説明の表示が例外になる", "", ()),
            # 文の途中の「期待」は、報告の形ではない
            ("説明に期待する動作を書く", "期待する動作を README に足す", ()),
        )}
        self.assertEqual([k for k in kinds.values()],
                         ["バグ", "入れ物", "入れ物", "バグ", "バグ", "バグ", "バグ", "そのほか", "そのほか", "バグ", "バグ", "バグ", "そのほか"], kinds)

    def test_pull_requests_are_not_listed_as_issues(self):
        self.serve(REAL + [issue(110, "Bump a from 1 to 2", pr=True, bot=True)])
        d = self.listed("--all")
        self.assertEqual(sorted(d["by"]), [102, 103, 104])
        self.assertEqual(d["open"], 3)

    def test_only_old_prs_from_others_and_tools_are_shown(self):
        self.serve(REAL + [issue(110, "Bump a from 1 to 2", pr=True, bot=True, days=10), issue(111, "Bump b from 1 to 2", pr=True, bot=True, days=2),
                           issue(112, "DEV: 自分の PR", pr=True, days=10), issue(113, "typo の直し", pr=True, who="NONE", days=10)])
        self.assertEqual([(p["number"], p["author"]) for p in self.listed()["prs"]], [(110, "ボット"), (113, "ほかの人")])
        out = self.run_issues("list")[1]
        self.assertIn("#110", out)
        self.assertNotIn("#112", out)


class Ledger(Base):
    def test_ledger_column_comes_from_the_source_field(self):
        d = self.listed("--all")
        self.assertEqual([r["id"] for r in d["by"][102]["ledger"]], ["B-027"])
        self.assertEqual([(r["id"], r["item"]) for r in d["by"][103]["ledger"]], [("B-028", "2")])
        self.assertEqual(d["by"][104]["ledger"], [])
        self.assertNotIn("写す", d["by"][102]["needs"])
        out = self.run_issues("list", "--all")[1]
        self.assertRegex(out, r"#102 +\S+ +0 +バグ +B-027 ")
        self.assertRegex(out, r"#103 +\S+ +0 +入れ物 +B-028（2） ")

    def test_apply_copies_only_bugs_missing_from_the_ledger(self):
        self.serve(REAL + [issue(105, "[P0] 保存のあとに起動しない", REPORT), issue(106, "紹介用の画面の画像を撮る")])
        code, out, _ = self.run_issues("ledger")
        self.assertEqual(code, 1)
        self.assertIn("#105", out)
        self.assertNotIn("#106", out)
        self.assertNotIn("B-029", self.ledger.read_text(encoding="utf-8"))  # --apply が無ければ書かない
        code, out, _ = self.run_issues("ledger", "--apply")
        self.assertEqual(code, 0, out)
        text = self.ledger.read_text(encoding="utf-8")
        self.assertIn("## B-029 [P0] 保存のあとに起動しない", text)
        self.assertIn("- 知った所: Issue #105", text)
        self.assertEqual(self.run_issues("ledger", "--apply")[0], 0)
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), text)  # 2 回目は足さない
        self.assertEqual([r["id"] for r in self.listed("--all")["by"][105]["ledger"]], ["B-029"])


class Mark(Base):
    def test_comments_added_after_mark_are_new(self):
        first = self.listed()
        self.assertEqual((first["code"], first["needs"]), (1, 3))  # 一度も読んでいない
        self.assertEqual(self.run_issues("mark")[0], 0)
        again = self.listed()
        self.assertEqual((again["code"], again["needs"], again["hidden"]), (0, 0, 3))
        grown = [dict(i, comments=3, updated_at=ago(0)) if i["number"] == 104 else i for i in REAL]
        self.serve(grown)
        d = self.listed()
        self.assertEqual((d["code"], sorted(d["by"])), (1, [104]))
        self.assertEqual(d["by"][104]["needs"], ["増えた +2"])
        # mark は list で見た物までを読んだ記録にする。mark のあとに付いたコメントは、次の list でまた出る
        self.assertEqual(self.run_issues("mark")[0], 0)
        self.serve([dict(i, comments=4, updated_at=ago(0)) if i["number"] == 104 else i for i in grown])
        self.assertEqual(self.listed()["by"][104]["needs"], ["増えた +1"])

    def read_at(self) -> str:
        return json.loads(next(self.state.rglob("*.json")).read_text(encoding="utf-8"))["read"]["at"]

    def age_the_record(self, hours: float, part: str = "read"):
        """読んだ記録（read）か、見た物（seen）の時刻を、今から何時間前かに書き換える。"""
        f = next(self.state.rglob("*.json"))
        d = json.loads(f.read_text(encoding="utf-8"))
        d[part]["at"] = ago(hours / 24)
        f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        return d[part]["at"]

    def test_a_list_with_nothing_to_do_renews_the_record(self):
        # 手の要る物が無ければ、読む物も無い。list を流すだけで記録の時刻が進み、mark を流し忘れてもフックに差し戻されない
        self.listed()
        self.run_issues("mark")
        old = self.age_the_record(30)
        self.assertEqual(self.listed()["code"], 0)
        self.assertGreater(self.read_at(), old)
        # 手の要る物があるうちは進めない（読んでいないのに、読んだことにしない）
        old = self.age_the_record(30)
        self.serve([dict(i, comments=5, updated_at=ago(0)) if i["number"] == 104 else i for i in REAL])
        self.assertEqual(self.listed()["code"], 1)
        self.assertEqual(self.read_at(), old)

    def test_mark_without_a_list_writes_nothing(self):
        code, out, _ = self.run_issues("mark")
        self.assertEqual(code, 1)
        self.assertIn("list", out)
        self.assertFalse(list(self.state.rglob("*.json")))
        # 1 日より前に見た一覧も、読んだ記録にしない（古い一覧を、今読んだことにしない）
        self.listed()
        self.age_the_record(30, "seen")
        code, out, _ = self.run_issues("mark")
        self.assertEqual(code, 1)
        self.assertIn("list が古い", out)
        self.assertNotIn("read", json.loads(next(self.state.rglob("*.json")).read_text(encoding="utf-8")))

    def test_show_new_gives_only_the_comments_after_the_last_read(self):
        old = {"body": "前のアイデア", "created_at": ago(3), "updated_at": ago(3), "user": {"type": "User"}, "author_association": "OWNER"}
        new = dict(old, body="あとから付いたアイデア", created_at=ago(-0.01), updated_at=ago(-0.01))
        self.serve(REAL, {"104": [old]})
        self.run_issues("list")
        self.run_issues("mark")
        self.serve(REAL, {"104": [old, new]})
        code, out, _ = self.run_issues("show", "104", "--new")
        self.assertEqual(code, 0)
        self.assertIn("あとから付いたアイデア", out)
        self.assertNotIn("前のアイデア", out)
        self.assertIn("前のアイデア", self.run_issues("show", "104")[1])


class Unreadable(Base):
    def assert_failed(self, code, out, err):
        self.assertEqual(code, 3)
        self.assertIn(issues.FAILED_LINE, err)
        self.assertNotIn("件", out)  # 読めなかったことを、0 件に見せない

    def test_api_failure_ends_with_3_and_no_count(self):
        self.serve(REAL, fail="gh: Not Found (HTTP 404)")
        code, out, err = self.run_issues("list")
        self.assert_failed(code, out, err)
        self.assertIn("HTTP 404", err)
        code, out, err = self.run_issues("list", "--json")
        self.assertEqual((code, json.loads(out)["ok"]), (3, False))
        self.assert_failed(*self.run_issues("ledger", "--apply"))
        # 読めなかったことは記録に残る（フックが、読もうとして読めなかったサイクルを見分ける）
        self.assertIn("failed", json.loads(next(self.state.rglob("*.json")).read_text(encoding="utf-8")))

    def test_a_reader_that_closes_early_gets_no_traceback(self):
        # 出力を | head で絞ると、読む側が先に閉じる。そこで落ちた出力（Traceback）を出さない
        self.serve([issue(120, "本文の長い報告", "長い本文の 1 行です。\n" * 20000)])
        p = subprocess.Popen([sys.executable, str(ISSUES), "show", "120", "--full", "--root", str(self.root), "--repo", "o/r"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
        first = p.stdout.readline().decode("utf-8")
        p.stdout.close()
        err = p.stderr.read().decode("utf-8", errors="replace")
        p.stderr.close()
        p.wait(timeout=60)
        self.assertIn("#120", first)
        self.assertEqual(err, "")

    def test_missing_gh_ends_with_3(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        code, out, err = self.run_issues("list", path=str(empty))
        self.assert_failed(code, out, err)
        self.assertIn("gh が無い", err)

    def test_unknown_repository_ends_with_3(self):
        code, out, err = self.run_issues("list", repo=())  # origin の無い場所で、--repo も無い
        self.assert_failed(code, out, err)
        self.assertIn("リポジトリが分からない", err)
        # API のパスに入れる名前に、上の階層を指す形や区切りを通さない
        for bad in ("../..", "o/..", "o/r/../x", "o/r?state=all"):
            code, out, err = self.run_issues("list", repo=("--repo", bad))
            self.assert_failed(code, out, err)
            self.assertIn("owner/repo ではない", err)


if __name__ == "__main__":
    unittest.main()
