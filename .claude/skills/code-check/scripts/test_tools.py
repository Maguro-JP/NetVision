#!/usr/bin/env python3
"""tools.py を、偽の道具で確かめる。入っているのに動かない道具を「あり」「使った」と出さないこと、
動かない道具と、依存の版を固定している道具を、その道具だけの環境に入れること。"""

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
import tools  # noqa: E402

TRACE = "Traceback (most recent call last):\n  File \"cli.py\", line 1, in <module>\nModuleNotFoundError: No module named 'gone'\n"


def fake_tool(bin_dir: Path, name: str, out: str = "", err: str = "", code: int = 0) -> Path:
    """決まった出力と終了コードを返すだけの道具を、bin_dir に置く。"""
    p = bin_dir / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.write({out!r})\nsys.stderr.write({err!r})\nsys.exit({code})\n", encoding="utf-8")
    p.chmod(0o755)
    return p


def tool(name: str) -> dict:
    return next(t for t in tools.TOOLS if t["name"] == name)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        # 偽の道具だけが見える PATH と、空の HOME にする。本物が入っている環境でも、同じに動かす（tools.py は ~/.local/bin を PATH に足す）
        env = mock.patch.dict(os.environ, {"PATH": str(self.bin), "HOME": str(self.tmp / "home"), "CODE_CHECK_TOOLS_HOME": str(self.tmp / "tools home")})
        env.start()
        self.addCleanup(env.stop)
        for k in ("CODE_CHECK_NO_TOOLS", "CODE_CHECK_NO_INSTALL"):
            os.environ.pop(k, None)
        tools._PROBE.clear()
        self.addCleanup(tools._PROBE.clear)


class WorksOrNot(Case):
    """入っているのに動かない道具を、ある物・使った物に数えないか。"""

    def test_a_crashing_tool_is_not_present_or_used(self):
        fake_tool(self.bin, "semgrep", err=TRACE, code=1)
        self.assertEqual(tools.broken("semgrep"), "ModuleNotFoundError: No module named 'gone'")
        self.assertEqual(tools.version("semgrep"), "")  # 落ちた出力の 1 行目を、版として出していた
        r = subprocess.run([sys.executable, str(HERE / "tools.py"), "--only", "semgrep"], capture_output=True, text=True)
        rows = r.stdout.splitlines()
        self.assertTrue(rows[0].lstrip().startswith("動かない"), r.stdout + r.stderr)
        self.assertIn("使った 無し ／ 無し 無し ／ 動かなかった semgrep（ModuleNotFoundError", rows[-1])
        self.assertTrue(rows[-1].endswith(f"（入れ直し方: {tools.INSTALL_CMD}）"), rows[-1])

    def test_a_version_flag_the_tool_does_not_know_is_not_a_crash(self):
        # 使い方を出して 2 で終わる道具を、動かない物にしない（入れ直させない）
        fake_tool(self.bin, "markdownlint-cli2", out="markdownlint-cli2 v0.1.0\nUsage: markdownlint-cli2 glob\n", code=2)
        fake_tool(self.bin, "ruff", out="ruff 0.1.2\n")
        self.assertEqual((tools.broken("markdownlint-cli2"), tools.broken("ruff"), tools.broken("bandit")), ("", "", ""))
        self.assertEqual(tools.version("ruff"), "0.1.2")
        self.assertEqual(tools.version("bandit"), "")  # 入っていない物

    def test_a_tool_that_cannot_start_is_broken(self):
        p = self.bin / "bandit"
        p.write_text("#!" + str(self.tmp / "no-such-python") + "\n", encoding="utf-8")
        p.chmod(0o755)
        self.assertTrue(tools.broken("bandit"))


class Line(unittest.TestCase):
    """検査の出力の先頭の 1 行。"""

    def test_line_keeps_its_form_and_adds_what_gave_nothing(self):
        how = tools.INSTALL_CMD
        self.assertEqual(tools.tools_line(["ruff"], ["bandit"]), f"ツール: 使った ruff ／ 無し bandit（入れ方: {how}）")
        self.assertEqual(tools.tools_line([], []), "ツール: 使った 無し ／ 無し 無し")
        missing = sorted({tools.no_result("semgrep", 1, TRACE), "bandit"})  # 検査のスクリプトは、重なりを除いて並べてから渡す
        self.assertEqual(tools.tools_line(["ruff"], missing),
                         f"ツール: 使った ruff ／ 無し bandit（入れ方: {how}） ／ 動かなかった semgrep（ModuleNotFoundError: No module named 'gone'）（入れ直し方: {how}）")

    def test_reason_is_one_short_line(self):
        self.assertEqual(tools.why(124, "timeout"), "時間切れ")
        self.assertEqual(tools.why(3, " \n"), "終了コード 3 で、出力が無い")
        self.assertEqual(tools.why(1, "a | b ／ c `d`\n"), "a / b / c /d/")
        self.assertEqual(len(tools.why(1, "x" * 500)), 80)


