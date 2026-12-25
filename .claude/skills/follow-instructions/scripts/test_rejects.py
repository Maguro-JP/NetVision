#!/usr/bin/env python3
"""フックの起動役（.claude/hooks/run.sh）が残す差し戻しの記録と、それを数える rejects.py を確かめる。

起動役は全部のフックの手前にあるので、ここが壊れると全部のフックが止まる。確かめるのは 3 つ。
  1. 標準入力・標準出力・標準エラー・終了コード・引数が、差し戻しを記録しない前の形（フックに exec で替わる形）と同じに渡ること
  2. 終了コード 2 のときだけ、決まった形の 1 行が足されること（書けないときも、フックの結果を変えないこと）。
     行には、フックの文の始まり（why）が入り、フックが引用した返答の文は入らないこと。一時のファイルを残さないこと
  3. 起動役が書いた行を、rejects.py がフックごとに数えられること（書く側と読む側が同じ形を見ていること）
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RUN = ROOT / ".claude" / "hooks" / "run.sh"
TEMPLATE = ROOT / ".claude" / "skills" / "repo-bootstrap" / "templates" / "hooks" / "run.sh"
REJECTS = Path(__file__).resolve().parent / "rejects.py"

# 差し戻しを記録しない前の起動役。受け渡しを、この形と比べる
PLAIN = """#!/bin/sh
cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
f="$1"
[ -n "$f" ] || exit 0
shift
[ -f "$f" ] || exit 0
case "$f" in
  *.py) exec python3 "$f" "$@" ;;
  *)    exec "$f" "$@" ;;
