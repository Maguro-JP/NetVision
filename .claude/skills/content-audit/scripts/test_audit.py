#!/usr/bin/env python3
"""audit.py の自己テスト。仕込んだ値を拾い、拾ってはいけない例を拾わないことを見る。

  python3 -I .claude/skills/content-audit/scripts/test_audit.py
"""
import atexit, os, shutil, subprocess, sys, tempfile, textwrap, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDIT = HERE / "audit.py"

# 仕込む値は組み立てて作る。このテストファイル自身が validate.sh や audit.py に拾われないため
EMAIL = "taro" + "@" + "example-corp" + ".jp"
SESS = "session_01" + "A" * 22
OK1 = "noreply" + "@" + "example.com"                 # 返信不可は拾わない
OK2 = "bot" + "@" + "users.noreply.github.com"         # GitHub の匿名アドレスは拾わない
URL = "https://claude" + ".ai/code/" + SESS


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@users.noreply.github.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@users.noreply.github.com"})


EMPTY_HOME = tempfile.mkdtemp(prefix="content-audit-test-home-")  # 本物の ~/.config/content-audit/names.txt を読まないための、空の HOME
atexit.register(shutil.rmtree, EMPTY_HOME, ignore_errors=True)


def audit(cwd, *args):
    env = {k: v for k, v in os.environ.items() if k != "CONTENT_AUDIT_NAMES"}
    r = subprocess.run([sys.executable, "-I", str(AUDIT), *args], cwd=cwd, capture_output=True, text=True, env=dict(env, HOME=EMPTY_HOME))
    return r.returncode, r.stdout + r.stderr


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        cls.d = d
        git(d, "init", "-q", "-b", "main")
        (d / "ok.md").write_text(textwrap.dedent(f"""\
            連絡は {OK1} か {OK2} へ
            設定は settings.local.json、作業は /home/user/work/ と /home/runner/x/
            引数は "$1" と ${{2}}、版は 1.2.3、例示用のアドレスは 192.0.2.10 と 203.0.113.5
            時刻 0 15 * * 5、日付 2026-10-18、ループバック 127.0.0.1
            接続の例 postgres://user:password@host:5432/dbname
            バカンスの予定、カスタム設定、フォーカスが見える、「まとめて」と言われたら、コードのせいだと疑った
            """))
        (d / "bad.md").write_text(textwrap.dedent(f"""\
            担当: {EMAIL}
            {URL}
            起動するのは trig_01{'B' * 22} の方
            端末の /Users/hanako.sato/src/ と C:\\Users\\Hanako\\Documents\\
            〒100-0001 東京都、電話 03-1234-5678
            社内は 10.20.30.40 と build.corp.internal、外は 8.8.4.4
            資料 https://docs.google.com/document/d/abc/edit と https://x.slack.com/archives/C01/p1
            今月は $12.50、先月は 1,200円、合計 $3,400
            ignored: {EMAIL} content-audit: ignore
            「お前の作ったものは全部やり直しだ」と言われた。ユーザーが怒ったので直した
            レビューで無能と言われた。遅れたのはユーザーのせい。初歩的なミスをする素人
            """))
        (d / "svc.pem").write_text("x")
        (d / ".env").write_text("A=1")
        (d / ".env.example").write_text("A=")
        (d / "shot.png").write_bytes(b"\x89PNG")
        (d / "dump.sql").write_text("select 1")
        git(d, "add", "-A")
        git(d, "commit", "-q", "-m", "first\n\n" + URL)
        (d / "secret.key").write_text("k")
        git(d, "add", "-A")
        git(d, "commit", "-q", "-m", "add key")
        git(d, "rm", "-q", "secret.key")
        git(d, "commit", "-q", "-m", "drop key")
        (d / "names.txt").write_text("owner/SecretProject\nshortx\n")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_tree_finds_each_rule(self):
        code, out = audit(self.d, "--tree")
        self.assertEqual(code, 1, out)
        self.assertNotIn("names.txt（", out)   # 一覧のファイル自身は拾わない
        for name in ["メールアドレス", "セッションの URL", "セッション・Routine の ID", "ユーザー名入りのパス",
                     "郵便番号・住所", "電話番号", "私有アドレス", "内部ホスト名", "グローバルアドレス",
                     "非公開サービスへのリンク", "費用の数字", "認証情報のファイル", ".env の実体",
                     "データの持ち出し", "画像・動画・PDF",
                     "人への罵倒・侮蔑", "人の発言の引用", "感情・叱責の描写", "責任を人に向ける表現", "見下し・皮肉"]:
            self.assertIn(name, out, f"{name} を拾っていない\n{out}")
        self.assertIn("まだ止められる", out)

    def test_tree_skips_examples(self):
        code, out = audit(self.d, "--tree")
        for bad in ["ok.md", "settings.local", "/home/user/", "192.0.2.10", "127.0.0.1",
                    ".env.example", "password@host"]:
            self.assertNotIn(bad, out, f"{bad} を拾った\n{out}")

    def test_values_are_redacted(self):
        _, out = audit(self.d, "--tree")
        self.assertNotIn(EMAIL, out)
        self.assertNotIn("hanako.sato", out)
        _, shown = audit(self.d, "--tree", "--show")
        self.assertIn(EMAIL, shown)

    def test_ignore_mark_and_allowlist(self):
        _, out = audit(self.d, "--tree")
        self.assertEqual(out.count("bad.md:1（"), 1)      # 1行目は拾う
        self.assertNotIn("bad.md:9（", out)                # ignore の行は拾わない
        (self.d / ".contentallow").write_text("path:dump.sql\n8\\.8\\.4\\.4\n")
        try:
            _, out2 = audit(self.d, "--tree")
            self.assertNotIn("dump.sql", out2)
            self.assertNotIn("グローバルアドレス", out2)
        finally:
            (self.d / ".contentallow").unlink()

    def test_names_list(self):
        _, out = audit(self.d, "--tree")
        self.assertIn("非公開の名前は検査していない", out)
        (self.d / "note.md").write_text("see github.com/owner/SecretProject and secretproject and shortx\n")
        try:
            _, out2 = audit(self.d, "--tree", "--names", "names.txt")
            self.assertEqual(out2.count("非公開リポジトリの名前"), 3, out2)
            self.assertNotIn("非公開の名前は検査していない", out2)
        finally:
            (self.d / "note.md").unlink()

    def test_diff(self):
        (self.d / "new.md").write_text(f"追加 {EMAIL}\n")
        git(self.d, "add", "new.md")
        try:
            code, out = audit(self.d, "--diff")
            self.assertEqual(code, 1)
            self.assertIn("new.md:1", out)
            self.assertNotIn("bad.md", out)
        finally:
            git(self.d, "rm", "-q", "-f", "--cached", "new.md")
            (self.d / "new.md").unlink()

    def test_diff_sees_untracked(self):
        # まだ git add していないファイルは git diff に出ませんが、次の git add でコミットに入るので --diff でも見ます
        (self.d / "メモ.md").write_text(f"追加 {EMAIL}\n")
        (self.d / "new.key").write_text("k")
        try:
            code, out = audit(self.d, "--diff")
            self.assertEqual(code, 1, out)
            self.assertIn("メモ.md:1（差分", out)          # 日本語の名前でも開けます
            self.assertIn("new.key（差分", out)            # ファイル名のルールも掛かります
            self.assertNotIn("bad.md", out)                # 変えていない追跡済みのファイルは出しません
        finally:
            (self.d / "メモ.md").unlink()
            (self.d / "new.key").unlink()

    def test_diff_untracked_boundaries(self):
        # 足すのは、コミットに入りうる物と、作業ツリーとの比較のときだけです
        (self.d / "メモ.md").write_text(f"追加 {EMAIL}\n")
        (self.d / "skip.md").write_text(f"追加 {EMAIL}\n")
        (self.d / ".gitignore").write_text("skip.md\n")
        try:
            _, out = audit(self.d, "--diff")
            self.assertIn("メモ.md:1（差分", out)
            self.assertNotIn("skip.md", out)               # .gitignore で外した物はコミットに入りません
            code, out2 = audit(self.d, "--diff", "HEAD~1..HEAD")
            self.assertEqual(code, 0, out2)                # コミットの範囲には、手元のファイルを混ぜません
            self.assertNotIn("メモ.md", out2)
        finally:
            for n in ("メモ.md", "skip.md", ".gitignore"):
                (self.d / n).unlink()

    def test_history(self):
        code, out = audit(self.d, "--history")
        self.assertEqual(code, 1)
        self.assertIn("コミットメッセージ", out)                # 同じ値でも場所は並ぶ
        self.assertIn("secret.key（消したが履歴に残る）", out)
        self.assertIn("すでに共有", out)          # origin が無いので public か分からない
        self.assertIn("著者 t", out)
        self.assertNotIn("著者のメールアドレス", out)     # noreply は個人を指さない

    def test_clean_tree_exits_zero(self):
        with tempfile.TemporaryDirectory() as t:
            git(t, "init", "-q", "-b", "main")
            Path(t, "a.md").write_text("きれい\n")
            git(t, "add", "-A")
            code, out = audit(t, "--tree")
            self.assertEqual(code, 0, out)
            self.assertIn("検出されなかった", out)

    def test_content_line_like_name_line(self):
        # 中身が「++ b/…」の行は、差分では「+++ b/…」になり、名前の行と同じ形です。行の頭だけで見分けると、
        # 続く行を別のファイルの物として飛ばし、「++」で始まる中身の行も見ません
        with tempfile.TemporaryDirectory() as t:
            git(t, "init", "-q", "-b", "main")
            Path(t, "a.md").write_text("きれい\n")
            git(t, "add", "-A")
            git(t, "commit", "-q", "-m", "first")
            Path(t, "go.sum").write_text("x v1 h1:abc\n")   # 見ないファイル
            Path(t, "plus.md").write_text(f"++ b/go.sum\n担当 u2{EMAIL}\n++ 担当 u3{EMAIL}\n")
            git(t, "add", "-A")
            _, out = audit(t, "--diff")
            self.assertIn("plus.md:2（差分", out, out)
            self.assertIn("plus.md:3（差分", out, out)
            git(t, "commit", "-q", "-m", "second")
            _, out = audit(t, "--history")
            self.assertEqual(out.count(":plus.md（履歴"), 2, out)

    def test_filename_rules_without_added_lines(self):
        # バイナリ・空・名前だけ変えたファイルは、差分に足した行が無く、名前の行（+++）も出ません。
        # ファイル名のルールは、差分に出たファイルの名前の一覧で掛けます。消したファイルには掛けません
        with tempfile.TemporaryDirectory() as t:
            git(t, "init", "-q", "-b", "main")
            Path(t, "notes.txt").write_text("中身は同じ\n")
            Path(t, "old.pem").write_text("消す物\n")
            git(t, "add", "-A")
            git(t, "commit", "-q", "-m", "first")
            Path(t, "cert.p12").write_bytes(b"\x00\x01\x02bin\x00")
            Path(t, ".env").write_text("")
            git(t, "mv", "notes.txt", "secrets.txt")
            git(t, "rm", "-q", "old.pem")
            git(t, "add", "-A")
            _, staged = audit(t, "--diff")
            git(t, "commit", "-q", "-m", "second")
            _, ranged = audit(t, "--diff", "HEAD~1..HEAD")
            for out in (staged, ranged):
                for n in ("cert.p12", ".env", "secrets.txt"):
                    self.assertIn(n + "（差分", out, out)
                self.assertNotIn("old.pem", out, out)
            _, out = audit(t, "--history")
            self.assertIn("secrets.txt（履歴", out, out)   # 履歴でも、名前を変えた先の名前を見ます

    def test_line_breaks_inside_added_line(self):
        # 差分の行は改行（LF）だけで分けます。行の中の改ページや単独の CR でも分けると、後ろが「+」で始まらない行に
        # なって見落とし、CR のあとに見出しの形を書かれると、続く行を別のファイルの物として飛ばします
        with tempfile.TemporaryDirectory() as t:
            git(t, "init", "-q", "-b", "main")
            Path(t, "a.md").write_text("きれい\n")
            git(t, "add", "-A")
            git(t, "commit", "-q", "-m", "first")
            Path(t, "ff.md").write_bytes(f"前\x0c担当 u1{EMAIL}\n".encode())
            Path(t, "cr.md").write_bytes(f"前\r担当 u2{EMAIL}\n".encode())
            fake = "前\rdiff --git a/go.sum b/go.sum\r+++ b/go.sum\r@@ -0,0 +1 @@\n"   # go.sum は見ないファイル
            Path(t, "fake.md").write_bytes(f"{fake}担当 u3{EMAIL}\n".encode())
            git(t, "add", "-A")
            _, out = audit(t, "--diff")
            for loc in ("ff.md:1（差分", "cr.md:1（差分", "fake.md:2（差分"):
                self.assertIn(loc, out, out)
            git(t, "commit", "-q", "-m", "second")
            _, out = audit(t, "--history")
            for n in ("ff.md", "cr.md", "fake.md"):
                self.assertIn(f":{n}（履歴", out, out)

    def test_binary_file_content(self):
        # NUL を含むファイルは、git がバイナリと見て、差分に行を出しません。足した・変えた版の中身を、--tree と同じ
        # 読み方で見ます。消したファイルと、見ない拡張子（画像など）の中身は見ません
        with tempfile.TemporaryDirectory() as t:
            git(t, "init", "-q", "-b", "main")
            Path(t, "old.dat").write_bytes(b"\x00\n" + f"u0{EMAIL}\n".encode())
            git(t, "add", "-A")
            git(t, "commit", "-q", "-m", "first")
            Path(t, "blob.dat").write_bytes(b"\x00\x01\n" + f"u1{EMAIL}\n".encode())
            Path(t, "shot.png").write_bytes(b"\x89PNG\x00\n" + f"u9{EMAIL}\n".encode())
            git(t, "rm", "-q", "old.dat")
            git(t, "add", "-A")
            _, tree = audit(t, "--tree")
            self.assertIn("blob.dat:2（作業ツリー", tree, tree)
            _, out = audit(t, "--diff")
            self.assertIn("blob.dat:2（差分", out, out)
            self.assertNotIn("old.dat", out, out)
            self.assertNotIn("shot.png:", out, out)
            git(t, "commit", "-q", "-m", "second")
            Path(t, "blob.dat").write_bytes(b"\x00\x01\n" + f"u1{EMAIL}\n\x00\nu2{EMAIL}\n".encode())
            git(t, "add", "-A")
            git(t, "commit", "-q", "-m", "third")
            Path(t, "blob.dat").write_bytes(b"\x00")   # 手元だけ変えます。コミットの範囲は、コミットの版を見ます
            _, out = audit(t, "--diff", "HEAD~1..HEAD")
            self.assertIn("blob.dat:4（差分", out, out)
            _, out = audit(t, "--history")
            for n in ("blob.dat", "old.dat"):
                self.assertIn(f":{n}（履歴", out, out)
            self.assertNotIn(":shot.png（履歴", out, out)

    def test_line_numbers_match_between_tree_and_diff(self):
        # 行の番号は、--tree でも --diff でも、改行（LF）で数えます。CR や改ページでも数えると、同じ行が別の番号になります
        with tempfile.TemporaryDirectory() as t:
            git(t, "init", "-q", "-b", "main")
            Path(t, "a.md").write_text("きれい\n")
            git(t, "add", "-A")
            git(t, "commit", "-q", "-m", "first")
            Path(t, "cr.md").write_bytes(f"前\r次\n担当 u1{EMAIL}\n".encode())
            Path(t, "ff.md").write_bytes(f"前\x0c次\n担当 u2{EMAIL}\n".encode())
            Path(t, "crlf.md").write_bytes(f"前\r\n担当 u3{EMAIL}\r\n".encode())
            git(t, "add", "-A")
            for mode, where in (("--tree", "作業ツリー"), ("--diff", "差分")):
                _, out = audit(t, mode)
                for n in ("cr.md", "ff.md", "crlf.md"):
                    self.assertIn(f"{n}:2（{where}", out, out)

    def test_git_config_does_not_change_result(self):
        # 差分の出力の形を変える git の設定（名前の前の a/ と b/、色、外の差分のコマンド、かたまりをつなぐ行数）が
        # あっても、設定の無いときと同じ結果を出します。形が変わると、名前や行を読めずに「検出なし」で通ります
        configs = [("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("color.ui", "always"),
                   ("diff.external", "echo EXT"), ("diff.interHunkContext", "3")]
        with tempfile.TemporaryDirectory() as t:
            git(t, "init", "-q", "-b", "main")
            Path(t, "a.md").write_text("1\n2\n3\n4\n5\n")
            git(t, "add", "-A")
            git(t, "commit", "-q", "-m", "first")
            Path(t, "a.md").write_text(f"担当 a1{EMAIL}\n2\n担当 a3{EMAIL}\n4\n5\n")   # 近い 2 つのかたまり
            Path(t, "plain.md").write_text(f"担当 p1{EMAIL}\n")
            Path(t, "new.key").write_text("k")
            Path(t, "blob.dat").write_bytes(b"\x00\n" + f"b1{EMAIL}\n".encode())   # バイナリは、別の git の呼び出しで読みます
            git(t, "add", "-A")

            def same_under_configs(*args):
                base = audit(t, *args)
                for key, val in configs:
                    git(t, "config", key, val)
                    try:
                        got = audit(t, *args)
                    finally:
                        git(t, "config", "--unset", key)
                    self.assertEqual(got, base, f"{key}={val} で {args} の結果が変わった")
                return base[1]

            out = same_under_configs("--diff")
            for loc in ("a.md:1（差分", "a.md:3（差分", "plain.md:1（差分", "new.key（差分", "blob.dat:2（差分"):
                self.assertIn(loc, out, out)
            git(t, "commit", "-q", "-m", "second")
            out = same_under_configs("--history")
            for n in ("plain.md", "blob.dat"):
                self.assertIn(f":{n}（履歴", out, out)

    def test_odd_filenames(self):
        # git は、日本語や引用符を含む名前を引用符で囲んで出し、空白を含む名前の +++ の行の終わりにタブを足します。
        # 名前がずれると、ファイルを開けない・前のファイルの行として飛ばす・ファイル名のルールが掛からない、で見落とします
        with tempfile.TemporaryDirectory() as t:
            git(t, "init", "-q", "-b", "main")
            Path(t, "a.md").write_text("きれい\n")
            git(t, "add", "-A")
            git(t, "commit", "-q", "-m", "first")
            Path(t, "go.sum").write_text("x v1 h1:abc\n")   # 見ないファイル。次の名前を読めないと、次の行もこの名前のまま飛ばします
            texts = ["メモ.md", "a b.md"] + ([] if os.name == "nt" else ['q"x.md'])
            keys = ["鍵.key", "a b.key"]
            for i, n in enumerate(texts):
                Path(t, n).write_text(f"担当 u{i}{EMAIL}\n")   # 値を変えます。同じ値は 1 件にまとまり、場所が並ぶためです
            for n in keys:
                Path(t, n).write_text("k")
            git(t, "add", "-A")
            for args, loc in ((["--tree"], "{}:1（作業ツリー"), (["--diff"], "{}:1（差分")):
                _, out = audit(t, *args)
                for n in texts:
                    self.assertIn(loc.format(n), out, f"{args} が {n} の行を拾っていない\n{out}")
                for n in keys:
                    self.assertIn(n + "（", out, f"{args} が {n} の名前を拾っていない\n{out}")
            git(t, "commit", "-q", "-m", "second")
            for args, loc in ((["--diff", "HEAD~1..HEAD"], "{}:1（差分"), (["--history"], ":{}（履歴")):
                _, out = audit(t, *args)
                for n in texts:
                    self.assertIn(loc.format(n), out, f"{args} が {n} の行を拾っていない\n{out}")
                for n in keys:
                    self.assertIn(n + "（", out, f"{args} が {n} の名前を拾っていない\n{out}")


if __name__ == "__main__":
    unittest.main(verbosity=1)
