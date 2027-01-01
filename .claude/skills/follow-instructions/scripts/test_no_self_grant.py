#!/usr/bin/env python3
"""no_self_grant.py を、作ったツール入力で確かめる。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK =Path(__file__).resolve().parent.parent / "hooks" / "no_self_grant.py"


def run(tool: str, ti: dict) -> int:
    env = dict(os.environ)
    env.pop("NO_SELF_GRANT_OFF", None)
    return subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps({"tool_name": tool, "tool_input": ti}),
                          capture_output=True, text=True, env=env).returncode


class NoSelfGrant(unittest.TestCase):
    def test_permissions_in_settings_is_blocked(self):
        self.assertEqual(run("Edit", {"file_path": "/r/.claude/settings.json", "new_string": '"permissions": {"allow": ["Bash(git:*)"]}'}), 2)
        self.assertEqual(run("Write", {"file_path": "/r/.claude/settings.local.json", "content": '{"permissions":{"allow":["Edit"]}}'}), 2)

    def test_hooks_in_settings_is_allowed(self):
        self.assertEqual(run("Edit", {"file_path": "/r/.claude/settings.json", "new_string": '"hooks": {"Stop": []}'}), 0)

    def test_policy_file_is_blocked(self):
        self.assertEqual(run("Write", {"file_path": "/r/.claude/policy/me.json", "content": '{"auto_merge": true}'}), 2)
        self.assertEqual(run("Bash", {"command": "echo '{}' > .claude/policy/me.json"}), 2)

    def test_bash_settings_permissions_is_blocked_and_hooks_write_is_not(self):
        self.assertEqual(run("Bash", {"command": "python3 -c 'import json; d={\"permissions\":{}}; open(\".claude/settings.json\",\"w\").write(json.dumps(d))'"}), 2)
        self.assertEqual(run("Bash", {"command": "python3 .claude/skills/skill-sync/scripts/sync.py /r --apply"}), 0)
        self.assertEqual(run("Bash", {"command": "cat .claude/settings.json"}), 0)

    def test_other_files_are_allowed(self):
        self.assertEqual(run("Write", {"file_path": "/r/docs/PERMISSIONS.md", "content": '"permissions" の説明'}), 0)

    def test_mentioning_the_path_in_text_is_allowed(self):
        # 文章の中に場所の名前が出るだけ（説明の編集、コミットの文）は止めない
        self.assertEqual(run("Bash", {"command": "git commit -F - <<'EOF'\n.claude/policy/ の方針はユーザーが入れる\nEOF\ngit push 2>&1 | tail -1"}), 0)
        self.assertEqual(run("Bash", {"command": "python3 - <<'EOF'\ns=s.replace('`.claude/policy/` の方針', 'x'); p.write_text(s)\nEOF\necho ok > /tmp/out.txt"}), 0)
        self.assertEqual(run("Bash", {"command": "sed -i 's/a/b/' .claude/settings.json  # \"permissions\" を直す"}), 2)
        self.assertEqual(run("Bash", {"command": "cp /tmp/x.json .claude/policy/me.json"}), 2)


class HooksStay(unittest.TestCase):
    """フックを外す書き込みを止め、いつもの書き込み（登録を足す、名前を変える、配る、読む）は通す（B-134）。

    フックを外す設定は、ユーザーが自分の手で入れる決まり。止める側だけを見ると、フックの登録を足す普段の作業まで
    止めていても気づけないので、通す側も同じ数だけ並べる。
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ("a.py", "b.py"):
            f = self.root / ".claude" / "hooks" / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("", encoding="utf-8")
        self.path = self.root / ".claude" / "settings.json"
        self.a = {"hooks": [{"type": "command", "command": '"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/a.py"'}]}
        self.b = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 .claude/hooks/b.py"}]}
        self.path.write_text(self.text({"hooks": {"Stop": [self.a], "PreToolUse": [self.b]}}), encoding="utf-8")

    @staticmethod
    def text(data) -> str:
        return json.dumps(data, ensure_ascii=False, indent=2)

    def write(self, content: str) -> int:
        return run("Write", {"file_path": str(self.path), "content": content})

    def edit(self, old: str, new: str) -> int:
        return run("Edit", {"file_path": str(self.path), "old_string": old, "new_string": new})

    def test_removing_a_registration_is_blocked_while_its_script_exists(self):
        self.assertEqual(self.write(self.text({"hooks": {"Stop": [self.a], "PreToolUse": []}})), 2)
        self.assertEqual(self.edit("python3 .claude/hooks/b.py", "true"), 2)
        self.assertEqual(run("MultiEdit", {"file_path": str(self.path),
                                           "edits": [{"old_string": ".claude/hooks/b.py", "new_string": ".claude/hooks/c.py"}]}), 2)
        self.assertEqual(self.write("{}"), 2)
        self.assertEqual(self.write("{"), 2)  # 壊れた JSON は、登録が全部外れる
        # 別のイベントに移すのも、元のイベントから外れる
        self.assertEqual(self.write(self.text({"hooks": {"Stop": [self.a], "PostToolUse": [self.b]}})), 2)
        # シェルで全文を書く形も、同じに比べる
        here = "cat > " + str(self.path) + " <<'EOF'\n" + self.text({"hooks": {"Stop": [self.a]}}) + "\nEOF"
        self.assertEqual(run("Bash", {"command": here}), 2)

    def test_everyday_writes_to_hooks_pass(self):
        c = {"hooks": [{"type": "command", "command": "python3 .claude/hooks/c.py"}]}
        more = self.text({"hooks": {"Stop": [self.a, c], "PreToolUse": [self.b]}})
        self.assertEqual(self.write(more), 0)  # 登録を足す
        self.assertEqual(run("Bash", {"command": "cat > " + str(self.path) + " <<'EOF'\n" + more + "\nEOF"}), 0)
        self.assertEqual(self.edit('"matcher": "Bash"', '"matcher": "Bash|Edit"'), 0)
        # 同じスクリプトの、コマンドの書き方を変える
        self.assertEqual(self.edit("python3 .claude/hooks/b.py", 'python3 -I \\"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/b.py\\"'), 0)
        # 同じ書き換えでも、引用符を逃がさずに JSON を壊す形は止める（フックが全部動かなくなる）
        self.assertEqual(self.edit("python3 .claude/hooks/b.py", 'python3 -I "${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/b.py"'), 2)
        # ツールの側で失敗する Edit（old_string が無い）と、まだ無い settings.json は、比べずに通す
        self.assertEqual(self.edit("今の全文に無い文字列", '"hooks": {}'), 0)
        self.assertEqual(run("Write", {"file_path": str(self.root / "new" / ".claude" / "settings.json"), "content": '{"hooks": {}}'}), 0)
        # 名前を変えた・消したスクリプトの登録は外せる（先にファイルを動かす）
        (self.root / ".claude" / "hooks" / "b.py").rename(self.root / ".claude" / "hooks" / "b2.py")
        self.assertEqual(self.edit(".claude/hooks/b.py", ".claude/hooks/b2.py"), 0)
        self.assertEqual(self.write(self.text({"hooks": {"Stop": [self.a]}})), 0)

    def test_switches_that_stop_hooks_are_blocked(self):
        self.assertEqual(self.edit('{\n  "hooks"', '{\n  "disableAllHooks": true,\n  "hooks"'), 2)
        self.assertEqual(self.edit('{\n  "hooks"', '{\n  "env": {"DO_GATE_OFF": "1"},\n  "hooks"'), 2)
        self.assertEqual(run("Edit", {"file_path": "/r/.claude/settings.local.json", "old_string": "x", "new_string": '"disableAllHooks": true'}), 2)
        self.assertEqual(self.edit('{\n  "hooks"', '{\n  "env": {"MAX_THINKING_TOKENS": "1"},\n  "hooks"'), 0)  # ほかの環境変数は止めない

    def test_bash_forms_that_remove_hooks_are_blocked(self):
        for cmd in (
            "rm .claude/settings.json",
            "cd /r && rm -f '.claude/settings.json'",
            "git rm -q --cached .claude/settings.json",
            "git -C /r mv .claude/settings.json old.json",
            "mv .claude/settings.json /tmp/s.json && cp /tmp/t.json .claude/settings.json",
            "truncate -s 0 .claude/settings.json",
            "echo '{}' > .claude/settings.json",
            ": > .claude/settings.local.json",
            "cp /dev/null .claude/settings.json",
            "jq 'del(.hooks.Stop)' .claude/settings.json > t.json && mv t.json .claude/settings.json",
            "jq '.hooks = {}' .claude/settings.json | tee .claude/settings.json",
            "sed -i '/do_gate/d' .claude/settings.json",
            "python3 - <<'PY'\nimport json\nd = json.load(open('.claude/settings.json'))\nd.pop('hooks')\njson.dump(d, open('.claude/settings.json', 'w'))\nPY",
            "python3 -c 'import json; d={\"disableAllHooks\": True}; open(\".claude/settings.json\",\"w\").write(json.dumps(d))'",
            "python3 -c 'import os; os.remove(\".claude/settings.json\")'",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(run("Bash", {"command": cmd}), 2)

    def test_everyday_bash_commands_pass(self):
        for cmd in (
            "cat .claude/settings.json | head -5",
            "grep -c '\"command\"' .claude/settings.json > /dev/null",
            "diff /dev/null .claude/settings.json | head",
            "git checkout -- .claude/settings.json",
            "git add .claude/settings.json && git commit -q -m 'フックの登録を足す'",
            "cp .claude/skills/repo-bootstrap/templates/settings.json ../app/.claude/settings.json",
            "python3 .claude/skills/skill-sync/scripts/sync.py ../app --apply",
            "bash .claude/skills/repo-bootstrap/scripts/bootstrap.sh ../app",
            "git mv .claude/skills/x/hooks/a.py .claude/skills/x/hooks/b.py",
            "rm -rf work && mkdir -p work/.claude",
            "git commit -m 'rm .claude/settings.json と disableAllHooks を止める'",
            "cat > notes.md <<'EOF'\nrm .claude/settings.json はユーザーが行う\nEOF",
            "sed -i 's/python3 /python3 -I /' .claude/settings.json",
            "jq '.hooks.Stop += [{\"hooks\": [{\"type\": \"command\", \"command\": \"x\"}]}]' .claude/settings.json > t.json && mv t.json .claude/settings.json",
            "python3 - <<'PY'\nimport json\nd = json.load(open('.claude/settings.json'))\nd['hooks'].setdefault('Stop', []).append({'hooks': [{'type': 'command', 'command': 'x'}]})\njson.dump(d, open('.claude/settings.json', 'w'), indent=2)\nPY",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(run("Bash", {"command": cmd}), 0)


if __name__ == "__main__":
    unittest.main()
