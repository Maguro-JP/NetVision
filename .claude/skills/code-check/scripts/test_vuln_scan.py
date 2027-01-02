#!/usr/bin/env python3
"""vuln_scan.py を、作った中身で確かめる。悪い例は文字列を分けて書き、このファイル自身が検査に引っかからないようにする。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vuln_scan  # noqa: E402
from common import changed, is_test, tracked  # noqa: E402


def ids(findings):
    return sorted({f.id for f in findings})


def v02(name, src):
    """V02（シェルを通すコマンド）の検出の重さ。"""
    return [f.sev for f in vuln_scan.scan_text(name, src) if f.id == "V02"]


class Patterns(unittest.TestCase):
    def test_python_bad(self):
        src = "\n".join([
            "import subprocess, pickle, yaml, hashlib, random, tempfile",
            "subprocess.run(f'ls {d}', sh" + "ell=True)",
            "pickle." + "loads(data)",
            "yaml." + "load(s)",
            "requests.get(u, ver" + "ify=False)",
            "p = tempfile.mk" + "temp()",
            "cur.execute(f'SELECT * FROM t WHERE id = {uid}')",
            "app.run(de" + "bug=True)",
            "os.chmod(p, 0o" + "777)",
            "try:", "    x()", "except:", "    pass",
        ])
        f = vuln_scan.scan_text("a.py", src)
        got = ids(f)
        for want in ("V02", "V03", "V04", "V05", "V07", "V10", "V11", "V16", "V17"):
            self.assertIn(want, got, want)
        self.assertTrue(all(x.sev in ("重大", "注意") for x in f))

    def test_python_ok(self):
        src = "\n".join(["import subprocess, yaml, hashlib, secrets", "subprocess.run(['ls', d])", "yaml.safe_load(s)", "h = hashlib.sha256(b).hexdigest()",
                         "t = secrets.token_hex(16)", "print('Enter password:')", "cur.execute('SELECT * FROM t WHERE id = ?', (uid,))"])
        self.assertEqual(vuln_scan.scan_text("a.py", src), [])

    def test_weak_hash_marked_not_for_security_is_not_high(self):
        """usedforsecurity=False の md5/sha1 は、近くに key などの語があっても重大にしない。鍵やパスワードの用途は重大のまま。"""
        ok = "key = hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()"
        bad = "key = hashlib.sha1(text.encode()).hexdigest()"
        self.assertEqual([f.sev for f in vuln_scan.scan_text("a.py", ok) if f.id == "V08"], ["注意"])
        self.assertEqual([f.sev for f in vuln_scan.scan_text("a.py", bad) if f.id == "V08"], ["重大"])

    def test_yaml_load_with_nested_call_and_safe_loader_is_ok(self):
        # 引数の中の呼び出しの ) で先読みが止まり、後ろの SafeLoader を見失って誤検出していた
        for src in ("yaml." + "load(fetch(), Loader=SafeLoader)",
                    "yaml." + "load(fetch(), Loader=yaml.CSafeLoader)",
                    "yaml." + "load(open(p).read(), Loader=BaseLoader)"):
            self.assertEqual(vuln_scan.scan_text("a.py", src), [], src)

    def test_yaml_load_unsafe_still_flagged(self):
        for src in ("yaml." + "load(fetch())",
                    "yaml." + "load(s, Loader=FullLoader)",
                    "yaml." + "load(s)"):
            self.assertIn("V04", ids(vuln_scan.scan_text("a.py", src)), src)

    def test_js_bad(self):
        src = "\n".join(["el.inner" + "HTML = user", "ev" + "al(code)", "exec(`rm ${p}`)", "const h = { rejectUnauthorized: fal" + "se }"])
        got = ids(vuln_scan.scan_text("a.js", src))
        for want in ("V14", "V01", "V02", "V05"):
            self.assertIn(want, got, want)

    def test_js_ok(self):
        src = "\n".join(["el.textContent = user", "el.innerHTML = ''", "JSON.parse(s)", "execFile('ls', [p])"])
        self.assertEqual(vuln_scan.scan_text("a.js", src), [])

    def test_shell_with_a_variable_is_high(self):
        # 同じ行の組み立ての記号（f-string、+）だけで重大を決めていて、組み立てた変数を渡す形が注意で止まっていた（B-027）。
        # 重大だけを差し込む code_nudge が黙るので、コマンドが決まった文字列でなければ重大にする（Bandit の B602、B605 と同じ分け方）
        k = "sh" + "ell=True"
        for src in ("subprocess.run(cmd, " + k + ")",
                    "subprocess.run(\n    cmd,\n    " + k + ",\n)",  # 整形で行が分かれた形。コマンドは shell=True の行に無い
                    chr(0xFEFF) + "import subprocess\nsubprocess.run(cmd, " + k + ")",  # 先頭に BOM のあるファイル（Windows で保存した物）
                    "subprocess.run(args=cmd, " + k + ")",
                    "os.sys" + "tem(cmd)"):
            self.assertEqual(v02("a.py", src), ["重大"], src)

    def test_shell_passed_as_a_variable_is_found(self):
        # shell=True の字面だけを見ていて、shell=use_shell のように変数で渡す形が何も出なかった（B-035）。Bandit の B602 は変数でも見る
        for src in ("subprocess.run(cmd, shell=use_shell)",
                    "subprocess.run(\n    cmd,\n    shell=self.use_shell,\n)"):
            self.assertEqual(v02("a.py", src), ["重大"], src)
        self.assertEqual(v02("a.py", "subprocess.run('ls -l', shell=use_shell)"), ["注意"])  # 決まった文字列は注意のまま

    def test_shell_variable_that_is_not_a_call_is_not_found(self):
        # 呼び出しではない形（引数の既定値）と、シェルを通さない値は出さない
        for src in ("def sh(cmd, shell=use_shell):\n    return cmd",
                    "subprocess.run(cmd, shell=False)",
                    "subprocess.run(cmd, shell=None)"):
            self.assertEqual(v02("a.py", src), [], src)

    def test_shell_with_a_fixed_string_stays_low(self):
        # 決まった文字列には注入の口が無いので、注意のまま（重大に上げると、直す所の無い行で PR の前の確認が止まる）
        k = "sh" + "ell=True"
        for src in ("subprocess.run('ls -l', " + k + ")",
                    'subprocess.run("git log --oneline "\n               "| head -5", ' + k + ")",  # 並べて書いた 1 つの決まった文字列
                    "os.sys" + "tem('ls -l')",
                    "def sh(cmd, " + k + "):\n    return cmd"):  # 引数の既定値。呼び出しではない
            self.assertEqual(v02("a.py", src), ["注意"], src)

    def test_js_exec_with_a_variable_is_high_only_for_child_process(self):
        # 同じ見逃しが JS にもあった。RegExp や DB の exec と名前が同じなので、child_process を読み込む行にある名前の exec だけを重大にする
        head = "const cp = require('child_process')\nconst { exec, execSync } = require('child_process')\n"
        for call in ("exec(cmd, cb)", "execSync(cmd)", "cp.exec(cmd)"):
            self.assertEqual(v02("a.js", head + call), ["重大"], call)
        for call in ("exec(`ls -l`)", "const m = re.exec(line)", "return $exec(regex, s) !== null"):
            self.assertEqual(v02("a.js", head + call), ["注意"], call)
        self.assertEqual(v02("a.js", "const m = re.exec(line)\ndb.exec(sql)"), ["注意", "注意"])  # child_process の無いファイル

    def test_js_exec_shapes_the_first_pattern_missed(self):
        # 引用符で始まる引数（文字列と変数をつないだ形）、複数行の呼び出し、const { exec } = cp の 2 段の取り出し、複数行の import は、重大にする
        cp = "const cp = require('child_process')\n"
        for src in ("const { exec } = require('child_process')\nexec('rm -rf ' + p)",
                    "const { exec } = require('child_process')\nexec(\"rm -rf \" + p, cb)",
                    "const { exec } = require('child_process')\nexec(\n  cmd\n)",
                    "const { exec } = require('child_process')\nexec(\n  'rm -rf ' + p\n)",
                    cp + "const { exec } = cp\nexec(cmd)",
                    "import {\n  exec,\n  spawn,\n} from 'child_process'\nexec(cmd)",
                    "const {\n  exec,\n} = require('child_process')\nexec(cmd)"):
            self.assertEqual(v02("a.js", src), ["重大"], src)
        # 決まった文字列と、child_process と分からない exec は、注意のまま
        for src in ("const { exec } = require('child_process')\nexec('ls -l')",
                    "const { exec } = require('child_process')\nexec('a' + 'b')",
                    "db.exec('SELECT ' + x)"):
            self.assertEqual(v02("a.js", src), ["注意"], src)

    def test_js_exec_of_a_regex_literal_is_not_child_process(self):
        # 正規表現のリテラルの .exec( は RegExp の物。リテラルの中の記号を、文字列の組み立てと読んで重大にしていた（B-119）
        head = "const { exec, execSync } = require('child_process')\n"
        for call in (r"const item = /^\s*-\s+(.*)$/.exec(line);", "const m = /(a+)$/i.exec(line)", "while ((m = /[/'\"]+(.*)$/gm.exec(text))) {",
                     "return /a$/.exec(`${x}`)", "const f = (s) => /a\\/b$/u.exec(s)", "/a$/.exec(x) || /b$/.exec(x)"):
            for src in (call, head + call):
                self.assertEqual(v02("a.js", src), [], src)
        # 本物の exec は重大のまま。同じ行の前に正規表現の .exec( があっても、割り算とコメントの / が前にあっても見逃さない
        for call in ("exec('rm -rf ' + p)", "exec(`rm ${p}`)", "execSync(\"rm \" + p)", "if (/^a$/.exec(p)) exec('rm -rf ' + p)",
                     "/a/.exec(p); execSync(`rm ${p}`)", "x = a / b / exec(`rm ${p}`)", "x = a /b/g.exec(`rm ${p}`)", "cp /* a */.exec(`rm ${p}`)"):
            self.assertEqual(v02("a.js", head + call), ["重大"], call)
        self.assertEqual(v02("a.js", head + "const m = re.exec(line)"), ["注意"])  # 変数に入れた正規表現は、これまでの判定のまま

    def test_js_exec_of_a_regex_variable_is_not_severe(self):
        # 同じファイルで正規表現を入れた変数の .exec( は RegExp の物。引数がテンプレートや連結でも、重大にしない（重大は precheck を止める）
        head = "const { exec } = require('child_process')\n"
        for src in ("const re = /x/;\nconst m = re.exec(`a${x}`);", "const re = new RegExp(p)\nre.exec(a + b)", "let re: RegExp = /a/\nre.exec(`${x}`)",
                    "var re = RegExp('a')\nwhile ((m = re.exec(s + t))) {}"):
            self.assertEqual(v02("a.ts", src), ["注意"], src)
            self.assertEqual(v02("a.ts", head + src), ["注意"], src)
        # 正規表現と分からない持ち主と、child_process の物は、これまでどおり重大
        for src in ("const cp = require('child_process')\ncp.exec(`rm ${p}`)", "const re = /x/\n" + head + "exec(`rm ${p}`)",
                    "const re = /x/\nshell.exec(`rm ${p}`)", "const cp = /x/\ncp = require('child_process')\ncp.exec(`rm ${p}`)",
                    "const n = a / b\n" + head + "n.exec(`rm ${p}`)"):
            self.assertEqual(v02("a.js", src), ["重大"], src)

    def test_a_long_line_ends_in_seconds(self):
        # 1 行が数十万文字の配布物でも、数秒で終わる。間を空けて 2 つを探す型は、始まりの語の数 × 行の長さの時間がかかり、終わらなかった
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "sql.js").write_text("x=a+b;" * 60000 + "\n", encoding="utf-8")
            (Path(d) / "sql.py").write_text("x = a + b; " * 40000 + "\n", encoding="utf-8")
            (Path(d) / "http.js").write_text("fetch(u);" * 50000 + "\n", encoding="utf-8")
            (Path(d) / "curl.js").write_text("curl(x);" * 50000 + "\n" + "git push x; " * 30000 + "\n", encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(HERE / "vuln_scan.py"), "--regex", d], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout[-300:] + r.stderr[-300:])
        # 長い行の中でも、SQL の近くの組み立ては重大のまま。同じ行でも遠く（2,000 文字より先）の組み立ては、その SQL の物と見ない
        pad = "x=1;" * 50000
        self.assertIn("V10", ids(vuln_scan.scan_text("a.js", pad + "db.query('SELECT * FROM t WHERE id = ' + id);" + pad)))
        self.assertIn("V10", ids(vuln_scan.scan_text("a.js", "const q = `SELECT * FROM t WHERE id = ${id}`")))
        self.assertIn("V10", ids(vuln_scan.scan_text("a.py", "q = 'SELECT * FROM t WHERE id = %s' % uid")))
        self.assertIn("V10", ids(vuln_scan.scan_text("a.py", "q = base + ' AND x = 1'; cur.execute('DELETE FROM t WHERE id = 1')")))
        self.assertNotIn("V10", ids(vuln_scan.scan_text("a.js", "db.query('SELECT * FROM t WHERE id = ?', [id]);" + pad + "y = a + b;")))
        self.assertNotIn("V10", ids(vuln_scan.scan_text("a.js", "db.query('SELECT * FROM t WHERE id = ?', [id])")))
        # 間に上限を付けた型も、ふつうの行では今までどおり拾う
        self.assertIn("V06", ids(vuln_scan.scan_text("a.py", "r = requests.get(base, params=p) or requests.get('http://api.example.jp/x')")))
        self.assertIn("V05", ids(vuln_scan.scan_text("a.py", "os.system('curl " + "-H x " * 50 + "-k https://example.jp')")))
        self.assertIn("V19", ids(vuln_scan.scan_text("a.py", "run('git commit -m x " + "-m y " * 50 + "--no-verify')")))

    def test_ignore_marker(self):
        src = "subprocess.run(cmd, sh" + "ell=True)  # code-check: ignore"
        self.assertEqual(vuln_scan.scan_text("a.py", src), [])
        self.assertEqual(vuln_scan.scan_text("test_a.py", "ev" + "al(x)", test=True), [])

    def test_hardcoded_secret(self):
        src = "api_key = 'sk-live-" + "0123456789abcdef'"  # secret-leak-check: ignore
        self.assertIn("V20", ids(vuln_scan.scan_text("c.py", src)))
        self.assertEqual(vuln_scan.scan_text("c.py", "api_key = os.environ['API_KEY']"), [])


class Repo(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.root = Path(self.d)
        subprocess.run(["git", "init", "-q"], cwd=self.d, check=True)
        (self.root / "ok.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "bad.js").write_text("ev" + "al(x)\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.d, check=True)
        subprocess.run(["git", "-c", "user.email=t@users.noreply.github.com", "-c", "user.name=t", "commit", "-q", "-m", "init"], cwd=self.d, check=True)

    def test_tracked_skips_node_modules(self):
        self.assertEqual(tracked(self.root), ["ok.py"])

    def test_changed_sees_new_file(self):
        (self.root / "new.py").write_text("y = 2\n", encoding="utf-8")
        self.assertIn("new.py", changed(self.root, "HEAD"))

    def changed_files_keep_their_own_names(self, names):
        # git は、日本語や引用符のある名前に引用符を付け、空白のある名前の差分の行にタブを付けて出す。そのまま読むと、
        # その名前のファイルは無いので、変えたファイルが検査から黙って抜け、変えた行も分からなくなる
        from common import changed_lines
        tracked_names, new_names = names[:-1], names[-1:]
        for n in tracked_names:
            try:
                (self.root / n).write_text("x = 1\n", encoding="utf-8")
            except OSError:
                self.skipTest(f"この環境では {n!r} という名前のファイルを作れない")
        subprocess.run(["git", "add", "-A"], cwd=self.d, check=True)
        subprocess.run(["git", "-c", "user.email=t@users.noreply.github.com", "-c", "user.name=t", "commit", "-q", "-m", "names"], cwd=self.d, check=True)
        for n in tracked_names:
            (self.root / n).write_text("x = 1\ny = 2\n", encoding="utf-8")  # 追跡していて変えた
        for n in new_names:
            (self.root / n).write_text("z = 3\n", encoding="utf-8")  # まだ追跡していない
        try:  # UTF-8 でない名前が 1 つあっても、そこで落ちずに、ほかのファイルを見る
            with open(os.path.join(os.fsencode(self.d), b"bad\xff.py"), "wb") as f:
                f.write(b"w = 4\n")
        except (OSError, ValueError):
            pass  # この環境では、その名前のファイルを作れない
        self.assertEqual(changed(self.root, "HEAD"), sorted(names))
        self.assertEqual(changed_lines(self.root, "HEAD"), {n: {2} for n in tracked_names})

    def test_changed_sees_files_with_japanese_names_or_spaces(self):
        self.changed_files_keep_their_own_names(["計算.py", "a b.py", "計算 2.py", "道具.py"])

    def test_changed_sees_files_with_a_quote_or_a_backslash(self):
        self.changed_files_keep_their_own_names(['q"uote.py', "back\\slash.py", 'new"quote.py'])

    def test_changed_lines_keep_their_file_after_a_line_that_looks_like_a_name_line_and_under_git_settings(self):
        # 足した行の中身が「++ b/…」で始まると、差分では名前の行（+++ b/…）と同じ形になる。行の頭だけで見分けると、後ろの
        # かたまりの行を、中身に書かれた名前に付ける（変えた行の重大が「前からある行」の注意に落ちる）。diff.noprefix などの
        # 設定があると、名前の前の字が変わって、名前の行を 1 つも読めない
        from common import changed_lines
        lines = [f"v{i} = {i}" for i in range(1, 9)]
        (self.root / "a.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.d, check=True)
        subprocess.run(["git", "-c", "user.email=t@users.noreply.github.com", "-c", "user.name=t", "commit", "-q", "-m", "a"], cwd=self.d, check=True)
        lines[1], lines[6] = "++ b/other.py", "v7 = 70"  # 2 行目と 7 行目。離れているので、別のかたまりになる
        (self.root / "a.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
        for conf in (None, "diff.noprefix", "diff.mnemonicPrefix"):
            with self.subTest(conf=conf):
                if conf:
                    subprocess.run(["git", "config", conf, "true"], cwd=self.d, check=True)
                got = changed_lines(self.root, "HEAD")
                if conf:
                    subprocess.run(["git", "config", "--unset", conf], cwd=self.d, check=True)
                self.assertEqual(got, {"a.py": {2, 7}})

    def test_is_test(self):
        self.assertTrue(is_test("tests/test_x.py"))
        self.assertTrue(is_test("a/b.test.ts"))
        self.assertFalse(is_test("src/app.py"))

    def test_cli_runs(self):
        (self.root / "bad.py").write_text("import os\nos.sys" + "tem('rm -rf ' + p)\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.d, check=True)  # 追跡している物だけ見るので足す
        env = dict(os.environ, CODE_CHECK_NO_TOOLS="1")  # ツールを隠し、正規表現の補いで動くことを見る
        r = subprocess.run([sys.executable, str(HERE / "vuln_scan.py"), self.d, "--no-ruff"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("V02", r.stdout)
        self.assertIn("無し bandit", r.stdout)
        self.assertIn("不具合や脆弱性: 重大 1", r.stdout)

    def test_diff_mode_only_blocks_on_changed_lines(self):
        bad = "import os\nos.sys" + "tem('rm -rf ' + p)\nx = 1\n"
        (self.root / "old.py").write_text(bad, encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.d, check=True)
        subprocess.run(["git", "-c", "user.email=t@users.noreply.github.com", "-c", "user.name=t", "commit", "-q", "-m", "old"], cwd=self.d, check=True)
        env = dict(os.environ, CODE_CHECK_NO_TOOLS="1")
        (self.root / "old.py").write_text(bad.replace("x = 1", "x = 2"), encoding="utf-8")  # 悪い行には触らない
        r = subprocess.run([sys.executable, str(HERE / "vuln_scan.py"), self.d, "--diff", "HEAD"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("前からある行", r.stdout)
        (self.root / "old.py").write_text(bad + "os.sys" + "tem('ls ' + q)\n", encoding="utf-8")  # 新しい悪い行
        r = subprocess.run([sys.executable, str(HERE / "vuln_scan.py"), self.d, "--diff", "HEAD"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("old.py:4", r.stdout)

    def test_ruff_shell_severity_follows_command(self):
        """決まった文字列の shell=True は、ruff でも bandit と正規表現と同じく注意。組み立てた文字列は重大。入っているツールで重さを変えない。"""
        import tools
        if not tools.find("ruff"):
            self.skipTest("ruff が無い")
        (self.root / "fixed.py").write_text("import subprocess\nsubprocess.run('/bin/ls -la', sh" + "ell=True)\n", encoding="utf-8")
        (self.root / "dyn.py").write_text("import subprocess\nsubprocess.run('ls ' + p, sh" + "ell=True)\n", encoding="utf-8")
        found = {f.path: f.sev for f in vuln_scan.ruff_findings(self.root, ["fixed.py", "dyn.py"]) if f.id == "S602"}
        self.assertEqual(found, {"fixed.py": "注意", "dyn.py": "重大"})

    def test_ruff_matches_bandit_medium(self):
        """bandit が重大（MEDIUM）にする mktemp（B306）と XML の読み込み（B314）は、ruff の S306・S314 でも重大。入っているツールで重さを変えない。"""
        import tools
        if not (tools.find("ruff") and tools.find("bandit")):
            self.skipTest("ruff と bandit が無い")
        (self.root / "m.py").write_text("import tempfile\nimport xml.etree.ElementTree as ET\ntempfile.mktemp()\nET.parse(f)\n", encoding="utf-8")
        r = {(f.id, f.sev) for f in vuln_scan.ruff_findings(self.root, ["m.py"])}
        b = {(f.id, f.sev) for f in vuln_scan.bandit_findings(self.root, ["m.py"])}
        self.assertIn(("B306", "重大"), b)
        self.assertIn(("B314", "重大"), b)
        self.assertLessEqual({("S306", "重大"), ("S314", "重大")}, r)

    def _sev_by_path(self, src):
        """同じ最後の行の重さを、bandit だけ、ruff だけ、どちらも無い（正規表現）の 3 つの経路で出す。行の無い経路は None。"""
        import tools
        if not (tools.find("ruff") and tools.find("bandit")):
            self.skipTest("ruff と bandit が無い")
        (self.root / "one.py").write_text(src, encoding="utf-8")
        last = len(src.splitlines())
        rank = {"重大": 3, "注意": 2, "情報": 1}
        out = {}
        for name, found in (("bandit", vuln_scan.bandit_findings(self.root, ["one.py"])), ("ruff", vuln_scan.ruff_findings(self.root, ["one.py"])), ("正規表現", vuln_scan.scan_text("one.py", src))):
            sevs = [f.sev for f in found if f.line == last and f.id not in ("F821",)]
            out[name] = max(sevs, key=lambda x: rank.get(x, 0)) if sevs else None
        return out

    def test_same_severity_hardcoded_secret(self):
        """直書きの鍵（B105・B106・B107、S105・S106・S107）は、どの経路でも重大（bandit は LOW を注意にしていた）。"""
        for src in ('password = "hunter2hunter"\n', 'DEFAULT_TOKEN = "hunter2hunter"\n', 'def f(password="hunter2hunter"): pass\n', 'connect(password="hunter2hunter")\n'):
            self.assertEqual(self._sev_by_path(src), {"bandit": "重大", "ruff": "重大", "正規表現": "重大"}, src)

    def test_same_severity_weak_hash(self):
        """md5 は、鍵やパスワードの近くなら重大、ほかは注意を、どの経路でも同じにする。"""
        self.assertEqual(self._sev_by_path("import hashlib\nhashlib.md5(data)\n"), {"bandit": "注意", "ruff": "注意", "正規表現": "注意"})
        self.assertEqual(self._sev_by_path("import hashlib\nhashlib.md5(password)\n"), {"bandit": "重大", "ruff": "重大", "正規表現": "重大"})

    def test_same_severity_request_without_timeout(self):
        """timeout の無い requests（B113、S113）は、どの経路でも注意。timeout があれば出さない。"""
        self.assertEqual(self._sev_by_path("import requests\nrequests.get(u)\n"), {"bandit": "注意", "ruff": "注意", "正規表現": "注意"})
        self.assertEqual(self._sev_by_path("import requests\nrequests.get(u, timeout=3)\n"), {"bandit": None, "ruff": None, "正規表現": None})

    def test_same_severity_random(self):
        """random（B311、S311）は、鍵やトークンの近くなら重大、それ以外は情報を、どの経路でも同じにする。"""
        self.assertEqual(self._sev_by_path("import random\nx = random.random()\n"), {"bandit": "情報", "ruff": "情報", "正規表現": "情報"})
        self.assertEqual(self._sev_by_path("import random\ntoken = random.random()\n"), {"bandit": "重大", "ruff": "重大", "正規表現": "重大"})

    def test_same_severity_xml_parse(self):
        """細工した XML を読む形（B313〜B319、S313〜S319）は、どの経路でも重大。defusedxml なら出さない。"""
        for head, call in (("import xml.etree.ElementTree as ET", "ET.parse(f)"), ("import xml.etree.cElementTree as CET", "CET.parse(f)"),
                           ("import xml.sax", "xml.sax.parseString(s, h)"), ("import xml.dom.minidom", "xml.dom.minidom.parse(f)"),
                           ("import xml.dom.pulldom", "xml.dom.pulldom.parse(f)"), ("import xml.dom.expatbuilder", "xml.dom.expatbuilder.parse(f)"),
                           ("import xml.sax.expatreader", "xml.sax.expatreader.create_parser()")):
            self.assertEqual(self._sev_by_path(head + "\n" + call + "\n"), {"bandit": "重大", "ruff": "重大", "正規表現": "重大"}, call)

    def test_cli_with_tools_merges_same_line(self):
        import tools
        if not (tools.find("bandit") and tools.find("ruff")):
            self.skipTest("bandit と ruff が無い")
        (self.root / "bad.py").write_text("import subprocess\nsubprocess.run('ls ' + p, sh" + "ell=True)\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.d, check=True)
        r = subprocess.run([sys.executable, str(HERE / "vuln_scan.py"), self.d, "--regex"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("bad.py:2"), 1, r.stdout)  # 3 つのツールと正規表現が同じ行を 1 行に畳む
        self.assertIn("使った", r.stdout)


class MovedBase(unittest.TestCase):
    """base が進んだあとの古いブランチ。base の側の変更（他人が直した行、足したファイル）を、自分の変更と数えないこと。
    base の先頭と比べると、base が直した悪い行が「私が足した行」に見え、関係の無い重大で precheck が落ちる（配った先で起きた）。"""

    def git(self, *args):
        subprocess.run(["git", "-c", "user.email=t@users.noreply.github.com", "-c", "user.name=t", *args], cwd=self.d, check=True, capture_output=True)

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.root = Path(self.d)
        self.git("init", "-q")
        self.git("checkout", "-q", "-b", "base")
        self.bad = "import os\nos.sys" + "tem('rm -rf ' + p)\nx = 1\n"
        (self.root / "old.py").write_text(self.bad, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "分かれ目")
        self.git("checkout", "-q", "-b", "work")
        # base が進む: 悪い行を直し、ファイルを 1 つ足す
        self.git("checkout", "-q", "base")
        (self.root / "old.py").write_text("import os\nx = 1\n", encoding="utf-8")
        (self.root / "theirs.py").write_text("y = 1\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base が進んだ")
        # 自分のブランチは、関係の無いファイルを 1 つ足しただけ
        self.git("checkout", "-q", "work")
        (self.root / "mine.py").write_text("z = 1\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "mine")

    def test_files_and_lines_changed_on_the_base_side_are_not_mine(self):
        from common import changed_lines
        self.assertEqual(changed(self.root, "base"), ["mine.py"])
        self.assertEqual(changed_lines(self.root, "base"), {"mine.py": {1}})

    def test_my_own_lines_are_still_mine(self):
        from common import changed_lines
        (self.root / "old.py").write_text(self.bad + "os.sys" + "tem('ls ' + q)\n", encoding="utf-8")  # 作業ツリーの、まだコミットしていない行
        self.assertEqual(changed(self.root, "base"), ["mine.py", "old.py"])
        self.assertEqual(changed_lines(self.root, "base"), {"mine.py": {1}, "old.py": {4}})

    def test_cli_does_not_block_on_what_the_base_fixed(self):
        env = dict(os.environ, CODE_CHECK_NO_TOOLS="1")
        for script, label in (("vuln_scan.py", "不具合や脆弱性"), ("info_scan.py", "情報の扱いや漏洩"), ("crash_check.py", "バグやクラッシュ")):
            extra = ["--no-tests", "--no-smoke"] if script == "crash_check.py" else []
            r = subprocess.run([sys.executable, str(HERE / script), self.d, "--diff", "base", *extra], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, script + "\n" + r.stdout + r.stderr)
            self.assertNotIn("old.py", r.stdout, script)
            self.assertIn(f"{label}: 重大 0", r.stdout, script)

    def test_a_base_that_does_not_exist_falls_back_to_itself(self):
        from common import merge_base
        self.assertEqual(merge_base(self.root, "no-such-ref"), "no-such-ref")
        self.assertEqual(len(merge_base(self.root, "base")), 40)


class BundledSemgrepRules(unittest.TestCase):
    """同梱の semgrep の規則が、正規表現の経路（V02）と同じ形を重大にするか。規則の読み込みの失敗も、ここで落ちる。"""

    SAMPLE = (
        'const { exec, execSync } = require("child_process");\n'
        "function a(cmd) { exec(cmd); }\n"
        "function b(cmd) { execSync(cmd, {}); }\n"
        "function c(x) { exec(`ls ${x}`); }\n"
        'function d(x) { exec("ls " + x); }\n'
        'function e() { exec("ls -l"); }\n'
        "function f() { exec(`ls -l`); }\n"
    )

    def test_exec_rule_sees_variable_template_and_concat_but_not_fixed_strings(self):
        import json
        import tools
        exe = tools.find("semgrep")
        if not exe:
            self.skipTest("semgrep が無い")
        bad = tools.broken("semgrep")  # 入っているのに動かない回を、JSON が読めない誤りにしない
        self.assertFalse(bad, f"semgrep が動かない（{bad}）。入れ直し方: {tools.INSTALL_CMD}")
        rules = HERE.parent / "references" / "semgrep-rules.yml"
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "sample.js"
            src.write_text(self.SAMPLE, encoding="utf-8")
            r = subprocess.run([exe, "scan", "--json", "--quiet", "--metrics=off", "--disable-version-check", "--config", str(rules), str(src)],
                               capture_output=True, text=True, cwd=d)
        data = json.loads(r.stdout)
        self.assertEqual(data.get("errors"), [], data.get("errors"))
        lines = sorted(x["start"]["line"] for x in data["results"] if x["check_id"].endswith("js-child-process-exec"))
        self.assertEqual(lines, [2, 3, 4, 5])


# 偽の semgrep。渡された引数を控え、見たファイルを、本物と同じ形（paths.scanned）で出す
FAKE_SEMGREP = """import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_SEMGREP_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")
if os.environ.get("FAKE_SEMGREP_FAIL") == "1":
    sys.exit(2)
