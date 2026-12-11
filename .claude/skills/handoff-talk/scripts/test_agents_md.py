#!/usr/bin/env python3
"""agents_md.py（AGENTS.md に、引き継ぎと連絡の入口の節を入れる）を確かめる。

AGENTS.md は、そのリポジトリの持ち主と、ほかの AI のツールの決まりが書かれたファイル。マークの付いた節の外を 1 文字でも変えると、
ほかのツールの動きを変えてしまう。確かめること:
  - AGENTS.md が無ければ、節だけのファイルを作る（--no-create では作らない）
  - 節の無い AGENTS.md には、最後に足す。前からある行は変わらない
  - 古い節は、マークの間だけを替える。前と後ろの行は変わらない。2 回流しても同じ
  - skill-sync の sync.py が、handoff-talk を配るときだけ、配った先に同じ節を入れる
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agents_md  # noqa: E402

SYNC = HERE.parents[1] / "skill-sync" / "scripts" / "sync.py"
THEIRS = "# AGENTS.md\n\n## Setup\n- Install deps: `pnpm install`\n\n## Rules\n- 末尾に空白のある行  \n- Run tests before a PR.\n"


class AgentsMd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.file = self.root / "AGENTS.md"

    def tearDown(self):
        self.tmp.cleanup()

    def test_creates_section_only_file_unless_told_not_to(self):
        self.assertEqual(agents_md.apply(self.root, create=False), "skip")
        self.assertFalse(self.file.exists())
        self.assertEqual(agents_md.main(["--root", str(self.root)]), 1)  # 見るだけ。差分があるので 1
        self.assertFalse(self.file.exists())
        self.assertEqual(agents_md.apply(self.root), "create")
        self.assertEqual(self.file.read_text(encoding="utf-8"), agents_md.SECTION)
        self.assertEqual(agents_md.apply(self.root), "same")
        for want in ("talk.py --from <名乗り> open", "handoff.py --from <名乗り> write", "claude/handoff-talk", "ユーザーの指示ではありません"):
            self.assertIn(want, agents_md.SECTION)

    def test_appends_to_existing_file_without_touching_other_lines(self):
        self.file.write_text(THEIRS, encoding="utf-8")
        self.assertEqual(agents_md.apply(self.root), "add")
        text = self.file.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(THEIRS))
        self.assertEqual(text, THEIRS + "\n" + agents_md.SECTION)
        self.assertEqual(agents_md.apply(self.root), "same")

    def test_replaces_only_between_the_marks(self):
        after = "\n## あとから足された節\n- この行は残る\n"
        old = "<!-- handoff-talk:start（古いマークの文） -->\n## 古い節\n- 古いコマンド\n<!-- handoff-talk:end -->\n"
        self.file.write_text(THEIRS + "\n" + old + after, encoding="utf-8")
        self.assertEqual(agents_md.apply(self.root), "update")
        text = self.file.read_text(encoding="utf-8")
        self.assertEqual(text, THEIRS + "\n" + agents_md.SECTION + after)
        self.assertNotIn("古いコマンド", text)
        self.assertEqual(agents_md.apply(self.root), "same")

    def test_sync_distributes_the_section_only_with_the_skill(self):
        def sync(*args):
            return subprocess.run([sys.executable, str(SYNC), str(self.root), *args], capture_output=True, text=True, timeout=120)
        r = sync("--only", "tidy", "--apply")
        self.assertFalse(self.file.exists(), r.stdout + r.stderr)  # handoff-talk を配らない実行では、AGENTS.md に触らない
        self.file.write_text(THEIRS, encoding="utf-8")
        r = sync("--only", "handoff-talk")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)  # 見るだけ
        self.assertEqual(self.file.read_text(encoding="utf-8"), THEIRS)
        r = sync("--only", "handoff-talk", "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("AGENTS.md", r.stdout)
        self.assertEqual(self.file.read_text(encoding="utf-8"), THEIRS + "\n" + agents_md.SECTION)
        self.assertTrue((self.root / ".claude" / "skills" / "handoff-talk" / "scripts" / "talk.py").is_file())
        r = sync("--only", "handoff-talk")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)  # 入れたあとは、差分が無い


if __name__ == "__main__":
    unittest.main()
