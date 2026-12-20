#!/usr/bin/env python3
"""push_msg_gate.py（PreToolUse）が、これから出すコミットのメッセージの、セッションの URL・ID・メールを止めることを確かめる。

確かめること: (1) メッセージに書いてはいけない物があるコミットを出す push は、1 行で止まる (2) 行を消して書き直せば通る
(3) もうリモートにあるコミットでは止めない（出てしまった物で、あとの push を止め続けない）
(4) push でないコマンド、消す push、試しの push、壊れた入力、止める指定では止めない (5) cd と git -C の先の置き場を見る。
一時のリポジトリと、その隣の裸のリモートを使い、本物のリモートに触らない。ID とメールは、置き場の検査に当たらないように、組み立てて作る。
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "push_msg_gate.py"
SESSION_LINE = "Claude-Session: https://claude.ai/code/" + "session_" + "01" + "TESTtest" * 3
MAIL = "someone" + "@" + "example.org"
ALLOWED = "Co-Authored-By: Claude <noreply" + "@" + "anthropic.com>"  # 付けてよい末尾の行


class Gate(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.work = base / "work"
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.env.pop("CONTENT_AUDIT_OFF", None)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(base / "remote.git")], check=True, env=self.env)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True, env=self.env)
        self.git("remote", "add", "origin", str(base / "remote.git"))
        self.commit("a", "最初のコミット")
        self.git("push", "-q", "-u", "origin", "main")

    def git(self, *args):
        r = subprocess.run(["git", "-C", str(self.work), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                           capture_output=True, text=True, timeout=30, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def commit(self, name, msg):
        (self.work / name).write_text(name, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", msg)

    def hook(self, cmd, cwd=None, raw=None, **env):
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd or self.work)}
        r = subprocess.run([sys.executable, str(HOOK)], input=raw if raw is not None else json.dumps(payload, ensure_ascii=False),
                           capture_output=True, text=True, timeout=60, env={**self.env, **env})
        return r.returncode, r.stderr

    def test_1_leak_in_an_unpushed_commit_blocks_with_one_line(self):
        self.commit("b", "直した\n\n" + SESSION_LINE)
        for cmd in ("git push", "git push -u origin main", "git push -q origin HEAD:refs/heads/main"):
            with self.subTest(cmd=cmd):
                code, out = self.hook(cmd)
                self.assertEqual(code, 2)
                self.assertEqual(len(out.strip().splitlines()), 1)
        self.git("commit", "-q", "--amend", "-m", "直した\n\n連絡は " + MAIL + " まで")
        self.assertEqual(self.hook("git push")[0], 2)

    def test_2_rewritten_message_passes(self):
        self.commit("b", "直した\n\n" + SESSION_LINE)
        self.git("commit", "-q", "--amend", "-m", "直した\n\n" + ALLOWED)
        self.assertEqual(self.hook("git push origin main")[0], 0)

    def test_3_commits_already_on_the_remote_do_not_block(self):
        self.commit("b", "直した\n\n" + SESSION_LINE)
        self.git("push", "-q", "origin", "main")
        self.commit("c", "次の直し")
        self.assertEqual(self.hook("git push origin main")[0], 0)

    def test_4_other_commands_and_broken_input_pass(self):
        self.commit("b", "直した\n\n" + SESSION_LINE)
        for cmd in ("git status", "git log --oneline", "git push origin --delete old", "git push --dry-run", "git push origin $BR"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.hook(cmd)[0], 0)
        self.assertEqual(self.hook("git push", raw="{")[0], 0)
        self.assertEqual(self.hook("git push", CONTENT_AUDIT_OFF="1")[0], 0)

    def test_5_place_is_read_from_cd_and_dash_c(self):
        self.commit("b", "直した\n\n" + SESSION_LINE)
        other = tempfile.mkdtemp()
        self.assertEqual(self.hook(f"cd {self.work} && git push origin main", cwd=other)[0], 2)
        self.assertEqual(self.hook(f"git -C {self.work} push origin main", cwd=other)[0], 2)
        self.assertEqual(self.hook("git push origin main", cwd=other)[0], 0)


if __name__ == "__main__":
    unittest.main()
