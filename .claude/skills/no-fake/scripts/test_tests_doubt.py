#!/usr/bin/env python3
"""tests_doubt.py（試験を疑うための検査）のテスト。

確かめること:
  - 確かめる文の無い試験を拾い、確かめる文のある補助の関数を呼ぶ試験は拾わない
  - 動かすスクリプトが HOME を読むのに、置き場を渡していない試験と、条件つきでしか渡していない試験を拾う。
    条件なしで渡している試験と、HOME を差し替えている試験は拾わない
  - 日付の定数があって時刻を渡していない試験を拾い、時刻を今から計算している試験は拾わない
  - 何を確かめる試験かが先頭に無い試験を拾う。理由を書いた ignore の種類は拾わない
  - --diff は、変わった試験だけを見る。配った先では、スキルの写しの試験を見ない
"""

import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tests_doubt as td  # noqa: E402

DOC = '"""確かめること: 例"""\n'


class Doubt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git("init", "-q")
        self.put("hooks/plain.py", "from pathlib import Path\nROOT = Path.home() / '.x'\n")
        self.put("hooks/state.py", "import os\nfrom pathlib import Path\nbase = os.environ.get('X_STATE')\nroot = Path(base) if base else Path.home() / '.x'\n")
        self.put("hooks/clock.py", "from datetime import datetime\nNOW = datetime.now()\n")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.email=t@users.noreply.github.com", "-c", "user.name=t", *args], check=True, capture_output=True)

    def put(self, rel, text):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(textwrap.dedent(text), encoding="utf-8")
        self.git("add", rel)

    def kinds(self, rel):
        return sorted(k for k, _, _ in td.check_file(self.root, rel))

    def test_each_shape_is_found_and_the_sound_ones_are_not(self):
        self.put("scripts/test_empty.py", DOC + "def check_it():\n    assert 1 == 1\n\ndef test_nothing():\n    print('x')\n\ndef test_helper():\n    check_it()\n")
        self.assertEqual(self.kinds("scripts/test_empty.py"), ["中身"])
        self.assertIn("test_nothing", td.check_file(self.root, "scripts/test_empty.py")[0][2])

        body = "import os, subprocess\nHOOK = 'plain.py'\ndef test_a():\n    assert subprocess.run(['x'], env={env}).returncode == 0\n"
        self.put("scripts/test_home.py", DOC + body.format(env="dict(os.environ)"))
        self.assertEqual(self.kinds("scripts/test_home.py"), ["HOME"])
        self.put("scripts/test_home_ok.py", DOC + body.format(env="dict(os.environ, HOME='/tmp/x')"))
        self.assertEqual(self.kinds("scripts/test_home_ok.py"), [])

        cond = "import os\nHOOK = 'state.py'\ndef run(state=None):\n    env = dict(os.environ)\n    if state:\n        env['X_STATE'] = state\n    return env\ndef test_a():\n    assert run()\n"
        self.put("scripts/test_cond.py", DOC + cond)
        self.assertEqual(self.kinds("scripts/test_cond.py"), ["HOME"])
        self.assertIn("条件つき", td.check_file(self.root, "scripts/test_cond.py")[0][2])
        self.put("scripts/test_cond_ok.py", DOC + cond.replace("    if state:\n        env['X_STATE'] = state\n", "    env['X_STATE'] = state or '/tmp/x'\n"))
        self.assertEqual(self.kinds("scripts/test_cond_ok.py"), [])
        self.put("scripts/test_none.py", DOC + "HOOK = 'state.py'\ndef test_a():\n    assert HOOK\n")
        self.assertIn("渡していない", td.check_file(self.root, "scripts/test_none.py")[0][2])

        # 試験が直に起こすシェルのスクリプトも見る。名前が文字列で出るだけの物（動かしていない）は拾わない
        self.put("hooks/launch.sh", '#!/bin/sh\nd="${X_STATE:-$HOME/.x}"\necho x >> "$d/log"\n')
        shell = "import os, subprocess\ndef test_a():\n    assert subprocess.run(['hooks/launch.sh', 'a'], env={env}).returncode == 0\n"
        self.put("test_shell.py", DOC + shell.format(env="dict(os.environ)"))
        self.assertEqual(self.kinds("test_shell.py"), ["HOME"])
        self.assertIn("X_STATE", td.check_file(self.root, "test_shell.py")[0][2])
        self.put("test_shell_ok.py", DOC + shell.format(env="dict(os.environ, X_STATE='/tmp/x')"))
        self.assertEqual(self.kinds("test_shell_ok.py"), [])
        self.put("test_shell_named.py", DOC + "NAME = 'hooks/launch.sh'\ndef test_a():\n    assert NAME\n")
        self.assertEqual(self.kinds("test_shell_named.py"), [])

        clock = "HOOK = 'clock.py'\nDAY = '2026-12-05'\ndef test_a():\n    assert DAY\n"
        self.put("scripts/test_clock.py", DOC + clock)
        self.assertEqual(self.kinds("scripts/test_clock.py"), ["時刻"])
        self.put("scripts/test_clock_ok.py", DOC + "from datetime import timedelta\n" + clock)
        self.assertEqual(self.kinds("scripts/test_clock_ok.py"), [])

        self.put("scripts/test_nodoc.py", '"""hook のテスト。"""\ndef test_a():\n    assert True\n')
        self.assertEqual(self.kinds("scripts/test_nodoc.py"), ["設計"])
        self.put("scripts/test_ignored.py", DOC + "# test-doubt: ignore HOME（本物の置き場とつながることを見る試験）\n" + body.format(env="dict(os.environ)"))
        self.assertEqual(self.kinds("scripts/test_ignored.py"), [])

    def test_diff_sees_changed_tests_and_copies_are_skipped_outside_the_source(self):
        self.put("scripts/test_old.py", '"""x"""\ndef test_a():\n    assert True\n')
        self.put(".claude/skills/s/scripts/test_copy.py", '"""x"""\ndef test_a():\n    assert True\n')
        self.git("commit", "-q", "-m", "base")
        self.put("scripts/test_new.py", '"""x"""\ndef test_a():\n    assert True\n')
        self.assertEqual(td.test_files(self.root, "HEAD"), ["scripts/test_new.py"])
        self.assertEqual(td.test_files(self.root, None), ["scripts/test_new.py", "scripts/test_old.py"])  # 配った先: 写しを見ない
        self.put("CLAUDE.md", "# Ciel での作業ルール\n")
        self.assertIn(".claude/skills/s/scripts/test_copy.py", td.test_files(self.root, None))  # 元のリポジトリ: 見る
        self.assertEqual(td.main([str(self.root)]), 0)
        self.assertEqual(td.main([str(self.root), "--strict"]), 1)


if __name__ == "__main__":
    unittest.main()
