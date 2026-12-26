#!/usr/bin/env python3
"""precheck.py を一時リポジトリで確かめる。

MovedBase: 差分の検査が、base との分かれ目から後だけを見ること。
配布のブランチが base より古いと、base の先頭との差分には、base が直した行が「足した行」として出る。
それを自分の変更と数えると、触っていない行の重大（文字の混入、鍵の形、行末の空白）で、出す前の確認が落ちる。

CiLint: リポジトリの CI が流している lint を、precheck も同じ引数で流すこと（B-026）。
CI の lint を流さないと、手元の precheck は通るのに、PR の CI が落ちる。

FixesNote: バグの帳簿で状態が進んだ節に Issue の番号があるのに、コミットメッセージに Fixes #N が無いとき、注意の 1 行が出ること。
出ないと、直したのに Issue が open のまま残る。PR の本文に書く道もあるので、落とさない。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PRECHECK = Path(__file__).resolve().parent / "precheck.py"
SKILLS = PRECHECK.parent.parent.parent
# 検査に当たらないように、悪い見本は実行のときに組み立てる
HANGUL = "한글이 섞인 줄"
KEY = "gh" + "p_" + "A1b2C3d4E5" * 4
OLD_BAD = f"# 古い文書\n\n{HANGUL}\n\n行末に空白がある行 \n\ntoken = {KEY}\n"
OLD_FIXED = "# 古い文書\n\n直した行です。\n"


class MovedBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.state = Path(self.tmp.name) / "state"
        self.repo.mkdir()
        # 差分の検査のスクリプトだけを置く（テストは置かない。置くと、precheck がそのテストまで流す）
        for rel in ("ja-proofread/scripts/proofread.py", "ja-proofread/scripts/ai_habits.py", "secret-leak-check/scripts/scan.py"):
            if not (SKILLS / rel).exists():
                self.skipTest(f"{rel} が入っていない")
            dst = self.repo / ".claude/skills" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SKILLS / rel, dst)
        self.write("docs/old.md", OLD_BAD)
        self.git("init", "-q", "-b", "main")
        self.commit("分かれ目")
        self.git("remote", "add", "origin", "https://example.invalid/o/Moved.git")
        self.git("checkout", "-q", "-b", "work")
        # main が進む: 悪い行を直し、文書を 1 つ足す
        self.git("checkout", "-q", "main")
        self.write("docs/old.md", OLD_FIXED)
        self.write("docs/theirs.md", "# ほかの人の文書\n\n足した行です。\n")
        self.commit("main が進んだ")
        # 自分のブランチは、関係の無い文書を 1 つ足しただけ
        self.git("checkout", "-q", "work")
        self.write("docs/mine.md", "# 自分の文書\n\n足した行です。\n")
        self.commit("mine")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def precheck(self, base="main"):
        env = dict(os.environ, PR_GATE_STATE=str(self.state))
        r = subprocess.run([sys.executable, "-I", str(PRECHECK), "--base", base], cwd=str(self.repo), capture_output=True, text=True, env=env, timeout=300)
        stamp = json.loads((self.state / "moved.json").read_text(encoding="utf-8"))
        return r, {s["name"]: s for s in stamp["steps"]}, stamp

    def test_what_the_base_fixed_is_not_counted_as_my_change(self):
        r, steps, stamp = self.precheck()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for name in ("git diff --check", "proofread", "secret-leak-check"):
            self.assertTrue(steps[name]["ok"], f"{name}: {steps[name]['tail']}")
        self.assertEqual(stamp["base"], "main")  # 記録の base は、渡された名前のまま
        self.assertEqual(stamp["sha"], self.git("rev-parse", "HEAD"))

    def test_my_own_bad_lines_still_stop(self):
        # 分かれ目から後に自分で足した行は、コミット済みでも、作業ツリーにあるだけでも、見る
        self.write("docs/mine.md", f"# 自分の文書\n\n{HANGUL}\n")
        self.commit("自分で混ぜた")
        self.write("docs/more.md", f"token = {KEY}\n")
        self.git("add", "-A")
        r, steps, _ = self.precheck()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse(steps["proofread"]["ok"], steps["proofread"]["tail"])
        self.assertFalse(steps["secret-leak-check"]["ok"], steps["secret-leak-check"]["tail"])

    def test_fork_point(self):
        sys.path.insert(0, str(PRECHECK.parent))
        import precheck
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            fork = precheck.fork_point("main")
            self.assertEqual(fork, self.git("merge-base", "main", "HEAD"))
            self.assertNotEqual(fork, self.git("rev-parse", "main"))
            self.assertEqual(precheck.fork_point("no-such-ref"), "no-such-ref")  # 分かれ目が取れなければ base のまま
        finally:
            os.chdir(cwd)


class FixesNote(unittest.TestCase):
    LEDGER = "# バグの帳簿\n\n## B-001 並べ替えが逆になる\n- 重さ: 重い\n- 状態: {state}\n- 知った所: ユーザーの発言\n- Issue: #12\n- 症状: 逆に並ぶ\n"
    write, git, commit, tearDown = MovedBase.write, MovedBase.git, MovedBase.commit, MovedBase.tearDown

    def precheck(self):
        # fixes は、Issue の状態を API で読む。テストでは読ませない（origin が例の場所なので、読んでも答えは無い）
        env = dict(os.environ, PR_GATE_STATE=str(self.state), ISSUES_OFFLINE="1")
        r = subprocess.run([sys.executable, "-I", str(PRECHECK), "--base", "main"], cwd=str(self.repo), capture_output=True, text=True, env=env, timeout=300)
        stamp = json.loads((self.state / "moved.json").read_text(encoding="utf-8"))
        return r, {s["name"]: s for s in stamp["steps"]}, stamp

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.state = Path(self.tmp.name) / "state"
        self.repo.mkdir()
        for rel in ("auto-dev/scripts/issues.py", "bug-first/scripts/bugs.py"):
            if not (SKILLS / rel).exists():
                self.skipTest(f"{rel} が入っていない")
            dst = self.repo / ".claude/skills" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SKILLS / rel, dst)
        self.write("docs/reports/bugs.md", self.LEDGER.format(state="未修正"))
        self.git("init", "-q", "-b", "main")
        self.commit("分かれ目")
        self.git("remote", "add", "origin", "https://example.invalid/o/Moved.git")
        self.git("checkout", "-q", "-b", "work")

    def test_a_fixed_bug_without_the_closing_line_is_a_note_not_a_stop(self):
        self.write("docs/reports/bugs.md", self.LEDGER.format(state="確認待ち"))
        self.commit("FIX B-001: 並びを直す")
        r, steps, stamp = self.precheck()
        self.assertIn("fixes", steps, r.stdout + r.stderr)
        self.assertIn("注意 Fixes: コミットメッセージに無い 1 件（Fixes #12）", steps["fixes"]["tail"])
        self.assertTrue(steps["fixes"]["ok"])
        self.assertTrue(stamp["ok"], r.stdout)
        self.git("commit", "-q", "--allow-empty", "-m", "帳簿: 閉じる行を足す\n\nFixes #12")
        r, steps, _ = self.precheck()
        self.assertIn("足りない物は無い", steps["fixes"]["tail"])


class CiLint(unittest.TestCase):
    PYPROJECT = ('[project]\nname = "demo"\nversion = "0.1.0"\n\n[tool.ruff]\nline-length = 88\n\n'
                 '[tool.ruff.lint]\nselect = ["E", "F", "B", "I"]\n')
    WORKFLOW = ("name: check\non: [push, pull_request]\njobs:\n  check:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - uses: actions/checkout@v4\n      - run: pip install ruff\n      - name: Lint\n        run: ruff check pkg api\n")
    # 並びの崩れた import（I001）、使っていない import（F401）、except の中の from の無い raise（B904）、長い行（E501）
    BAD = ("import sys\nimport json\n\n\ndef load(path):\n    try:\n        return json.loads(open(path).read())\n"
           "    except ValueError:\n        raise RuntimeError(\"cannot read the settings file; check the format and run it again: \" + path)\n")
    LONG = "MESSAGE = \"" + "x" * 90 + "\"\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.state = Path(self.tmp.name) / "state"
        self.repo.mkdir()
        self.write("pyproject.toml", self.PYPROJECT)
        self.write(".github/workflows/check.yml", self.WORKFLOW)
        self.write("pkg/__init__.py", "")
        self.write("api/__init__.py", "")
        self.git("init", "-q", "-b", "main")
        self.commit("土台")
        self.git("remote", "add", "origin", "https://example.invalid/o/Lint.git")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def precheck(self, **env):
        e = dict(os.environ, PR_GATE_STATE=str(self.state), **env)
        r = subprocess.run([sys.executable, "-I", str(PRECHECK), "--base", "main"], cwd=str(self.repo), capture_output=True, text=True, env=e, timeout=300)
        stamp = json.loads((self.state / "lint.json").read_text(encoding="utf-8"))
        return r, {s["name"]: s for s in stamp["steps"]}

    def need_ruff(self):
        if not shutil.which("ruff") and not (Path.home() / ".local" / "bin" / "ruff").exists():
            self.skipTest("ruff が入っていない")

    def test_lint_that_ci_runs_stops_precheck(self):
        # CI の check.yml の ruff check で落ちる差分は、precheck も lint の段で落とす（直す前は、この段が無く、全部の段が OK で通っていた）
        self.need_ruff()
        self.git("checkout", "-q", "-b", "work")
        self.write("pkg/app.py", self.BAD)
        self.commit("足した")
        r, steps = self.precheck()
        self.assertIn("lint", steps, r.stdout + r.stderr)
        self.assertFalse(steps["lint"]["ok"], steps["lint"]["tail"])
        for code in ("I001", "F401", "B904", "E501"):
            self.assertIn(code, steps["lint"]["tail"])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_findings_already_on_base_are_notes(self):
        # main がもともと赤いとき、ベースからある指摘は注意にして通し、このブランチで増やした指摘だけで落とす
        self.need_ruff()
        self.write("pkg/old.py", self.LONG)
        self.commit("main に前からある長い行")
        self.git("checkout", "-q", "-b", "work")
        self.write("api/new.py", "VALUE = 1\n")
        self.commit("関係の無いファイル")
        r, steps = self.precheck()
        self.assertTrue(steps["lint"]["ok"], steps["lint"]["tail"])
        self.assertIn("前からある 1", steps["lint"]["tail"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.write("api/new.py", "VALUE = 1\n" + self.LONG)
        self.commit("自分で長い行を足した")
        r, steps = self.precheck()
        self.assertFalse(steps["lint"]["ok"], steps["lint"]["tail"])
        self.assertIn("E501", steps["lint"]["tail"])

    def test_missing_tool_is_not_a_pass(self):
        # CI の lint のツールが手元に無ければ「飛ばした（ツールが無い）」と出し、通ったことにしない
        r, steps = self.precheck(CODE_CHECK_NO_TOOLS="1")
        self.assertIn("lint", steps, r.stdout + r.stderr)
        self.assertFalse(steps["lint"]["ok"], steps["lint"]["tail"])
        self.assertIn("ツールが無い", steps["lint"]["tail"])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    WORKFLOWS = """name: ci
