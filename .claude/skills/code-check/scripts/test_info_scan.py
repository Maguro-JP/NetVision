#!/usr/bin/env python3
"""info_scan.py と code_nudge.py を、作った中身で確かめる。悪い例は文字列を分けて書く。"""

import json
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
import info_scan  # noqa: E402
import tools  # noqa: E402

HOOK = HERE.parent / "hooks" / "code_nudge.py"


def ids(findings):
    return sorted({f.id for f in findings})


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


class Text(unittest.TestCase):
    def test_log_secret(self):
        f = info_scan.scan_text("a.py", "print('tok', " + "api" + "_key)")
        self.assertIn("I04", ids(f))
        self.assertEqual(info_scan.scan_text("a.py", "print('Enter pass" + "word:')"), [])
        self.assertEqual(info_scan.scan_text("a.py", "logger.info('token length %d', len(" + "token))"), [])
        self.assertEqual(info_scan.scan_text("a.py", "print(f'約 {tokens(text)} トークン')"), [])
        self.assertEqual([f.sev for f in info_scan.scan_text("notes.md", "https://deploy:p" + "w@artifacts.example.net")], ["注意"])  # 文書の中は注意
        self.assertEqual(info_scan.scan_text("notes.md", "https://deploy:p" + "w@host.example.net  # secret-leak-check: ignore"), [])

    def test_shell_exit_code_echo_is_not_a_secret_output(self):
        # 鍵の語がある文と、終了コードだけを出す echo が同じ行にあっても、echo は鍵を出していない（B-053）
        self.assertEqual(info_scan.scan_text("a.sh", "cat to" + "ken.txt; echo \"rc=$?\""), [])
        self.assertEqual(info_scan.scan_text("a.sh", "python3 x.py --to" + "ken \"${T}\" && echo \"rc=$?\""), [])
        # 同じ文の中で鍵を echo するものは、これまで通り見つける
        self.assertIn("I04", ids(info_scan.scan_text("a.sh", "echo $pass" + "word")))
        self.assertIn("I04", ids(info_scan.scan_text("a.sh", "cat x; echo $api" + "_key")))

    def test_url_secret(self):
        f = info_scan.scan_text("a.js", "fetch('https://api.example.net/v1?api" + "_key=abc123')")
        self.assertIn("I05", ids(f))
        self.assertIn("I08", ids(f))
        self.assertEqual(ids(info_scan.scan_text("a.js", "fetch(`https://api.example.net/v1?api" + "_key=${k}`)")), ["I08"])

    def test_chmod_key(self):
        f = info_scan.scan_text("a.py", "key = p / 'id_rsa'\nos.chmod(key, 0o" + "644)")
        self.assertIn("I07", ids(f))

    def test_pii_and_telemetry(self):
        f = info_scan.scan_text("m.py", "class User:\n    email = Column()\n    phone = Column()\nimport sentry_sdk\n")
        self.assertIn("I09", ids(f))
        self.assertIn("I10", ids(f))

    def test_age_as_elapsed_time_is_not_personal_info(self):
        f = info_scan.scan_text("m.py", "age = now - mtime\nif age > 3600:\n    pass\n")
        self.assertNotIn("I09", ids(f))

    def test_age_as_person_attribute_is_personal_info(self):
        for src in ("user_age = 30\n", "d = {'age': 30}\n", "age INTEGER NOT NULL,\n"):
            self.assertIn("I09", ids(info_scan.scan_text("m.py", src)), src)

    def test_bare_age_needs_a_person_cue(self):
        for src in ("age = 30\n", "age: int\n", "def f(user):\n    x = 1\n    age = row[2]\n"):
            self.assertIn("I09", ids(info_scan.scan_text("m.py", src)), src)
        for src in ("max_age = 3600\n", "cache_age = 10\n", "user = 1\nage = time.time() - start\n", "age = row[2]\n"):
            self.assertNotIn("I09", ids(info_scan.scan_text("m.py", src)), src)

    def test_test_files_only_output_rules(self):
        f = info_scan.scan_text("test_a.py", "os.chmod(key, 0o" + "644)\nclass U:\n    email = 1\n", test=True)
        self.assertEqual(f, [])


