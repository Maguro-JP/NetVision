#!/usr/bin/env python3
"""budget.py が、測るために動かしたフックに、動かした人の記録（HOME の下）を書かせないことを確かめる。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "budget.py"
# 一言のたびに記録を書くフックの見本（user-emotion の emotion.py と同じ置き場に 1 行足して、3 文字を出す）
HOOK = ("import pathlib\n"
        "d = pathlib.Path.home() / '.claude' / 'state' / 'user-emotion'\n"
        "d.mkdir(parents=True, exist_ok=True)\n"
        "(d / 'metrics.jsonl').open('a').write('{}\\n')\n"
        "print('abc', end='')\n")


class Budget(unittest.TestCase):
    def test_measuring_does_not_write_into_the_callers_records(self):
        """測るために動かしたフックが一言の記録（metrics.jsonl）を書いても、動かした人の HOME の下には増えない
        （測った回の行が、週 1 回の「短い一言の数」に混ざった）。フックの出力の文字数は、今まで通りに数える。"""
        with tempfile.TemporaryDirectory() as tmp:
            repo, home = Path(tmp) / "repo", Path(tmp) / "home"
            (repo / ".claude").mkdir(parents=True)
            home.mkdir()
            (repo / "hook.py").write_text(HOOK, encoding="utf-8")
            conf = {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": f"{sys.executable} hook.py"}]}]}}
            (repo / ".claude" / "settings.json").write_text(json.dumps(conf), encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(repo)], capture_output=True, text=True, timeout=120, env=dict(os.environ, HOME=str(home)))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("UserPromptSubmit 3 文字", r.stdout)
            self.assertEqual(sorted(str(p.relative_to(home)) for p in home.rglob("metrics.jsonl")), [])


if __name__ == "__main__":
    unittest.main()