on:
  pull_request:
jobs:
  py:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: ruff check と書いた名前は拾わない
        run: pip install ruff && ruff check src tests --output-format=github
      - run: |
          # 塊の中のコメントの行
          ruff format --check .
          echo done
      - name: 落ちても止まらない
        run: ruff check scripts || true
      - run: >-
          uv run ruff check
          extra
  web:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: web
    steps:
      - run: npm ci
      - run: npx eslint . --max-warnings 0
      - run: npm run lint
        continue-on-error: true
      - run: npx prettier --write .
      - run: cd ../docs && npx prettier --check "**/*.md"
      - run: npx eslint ${{ matrix.dir }}
      - run: yarn eslint src
"""

    def test_reads_lint_commands_from_workflow_runs(self):
        # run の段の書き方（1 行、| と > の塊、&& と || true、cd、defaults、continue-on-error）を読み分け、lint だけを拾う。PyYAML が無くても同じに読む
        sys.path.insert(0, str(PRECHECK.parent))
        import ci_lint
        root = Path(self.tmp.name) / "wf"
        (root / ".github/workflows").mkdir(parents=True)
        (root / ".github/workflows/ci.yml").write_text(self.WORKFLOWS, encoding="utf-8")
        (root / "pyproject.toml").write_text(self.PYPROJECT, encoding="utf-8")
        want = [("ruff-check", "ruff check src tests --output-format=github", ".", True, False),
                ("ruff-format", "ruff format --check .", ".", True, False),
                ("ruff-check", "ruff check scripts", ".", False, False),
                ("ruff-check", "uv run ruff check extra", ".", True, False),
                ("eslint", "npx eslint . --max-warnings 0", "web", True, False),
                ("script", "npm run lint", "web", False, False),
                ("generic", "npx prettier --check **/*.md", "docs", True, False),
                ("eslint", "npx eslint ${{ matrix.dir }}", "web", True, True),
                ("eslint", "yarn eslint src", "web", True, False)]
        try:
            import yaml  # noqa: F401
            modes = (False, True)
        except ImportError:
            modes = (False,)
        for use_yaml in modes:
            got = [(x.kind, " ".join(x.words), x.cwd, x.blocking, bool(x.reason)) for x in ci_lint.collect(root, use_yaml)]
            self.assertEqual(got, want, f"PyYAML を使う: {use_yaml}")
        # workflow に ruff check が無くても [tool.ruff] があれば ruff check . を流す。CI の物ではないので、ツールが無くても止めない
        (root / ".github/workflows/ci.yml").unlink()
        got = [(x.kind, " ".join(x.words), x.required) for x in ci_lint.collect(root)]
        self.assertEqual(got, [("ruff-check", "ruff check .", False)])


class TestSet(unittest.TestCase):
    """precheck が動かすテストの集まりが、CI（scripts/run-tests.py）と同じであること（B-075）。
    食い違うと、手元の precheck は通るのに、PR の CI がテストで落ちる。"""
    RUNNER = SKILLS.parent.parent / "scripts" / "run-tests.py"
    # 動いたことを、置き場に名前で残すテスト
    PASSING = ("import os, unittest\nfrom pathlib import Path\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n"
               "        Path(os.environ[\"RUN_TESTS_MARK\"], \"{mark}\").write_text(\"ran\")\n\n\n"
               "if __name__ == \"__main__\":\n    unittest.main()\n")
    FAILING = ("import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ng(self):\n        self.assertEqual(1, 2)\n\n\n"
               "if __name__ == \"__main__\":\n    unittest.main()\n")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.state = Path(self.tmp.name) / "state"
        self.repo.mkdir()
        self.write(".claude/skills/a/scripts/test_skill.py", self.PASSING.format(mark="skill"))
        self.write("scripts/test_root.py", self.PASSING.format(mark="root"))
        self.write("tools/deep/test_elsewhere.py", self.PASSING.format(mark="elsewhere"))

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def with_runner(self):
        if not self.RUNNER.exists():
            self.skipTest("scripts/run-tests.py が入っていない（配った先のリポジトリ）")
        self.write("scripts/run-tests.py", self.RUNNER.read_text(encoding="utf-8"))

    def start(self):
        for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "土台"),
                     ("remote", "add", "origin", "https://example.invalid/o/Tests.git")):
            subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                           capture_output=True, text=True, check=True)

    def ran(self, cmd):
        """cmd を動かし、動いたテストの名前の集まりを返す。"""
        mark = Path(tempfile.mkdtemp(dir=self.tmp.name))
        env = dict(os.environ, PR_GATE_STATE=str(self.state), RUN_TESTS_MARK=str(mark))
        r = subprocess.run(cmd, cwd=str(self.repo), capture_output=True, text=True, env=env, timeout=300)
        return r, {p.name for p in mark.iterdir()}

    def test_precheck_runs_the_same_tests_as_ci(self):
        self.with_runner()
        self.start()
        r, local = self.ran([sys.executable, "-I", str(PRECHECK), "--base", "HEAD"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, ci = self.ran([sys.executable, "scripts/run-tests.py"])
        self.assertEqual(local, ci)
        self.assertEqual(local, {"skill", "root", "elsewhere"})

    def test_failing_test_outside_the_skills_stops_precheck(self):
        self.with_runner()
        self.write("scripts/test_root.py", self.FAILING)
        self.start()
        r, _ = self.ran([sys.executable, "-I", str(PRECHECK), "--base", "HEAD"])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"NG\s+scripts/test_root\.py")

    def test_without_the_runner_the_skill_tests_still_run(self):
        # 配った先には scripts/run-tests.py が無い。スキルのテストは、今までどおり動かす
        self.start()
        r, local = self.ran([sys.executable, "-I", str(PRECHECK), "--base", "HEAD"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("skill", local)

    def test_a_failed_step_names_the_part_this_environment_lacks(self):
        # 試験が、差分のせいではなく、環境に依存が入っていないために落ちたとき、1 行に、無い部品の名前を出す
        self.write(".claude/skills/a/scripts/test_need.py", "import part_not_installed_here.sub\n")
        self.write(".claude/skills/a/scripts/test_plain.py", self.FAILING)
        self.start()
        r, _ = self.ran([sys.executable, "-I", str(PRECHECK), "--base", "HEAD"])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"NG\s+a/test_need\.py: .*（この環境に無い部品: part_not_installed_here）")
        plain = [l for l in r.stdout.splitlines() if "a/test_plain.py" in l]
        self.assertEqual(len(plain), 1, r.stdout)
        self.assertNotIn("この環境に無い部品", plain[0])  # 普通に落ちた試験には、足さない

    def test_what_the_tests_leave_in_the_temp_folder_is_removed(self):
        # 試験が消し忘れた一時のディレクトリが、precheck のあとに残らない（残ると、回すたびにディスクに溜まる）
        self.write(".claude/skills/a/scripts/test_leave.py", "import os, tempfile\nfrom pathlib import Path\n\n"
                   "Path(os.environ[\"RUN_TESTS_MARK\"], \"left\").write_text(tempfile.mkdtemp(), encoding=\"utf-8\")\n")
        self.start()
        mark = Path(tempfile.mkdtemp(dir=self.tmp.name))
        env = dict(os.environ, PR_GATE_STATE=str(self.state), RUN_TESTS_MARK=str(mark))
        r = subprocess.run([sys.executable, "-I", str(PRECHECK), "--base", "HEAD"], cwd=str(self.repo), capture_output=True, text=True,
                           env=env, timeout=300, check=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        left = Path((mark / "left").read_text(encoding="utf-8"))
        self.assertTrue(left.parent.name.startswith("precheck-"), str(left))  # 試験の一時の置き場は、precheck が用意した所になる
        self.assertFalse(left.parent.exists(), str(left))


if __name__ == "__main__":
    unittest.main()
