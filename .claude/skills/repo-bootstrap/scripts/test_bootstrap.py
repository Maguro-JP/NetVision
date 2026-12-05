#!/usr/bin/env python3
"""bootstrap.sh が作る test.sh（止まる前に走るテスト）を、一時のリポジトリに土台を置いて動かして確かめる。

この道具が守る決まりは、自分が止めた直後の再実行（stop_hook_active が真）では、test.sh がテストを流さないこと。
戻ると、テストが落ちている間、止めた直後にまた止める。見分けは、入力の JSON の書き方（空白、改行）で変わっては
いけないので、書き方を変えて渡す。偽のとき・読めない入力のときにテストを流さなくなると、落ちたテストを黙って
通すので、流すことも見る。
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BOOTSTRAP = Path(__file__).resolve().parent / "bootstrap.sh"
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


if __name__ == "__main__":
    unittest.main()