esac
"""

ECHO_PY = """import sys
data = sys.stdin.read()
sys.stdout.write("out:" + data + ":" + ",".join(sys.argv[2:]))
sys.stderr.write("err:" + str(len(data)))
sys.exit(int(sys.argv[1]))
"""


class RunSh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.proj = self.dir / "proj"
        (self.proj / "hooks").mkdir(parents=True)
        (self.proj / "hooks" / "echo.py").write_text(ECHO_PY, encoding="utf-8")
        sh = self.proj / "hooks" / "plain.sh"
        sh.write_text('#!/bin/sh\ncat\nprintf "%s" "$1" >&2\nexit "$2"\n', encoding="utf-8")
        sh.chmod(0o755)
        self.plain = self.dir / "plain-run.sh"
        self.plain.write_text(PLAIN, encoding="utf-8")
        self.state = self.dir / "state"
        self.log = self.state / "rejects.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, **extra):
        return {**os.environ, "CLAUDE_PROJECT_DIR": str(self.proj), "CLAUDE_GATES_STATE": str(self.state), **extra}

    def run_sh(self, *args, script=None, stdin="入力 1 行\n", cwd=None, env=None, shell="sh"):
        r = subprocess.run([shell, str(script or RUN), *args], input=stdin.encode("utf-8"), capture_output=True,
                           cwd=str(cwd or self.proj), env=env or self.env(), timeout=30)
        return r.returncode, r.stdout.decode("utf-8"), r.stderr.decode("utf-8")

    def rows(self):
        return [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def test_template_is_the_same_file(self):
        # 配られるのはひな形の方。手元だけを直すと、配った先には記録しない起動役が残る
        self.assertEqual(RUN.read_bytes(), TEMPLATE.read_bytes())

    def test_passes_through_like_the_plain_runner(self):
        other = self.dir / "elsewhere"
        other.mkdir()
        cases = [("終了コード 0", ["hooks/echo.py", "0", "a", "b c"], None), ("終了コード 2", ["hooks/echo.py", "2"], None),
                 ("そのほかの終了コード", ["hooks/echo.py", "7"], None), ("py ではないフック", ["hooks/plain.sh", "文", "3"], None),
                 ("無いフック", ["hooks/none.py"], None), ("引数が無い", [], None), ("cd のあと", ["hooks/echo.py", "2"], other)]
        shells = [s for s in ("sh", "bash") if subprocess.run(["which", s], capture_output=True).returncode == 0]
        for shell in shells:
            for name, args, cwd in cases:
                with self.subTest(shell=shell, name=name):
                    self.assertEqual(self.run_sh(*args, cwd=cwd, shell=shell), self.run_sh(*args, script=self.plain, cwd=cwd, shell=shell))

    def test_closed_stdin_does_not_stop_the_hook(self):
        # 標準入力が閉じていても、起動役が終了コード 2（止める）で終わらない。フックは、空の入力を読む
        for shell in ("sh", "bash"):
            with self.subTest(shell=shell):
                r = subprocess.run(f'{shell} "$RUN" hooks/echo.py 0 <&-', shell=True, capture_output=True, text=True, cwd=str(self.proj),
                                   env=self.env(RUN=str(RUN)), timeout=30)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "out::", "err:0"))

    def test_closed_stdin_is_empty_even_when_dev_null_is_a_plain_file(self):
        # /dev/null が普通のファイルになっている環境では、捨てたつもりのシェルのエラーの文が残り、読み返すとフックの入力に混ざる。
        # 起動役の写しの中のパスを、普通のファイルに替えて動かす（シェルが自分で開く /dev/null は、次の試験で見る）
        null = self.dir / "null"
        script = self.dir / "run-null.sh"
        script.write_text(RUN.read_text(encoding="utf-8").replace("/dev/null", str(null)), encoding="utf-8")
        closed = [("py", "hooks/echo.py 0", (0, "out::", "err:0")), ("差し戻す py", "hooks/echo.py 2 a", (2, "out::a", "err:0")),
                  ("py ではないフック", "hooks/plain.sh 文 3", (3, "", "文"))]
        for shell in ("sh", "bash"):
            for name, args, want in closed:
                with self.subTest(shell=shell, name=name):
                    null.write_text("", encoding="utf-8")
                    r = subprocess.run(f'{shell} "$RUN" {args} <&-', shell=True, capture_output=True, text=True, cwd=str(self.proj),
                                       env=self.env(RUN=str(script)), timeout=30)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), want)
            for name, said in (("1 行", "入力 1 行\n"), ("複数の行", "a\n\nb"), ("空", "")):  # 開いている標準入力は、そのまま届く
                with self.subTest(shell=shell, name=name):
                    self.assertEqual(self.run_sh("hooks/echo.py", "0", script=script, stdin=said, shell=shell), (0, f"out:{said}:", f"err:{len(said)}"))

    def test_closed_stdin_is_empty_when_the_real_dev_null_is_replaced(self):
        # 中身が空のヒアドキュメントには、bash が自分で /dev/null を開く。スクリプトの中のパスを替えても見えないので、本物を替えて動かす。
        # 替えるのは、この試験だけの mount の名前空間の中（外の /dev/null には触らない）
        null = self.dir / "null"
        null.write_text("", encoding="utf-8")
        inside = ["unshare", "-r", "-m", "sh", "-c", 'mount --bind "$NULL" /dev/null && [ -f /dev/null ] || exit 99; eval "$1"', "sh"]
        env = self.env(RUN=str(RUN), NULL=str(null))
        try:
            ready = subprocess.run([*inside, "exit 0"], capture_output=True, env=env, timeout=30).returncode == 0
        except FileNotFoundError:
            ready = False
        if not ready:
            self.skipTest("mount の名前空間を作れない環境")
        for shell in ("sh", "bash"):
            with self.subTest(shell=shell):
                null.write_text("", encoding="utf-8")
                r = subprocess.run([*inside, f'{shell} "$RUN" hooks/echo.py 0 <&-'], capture_output=True, text=True, cwd=str(self.proj),
                                   env=env, timeout=30)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "out::", "err:0"))

    def test_large_stdin_arrives_whole(self):
        big = "あ" * 300_000  # フックの入力には、最後の返答の全文が入る
        code, out, err = self.run_sh("hooks/echo.py", "0", stdin=big)
        self.assertEqual((code, len(out), err), (0, len("out:" + big + ":"), "err:300000"))

    def test_only_exit_2_is_recorded(self):
        before = int(time.time())
        for code in ("0", "7", "2", "2"):
            self.run_sh("hooks/echo.py", code)
        self.run_sh("hooks/plain.sh", "文", "2")
        rows = self.rows()
        self.assertEqual([(r["hook"], r["why"]) for r in rows], [("echo.py", "err"), ("echo.py", "err"), ("plain.sh", "文")])
        self.assertTrue(all(set(r) == {"t", "hook", "why"} and before <= r["t"] <= int(time.time()) for r in rows))
        self.assertNotIn("入力", self.log.read_text(encoding="utf-8"))  # 会話の文は書かない

    def test_why_is_the_start_of_the_message_without_the_quoted_reply(self):
        # 何を間違えて差し戻されたかを残す。フックが引用した返答の文と、件数や番号は残さない
        gate = self.proj / "hooks" / "gate.py"
        gate.write_text("import sys\nsys.stderr.write(sys.argv[1])\nsys.exit(2)\n", encoding="utf-8")
        cases = [("経過の行がある（「🔵 引用した返答」）。ユーザーに見せる文字は成果物と答えだけ。\n2 行目", "経過の行がある"),
                 ("文書（.md）を書いたのに、文を読んでいない。差分を読む", "文書を書いたのに、文を読んでいない"),
                 ("担当の無い重いバグが 3 件ある（B-015）", "担当の無い重いバグが N 件ある"),
                 ("ユーザーの語に直す: 「引用した返答」", "ユーザーの語に直す"),
                 ("「引用した返答」は根拠が無い", "は根拠が無い"), ("閉じていない「引用した返答", "閉じていない"), ("", None)]
        for said, _ in cases:
            self.assertEqual(self.run_sh("hooks/gate.py", said)[::2], (2, said))  # 標準エラーは、そのまま返る
        self.assertEqual([r.get("why") for r in self.rows()], [why for _, why in cases])
        self.assertNotIn("引用した返答", self.log.read_text(encoding="utf-8"))

    def test_no_temporary_file_is_left_and_a_missing_place_for_it_still_runs(self):
        tmp = self.dir / "tmp"
        tmp.mkdir()
        for code in ("0", "2", "7"):
            self.assertEqual(self.run_sh("hooks/echo.py", code, env=self.env(TMPDIR=str(tmp))), (int(code), "out:入力 1 行\n:", "err:7"))
            self.assertEqual(list(tmp.iterdir()), [])
        # 一時のファイルを作れないときは、直に返す。差し戻しは記録するが、why は付かない
        self.assertEqual(self.run_sh("hooks/echo.py", "2", env=self.env(TMPDIR=str(self.dir / "none"))), (2, "out:入力 1 行\n:", "err:7"))
        self.assertEqual([set(r) for r in self.rows()], [{"t", "hook", "why"}, {"t", "hook"}])

    def test_default_place_is_under_home(self):
        env = self.env(HOME=str(self.dir / "home"))
        env.pop("CLAUDE_GATES_STATE")
        self.assertEqual(self.run_sh("hooks/echo.py", "2", env=env)[0], 2)
        self.assertTrue((self.dir / "home" / ".claude" / "state" / "gates" / "rejects.jsonl").is_file())

    def test_unwritable_place_keeps_the_result(self):
        blocker = self.dir / "file"
        blocker.write_text("x", encoding="utf-8")  # ディレクトリを作れない置き場
        code, out, err = self.run_sh("hooks/echo.py", "2", env=self.env(CLAUDE_GATES_STATE=str(blocker / "sub")))
        self.assertEqual((code, out, err), (2, "out:入力 1 行\n:", "err:7"))

    def test_odd_hook_name_cannot_break_the_line(self):
        odd = self.proj / "hooks" / 'a"b c.sh'
        odd.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
        odd.chmod(0o755)
        self.assertEqual(self.run_sh('hooks/a"b c.sh')[0], 2)
        self.assertEqual([r["hook"] for r in self.rows()], ["abc.sh"])

    def test_old_rows_are_dropped_when_writing(self):
        now = int(time.time())
        self.state.mkdir()
        old = [{"t": now - 40 * 86400, "hook": "old.py"}, {"t": now - 31 * 86400, "hook": "old.py"}, {"t": now - 29 * 86400, "hook": "kept.py"}]
        self.log.write_text("".join(json.dumps(r) + "\n" for r in old), encoding="utf-8")
        self.run_sh("hooks/echo.py", "2")
        self.assertEqual([r["hook"] for r in self.rows()], ["kept.py", "echo.py"])
        self.assertEqual([p.name for p in self.state.iterdir()], ["rejects.jsonl"])  # 書き直しの途中のファイルを残さない

    def test_terminating_the_runner_stops_the_hook(self):
        # 時間切れで起動役が止められたとき、フックを残さない
        slow = self.proj / "hooks" / "slow.py"
        slow.write_text("import os, sys, time\nopen(sys.argv[1], 'w').write(str(os.getpid()))\ntime.sleep(60)\n", encoding="utf-8")
        pidfile = self.dir / "pid"
        p = subprocess.Popen(["sh", str(RUN), "hooks/slow.py", str(pidfile)], stdin=subprocess.DEVNULL, cwd=str(self.proj), env=self.env())
        try:
            for _ in range(100):
                if pidfile.exists() and pidfile.read_text():
                    break
                time.sleep(0.05)
            child = int(pidfile.read_text())
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(timeout=10), 143)
            for _ in range(100):
                try:
                    os.kill(child, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail("起動役を止めたあとも、フックが動いている")
        finally:
            if p.poll() is None:
                p.kill()

    # 書く側（run.sh）と読む側（rejects.py）が、同じ形を見ている
    def count(self, *args):
        r = subprocess.run([sys.executable, "-I", str(REJECTS), *args], capture_output=True, text=True, env=self.env(), check=True)
        return r.stdout

    def test_rejects_counts_what_the_runner_wrote(self):
        for name, times in (("echo.py", 3), ("plain.sh", 1)):
            for _ in range(times):
                self.run_sh(f"hooks/{name}", "2", "2")
        self.assertEqual(self.count(), "差し戻し: この 7 日で 4 回（フック 2 本）\n     3  echo.py\n     1  plain.sh\n")
        got = json.loads(self.count("--json"))
        self.assertEqual((got["days"], got["total"], got["hooks"], got["found"]), (7, 4, {"echo.py": 3, "plain.sh": 1}, True))

    def test_rejects_window_and_broken_rows(self):
        now = int(time.time())
        self.state.mkdir()
        rows = [json.dumps({"t": now - 8 * 86400, "hook": "a.py"}), json.dumps({"t": now - 86400, "hook": "a.py"}), "壊れた行", json.dumps({"t": "x", "hook": "a.py"}),
                json.dumps({"t": now, "hook": ""}), json.dumps([1, 2])]
        self.log.write_text("\n".join(rows) + "\n", encoding="utf-8")
        self.assertEqual(self.count(), "差し戻し: この 7 日で 1 回（フック 1 本）\n     1  a.py\n")
        self.assertEqual(json.loads(self.count("--days", "30", "--json"))["hooks"], {"a.py": 2})

    def test_missing_log_is_not_shown_as_zero(self):
        self.assertIn("記録が無い", self.count())
        self.assertEqual(json.loads(self.count("--json"))["found"], False)


if __name__ == "__main__":
    unittest.main()
