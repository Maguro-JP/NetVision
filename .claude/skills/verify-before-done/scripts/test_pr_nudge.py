#!/usr/bin/env python3
"""pr-nudge.sh が、動くコマンドの git push と gh pr create だけに反応することを確かめる（B-052）。

ヒアドキュメントや引用符の中の文は、コマンドではなく文章です。そこに書いた語で「push した」と知らせないための試験です。
"""

import json
import subprocess
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[3] / "hooks" / "pr-nudge.sh"
TEMPLATE = Path(__file__).resolve().parents[2] / "repo-bootstrap" / "templates" / "hooks" / "pr-nudge.sh"


def run(hook: Path, cmd: str, tool: str = "Bash") -> str:
    raw = json.dumps({"tool_name": tool, "tool_input": {"command": cmd}}, ensure_ascii=False)
    r = subprocess.run(["bash", str(hook)], input=raw, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stderr == "", (r.returncode, r.stderr)
    return r.stdout


class PrNudge(unittest.TestCase):
    def check(self, hook: Path):
        # 実際に動くコマンドには知らせる
        for cmd in ("git push origin HEAD", "git status && git push", "gh pr create --fill", "cat <<'EOF'\nメモです\nEOF\ngit push"):
            with self.subTest(fires=cmd):
                self.assertIn("solo-pr-flow", run(hook, cmd))
        # 文章の中の語には知らせない
        for cmd in (
            "cat <<'EOF'\n手順です\ngit push はしません\nEOF",
            "cat <<EOF > memo.md\ngh pr create の前に確かめます\nEOF",
            "echo 'git push はしません'",
            'git commit -m "git push の通知を直す"',
            'git commit -m "FIX: 直しました\n\ngit push の通知を直す"',
        ):
            with self.subTest(silent=cmd):
                self.assertEqual(run(hook, cmd), "")

    def test_hook(self):
        self.check(HOOK)

    def test_template_matches_hook(self):
        # 配る側の写しが違うと、他のリポジトリにバグが残る
        self.assertEqual(HOOK.read_text(encoding="utf-8"), TEMPLATE.read_text(encoding="utf-8"))

    def test_create_pull_request_tool(self):
        self.assertIn("solo-pr-flow", run(HOOK, "", tool="mcp__github__create_pull_request"))


if __name__ == "__main__":
    unittest.main()