class Install(Case):
    """--install が、どの道具を、どこに入れるか。入れる処理そのものは動かさない。"""

    def install(self, names, present=(), bad=None, venv_ok=True):
        """(結果, 呼んだ入れ方) を返す。"""
        bad = dict(bad or {})
        have = set(present)
        calls = []
        by_pkg = {t["pkg"]: t for t in tools.TOOLS}

        def run(cmd, **kw):
            pkgs = [by_pkg[c] for c in cmd if c in by_pkg]
            calls.append(("pip --user" if "--user" in cmd else cmd[0], sorted(t["name"] for t in pkgs)))
            have.update(t["exe"] for t in pkgs)  # 入る。動かなかった物は、同じ場所に入れ直しても、動かないまま
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def venv(t):
            calls.append(("venv", [t["name"]]))
            if venv_ok:
                have.add(t["exe"])
                bad.pop(t["name"], None)
            return venv_ok, "" if venv_ok else "専用の環境を作れない: ensurepip is not available"

        with mock.patch.object(tools.shutil, "which", lambda exe: f"/bin/{exe}" if exe in have else None), \
                mock.patch.object(tools.subprocess, "run", run), mock.patch.object(tools, "_install_venv", venv), \
                mock.patch.object(tools, "broken", lambda name: bad.get(name, "")), mock.patch.object(tools, "ensure_path", lambda: None):
            return tools.install(names), calls

    def test_missing_semgrep_goes_to_its_own_environment(self):
        # semgrep は依存の版を固定している。開発する物と同じ場所に入れると、どちらかが動かなくなる
        self.assertEqual(self.install(["semgrep"]), ([("semgrep", True, "")], [("venv", ["semgrep"])]))

    def test_missing_tool_without_pinned_dependencies_goes_to_the_user_site(self):
        self.assertEqual(self.install(["bandit"]), ([("bandit", True, "")], [("pip --user", ["bandit"])]))

    def test_broken_tool_is_reinstalled_in_its_own_environment(self):
        for name in ("semgrep", "bandit"):
            with self.subTest(name=name):
                got = self.install([name], present=[tool(name)["exe"]], bad={name: "ModuleNotFoundError: x"})
                self.assertEqual(got, ([(name, True, "")], [("venv", [name])]))

    def test_broken_tool_is_never_reinstalled_in_the_shared_place(self):
        # pip --user で入れ直すと、pip が、開発する物の依存の版を、道具に合わせて動かす
        got, calls = self.install(["semgrep"], present=["semgrep"], bad={"semgrep": "ModuleNotFoundError: x"}, venv_ok=False)
        self.assertEqual(got, [("semgrep", False, "専用の環境を作れない: ensurepip is not available")])
        self.assertEqual(calls, [("venv", ["semgrep"])])

    def test_missing_tool_falls_back_to_the_user_site_when_no_environment_can_be_made(self):
        got, calls = self.install(["semgrep"], venv_ok=False)
        self.assertEqual(got, [("semgrep", True, "")])
        self.assertEqual(calls, [("venv", ["semgrep"]), ("pip --user", ["semgrep"])])

    def test_pytest_stays_in_the_project_environment(self):
        got, calls = self.install(["pytest"], present=["pytest"], bad={"pytest": "ImportError: x"})
        self.assertEqual(got, [("pytest", False, "まだ動かない: ImportError: x")])
        self.assertEqual(calls, [("pip --user", ["pytest"])])

    def test_working_tool_and_the_switch_that_stops_installing(self):
        self.assertEqual(self.install(["ruff"], present=["ruff"]), ([], []))
        with mock.patch.dict(os.environ, {"CODE_CHECK_NO_INSTALL": "1"}):
            got = self.install(["semgrep", "bandit"])
        self.assertEqual(got, ([("bandit", False, "CODE_CHECK_NO_INSTALL=1"), ("semgrep", False, "CODE_CHECK_NO_INSTALL=1")], []))


class OwnEnvironment(Case):
    """その道具だけの環境と、呼び出し役。環境を作る処理と pip は、置き場に実行ファイルを置くだけの物に替える。"""

    def test_wrapper_runs_the_tool_from_its_own_environment(self):
        real = subprocess.run

        def run(cmd, **kw):
            if cmd[1:3] == ["-m", "venv"]:
                (Path(cmd[-1]) / "bin").mkdir(parents=True)
            elif cmd[1:4] == ["-m", "pip", "install"]:
                exe = Path(cmd[0]).parent / "semgrep"
                exe.write_text(f"#!{sys.executable}\nimport sys\nprint(sys.argv[1:])\n", encoding="utf-8")
                exe.chmod(0o755)
            else:
                return real(cmd, **kw)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(tools.subprocess, "run", run):
            self.assertEqual(tools._install_venv(tool("semgrep")), (True, ""))
        call = Path(os.environ["CODE_CHECK_TOOLS_HOME"]) / "bin" / "semgrep"
        # 置き場の名前に空白があっても、呼び出し役が、引数をそのまま渡す
        r = subprocess.run([str(call), "scan", "a b"], capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "['scan', 'a b']", r.stderr)
        # 動かない共有の物が PATH にあっても、入れ直した物を先に見つける
        fake_tool(self.bin, "semgrep", err=TRACE, code=1)
        tools.ensure_path()
        self.assertEqual(shutil.which("semgrep"), str(call))
        tools._PROBE.clear()
        self.assertEqual(tools.broken("semgrep"), "")

    def test_reason_when_the_environment_cannot_be_made(self):
        def run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, "", "Error: ensurepip is not available\n")

        with mock.patch.object(tools.subprocess, "run", run):
            got = tools._install_venv(tool("semgrep"))
        self.assertEqual(got, (False, "専用の環境を作れない: Error: ensurepip is not available"))


if __name__ == "__main__":
    unittest.main()
