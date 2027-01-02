#!/usr/bin/env python3
"""crash_check.py を、作ったリポジトリで確かめる。"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import crash_check  # noqa: E402
import tools  # noqa: E402


def make_repo(files: dict) -> Path:
    d = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    for rel, text in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=d, check=True)
    subprocess.run(["git", "-c", "user.email=t@users.noreply.github.com", "-c", "user.name=t", "commit", "-q", "-m", "init"], cwd=d, check=True)
    return d


class Crash(unittest.TestCase):
    def test_syntax_error(self):
        root = make_repo({"a.py": "def f(:\n    pass\n"})
        used, missing = [], []
        f = crash_check.syntax(root, ["a.py"], used, missing)
        self.assertEqual([x.id for x in f], ["C01"])
        self.assertEqual(f[0].sev, "重大")

    def test_bom_is_not_syntax_error(self):
        # 先頭の BOM は Python 自身は読める。構文の誤りにしない。BOM と関係の無い誤りは重大のまま
        bom = chr(0xFEFF)
        root = make_repo({"a.py": bom + "def f():\n    return 1\n", "b.py": bom + "def f(:\n    pass\n"})
        f = crash_check.syntax(root, ["a.py", "b.py"], [], [])
        self.assertEqual([(x.path, x.id) for x in f], [("b.py", "C01")])

    def test_clean(self):
        root = make_repo({"a.py": "def f():\n    return 1\n"})
        f, used, missing = crash_check.scan(root, ["a.py"], no_tests=True, no_smoke=True)
        self.assertEqual([x for x in f if x.sev == "重大"], [])

    def test_smoke_crash(self):
        root = make_repo({"main.py": "import argparse\nraise RuntimeError('boom')\n"})
        f = crash_check.smoke(root)
        self.assertEqual([x.id for x in f], ["C06"])
        self.assertEqual(f[0].sev, "重大")

    def test_smoke_missing_dependency_is_notice_and_only_filter(self):
        root = make_repo({"main.py": "import argparse\nimport nonexistent_module_xyz\n"})
        f = crash_check.smoke(root)
        self.assertEqual([(x.id, x.sev) for x in f], [("C07", "注意")])  # 依存が無い環境は、不具合と決めない
        self.assertEqual(crash_check.smoke(root, only=set()), [])  # 差分の検査では、変えていない入口を動かさない

    def test_smoke_ok_and_gui(self):
        root = make_repo({"main.py": "import argparse\np = argparse.ArgumentParser()\np.parse_args()\n",
                          "app.py": "import webview\nimport argparse\n"})
        f = crash_check.smoke(root)
        self.assertEqual([(x.id, x.sev) for x in f], [("C07", "注意")])

    def test_tests_fail(self):
        root = make_repo({"tests/test_x.py": "def test_x():\n    assert 1 == 2\n"})
        used, missing = [], []
        f = crash_check.tests(root, used, missing)
        if "pytest" in missing:
            self.skipTest("pytest が無い")
        self.assertEqual([x.id for x in f], ["C05"])

    def test_cli(self):
        root = make_repo({"a.py": "x = (\n"})
        r = subprocess.run([sys.executable, str(HERE / "crash_check.py"), str(root), "--no-tests", "--no-smoke"], capture_output=True, text=True,
                           env=dict(os.environ, CODE_CHECK_NO_TOOLS="1"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("C01", r.stdout)
        self.assertIn("バグやクラッシュ: 重大 1", r.stdout)


TRACE = "Traceback (most recent call last):\n  File \"cli.py\", line 1, in <module>\nModuleNotFoundError: No module named 'gone'\n"


def fake_tool(bin_dir: Path, name: str, out: str = "", err: str = "", code: int = 0) -> None:
    """決まった出力と終了コードを返すだけの道具を、bin_dir に置く。"""
    p = bin_dir / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.write({out!r})\nsys.stderr.write({err!r})\nsys.exit({code})\n", encoding="utf-8")
    p.chmod(0o755)



class ToolsThatGiveNothing(unittest.TestCase):
    """入っているのに結果を出さなかった道具を、使った物に数えないか。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin = Path(tmp.name)

    def repo(self, files: dict) -> Path:
        root = make_repo(files)
        self.addCleanup(shutil.rmtree, root, True)
        return root

    def only_fakes(self, *more):
        """偽の道具の場所を先頭にした PATH。"""
        return mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(self.bin), *more])})

    @staticmethod
    def gave_nothing(missing):
        return sorted(m.split("（")[0] for m in missing if isinstance(m, tools.Broken))

    def test_crashing_shellcheck_falls_back_to_bash(self):
        root = self.repo({"a.sh": "#!/bin/sh\nif true; then\n  echo x\n"})  # fi が無い
        fake_tool(self.bin, "shellcheck", err=TRACE, code=1)
        used, missing = [], []
        with self.only_fakes(str(Path(shutil.which("bash")).parent)):
            found = crash_check.syntax(root, ["a.sh"], used, missing)
        self.assertEqual([x.id for x in found], ["C01"])
        self.assertNotIn("shellcheck", used)
        self.assertEqual(self.gave_nothing(missing), ["shellcheck"])

    def test_crashing_ruff_is_not_used(self):
        root = self.repo({"a.py": "x = 1\n"})
        fake_tool(self.bin, "ruff", err=TRACE, code=1)
        used, missing = [], []
        with self.only_fakes():
            crash_check.undefined(root, ["a.py"], used, missing)
        self.assertEqual((used, self.gave_nothing(missing)), ([], ["ruff"]))
        # 検出が無い回（空の結果）は、使った物
        fake_tool(self.bin, "ruff", out="[]\n")
        used, missing = [], []
        with self.only_fakes():
            crash_check.undefined(root, ["a.py"], used, missing)
        self.assertEqual((used, missing), (["ruff"], []))

    def test_eslint_and_tsc_that_give_nothing_are_not_used(self):
        root = self.repo({"a.js": "const a = 1;\n", "a.ts": "const b: number = 1;\n", "eslint.config.js": "module.exports = [];\n", "tsconfig.json": "{}\n"})
        fake_tool(self.bin, "eslint", err="Oops! Something went wrong! :(\nError: Cannot find module 'x'\n", code=2)
        fake_tool(self.bin, "tsc", out="error TS18003: No inputs were found in config file 'tsconfig.json'.\n", code=2)
        used, missing = [], []
        with self.only_fakes():
            found = crash_check.js_checks(root, ["a.js", "a.ts"], used, missing)
        self.assertEqual((found, used, self.gave_nothing(missing)), ([], [], ["eslint", "tsc"]))
        # 型の誤りを出して落ちた回は、tsc が見た回
        fake_tool(self.bin, "eslint", out="[]\n")
        fake_tool(self.bin, "tsc", out="a.ts(1,7): error TS2322: Type 'string' is not assignable to type 'number'.\n", code=2)
        used, missing = [], []
        with self.only_fakes():
            found = crash_check.js_checks(root, ["a.js", "a.ts"], used, missing)
        self.assertEqual(([x.id for x in found], sorted(used), missing), (["TS2322"], ["eslint", "tsc"], []))


if __name__ == "__main__":
    unittest.main()