class Repo(unittest.TestCase):
    def test_tracked_env(self):
        root = make_repo({".env": "A=1\n", "a.py": "x = 1\n", ".env.example": "A=\n", "notes.db": "", ".gitignore": "*.pyc\n"})
        f = info_scan.tracked_files(root, ["a.py"])
        got = {(x.id, x.path) for x in f}
        self.assertIn(("I01", ".env"), got)
        self.assertNotIn(("I01", ".env.example"), got)
        self.assertIn(("I02", "notes.db"), got)
        self.assertIn(("I03", ".gitignore"), got)

    def test_diff_mode_does_not_scan_the_whole_tree(self):
        root = make_repo({".env": "A=1\n", "a.py": "x = 1\n", ".gitignore": "*.pyc\n"})
        env = dict(os.environ, CODE_CHECK_NO_TOOLS="1", CIEL_ROOT="/nonexistent")
        (root / "a.py").write_text("x = 2\n", encoding="utf-8")
        r = subprocess.run([sys.executable, str(HERE / "info_scan.py"), str(root), "--diff", "HEAD"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # 前からある .env では止めない
        self.assertNotIn("I01", r.stdout)
        r = subprocess.run([sys.executable, str(HERE / "info_scan.py"), str(root)], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)  # 木全体の検査では見つける
        self.assertIn("I01", r.stdout)

    def test_cli_without_tools(self):
        root = make_repo({"a.py": "print('x', pass" + "word)\n"})
        env = dict(os.environ, CODE_CHECK_NO_TOOLS="1", CIEL_ROOT="/nonexistent")
        r = subprocess.run([sys.executable, str(HERE / "info_scan.py"), str(root)], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("I04", r.stdout)
        self.assertIn("無し", r.stdout)


class CielSkillsDefault(unittest.TestCase):
    def test_default_is_the_clone_holding_the_script(self):
        # 別の場所に置いた clone で CIEL_ROOT が無いとき、決め打ちの場所ではなく自分の clone のスキルを見る
        d = Path(tempfile.mkdtemp())
        dest = d / ".claude" / "skills" / "code-check" / "scripts"
        dest.mkdir(parents=True)
        (dest / "common.py").write_text((HERE / "common.py").read_text(encoding="utf-8"), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "CIEL_ROOT"}
        r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import common; print(common.CIEL_SKILLS)", str(dest)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(r.stdout.strip()).resolve(), (d / ".claude" / "skills").resolve())


class Hook(unittest.TestCase):
    def run_hook(self, path, env=None):
        payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(path), "content": "x"}})
        r = subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True, text=True, timeout=60, env=env)
        out = r.stdout.strip()
        if not out:
            return ""
        # 素の標準出力は Claude に届かない。additionalContext の形で出ていることを、ここで見る（形が違えば KeyError で落ちる）
        d = json.loads(out)
        self.assertEqual(d["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        return d["hookSpecificOutput"]["additionalContext"]

    def tree(self) -> Path:
        """git の作業の木（出す物の置き場）。フックは、どのリポジトリにも入っていないファイルを見ない。"""
        d = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        return d

    def test_hook_silent_outside_any_repository(self):
        # 一時の置き場のスクリプトは出す物ではない。重大の形があっても黙る（B-053）
        d = Path(tempfile.mkdtemp())
        bad = d / "b.py"
        bad.write_text("import subprocess\nsubprocess.run(f'ls {d}', sh" + "ell=True)\n", encoding="utf-8")
        self.assertEqual(self.run_hook(bad), "")
        in_tree = self.tree() / "b.py"
        in_tree.write_text(bad.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertIn("重大", self.run_hook(in_tree))

    def test_hook_flags_shell_and_syntax(self):
        d = self.tree()
        bad = d / "b.py"
        bad.write_text("import subprocess\nsubprocess.run(f'ls {d}', sh" + "ell=True)\n", encoding="utf-8")
        out = self.run_hook(bad)
        self.assertIn("code-check:", out)
        self.assertIn("重大", out)
        self.assertLessEqual(len(out), 300)
        broken = d / "c.py"
        broken.write_text("def f(:\n", encoding="utf-8")
        self.assertIn("C01", self.run_hook(broken))

    def test_hook_flags_a_variable_passed_to_the_shell_without_ruff(self):
        # ruff の無い環境（配った先）では、正規表現の補いで見る。変数を渡す shell=True が注意で止まり、フックが黙っていた（B-027）
        d = self.tree()
        bad = d / "b.py"
        bad.write_text("import subprocess\n\n\ndef run(cmd):\n    return subprocess.run(cmd, sh" + "ell=True)\n", encoding="utf-8")
        # PATH を空の場所にして ruff を見つけさせない。HOME も変える（tools.py が ~/.local/bin を PATH に足すため）
        out = self.run_hook(bad, env=dict(os.environ, PATH=str(d / "bin"), HOME=str(d)))
        self.assertIn("V02", out)
        self.assertIn("重大", out)

    def test_hook_silent_on_clean(self):
        d = self.tree()
        ok = d / "ok.py"
        ok.write_text("import subprocess\nsubprocess.run(['ls', '-l'])\n", encoding="utf-8")
        self.assertEqual(self.run_hook(ok), "")
        self.assertEqual(self.run_hook(d / "README.md"), "")


TRACE = "Traceback (most recent call last):\n  File \"cli.py\", line 1, in <module>\nModuleNotFoundError: No module named 'gone'\n"


def fake_tool(bin_dir: Path, name: str, out: str = "", err: str = "", code: int = 0) -> None:
    """決まった出力と終了コードを返すだけの道具を、bin_dir に置く。"""
    p = bin_dir / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.write({out!r})\nsys.stderr.write({err!r})\nsys.exit({code})\n", encoding="utf-8")
    p.chmod(0o755)



class ToolsThatGiveNothing(unittest.TestCase):
    """鍵を探す道具が、入っているのに結果を出さなかった回を、使った物に数えないか。"""

    def test_secret_tools_that_give_nothing_are_not_used(self):
        root = make_repo({"a.py": "x = 1\n"})
        self.addCleanup(shutil.rmtree, root, True)
        with tempfile.TemporaryDirectory() as bin_dir:
            fake_tool(Path(bin_dir), "detect-secrets", err=TRACE, code=1)
            fake_tool(Path(bin_dir), "gitleaks", err="FTL unable to load gitleaks config\n", code=1)
            used, missing = [], []
            with mock.patch.dict(os.environ, {"PATH": bin_dir}):
                found = info_scan.secret_tools(root, ["a.py"], False, used, missing)
            self.assertEqual((found, used), ([], []))
            self.assertEqual(sorted(m.split("（")[0] for m in missing if isinstance(m, tools.Broken)), ["detect-secrets", "gitleaks"])
            # 検出が無い回（空の結果）は、使った物。標準エラーの行が後ろに付いても、結果として読む
            fake_tool(Path(bin_dir), "detect-secrets", out=json.dumps({"results": {}}) + "\n", err="warning: x\n")
            (Path(bin_dir) / "gitleaks").write_text(f"#!{sys.executable}\nimport sys\nopen(sys.argv[sys.argv.index('-r') + 1], 'w').write('[]')\n", encoding="utf-8")
            used, missing = [], []
            with mock.patch.dict(os.environ, {"PATH": bin_dir}):
                info_scan.secret_tools(root, ["a.py"], False, used, missing)
            self.assertEqual((sorted(used), missing), (["detect-secrets", "gitleaks"], []))


if __name__ == "__main__":
    unittest.main()
