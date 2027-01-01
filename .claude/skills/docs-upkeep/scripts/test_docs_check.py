#!/usr/bin/env python3
"""docs_check.py を、作ったリポジトリで確かめる。"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parent / "docs_check.py"


def repo(tmp: Path, readme: str, usage: str = "", extra=None):
    (tmp / "docs").mkdir(exist_ok=True)
    for s in ("alpha", "beta"):
        (tmp / ".claude" / "skills" / s).mkdir(parents=True, exist_ok=True)
        (tmp / ".claude" / "skills" / s / "SKILL.md").write_text(f"---\nname: {s}\n---\n# {s}\n", encoding="utf-8")
    (tmp / "README.md").write_text(readme, encoding="utf-8")
    (tmp / "docs" / "USAGE.md").write_text(usage or "# 使い方\n", encoding="utf-8")
    for name, body in (extra or {}).items():
        p = tmp / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")


def run(tmp: Path):
    r = subprocess.run([sys.executable, "-I", str(CHECK), str(tmp)], capture_output=True, text=True)
    return r.returncode, r.stdout


GOOD = "# X\n\n| スキル | 用途 |\n|---|---|\n| [`alpha`](.claude/skills/alpha/) | a |\n| [`beta`](.claude/skills/beta/) | b |\n\n[使い方](docs/USAGE.md)\n"


class DocsCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_clean_repo_passes(self):
        repo(self.dir, GOOD)
        code, out = run(self.dir)
        self.assertEqual(code, 0, out)
        self.assertIn("誤り 0", out)

    def test_broken_link_and_missing_path(self):
        repo(self.dir, GOOD + "\n[無い](docs/NOPE.md) と `scripts/nope.sh` を見る\n")
        code, out = run(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("壊れたリンク: docs/NOPE.md", out)
        self.assertIn("無いファイルへの言及: scripts/nope.sh", out)

    def test_skill_table_mismatch(self):
        repo(self.dir, "# X\n\n| スキル | 用途 |\n|---|---|\n| [`alpha`](.claude/skills/alpha/) | a |\n| `gamma` | g |\n\n[使い方](docs/USAGE.md)\n")
        code, out = run(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("一覧に無いスキル: beta", out)
        self.assertIn("あるが無いスキル: gamma", out)

    def test_orphan_doc(self):
        repo(self.dir, GOOD, extra={"docs/LOST.md": "# 迷子\n"})
        code, out = run(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("docs/LOST.md は README からも USAGE からも辿れない", out)

    def test_notes_do_not_fail(self):
        repo(self.dir, GOOD + "\nテストは 3 本（7 件）ある。**強調**。あとで直す予定。\n")
        code, out = run(self.dir)
        self.assertEqual(code, 0)
        self.assertIn("古くなる数", out)
        self.assertIn("強調の記号", out)
        self.assertIn("予定の語", out)


    def test_fence_examples_are_not_checked(self):
        """囲みの中の壊れたリンクと言及は数えない（README の例を配る文書で、誤りにしないため）。"""
        body = "\n```markdown\n[LICENSE](LICENSE) と `scripts/nope.sh`\n```\n\n  ~~~\n  [x](docs/NOPE.md)\n  ~~~\n\n- 例\n  ```\n  [y](NOPE2.md)\n  ```\n"
        repo(self.dir, GOOD + body)
        code, out = run(self.dir)
        self.assertEqual(code, 0, out)

    def test_same_link_outside_fence_still_fails(self):
        """囲みを閉じたあとの同じ壊れたリンクは、今までどおり誤りにする（検査を弱めていないこと）。"""
        repo(self.dir, GOOD + "\n```\n[LICENSE](LICENSE)\n```\n[LICENSE](LICENSE)\n")
        code, out = run(self.dir)
        self.assertEqual(code, 1)
        self.assertEqual(out.count("壊れたリンク: LICENSE"), 1, out)

    def test_link_in_inline_code_is_not_checked(self):
        """行の中のコードに書いたリンクの形は、リンクとして見ない。"""
        repo(self.dir, GOOD + "\n書き方は `[LICENSE](LICENSE)` です\n")
        code, out = run(self.dir)
        self.assertEqual(code, 0, out)

    def test_unclosed_fence_runs_to_end(self):
        """閉じていない囲みは、ファイルの終わりまでを囲みとする。"""
        repo(self.dir, GOOD + "\n```\n[LICENSE](LICENSE)\n\n[x](docs/NOPE.md)\n")
        code, out = run(self.dir)
        self.assertEqual(code, 0, out)

    def test_template_names_are_skipped_but_upper_names_are_not(self):
        """飛ばすのは、ひな形（YYYY、NNN）だけ。大文字の名前の、無いファイルへの言及は誤りに出す。"""
        repo(self.dir, GOOD + "\n`docs/NOPE.md` と `docs/USAGE_OLD.md` と `docs/reports/YYYY-MM-DD.md`\n")
        code, out = run(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("無いファイルへの言及: docs/NOPE.md", out)
        self.assertIn("無いファイルへの言及: docs/USAGE_OLD.md", out)
        self.assertNotIn("YYYY", out)


TOOL = """import argparse
ap = argparse.ArgumentParser()
ap.add_argument("root", nargs="?")
ap.add_argument("--md", metavar="FILE",
                help="書き出し先")
