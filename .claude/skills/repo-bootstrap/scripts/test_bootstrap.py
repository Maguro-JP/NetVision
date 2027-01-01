#!/usr/bin/env python3
"""bootstrap.sh が作る test.sh（止まる前に走るテスト）を、一時のリポジトリに土台を置いて動かして確かめる。

この道具が守る決まりは、自分が止めた直後の再実行（stop_hook_active が真）では、test.sh がテストを流さないこと。
戻ると、テストが落ちている間、止めた直後にまた止める。見分けは、入力の JSON の書き方（空白、改行）で変わっては
いけないので、書き方を変えて渡す。偽のとき・読めない入力のときにテストを流さなくなると、落ちたテストを黙って
通すので、流すことも見る。

もう 1 つは、既にある CLAUDE.md に「## ユーザーの決めたこと」の節が無いことを「手でやること」に出すこと。
節が無いと skill-sync の rules_sync.py は何も写さないので、黙っていると、決まりが入らないまま土台を置いたことになる。
"""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

BOOTSTRAP = Path(__file__).resolve().parent / "bootstrap.sh"


class PublicRepoCi(unittest.TestCase):
    """公開のリポジトリに置く CI と、ひな形の設定が呼ぶ起動役が、置いたままの形で動くことを確かめる（B-136）。

    置いた CI が最初の push で落ちる、置いた設定のフックが全部動かない、のどちらも、土台を置いた人には原因が見えない。
    """

    def bootstrap(self, files: dict) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name)
        repo = t / "repo"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True, env=env)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/o/r.git"], check=True, capture_output=True, env=env)
        for name, body in files.items():
            (repo / name).write_text(body, encoding="utf-8")
        # 公開範囲の問い合わせ（gh api repos/o/r --jq .private）には、公開（false）と答える。外には出ない
        (t / "bin").mkdir()
        (t / "bin" / "gh").write_text("#!/bin/sh\necho false\n", encoding="utf-8")
        (t / "bin" / "gh").chmod(0o755)
        (t / "no-ciel").mkdir()
        env = dict(env, CIEL=str(t / "no-ciel"), PATH=str(t / "bin") + os.pathsep + env.get("PATH", ""))
        r = subprocess.run(["bash", str(BOOTSTRAP), str(repo)], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return repo

    def test_node_checks_are_joined_with_and(self):
        pkg = json.dumps({"scripts": {"lint": "eslint .", "typecheck": "tsc --noEmit", "test": "node --test"}})
        ci = (self.bootstrap({"package.json": pkg}) / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
        self.assertIn("      - run: npm run lint && npm run typecheck\n", ci)
        self.assertNotIn("@@", ci)

    def test_python_ci_installs_the_checker_it_runs(self):
        ci = (self.bootstrap({"pyproject.toml": "[tool.ruff]\nline-length = 100\n"}) / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
        self.assertIn("      - run: ruff check .\n", ci)
        self.assertRegex(ci, r"pip install [^\n]*\bruff\b")

    def test_every_launcher_the_settings_call_is_placed(self):
        repo = self.bootstrap({"package.json": json.dumps({"scripts": {"test": "node --test"}})})
        settings = json.loads((repo / ".claude" / "settings.json").read_text(encoding="utf-8"))
        called = {m for groups in settings["hooks"].values() for g in groups for h in g["hooks"]
                  for m in re.findall(r"\.claude/hooks/[\w.-]+\.sh", h["command"])}
        self.assertIn(".claude/hooks/run.sh", called)
        self.assertEqual(sorted(c for c in called if not os.access(repo / c, os.X_OK)), [])
# 同じ入力の、JSON の書き方。JSON は区切りの前後に空白や改行を入れてよいので、フックはどの書き方でも同じに動く
WRITINGS = {
    "空白無し": lambda e: json.dumps(e, separators=(",", ":")),
    "コロンのあとに空白（json.dumps の既定）": json.dumps,
    "コロンの前後に空白": lambda e: json.dumps(e, separators=(" , ", " : ")),
    "改行と字下げ": lambda e: json.dumps(e, indent=2),
}


class GeneratedTestHook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.repo = tmp / "repo"
        # 外側の git の環境変数（フックの中で動かしたときの GIT_DIR など）が、一時のリポジトリの外を指さないようにする
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, capture_output=True, env=self.env)
        # テストのコマンドが 1 つ見つかり（make test）、必ず落ちるリポジトリ。make の無い機械でも、コマンドの失敗として同じに落ちる
        (self.repo / "Makefile").write_text("test:\n\t@echo 落ちるテスト; exit 1\n", encoding="utf-8")
        # 外に出ない。スキルの取り込みは、Ciel の無い場所を指して飛ばす。公開範囲の問い合わせ（gh）は、必ず失敗する物に替える
        (tmp / "bin").mkdir()
        (tmp / "bin" / "gh").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (tmp / "bin" / "gh").chmod(0o755)
        (tmp / "no-ciel").mkdir()
        env = dict(self.env, CIEL=str(tmp / "no-ciel"), PATH=str(tmp / "bin") + os.pathsep + self.env.get("PATH", ""))
        r = subprocess.run(["bash", str(BOOTSTRAP), str(self.repo)], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.hook = self.repo / ".claude" / "hooks" / "test.sh"
        self.assertIn("make test", self.hook.read_text(encoding="utf-8"))

    def tearDown(self):
        self.tmp.cleanup()

    def feed(self, raw):
        r = subprocess.run(["bash", str(self.hook)], input=raw, cwd=self.repo, capture_output=True, text=True, env=self.env, timeout=60)
        return r.returncode, r.stderr

    def test_does_not_run_again_while_the_stop_hook_is_active(self):
        # 文字の並びで見分けると、空白の入った書き方で外れて、止めた直後にまたテストを流して止める（B-028 と同じ原因）
        for name, write in WRITINGS.items():
            with self.subTest(shape=name, stop_hook_active=True):
                self.assertEqual(self.feed(write({"stop_hook_active": True})), (0, ""))
            with self.subTest(shape=name, stop_hook_active=False):
                code, err = self.feed(write({"stop_hook_active": False}))
                self.assertEqual(code, 2)
                self.assertIn("[make test]", err)

    def test_input_that_is_not_a_json_object_still_runs_the_tests(self):
        # 手で確かめるときの入力（echo '{}'）や、読めない入力では、テストを流す。見分けを JSON の読み取りに替えても変えない
        for raw in ("{}", "", "JSON ではない文", "[1, 2]"):
            with self.subTest(raw=raw):
                code, err = self.feed(raw)
                self.assertEqual(code, 2)
                self.assertIn("[make test]", err)


class InferredTests(unittest.TestCase):
    """止まる前に走るテストのコマンドの推定。そのリポジトリが動かし方を決めていれば、それを使う。"""

    def hook(self, scripts):
        """package.json（scripts）と tests/ のあるリポジトリに土台を置き、置かれた test.sh の文を返す。"""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            repo = tmp / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True, env=env)
            (repo / "package.json").write_text(json.dumps({"name": "x", "scripts": scripts}), encoding="utf-8")
            (repo / "tests").mkdir()
            # 外に出ない（GeneratedTestHook と同じ）
            (tmp / "bin").mkdir()
            (tmp / "bin" / "gh").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            (tmp / "bin" / "gh").chmod(0o755)
            (tmp / "no-ciel").mkdir()
            env.update(CIEL=str(tmp / "no-ciel"), PATH=str(tmp / "bin") + os.pathsep + env.get("PATH", ""))
            r = subprocess.run(["bash", str(BOOTSTRAP), str(repo)], capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return (repo / ".claude" / "hooks" / "test.sh").read_text(encoding="utf-8")

    def test_a_python_runner_declared_in_package_json_wins_over_the_guess(self):
        # tests/ があるだけで pytest と推定し、unittest で動かすと決めてあるリポジトリの試験を、入っていない道具で落とした
        for name in ("test:py", "test:python"):
            with self.subTest(name):
                text = self.hook({"test": "vitest run", name: "python3 -m unittest discover -s tests -t ."})
                self.assertIn("out=$(npm test 2>&1)", text)
                self.assertIn(f"out=$(npm run {name} 2>&1)", text)
                self.assertNotIn("pytest", text)

    def test_the_guess_stays_when_nothing_is_declared(self):
        for name, scripts in {"test だけ": {"test": "vitest run"}, "似た名前": {"test": "vitest run", "test:pyramid": "node x.js"}, "scripts が空": {}}.items():
            with self.subTest(name):
                text = self.hook(scripts)
                self.assertIn("out=$(python3 -m pytest -q 2>&1)", text)
                self.assertNotIn("npm run test:py", text)


class RulesSectionNote(unittest.TestCase):
    NOTE = "CLAUDE.md に「## ユーザーの決めたこと」の節が無い"

    def place(self, claude_md, prepare=None):
        """CLAUDE.md（None なら無し）のあるリポジトリに土台を置き、「手でやること」から後ろと、置いたあとの CLAUDE.md を返す。
        prepare は、土台を置く前に、リポジトリに手を入れる関数（repo を受け取る）。"""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            repo = tmp / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True, env=env)
            if claude_md is not None:
                (repo / "CLAUDE.md").write_bytes(claude_md.encode("utf-8"))
            if prepare:
                prepare(repo)
            # 外に出ない（GeneratedTestHook と同じ）
            (tmp / "bin").mkdir()
            (tmp / "bin" / "gh").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            (tmp / "bin" / "gh").chmod(0o755)
            (tmp / "no-ciel").mkdir()
            env.update(CIEL=str(tmp / "no-ciel"), PATH=str(tmp / "bin") + os.pathsep + env.get("PATH", ""))
            r = subprocess.run(["bash", str(BOOTSTRAP), str(repo)], capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("手でやること:", r.stdout)
            return r.stdout.split("手でやること:", 1)[1], (repo / "CLAUDE.md").read_bytes().decode("utf-8")

    PRE_PUSH = "pre-push のフックがある"

    @staticmethod
    def hook_at(rel, hooks_path=""):
        """リポジトリの rel に pre-push を置く関数を返す。hooks_path があれば core.hooksPath に書く。"""
        def prepare(repo):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            if hooks_path:
                subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", hooks_path], check=True)
        return prepare

    def test_tells_when_the_repo_has_a_pre_push_hook(self):
        # 専用のブランチへの push を pre-push が止めるリポジトリで、引き継ぎが出ないまま続いた。在ることを、入れるときに知らせる
        for name, prepare in {
            "既定の場所": self.hook_at(".git/hooks/pre-push"),
            "core.hooksPath の先": self.hook_at("tools/hooks/pre-push", "tools/hooks"),
            "husky（まだ core.hooksPath が無い）": self.hook_at(".husky/pre-push"),
            ".githooks（まだ core.hooksPath が無い）": self.hook_at(".githooks/pre-push"),
        }.items():
            with self.subTest(name):
                notes, _ = self.place(None, prepare)
                self.assertEqual(notes.count(self.PRE_PUSH), 1, notes)
                self.assertIn("claude/handoff-talk", notes)

    def test_stays_quiet_without_a_pre_push_hook(self):
        for name, prepare in {
            "フックが無い（見本の pre-push.sample だけ）": None,
            "ほかのフックだけ": self.hook_at(".git/hooks/pre-commit"),
            "core.hooksPath の先に pre-push が無い": self.hook_at("tools/hooks/pre-commit", "tools/hooks"),
        }.items():
            with self.subTest(name):
                self.assertNotIn(self.PRE_PUSH, self.place(None, prepare)[0])

    def test_tells_when_the_existing_claude_md_has_no_section(self):
        # rules_sync.py が節と読まない形。どれも決まりが写らないので、知らせる
        for name, text in {
            "節が無い": "# 決まり\n\nwork-style を読む\n",
            "本文に語が出るだけ": "# 決まり\n\n下の「## ユーザーの決めたこと」を見る\n",
            "見出しの段が違う": "# 決まり\n\n### ユーザーの決めたこと\n\n- 決まり\n",
            "見出しに続きがある": "# 決まり\n\n## ユーザーの決めたこと（追記）\n\n- 決まり\n",
        }.items():
            with self.subTest(name):
                notes, after = self.place(text)
                self.assertEqual(notes.count(self.NOTE), 1, notes)
                self.assertIn("rules_sync.py", notes)
                self.assertEqual(after, text)  # 在るファイルは書き換えない

    def test_stays_quiet_when_the_section_is_there(self):
        for name, text in {
            "節がある": "# 決まり\n\n## ユーザーの決めたこと\n\n- 決まり\n\n## 次\n",
            "節が空": "## ユーザーの決めたこと\n",
            "改行が CRLF": "# 決まり\r\n\r\n## ユーザーの決めたこと\r\n\r\n- 決まり\r\n",
            "CLAUDE.md を今回置いた": None,
        }.items():
            with self.subTest(name):
                self.assertNotIn(self.NOTE, self.place(text)[0])


if __name__ == "__main__":
    unittest.main()