seen = [a for a in args if a.endswith((".js", ".py")) and a != os.environ.get("FAKE_SEMGREP_SKIP")]
hit = os.environ.get("FAKE_SEMGREP_HIT", "")
results = [{"check_id": "rules.fake-sql", "path": hit.split(":")[0], "start": {"line": int(hit.split(":")[1])},
            "extra": {"severity": "ERROR", "message": "fake"}}] if hit else []
print(json.dumps({"results": results, "errors": [], "paths": {"scanned": seen}}))
"""


class SemgrepTargets(unittest.TestCase):
    """semgrep に渡すファイルと、semgrep が見なかったファイルの補い。

    偽の semgrep で確かめるので、本物が入っていない環境（CI）でも同じに動く。本物が入っている環境では、
    Patterns の test_a_long_line_ends_in_seconds が、時間を見る。
    """

    SQL = "db.query('SELECT * FROM t WHERE id = ' + id);"

    def scan(self, files: dict, **env):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as bin_dir:
            for name, text in files.items():
                (Path(d) / name).write_text(text, encoding="utf-8")
            exe = Path(bin_dir) / "semgrep"
            exe.write_text("#!" + sys.executable + "\n" + FAKE_SEMGREP, encoding="utf-8")
            exe.chmod(0o755)
            log = Path(bin_dir) / "calls.jsonl"
            with mock.patch.dict(os.environ, dict(env, PATH=bin_dir + os.pathsep + os.environ.get("PATH", ""), FAKE_SEMGREP_LOG=str(log))):
                os.environ.pop("CODE_CHECK_NO_TOOLS", None)
                findings, used, _ = vuln_scan.scan(Path(d), sorted(files), use_ruff=False, diff_mode=True)
            calls = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []
        return findings, used, calls

    def sql(self, findings):
        return {(f.path, f.id) for f in findings if f.id == "V10"}

    def test_minified_files_go_to_the_regex_and_not_to_semgrep(self):
        # まとめられた配布物（1 行が長い）を semgrep に渡すと、1 本に 40 秒から 150 秒以上かかった。渡さずに、正規表現で見る
        findings, used, calls = self.scan({"app.js": "const a = 1;\nconsole.log(a);\n", "min.js": "x=1;" * 5000 + self.SQL + "\n"})
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("app.js", calls[0])
        self.assertNotIn("min.js", calls[0])
        self.assertEqual(self.sql(findings), {("min.js", "V10")})
        self.assertTrue(any("見なかった 1 本" in u for u in used), used)
        # 渡す物が 1 本も無い回は、semgrep を呼ばない
        findings, _, calls = self.scan({"min.js": "x=1;" * 5000 + self.SQL + "\n"})
        self.assertEqual(calls, [])
        self.assertEqual(self.sql(findings), {("min.js", "V10")})

    def test_files_semgrep_did_not_see_go_to_the_regex(self):
        # semgrep が失敗した回と、semgrep が見なかったファイル（大きすぎる、読めない）は、何の検査も受けていなかった。
        # どちらも、全部の行を正規表現で見る
        src = {"a.js": "const id = req.query.id;\n" + self.SQL + "\n", "b.js": "const a = 1;\nconsole.log(a);\n"}
        for env in ({"FAKE_SEMGREP_FAIL": "1"}, {"FAKE_SEMGREP_SKIP": "a.js"}):
            with self.subTest(env=env):
                findings, _, calls = self.scan(src, **env)
                self.assertTrue(calls)
                self.assertEqual(self.sql(findings), {("a.js", "V10")})
        # semgrep が全部を見て、何も出さなかった行は、正規表現で見る。semgrep の規則の束に無い型（SQL の組み立て）が、
        # semgrep を入れると見つからなくなっていた（道具を入れて、見つかる物を減らさない）
        findings, used, calls = self.scan(src)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(self.sql(findings), {("a.js", "V10")})
        self.assertFalse(any("見なかった" in u for u in used), used)
        self.assertTrue(any("ツールが出さなかった行 1 件" in u for u in used), used)
        # semgrep が出した行には、正規表現を重ねない（同じ所を 2 回出さない）
        findings, used, _ = self.scan(src, FAKE_SEMGREP_HIT="a.js:2")
        self.assertEqual([f.id for f in findings if f.path == "a.js"], ["fake-sql"])
        self.assertFalse(any("出さなかった行" in u for u in used), used)

    def test_what_counts_as_minified(self):
        # 決め方は semgrep の説明と同じ（空白が 7% より少ないか、1 行の平均が 1,000 バイトを超える）
        self.assertTrue(vuln_scan.minified("x=a+b;" * 400 + "\n"))                 # 空白が無い
        self.assertTrue(vuln_scan.minified("x = a + b; " * 200 + "\n"))            # 1 行が 2,200 バイト
        self.assertFalse(vuln_scan.minified("const a = 1;\nconsole.log(a);\n"))
        self.assertFalse(vuln_scan.minified(("x = a + b;\n") * 5000))              # 大きくても、行が短い
        self.assertFalse(vuln_scan.minified(""))


class BadRoot(unittest.TestCase):
    """root がディレクトリでないとき、検査せずに「検出なし」で通さない（B-032）。"""

    def test_file_or_missing_root_is_a_usage_error(self):
        env = dict(os.environ, CODE_CHECK_NO_TOOLS="1")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "sample.py"
            f.write_text("import subprocess\nsubprocess.run(cmd, sh" + "ell=True)\n", encoding="utf-8")
            for script in ("vuln_scan.py", "info_scan.py", "crash_check.py", "code_check.py"):
                for target in (f, Path(d) / "no-such-dir"):
                    r = subprocess.run([sys.executable, str(HERE / script), str(target)], capture_output=True, text=True, env=env)
                    self.assertNotEqual(r.returncode, 0, script + " " + target.name + "\n" + r.stdout)
                    self.assertNotIn("検出なし", r.stdout, script)
                    self.assertIn("ディレクトリ", r.stderr, script)


TRACE = "Traceback (most recent call last):\n  File \"cli.py\", line 1, in <module>\nModuleNotFoundError: No module named 'gone'\n"


def fake_tool(bin_dir: Path, name: str, out: str = "", err: str = "", code: int = 0) -> None:
    """決まった出力と終了コードを返すだけの道具を、bin_dir に置く。"""
    p = bin_dir / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.write({out!r})\nsys.stderr.write({err!r})\nsys.exit({code})\n", encoding="utf-8")
    p.chmod(0o755)



class ToolsThatGiveNothing(unittest.TestCase):
    """入っているのに結果を出さなかった道具を、使った物に数えず、補いの正規表現を動かすか。
    落ちる道具を「使った」と出し、見なかったことを知らせずに、0 件で通していた。"""

    def scan(self, files: dict, fakes: dict, **kw):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as bin_dir:
            for name, text in files.items():
                (Path(d) / name).write_text(text, encoding="utf-8")
            for name, spec in fakes.items():
                fake_tool(Path(bin_dir), name, **spec)
            with mock.patch.dict(os.environ, {"PATH": bin_dir}):  # 偽の道具だけが見える。本物が入っている環境でも、同じに動かす
                os.environ.pop("CODE_CHECK_NO_TOOLS", None)
                return vuln_scan.scan(Path(d), sorted(files), **kw)

    @staticmethod
    def gave_nothing(missing):
        import tools
        return sorted(str(m) for m in missing if isinstance(m, tools.Broken))

    def test_crashing_semgrep_is_not_used_and_js_gets_the_regex(self):
        import tools
        src = {"a.js": "const id = req.query.id;\ndb.query('SELECT * FROM t WHERE id = ' + id);\n"}
        findings, used, missing = self.scan(src, {"semgrep": {"err": TRACE, "code": 1}}, use_ruff=False, diff_mode=True)
        self.assertNotIn("semgrep", used)
        self.assertEqual(self.gave_nothing(missing), ["semgrep（ModuleNotFoundError: No module named 'gone'）"])
        self.assertIn(("a.js", "V10"), {(f.path, f.id) for f in findings})
        line = tools.tools_line(used, missing)
        self.assertIn("動かなかった semgrep（", line)
        self.assertNotIn("semgrep", line.split("／")[0])
        self.assertIn("正規表現", line.split("／")[0])

    def test_crashing_bandit_and_ruff_fall_back_to_the_regex(self):
        src = {"b.py": "import subprocess\n\n\ndef run(cmd):\n    return subprocess.run(cmd, sh" + "ell=True)\n"}
        crash = {"err": TRACE, "code": 1}
        findings, used, missing = self.scan(src, {"bandit": crash, "ruff": crash})
        self.assertEqual([m.split("（")[0] for m in self.gave_nothing(missing)], ["bandit", "ruff"])
        self.assertFalse({"bandit", "ruff"} & set(used), used)
        self.assertIn("V02", {f.id for f in findings})
        # 片方が結果を出せば、Python はその道具が見た物。道具が同じ重さで出した行には、正規表現を重ねない（同じ所を 2 回出さない）
        hit = {"results": [{"filename": "b.py", "line_number": 5, "issue_severity": "HIGH", "test_id": "B602", "issue_text": "x"}]}
        findings, used, missing = self.scan(src, {"bandit": {"out": json.dumps(hit)}, "ruff": crash})
        self.assertIn("bandit", used)
        self.assertEqual([m.split("（")[0] for m in self.gave_nothing(missing)], ["ruff"])
        self.assertEqual([f.id for f in findings], ["B602"])
        # 道具が何も出さなかった行と、道具より重く見た行は、正規表現で見る（道具の規則の束に無い型を、落とさない）
        findings, used, _ = self.scan(src, {"bandit": {"out": json.dumps({"results": []})}, "ruff": crash})
        self.assertEqual([(f.id, f.sev) for f in findings], [("V02", "重大")])
        self.assertTrue(any("ツールが出さなかった行 1 件" in u for u in used), used)
        hit["results"][0]["issue_severity"] = "LOW"
        findings, used, _ = self.scan(src, {"bandit": {"out": json.dumps(hit)}, "ruff": crash})
        self.assertEqual(sorted((f.id, f.sev) for f in findings), [("B602", "注意"), ("V02", "重大")])
        self.assertTrue(any("ツールより重く見た行 1 件" in u for u in used), used)

    def test_dependency_findings_survive_warnings_after_the_json(self):
        doc = {"dependencies": [{"name": "requests", "version": "2.19.0", "vulns": [{"id": "PYSEC-2018-28", "fix_versions": ["2.20.0"]}]}], "fixes": []}
        files = {"requirements.txt": "requests==2.19.0\n"}
        warn = "WARNING:pip_audit._cli:--no-deps is supported, but users are encouraged to fully hash their pinned dependencies\n"
        findings, _, missing = self.scan(files, {"pip-audit": {"out": json.dumps(doc) + "\n", "err": warn, "code": 1}})
        self.assertEqual([(f.id, f.path) for f in findings], [("D01", "requirements.txt")])
        self.assertEqual(self.gave_nothing(missing), [])
        # 結果を出さなかった回は、0 件として通さない
        findings, _, missing = self.scan(files, {"pip-audit": {"err": "ERROR: 届かない\n", "code": 1}})
        self.assertEqual(findings, [])
        self.assertEqual(self.gave_nothing(missing), ["pip-audit（ERROR: 届かない）"])
        # npm audit は、届かない回に、message と error だけの JSON を返す
        files = {"package-lock.json": "{}\n"}
        findings, _, missing = self.scan(files, {"npm": {"out": json.dumps({"message": "request failed", "error": {"summary": ""}}), "code": 1}})
        self.assertEqual(findings, [])
        self.assertEqual(self.gave_nothing(missing), ["npm audit（request failed）"])
        ok = {"auditReportVersion": 2, "vulnerabilities": {"lodash": {"severity": "high", "range": "<4.17.21"}}}
        findings, _, missing = self.scan(files, {"npm": {"out": json.dumps(ok) + "\n", "err": "npm warn x\n", "code": 1}})
        self.assertEqual([(f.id, f.sev) for f in findings], [("D02", "重大")])
        self.assertEqual(self.gave_nothing(missing), [])


NV = "--no" + "-verify"  # 検査を飛ばす呼び出しと、鍵の直書きの形を、試験のファイルにそのまま書かない（ほかの検査が、このファイルで鳴る）
PW = "pass" + "word"
SAMPLES = [  # （拡張子、型、危ない行の番号、中身）。型（PATTERNS）を足したら、ここにも見本を 1 つ足す
    (".py", "V01", 3, "import sys\ndef run(expr):\n    return eval(expr)\n"),
    (".py", "V02a", 3, "import subprocess\ndef run(cmd):\n    return subprocess.run(cmd, sh" + "ell=True)\n"),
    (".py", "V02b", 3, "import os\ndef run(name):\n    os.system('ls ' + name)\n"),
    (".py", "V03", 3, "import pickle\ndef load(data):\n    return pickle.loads(data)\n"),
    (".py", "V04", 3, "import yaml\ndef load(text):\n    return yaml.load(text)\n"),
    (".py", "V05", 3, "import requests\ndef get(url):\n    return requests.get(url, verify=False, timeout=5)\n"),
    (".py", "V06", 3, "import requests\ndef get():\n    return requests.get('http://api.example.com/v1/users', timeout=5)\n"),
    (".py", "V07", 3, "import tempfile\ndef name():\n    return tempfile.mktemp()\n"),
    (".py", "V08", 3, "import hashlib\ndef digest(password):\n    return hashlib.md5(password.encode()).hexdigest()\n"),
    (".py", "V09", 3, "import random\ndef make_token():\n    token = random.randint(0, 999999)\n    return token\n"),
    (".py", "V10", 2, "def find(cur, uid):\n    cur.execute('SELECT * FROM users WHERE id = ' + uid)\n"),
    (".py", "V11a", 3, "from flask import Flask\napp = Flask(__name__)\napp.run(debug=True)\n"),
    (".py", "V11b", 3, "from flask import Flask\napp = Flask(__name__)\napp.run(host='0.0.0.0')\n"),
    (".py", "V12", 3, "from fastapi.middleware.cors import CORSMiddleware\ndef setup(app):\n    app.add_middleware(CORSMiddleware, allow_origins=['*'])\n"),
    (".py", "V13a", 3, "from markupsafe import Markup\ndef render(user_html):\n    return Markup(user_html)\n"),
    (".py", "V13b", 1, "TEMPLATE = '<p>{{ user_html | safe }}</p>'\n"),
    (".py", "V15", 4, "import tarfile\ndef unpack(path, dest):\n    with tarfile.open(path) as tar:\n        tar.extractall(dest)\n"),
    (".py", "V16", 3, "import os\ndef open_up(path):\n    os.chmod(path, 0o777)\n"),
    (".py", "V17", 4, "def load(f):\n    try:\n        return f()\n    except:\n        pass\n"),
    (".py", "V18", 2, "def delete(user, item):\n    assert user.is_admin\n    item.delete()\n"),
    (".py", "V19", 1, "CMD = 'git push " + NV + " origin main'\n"),
    (".py", "V20", 2, "def connect():\n    " + PW + " = 'hunter2hunter'\n    return " + PW + "\n"),
    (".py", "V21", 3, "import xml.etree.ElementTree as ET\ndef read(path):\n    return ET.parse(path)\n"),
    (".py", "V22", 3, "import requests\ndef get(url):\n    return requests.get(url)\n"),
    (".js", "V01", 4, "const express = require('express');\nconst app = express();\napp.get('/run', (req, res) => {\n  res.send(String(eval(req.query.code)));\n});\n"),
    (".js", "V02", 3, "const { exec } = require('child_process');\nfunction list(dir) {\n  exec('ls ' + dir, (err, out) => console.log(out));\n}\n"),
    (".js", "V05", 2, "const https = require('https');\nconst agent = new https.Agent({ rejectUnauthorized: false });\n"),
    (".js", "V06", 2, "async function load() {\n  return fetch('http://api.example.com/v1/users');\n}\n"),
    (".js", "V08", 3, "const crypto = require('crypto');\nfunction digest(password) {\n  return crypto.createHash('md5').update(password).digest('hex');\n}\n"),
    (".js", "V09", 2, "function makeToken() {\n  const token = Math.random().toString(36).slice(2);\n  return token;\n}\n"),
    (".js", "V10", 6, "const express = require('express');\nconst db = require('./db');\nconst app = express();\napp.get('/user', (req, res) => {\n  const id = req.query.id;\n"
                      "  db.query('SELECT * FROM users WHERE id = ' + id, (err, rows) => res.json(rows));\n});\n"),
    (".js", "V12", 2, "const cors = require('cors');\nmodule.exports = cors({ origin: '*' });\n"),
    (".js", "V13b", 1, "const TEMPLATE = '<p>{{ user_html | safe }}</p>';\n"),
    (".js", "V14a", 2, "function show(el, req) {\n  el.innerHTML = req.query.name;\n}\n"),
    (".js", "V14b", 2, "function show(text) {\n  document.write(text);\n}\n"),
    (".js", "V16", 2, "const fs = require('fs');\nfs.chmod('/srv/app/data', 0o777, () => {});\n"),
    (".js", "V17", 2, "function load(f) {\n  try { return f(); } catch (e) {}\n}\n"),
    (".js", "V19", 1, "const cmd = 'git push " + NV + " origin main';\n"),
    (".js", "V20", 1, "const " + PW + " = 'hunter2hunter';\nmodule.exports = { " + PW + " };\n"),
]


class NothingIsLostWithTools(unittest.TestCase):
    """ツールのある経路が、正規表現だけの経路より、見つける物と重さを減らさないか。型ごとの見本を、両方の経路に流して比べる。
    ツールが動けば、その言語は見た物と数えて、ツールの規則の束に無い型（JS の SQL の組み立て、Python の平文の URL と CORS の全開）を落としていた。
    ツールの入っていない環境では、どちらの経路も正規表現なので、同じになる。"""

    RANK = {"重大": 3, "注意": 2, "情報": 1}

    def worst(self, findings, rel, line):
        return max((self.RANK.get(f.sev, 0) for f in findings if f.path == rel and f.line == line), default=0)

    def compare(self, hide=()):
        import tools
        real = tools.find
        with tempfile.TemporaryDirectory() as d, mock.patch.object(tools, "find", lambda name, *a, **k: None if name in hide else real(name, *a, **k)):
            root, rows = Path(d), []
            for ext, vid, line, text in SAMPLES:
                rel = f"{ext[1:]}_{vid.lower()}{ext}"
                (root / rel).write_text(text, encoding="utf-8")
                rows.append((rel, line, text))
            findings, used, _ = vuln_scan.scan(root, sorted(r[0] for r in rows))
        for rel, line, text in rows:
            with self.subTest(sample=rel, hide=hide, used=used):
                want = self.worst(vuln_scan.scan_text(rel, text), rel, line)
                self.assertGreater(want, 0, "見本が、正規表現の経路で出ない")
                self.assertGreaterEqual(self.worst(findings, rel, line), want)

    def test_with_every_tool_that_is_installed(self):
        self.compare()

    def test_with_ruff_only(self):
        self.compare(hide=("bandit", "semgrep"))  # ruff は、握りつぶしと assert を正規表現に任せ、debug=True と 777 の権限を注意にする

    def test_with_bandit_only(self):
        self.compare(hide=("ruff", "semgrep"))

    def test_every_pattern_has_a_sample(self):
        seen = {(vid[:3], ext) for ext, vid, _, _ in SAMPLES}
        for pid, exts, *_ in vuln_scan.PATTERNS:
            with self.subTest(id=pid, exts=sorted(exts)):
                self.assertTrue(any((pid, e) in seen for e in exts), "型を足したら、SAMPLES にも見本を足す（ツールのある経路に流して、減らないことを見る）")


if __name__ == "__main__":
    unittest.main()
