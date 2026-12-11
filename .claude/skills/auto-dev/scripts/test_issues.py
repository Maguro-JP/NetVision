#!/usr/bin/env python3
"""issues.py を、偽の gh と一時のリポジトリで確かめる（ネットワークは使わない。PATH の先頭に置いた偽の gh が、用意した JSON を返す）。

確かめること:
  - open の一覧から PR を除き、種類を、実際の Issue の形（1 件 1 バグの報告、ツールが書き足す入れ物、依頼）で決める
  - 帳簿の「知った所」の Issue #N と突き合わせ、帳簿に無いバグだけを「写す」と出す
  - ledger --apply が、一時のリポジトリの帳簿に、知った所を Issue #N として足し、2 回目は足さない
  - mark のあとに増えたコメントを、新しい物（増えた +N）と数える。list を流していなければ、mark は読んだ記録を書かない
  - 読めなかった（API の失敗、gh が無い、リポジトリが分からない）ときに、3 で終わり、0 件と言わない
  - 7 日より古い、ほかの人やボットが出した PR だけを、2 つ目の表に出す
  - file が、帳簿の節から Issue を作って番号を節に書く。同じ番号のタイトルの Issue があれば作らない。作れなかったことを、作ったように見せない。
    タイトルと本文に重大（鍵、メール、名前入りのパス）がある節は出さない。自分で作った Issue を、list と ledger が帳簿に写し直さない
  - fixes が、状態の進んだ節の Fixes #N だけを出す。入れ物の Issue（項目の形の節、タイトルが「（自動）」で終わる Issue）と、
    もう閉じている Issue には、閉じる行を出さない（入れ物を閉じると、ほかの項目ごと閉じる）
偽の gh は、POST を受けると Issue を 1 件足して、受けたタイトル・本文・ラベルを控える（本物の GitHub には何も作らない）。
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
f = os.environ["FAKE_GH_DATA"]
d = json.load(open(f, encoding="utf-8"))
def fail(text):
    sys.stderr.write(text + "\n")
    sys.exit(1)
if sys.argv[1:2] != ["api"] or d.get("fail"):
    fail(d.get("fail") or "gh: unknown command")
method, path, fields, rest = "GET", "", {}, sys.argv[2:]
while rest:
    a = rest.pop(0)
    if a == "-X":
        method = rest.pop(0)
    elif a in ("-f", "-F"):
        k, v = rest.pop(0).split("=", 1)
        if a == "-F" and v.startswith("@"):
            v = open(v[1:], encoding="utf-8").read()
        fields.setdefault(k, []).append(v)
    else:
        path = a
u = urlsplit(path)
q = parse_qs(u.query)
if method == "POST":
    labels = fields.get("labels[]", [])
    posts = d.setdefault("posts", [])
    if u.path != "repos/o/r/issues":
        fail("gh: Not Found (HTTP 404)")
    if d.get("post_fail") and len(posts) >= d.get("post_fail_after", 0) and (labels or not d.get("post_fail_if_label")):
        fail(d["post_fail"])
    it = {"number": max([i["number"] for i in d["items"] + d.get("closed", [])] + [200]) + 1, "title": fields["title"][0], "body": fields["body"][0],
          "state": "open", "comments": 0, "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z",
          "labels": [{"name": l} for l in labels], "user": {"login": "someone", "type": "User"}, "author_association": "OWNER"}
    d["items"].append(it)
    d["items"] += d.pop("on_post_add", [])  # 同じ時に、ほかのセッションが作った Issue（作ったあとの一覧に出る）
    posts.append({"title": it["title"], "body": it["body"], "labels": labels})
    json.dump(d, open(f, "w", encoding="utf-8"), ensure_ascii=False)
    print(json.dumps(it))
    sys.exit(0)
if d.get("get_fail_after_post") and d.get("posts"):
    fail(d["get_fail_after_post"])
if u.path == "repos/o/r":
    print(json.dumps({"full_name": "o/r", "has_issues": d.get("has_issues", True)}))
    sys.exit(0)
if u.path == "repos/o/r/labels/bug" and d.get("label", True):
    print(json.dumps({"name": "bug", "color": "d73a4a"}))
    sys.exit(0)
m = re.fullmatch(r"repos/o/r/issues(?:/(\d+)(/comments)?)?", u.path)
if not m:
    fail("gh: Not Found (HTTP 404)")
if m.group(1) and not m.group(2):
    one = [i for i in d["items"] + d.get("closed", []) if str(i["number"]) == m.group(1)]
    if not one:
        fail("gh: Not Found (HTTP 404)")
    print(json.dumps(one[0]))
    sys.exit(0)
if not m.group(1):
    rows = d["items"] + (d.get("closed", []) if q.get("state") == ["all"] else [])
else:
    rows = [c for c in d["comments"].get(m.group(1), []) if c["updated_at"] >= q.get("since", [""])[0]]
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

    def serve(self, items, comments=None, fail="", **more):
        self.data.write_text(json.dumps(dict({"items": items, "comments": comments or {}, "fail": fail}, **more), ensure_ascii=False), encoding="utf-8")

    def env(self, path=None) -> dict:
        return dict(os.environ, PATH=path if path is not None else f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
                    FAKE_GH_DATA=str(self.data), AUTO_DEV_STATE=str(self.state), HOME=self.tmp.name, ISSUES_FILE_PAUSE="0")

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


SECTION = """
## {id} {title}
- 重さ: {severity}
- 状態: {state}
- 見つけた日: 2026-12-06 10:00
- 知った所: {source}
- Issue:
- 症状: {detail}
- 再現の手順: 一覧を開き、新しい順を選ぶ
"""


class FileBase(Base):
    """帳簿に、Issue の無い節（B-029）を 1 つ足した形から始める。"""

    def setUp(self):
        super().setUp()
        self.section("B-029", "並べ替えが逆になる")

    def section(self, bug_id, title, severity="重い", state="未修正", source="ユーザーの発言", detail="新しい順を選ぶと古い順に並ぶ"):
        with self.ledger.open("a", encoding="utf-8") as f:
            f.write(SECTION.format(id=bug_id, title=title, severity=severity, state=state, source=source, detail=detail))

    def posts(self) -> list:
        return json.loads(self.data.read_text(encoding="utf-8")).get("posts", [])

    def number_of(self, bug_id) -> str:
        return next(b["Issue"] for b in issues.load_bugs().load(self.root) if b["id"] == bug_id)


class File(FileBase):
    def test_creates_the_issue_and_writes_its_number_in_the_ledger(self):
        code, out, err = self.run_issues("file", "B-029")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("B-029: Issue #201 を作りました", out)
        self.assertEqual(self.number_of("B-029"), "#201")
        post, = self.posts()
        self.assertEqual((post["title"], post["labels"]), ("[バグ][重い] B-029 並べ替えが逆になる", ["bug"]))
        for want in ("B-029", "- 重さ: 重い", "- 症状: 新しい順を選ぶと古い順に並ぶ", "- 再現の手順: 一覧を開き、新しい順を選ぶ", "- 知った所: ユーザーの発言"):
            self.assertIn(want, post["body"])
        # 自分で作った Issue を、読む側が「帳簿に無いバグ」として写し直さない
        row = self.listed("--all")["by"][201]
        self.assertEqual((row["kind"], [r["id"] for r in row["ledger"]]), ("バグ", ["B-029"]))
        self.assertNotIn("写す", row["needs"])
        text = self.ledger.read_text(encoding="utf-8")
        self.assertEqual(self.run_issues("ledger", "--apply")[0], 0)
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), text)

    def test_an_issue_filed_from_another_ledger_is_not_copied_back(self):
        # 別のブランチの帳簿から作った Issue（この帳簿に、その番号の欄が無い）も、帳簿に写さない
        self.serve(REAL + [issue(150, "[バグ][軽い] B-044 見出しの余白が広い")])
        self.assertNotIn("写す", self.listed("--all")["by"][150]["needs"])
        self.assertNotIn("#150", self.run_issues("ledger")[1])

    def test_all_files_only_open_sections_without_an_issue(self):
        """--all が作るのは、直していない節のうち Issue の無い物だけ。Issue から写した節、入れ物の項目、修正済み、対象外は作らない。"""
        self.section("B-030", "文言が古い", "軽い", "修正済み")
        self.section("B-031", "誤報だった", "重い", "対象外")
        self.section("B-032", "保存のあとに起動しない", "致命的", "確認待ち")
        code, out, _ = self.run_issues("file", "--all")
        self.assertEqual(code, 0, out)
        self.assertEqual([p["title"] for p in self.posts()], ["[バグ][重い] B-029 並べ替えが逆になる", "[バグ][致命的] B-032 保存のあとに起動しない"])
        self.assertIn("作った 2、既にあって帳簿に書いた 0、止めた 0、残り 0", out)
        # 2 回目は作らない（番号が帳簿にある）
        code, out, _ = self.run_issues("file", "--all")
        self.assertEqual((code, len(self.posts())), (0, 2))
        self.assertIn("帳簿にありません", out)
        code, out, _ = self.run_issues("file", "B-027")  # 知った所が Issue #102
        self.assertEqual((code, len(self.posts())), (0, 2))
        self.assertIn("Issue #102 にあります", out)
        self.assertIn("状態が修正済みなので", self.run_issues("file", "B-030")[1])
        # list が、Issue の無いバグの数を出す。全部に番号が付いたので、今は出ない
        self.assertEqual(self.listed("--all")["unfiled"], [])

    def test_an_existing_issue_with_the_same_ledger_id_is_linked_not_duplicated(self):
        """作ったあと帳簿に番号を書けなかった・別の所で作った、で同じ帳簿の番号のタイトルの Issue があれば、作らずにその番号を書く。closed も見る。"""
        self.assertEqual(self.listed("--all")["unfiled"], ["B-029"])
        self.serve(REAL, closed=[dict(issue(150, "[バグ][重い] B-029 並べ替えが逆になる"), state="closed")])
        code, out, _ = self.run_issues("file", "B-029")
        self.assertEqual((code, self.posts()), (0, []))
        self.assertIn("B-029: 既にある Issue #150（closed）を帳簿に書きました", out)
        self.assertEqual(self.number_of("B-029"), "#150")
        # 重さだけが違うタイトル（作ったあとに重さを変えた）は、同じバグ
        self.section("B-034", "保存が遅い", "軽い")
        self.serve(REAL, closed=[issue(152, "[バグ][重い] B-034 保存が遅い")])
        self.assertEqual((self.run_issues("file", "B-034")[0], self.posts(), self.number_of("B-034")), (0, [], "#152"))

    def test_the_same_ledger_id_with_another_title_is_neither_linked_nor_duplicated(self):
        """別のブランチが同じ番号を別のバグに振った形。つなぐと、直したときの Fixes が関係の無い Issue を閉じる。つながず、作らず、1 行で知らせる。"""
        self.serve(REAL + [issue(151, "[バグ][重い] B-029 取り込みが途中で止まる")])
        code, out, _ = self.run_issues("file", "B-029")
        self.assertEqual((code, self.posts(), self.number_of("B-029")), (1, [], ""))
        self.assertIn("B-029: 作りません（同じ番号でタイトルの違う Issue #151 がある", out)
        self.assertIn("--set B-029 --issue 151", out)

    def test_a_twin_created_at_the_same_time_is_reported_and_the_smaller_number_is_kept(self):
        """作った直後に読み直して、同じタイトルの Issue が 2 つあれば、番号の小さい方を帳簿に書き、重なった方を 1 行で知らせる（閉じない）。"""
        self.serve(REAL, on_post_add=[issue(150, "[バグ][重い] B-029 並べ替えが逆になる")])
        code, out, _ = self.run_issues("file", "B-029")
        self.assertEqual((code, len(self.posts()), self.number_of("B-029")), (0, 1, "#150"))
        self.assertIn("B-029: 同じタイトルの Issue が重なった（#150、#201）。帳簿には番号の小さい #150 を書いた。#201 は閉じていない", out)

    def test_from_the_second_one_the_list_is_read_again_right_before_creating(self):
        """最初の読み出しのあとに、ほかのセッションが作った Issue は、作る直前の読み直しで見つけて、作らずに番号を書く。"""
        self.section("B-030", "検索が効かない")
        self.serve(REAL, on_post_add=[issue(250, "[バグ][重い] B-030 検索が効かない")])
        code, out, _ = self.run_issues("file", "--all")
        self.assertEqual((code, [p["title"] for p in self.posts()]), (0, ["[バグ][重い] B-029 並べ替えが逆になる"]))
        self.assertEqual((self.number_of("B-029"), self.number_of("B-030")), ("#201", "#250"))
        self.assertIn("作る直前の読み直しで見つけた", out)

    def test_the_number_is_written_even_when_the_list_cannot_be_read_again(self):
        # 作ったあとの読み直しができなくても、作った Issue の番号は帳簿に書く。重なりを見ていないことは言う
        self.serve(REAL, get_fail_after_post="gh: Service Unavailable (HTTP 503)")
        code, out, _ = self.run_issues("file", "B-029")
        self.assertEqual((code, self.number_of("B-029")), (0, "#201"))
        self.assertIn("読み直しはできなかった", out)

    def test_dry_run_creates_nothing(self):
        code, out, _ = self.run_issues("file", "--all", "--dry-run")
        self.assertEqual((code, self.posts(), self.number_of("B-029")), (0, [], ""))
        self.assertIn("B-029: 作る予定", out)
        self.assertIn("作っていません", out)
        self.assertNotIn("を作りました", out)

    def test_a_failed_creation_is_not_shown_as_created(self):
        """API の失敗（権限など）と gh が無いときは、3 で終わり、作れない理由を 1 行出し、帳簿の欄は空のまま。"""
        self.serve(REAL, post_fail="gh: Resource not accessible by integration (HTTP 403)")
        code, out, err = self.run_issues("file", "B-029")
        self.assertEqual(code, 3)
        self.assertIn("❌ Issue: 作れない（", err)
        self.assertIn("HTTP 403", err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertNotIn("を作りました", out + err)
        self.assertNotIn("作った", out)
        self.assertEqual((self.posts(), self.number_of("B-029")), ([], ""))
        # 作れなかったことは、Issue を読めなかった記録にはしない（issue_gate.py が読む記録）
        self.assertFalse(list(self.state.rglob("*.json")))
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        code, out, err = self.run_issues("file", "--all", path=str(empty))
        self.assertEqual(code, 3)
        self.assertIn("❌ Issue: 作れない（gh が無い", err)
        self.assertEqual(self.number_of("B-029"), "")

    def test_a_failure_midway_keeps_what_was_created(self):
        """2 件目で失敗したら、1 件目は作ったと出して帳簿に番号を書き、2 件目の欄は空のまま、3 で終わる。"""
        self.section("B-030", "検索が効かない")
        self.serve(REAL, post_fail="gh: Service Unavailable (HTTP 503)", post_fail_after=1)
        code, out, err = self.run_issues("file", "--all")
        self.assertEqual(code, 3)
        self.assertIn("B-029: Issue #201 を作りました", out)
        self.assertIn("作った 1、", out)
        self.assertIn("残り 1", out)
        self.assertIn("❌ Issue: 作れない（", err)
        self.assertEqual((self.number_of("B-029"), self.number_of("B-030")), ("#201", ""))

    def test_label_is_used_only_when_the_repository_has_it(self):
        self.serve(REAL, label=False)
        self.assertEqual(self.run_issues("file", "B-029")[0], 0)
        self.assertEqual(self.posts()[0]["labels"], [])

    def test_a_rejected_label_is_retried_without_the_label(self):
        self.serve(REAL, post_fail="gh: Validation Failed (HTTP 422)", post_fail_if_label=True)
        code, out, err = self.run_issues("file", "B-029")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([p["labels"] for p in self.posts()], [[]])
        self.assertEqual(self.number_of("B-029"), "#201")

    def test_text_with_a_secret_or_a_personal_value_is_not_posted(self):
        """タイトルと本文に重大（鍵、メール）がある節は作らない。理由の行に、値そのものは出さない。ほかの節は作る。"""
        token = "gh" + "p_" + "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bD1fH3jL5"  # 検査に当たる形を、その場で組み立てる
        mail = "taro" + "@" + "mail.corp-sample.jp"
        self.section("B-030", "ログに鍵が出る", detail=f"起動のログに {token} が出る")
        self.section("B-031", "通知の宛先が違う", source=f"{mail} の報告")
        code, out, _ = self.run_issues("file", "--all")
        self.assertEqual(code, 1)
        self.assertEqual([p["title"] for p in self.posts()], ["[バグ][重い] B-029 並べ替えが逆になる"])
        self.assertRegex(out, r"B-030: 作りません（タイトルか本文に重大: GitHub token")
        self.assertRegex(out, r"B-031: 作りません（タイトルか本文に重大: メールアドレス")
        self.assertNotIn(token, out)
        self.assertNotIn(mail, out)
        self.assertIn("止めた 2、残り 2", out)
        self.assertEqual((self.number_of("B-030"), self.number_of("B-031")), ("", ""))

    def test_without_the_checkers_nothing_is_posted(self):
        """検査のツール（secret-leak-check、content-audit）が入っていない場所では、タイトルと本文を検査できないので、作らずに 3 で終わる。"""
        import shutil
        skills = Path(self.tmp.name) / "skills"
        for rel in ("auto-dev/scripts/issues.py", "bug-first/scripts/bugs.py"):
            (skills / rel).parent.mkdir(parents=True)
            shutil.copy2(HERE.parent.parent / rel, skills / rel)
        r = subprocess.run([sys.executable, str(skills / "auto-dev/scripts/issues.py"), "file", "B-029", "--root", str(self.root), "--repo", "o/r"],
                           capture_output=True, text=True, env=self.env())
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("検査できない", r.stderr)
        self.assertEqual((self.posts(), self.number_of("B-029")), ([], ""))

    def test_a_repository_with_issues_turned_off_is_reported_and_recorded(self):
        """has_issues が false のリポジトリでは、1 行で知らせて作らない。記録に残る（フックが、そのリポジトリでは差し戻さない）。入れ直されたら、記録を消して作る。"""
        self.serve(REAL, has_issues=False)
        code, out, _ = self.run_issues("file", "--all")
        self.assertEqual((code, self.posts(), self.number_of("B-029")), (0, [], ""))
        self.assertIn("has_issues が false", out)
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("issues_off", json.loads(next(self.state.rglob("*.json")).read_text(encoding="utf-8")))
        self.serve(REAL)
        self.assertEqual(self.run_issues("file", "--all")[0], 0)
        self.assertEqual(len(self.posts()), 1)
        self.assertNotIn("issues_off", json.loads(next(self.state.rglob("*.json")).read_text(encoding="utf-8")))

    def test_one_run_creates_at_most_twenty(self):
        for n in range(30, 51):
            self.section(f"B-{n:03d}", f"不具合その {n}")
        code, out, _ = self.run_issues("file", "--all")
        self.assertEqual((code, len(self.posts())), (1, issues.FILE_MAX))
        self.assertIn("残り 2", out)
        code, out, _ = self.run_issues("file", "--all")
        self.assertEqual((code, len(self.posts())), (0, 22))

    def test_usage_needs_one_target(self):
        self.assertEqual(self.run_issues("file")[0], 2)
        self.assertEqual(self.run_issues("file", "B-029", "--all")[0], 2)
        self.assertEqual(self.posts(), [])


class AddFiles(FileBase):
    """bug-first の bugs.py --add が、帳簿に足したあと Issue も作る（origin が o/r の、一時のリポジトリで）。"""

    def setUp(self):
        super().setUp()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.root), "remote", "add", "origin", "https://github.invalid/o/r.git"], check=True, capture_output=True)

    def add(self, *args, **env):
        r = subprocess.run([sys.executable, str(issues.BUGS), "--root", str(self.root), "--add", *args], capture_output=True, text=True, env=dict(self.env(), **env))
        self.assertNotIn("Traceback", r.stderr)
        return r.returncode, r.stdout + r.stderr

    def test_add_writes_the_ledger_and_files_the_issue(self):
        code, out = self.add("保存のあとに起動しない", "--severity", "致命的")
        self.assertEqual(code, 0, out)
        self.assertIn("B-030: Issue #201 を作りました", out)
        self.assertEqual((self.number_of("B-030"), self.posts()[0]["title"]), ("#201", "[バグ][致命的] B-030 保存のあとに起動しない"))

    def test_add_from_an_issue_does_not_file_another(self):
        # Issue から写した節は、元の Issue がその Issue。欄に番号を書き、作らない
        code, out = self.add("取り込みが途中で止まる", "--source", "Issue #105")
        self.assertEqual((code, self.posts(), self.number_of("B-030")), (0, [], "#105"))
        self.assertNotIn("作りません", out)  # Issue のある節では、作るツールを呼びもしない（API を読みに行かない）
        code, out = self.add("止めた直後にもう一度止める", "--source", "Issue #103 の 3")  # 入れ物の項目
        self.assertEqual((code, self.posts(), self.number_of("B-031")), (0, [], ""))

    def test_add_says_so_when_the_issue_could_not_be_created(self):
        self.serve(REAL, post_fail="gh: Resource not accessible by integration (HTTP 403)")
        code, out = self.add("保存のあとに起動しない")
        self.assertIn("B-030 を足しました", out)  # 帳簿には足す
        self.assertIn("❌ Issue: 作れない（", out)
        self.assertNotIn("を作りました", out)
        self.assertEqual(self.number_of("B-030"), "")


class Fixes(FileBase):
    """fixes は、分かれ目のあとに状態が進んだ節の Fixes #N を出す。一時の git のリポジトリで、main と作業のブランチを作る。"""

    def git(self, *args):
        r = subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def setUp(self):
        super().setUp()
        self.bugs = issues.load_bugs()
        self.bugs.set_fields(self.root, "B-029", {"Issue": "#201"})
        self.section("B-035", "前の PR で直した物", state="修正済み")  # 分かれ目の前から修正済み。閉じる行は、前の PR が持っていった
        self.bugs.set_fields(self.root, "B-035", {"Issue": "#300"})
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("switch", "-q", "-c", "work")

    def fixes(self, *args, repo=()):
        """repo が空なら、origin の無い場所なので API を読まない（帳簿と git だけ）。("--repo", "o/r") を渡すと、偽の gh を読む。"""
        code, out, err = self.run_issues("fixes", "--base", "main", *args, repo=repo)
        self.err = err
        return code, out.strip()

    def test_lines_for_sections_that_moved_forward(self):
        self.assertEqual(self.fixes(), (0, ""))
        self.bugs.set_fields(self.root, "B-027", {"状態": "確認待ち"})   # 知った所が Issue #102
        self.bugs.set_fields(self.root, "B-028", {"状態": "修正済み"})   # 入れ物の項目（Issue #103 の 2）。閉じる語を付けない行で出す
        self.bugs.set_fields(self.root, "B-029", {"状態": "修正済み"})   # 欄が #201
        self.assertEqual(self.fixes(), (0, "Fixes #102\nFixes #201\nRefs #103（2）"))
        # コミットメッセージに無い物を、注意の 1 行で知らせる。落とさない（PR の本文に書く道もあり、precheck からは本文が見えない）
        code, out = self.fixes("--check")
        self.assertEqual(code, 0)
        self.assertRegex(out.splitlines()[-1], r"^注意 Fixes: コミットメッセージに無い 2 件（Fixes #102、Fixes #201）")
        self.assertIn("Issue の状態を読めなかった（API を読んでいない）", out.splitlines()[0])  # origin の無い場所。見分けずに出したことを言う
        self.git("commit", "-q", "-am", "FIX B-027: 判定を直す\n\nFixes #102")
        self.assertRegex(self.fixes("--check")[1], r"コミットメッセージに無い 1 件（Fixes #201）")
        self.git("commit", "-q", "--allow-empty", "-m", "FIX B-029: 並びを直す\n\nfixes: #201")
        self.assertRegex(self.fixes("--check")[1].splitlines()[-1], r"^Fixes: 足りない物は無い")

    def test_an_item_of_a_container_never_gets_a_closing_line(self):
        """入れ物の項目の節（知った所が「Issue #103 の B2」。項目の番号は英字で始まることがある）が確認待ちに進んでも、Fixes #103 は出ない。
        出ると、PR のマージで入れ物の Issue が、ほかの項目ごと閉じる。閉じる語の無い行で出し、precheck の「Fixes が無い」にも数えない。"""
        self.section("B-036", "差分のファイルの名前を読み違える", source="Issue #103 の B2")
        self.section("B-037", "外の場所で落ちる", source="Issue #103 の S-outside")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "帳簿: 入れ物の項目を足す")
        self.git("branch", "-f", "main")
        self.bugs.set_fields(self.root, "B-036", {"状態": "確認待ち"})
        self.bugs.set_fields(self.root, "B-037", {"状態": "修正済み"})
        code, out = self.fixes()
        self.assertEqual((code, out), (0, "Refs #103（B2、S-outside）"))
        self.assertNotRegex(out, issues.CLOSES)
        self.assertRegex(self.fixes("--check")[1], r"^Fixes: 足りない物は無い")

    def test_a_container_or_a_closed_issue_is_not_closed_when_the_api_can_tell(self):
        """項目の形でない節でも、Issue のタイトルが「（自動）」で終わる入れ物なら閉じない。もう閉じている Issue には、閉じる行を出さない。"""
        self.section("B-036", "報告の全体に当たる不具合", source="Issue #103")       # #103 は「日次バグレポート（自動）」
        self.section("B-037", "前に閉じた Issue の物", source="Issue #150")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "帳簿: 節を足す")
        self.git("branch", "-f", "main")
        self.serve(REAL, closed=[dict(issue(150, "[BUG] 前に閉じた報告"), state="closed")])
        for b in ("B-027", "B-036", "B-037"):
            self.bugs.set_fields(self.root, b, {"状態": "確認待ち"})
        self.assertEqual(self.fixes(repo=("--repo", "o/r")), (0, "Fixes #102\nRefs #103"))
        self.assertEqual(self.err, "")
        self.assertRegex(self.fixes("--check", repo=("--repo", "o/r"))[1], r"^注意 Fixes: コミットメッセージに無い 1 件（Fixes #102）")
        # API を読めないときは、見分けずに出して、読めなかったことを 1 行で知らせる（黙って出さない・黙って落とさない）
        self.serve(REAL, fail="gh: Service Unavailable (HTTP 503)")
        self.assertEqual(self.fixes(repo=("--repo", "o/r")), (0, "Fixes #102\nFixes #103\nFixes #150"))
        self.assertIn("Issue の状態を読めなかった", self.err)
        self.assertIn("#102、#103、#150", self.err)
        out = self.fixes("--check", repo=("--repo", "o/r"))[1].splitlines()
        self.assertIn("Issue の状態を読めなかった", out[0])
        self.assertRegex(out[-1], r"^注意 Fixes: ")  # precheck が写す最後の行は、数の行のまま

    def test_an_issue_shared_with_an_unfixed_section_is_not_closed(self):
        # 同じ Issue から写した節が 2 つあり、片方がまだ直っていないうちは、閉じる行を出さない
        self.section("B-030", "同じ報告の、別の症状", source="Issue #102")
        self.bugs.set_fields(self.root, "B-027", {"状態": "修正済み"})
        self.assertEqual(self.fixes(), (0, ""))
        self.bugs.set_fields(self.root, "B-030", {"状態": "確認待ち"})
        self.assertEqual(self.fixes(), (0, "Fixes #102"))


if __name__ == "__main__":
    unittest.main()
