#!/usr/bin/env python3
"""check.sh が、見ているブランチの変化だけを「増えた」と言うことを確かめる（B-141）。

ルーティンを起動したあとに、リポジトリに書き込みが増えたかを待つ道具です。ほかのブランチが動いただけで「増えた」と言うと、
起動が空振りでも、動いたように見えます。git と sleep は偽物に替えるので、外には出ず、待ちもしません。
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parent / "check.sh"
SYNC = "aaa1\trefs/heads/claude/SYNC-20270102"
DEV = "bbb2\trefs/heads/claude/DEV-20270102"
# 1 回目の ls-remote には BEFORE、2 回目からは AFTER の中身を返す
FAKE_GIT = """#!/bin/sh
n=$(cat "$CALLS" 2>/dev/null || echo 0)
echo $((n + 1)) > "$CALLS"
if [ "$n" -eq 0 ]; then cat "$BEFORE"; else cat "$AFTER"; fi
"""


class Check(unittest.TestCase):
    def run_check(self, before: str, after: str):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "bin").mkdir()
            for name, body in (("git", FAKE_GIT), ("sleep", "#!/bin/sh\nexit 0\n")):
                (t / "bin" / name).write_text(body, encoding="utf-8")
                (t / "bin" / name).chmod(0o755)
            (t / "before").write_text(before + "\n", encoding="utf-8")
            (t / "after").write_text(after + "\n", encoding="utf-8")
            env = dict(os.environ, PATH=str(t / "bin") + os.pathsep + os.environ.get("PATH", ""),
                       CALLS=str(t / "calls"), BEFORE=str(t / "before"), AFTER=str(t / "after"))
            r = subprocess.run(["bash", str(CHECK), "o/r", "SYNC", "20"], capture_output=True, text=True, env=env, timeout=60)
            return r.returncode, r.stdout

    def test_change_on_another_branch_is_not_reported(self):
        code, out = self.run_check(f"{SYNC}\n{DEV}", f"{SYNC}\n{DEV.replace('bbb2', 'ccc3')}")
        self.assertEqual(code, 1, out)
        self.assertIn("変化なし", out)

    def test_change_on_the_watched_branch_is_reported(self):
        code, out = self.run_check(f"{SYNC}\n{DEV}", f"{SYNC.replace('aaa1', 'ddd4')}\n{DEV}")
        self.assertEqual(code, 0, out)
        self.assertIn("増えた", out)

    def test_new_watched_branch_is_reported(self):
        code, out = self.run_check(DEV, f"{SYNC}\n{DEV}")
        self.assertEqual(code, 0, out)
        self.assertIn("SYNC-20270102", out)


if __name__ == "__main__":
    unittest.main()