ap.add_argument("--all", action="store_true")
ap.add_argument("--level", nargs="?")
ap.add_argument("--all-files", action="store_true")
"""
TOOL_PATH = ".claude/skills/alpha/scripts/tool.py"


class Commands(unittest.TestCase):
    """スキルの文に書いたコマンドが、今のスクリプトと合っているか。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, body, extra=None):
        files = {TOOL_PATH: TOOL, ".claude/skills/alpha/SKILL.md": "# alpha\n\n" + body + "\n"}
        repo(self.dir, GOOD, extra={**files, **(extra or {})})
        return run(self.dir)

    def assert_clean(self, body, extra=None):
        code, out = self.check(body, extra)
        self.assertEqual(code, 0, out)
        self.assertIn("誤り 0 / 注意 0", out)

    def test_unknown_option_is_an_error(self):
        for body in ("`tool.py --nope`", "`scripts/tool.py --all --nope=1`", f"```bash\npython3 {TOOL_PATH} . --nope\n```",
                     f"```bash\ngit status && python3 {TOOL_PATH} \\\n  --nope\n```",
                     f"```yaml\n- run: ~/Ciel/{TOOL_PATH} --nope\n```", "```\n数: `tool.py --nope` の 1 行\n```"):
            with self.subTest(body=body):
                code, out = self.check(body)
                self.assertEqual(code, 1, out)
                self.assertRegex(out, r"SKILL\.md:\d+ 無いオプション: tool\.py --nope")

    def test_option_that_is_only_a_prefix_is_an_error(self):
        code, out = self.check("`tool.py --all-file`")
        self.assertEqual(code, 1, out)
        self.assertIn("無いオプション: tool.py --all-file", out)

    def test_shell_script_options(self):
        sh = {".claude/skills/alpha/scripts/run.sh": "case $1 in --fast) ;; esac\n"}
        self.assert_clean("`run.sh --fast`", sh)
        code, out = self.check("`run.sh --slow`", sh)
        self.assertEqual(code, 1, out)
        self.assertIn("無いオプション: run.sh --slow", out)

    def test_options_of_other_tools_are_not_checked(self):
        for body in ("`git log --oneline`", "`tool.py --all | grep --color x`", "`tool.py --all && gh api --paginate`",
                     "`tool.py --all; git push --tags`", "`tool.py --md \"a; b --zzz\"`", "`$(tool.py --all) --zzz`",
                     "`ruff check tool.py --select E`", "`missing.py --zzz`", "`tool.py --help`",
                     "```bash\ntool.py --all  # 次は --zzz\n```"):
            with self.subTest(body=body):
                self.assert_clean(body)

    def test_same_name_in_other_skills_passes_if_any_has_it(self):
        other = {".claude/skills/beta/scripts/dup.py": "'--one'\n", ".claude/skills/gamma/scripts/dup.py": "'--two'\n"}
        files = {TOOL_PATH: TOOL, ".claude/skills/alpha/SKILL.md": "`dup.py --two` と `dup.py --three`\n", **other}
        repo(self.dir, GOOD + "\n| `gamma` | g |\n", extra=files)
        _, out = run(self.dir)
        self.assertNotIn("dup.py --two", out)
        self.assertIn("無いオプション: dup.py --three", out)

    def test_missing_value_is_an_error(self):
        for body in ("`tool.py --md`", "`tool.py --md --all`", "`tool.py --md | head`", "`tool.py --md && ls`", "`tool.py --md; ls`",
                     "`$(tool.py --md)`", "`tool.py [--md]`", "```bash\ntool.py --md  # 表\n```"):
            with self.subTest(body=body):
                code, out = self.check(body)
                self.assertEqual(code, 1, out)
                self.assertRegex(out, r"SKILL\.md:\d+ 値の無いオプション: tool\.py --md")

    def test_value_or_placeholder_passes(self):
        for body in ("`tool.py --md out.md`", "`tool.py --md=out.md`", "`tool.py --md <出力先>`", "`tool.py --md <a | b>`", "`tool.py --md …`",
                     "`tool.py --md [出力先]`", "`tool.py [--md out.md] --all`", "`tool.py --level`", "`tool.py --all`",
                     "```bash\ntool.py --md \\\n  out.md\n```"):
            with self.subTest(body=body):
                self.assert_clean(body)

    def test_option_defined_outside_argparse_has_no_value_check(self):
        self.assert_clean("`raw.py --md`", {".claude/skills/alpha/scripts/raw.py": "import sys\n'--md' in sys.argv\n"})

    def test_relative_path_in_fence_is_a_note(self):
        for cmd in ("python3 scripts/tool.py --all", "scripts/tool.py --all"):
            with self.subTest(cmd=cmd):
                code, out = self.check(f"```bash\n{cmd}\n```")
                self.assertEqual(code, 0, out)
                self.assertIn("SKILL.md:4 根から動かないパス: scripts/tool.py", out)
        code, out = self.check("```\nhooks/h.py\n```", {".claude/skills/alpha/hooks/h.py": ""})
        self.assertIn("根から動かないパス: hooks/h.py", out)

    def test_relative_path_that_runs_from_root_or_is_inline_passes(self):
        self.assert_clean("`scripts/tool.py --all`")
        self.assert_clean(f"```\npython3 {TOOL_PATH}\npython3 scripts/other.py\n```")
        self.assert_clean("```\npython3 scripts/tool.py\n```", {"scripts/tool.py": TOOL})


if __name__ == "__main__":
    unittest.main()
