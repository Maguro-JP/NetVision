#!/usr/bin/env python3
"""squad.py と squad_gate.py を、作った帳簿と会話の記録で確かめる。登録も見る。

記録の形は bug-first の test_hooks.py に合わせる（人の発言、ツールの呼び出しと結果、返答の文）。
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
SQUAD = SKILL / "scripts" / "squad.py"
GATE = SKILL / "hooks" / "squad_gate.py"
SETTINGS = [SKILL.parents[1] / "settings.json", SKILL.parent / "repo-bootstrap" / "templates" / "settings.json"]
HAS_CS = (SKILL.parent / "common-sense" / "hooks" / "_cs.py").is_file()
sys.path.insert(0, str(SKILL / "scripts"))
import squad  # noqa: E402

bugs = squad.bugs


def user(text):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def call(name, inp, tid):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}}


def result(tid, text="ok", is_error=False):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": is_error}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()

    def ledger(self, *rows):
        """rows は (症状, 重さ, 状態)。番号は B-001 から。"""
        for i, (title, severity, state) in enumerate(rows, 1):
            bugs.add(self.root, title, severity=severity)
            if state != "未修正":
                bugs.set_fields(self.root, f"B-{i:03d}", {"状態": state})

    def squad(self, *args):
        r = subprocess.run([sys.executable, "-I", str(SQUAD), "--root", str(self.root), *args], capture_output=True, text=True, timeout=60, check=False)
        self.assertNotIn("Traceback", r.stderr)
        return r.returncode, r.stdout, r.stderr


class Assign(Base):
    def test_one_owner_per_bug(self):
        """同じ件に 2 本を着けない: 担当のある節は上書きせず 1 で終わる。"""
        self.ledger(("検索が効かない", "重い", "未修正"))
        self.assertEqual(self.squad("--assign", "B-001", "Agent sonnet")[0], 0)
        code, _, err = self.squad("--assign", "B-001", "Agent opus")
        self.assertEqual(code, 1)
        self.assertIn("Agent sonnet", err)
        text = (self.root / bugs.FILE).read_text(encoding="utf-8")
        self.assertEqual(text.count("- 担当:"), 1)
        self.assertRegex(text, r"- 担当: Agent sonnet（\d{4}-\d\d-\d\d \d\d:\d\d）")
        self.assertEqual(bugs.load(self.root)[0]["状態"], "未修正")  # 担当の欄のほかは変えない


class Check(Base):
    def test_only_unassigned_heavy_and_fatal_unfixed(self):
        """--check はフックと同じ物（担当の無い、致命的か重いの未修正）だけを 1 件 1 行で出し、あれば 1 で終わる。"""
        self.ledger(("起動しない", "致命的", "未修正"), ("検索が効かない", "重い", "未修正"), ("文言が古い", "軽い", "未修正"),
                    ("並びが逆", "重い", "修正中"), ("落ちる", "致命的", "確認待ち"), ("消えた", "致命的", "修正済み"))
        bugs.set_fields(self.root, "B-002", {"担当": "Agent sonnet（2026-12-02 10:00）"})
        code, out, _ = self.squad("--check")
        self.assertEqual(code, 1)
        self.assertEqual([ln.split()[0] for ln in out.splitlines()], ["B-001"])
        bugs.set_fields(self.root, "B-001", {"担当": "Agent opus（2026-12-02 10:01）"})
        self.assertEqual(self.squad("--check")[:2], (0, ""))


class Prompts(Base):
    def test_one_full_prompt_per_unassigned_bug(self):
        """--prompts は担当の無い未修正の各件に 1 行の JSON を出し、prompt に再現のテストを先に・push・帳簿の書き戻しがある。"""
        self.ledger(("文言が古い", "軽い", "未修正"), ("起動しない", "致命的", "未修正"), ("並びが逆", "重い", "修正中"))
        code, out, _ = self.squad("--prompts")
        self.assertEqual(code, 0)
        rows = [json.loads(ln) for ln in out.splitlines()]
        self.assertEqual([r["id"] for r in rows], ["B-002", "B-001"])  # 致命的が先。修正中は出さない
        self.assertEqual(set(rows[0]), {"id", "重さ", "題", "prompt"})
        p = rows[0]["prompt"]
        for want in ("B-002", "再現するテストを先に書き", "最小の修正", "git push origin HEAD:refs/heads/claude/FIX-b-002-",
                     "--set B-002 --state 確認待ち", str(self.root), "セッションやルーティンを作らず"):
            self.assertIn(want, p)


@unittest.skipUnless(HAS_CS, "common-sense（会話の記録の読み手）が無い")
class Gate(Base):
    def stop(self, lines, last="★ 足しました。", **payload):
        t = Path(self.tmp.name) / "t.jsonl"
        t.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")
        d = {"hook_event_name": "Stop", "session_id": "s1", "transcript_path": str(t), "stop_hook_active": False, "last_assistant_message": last}
        d.update(payload)
        env = {k: v for k, v in os.environ.items() if k not in ("BUG_FIRST_OFF", "BUG_SQUAD_OFF")}
        env.update(HOME=self.tmp.name, **{k: d.pop(k) for k in list(d) if k.startswith("BUG_")})
        r = subprocess.run([sys.executable, "-I", str(GATE)], input=json.dumps(d, ensure_ascii=False), capture_output=True, text=True,
                           timeout=60, env=env, cwd=self.root, check=False)
        self.assertNotIn("Traceback", r.stderr)
        return r.returncode, r.stderr.strip()

    def agent(self, prompt, tid="a1"):
        return [call("Agent", {"description": "担当", "prompt": prompt, "run_in_background": True, "isolation": "worktree"}, tid), result(tid, "launched")]

    def bash(self, cmd, tid="b1", out="ok"):
        return [call("Bash", {"command": cmd}, tid), result(tid, out)]

    def edit(self, path=None, tid="e1", ok=True):
        p = str(path or self.root / "src" / "app.py")
        return [call("Edit", {"file_path": p, "old_string": "a", "new_string": "b"}, tid), result(tid, "updated" if ok else "String to replace not found", not ok)]

    ADD = "python3 .claude/skills/bug-first/scripts/bugs.py --add 検索が効かない --severity 重い"

    def test_blocks_until_an_agent_carries_the_bug_id(self):
        """担当の無い重いバグを帳簿に書いたのに、その番号の担当を立てていないターンは 1 行で差し戻し、番号入りの Agent を立てれば通す。"""
        self.ledger(("検索が効かない", "重い", "未修正"))
        code, err = self.stop([user("検索が効かない")] + self.bash(self.ADD))
        self.assertEqual(code, 2)
        self.assertEqual(len(err.splitlines()), 1)
        self.assertIn("B-001 検索が効かない", err)
        self.assertIn("bug-squad", err)
        self.assertEqual(self.stop([user("調べて")] + self.edit() + self.agent("README を調べる"))[0], 2)  # 別の用の Agent は担当に数えない
        self.assertEqual(self.stop([user("直して")] + self.bash(self.ADD) + self.agent("バグ B-001「検索が効かない」の担当です。")), (0, ""))

    def test_read_only_turn_passes(self):
        """読むだけのターン（問いへの答え、validate の無害な入力）、失敗した編集、リポジトリの外への書き込みでは止めない。commit と push は作業に数える。"""
        self.ledger(("検索が効かない", "重い", "未修正"))
        reading = [user("状況は?")] + self.bash("./scripts/validate.sh", out="誤り 0") + [call("Read", {"file_path": str(self.root / "README.md")}, "r1"), result("r1")]
        self.assertEqual(self.stop(reading), (0, ""))
        self.assertEqual(self.stop([user("メモして")] + self.edit(ok=False) + self.edit(Path(self.tmp.name) / "scratch" / "n.md", "e2")), (0, ""))
        self.assertEqual(self.stop([user("出して")] + self.bash("git commit -q -m 'x' && git push origin HEAD"))[0], 2)

    def test_assigned_light_and_fixing_pass(self):
        """担当のある件、軽い件、修正中の件では止めない。"""
        self.ledger(("検索が効かない", "重い", "未修正"), ("文言が古い", "軽い", "未修正"), ("並びが逆", "重い", "修正中"))
        bugs.set_fields(self.root, "B-001", {"担当": "Agent sonnet（2026-12-02 10:00）"})
        self.assertEqual(self.stop([user("足して")] + self.edit()), (0, ""))

    def test_escape_line_stop_hook_active_child_and_off_pass(self):
        """理由の 1 行、2 回目の Stop、子のセッション、BUG_SQUAD_OFF では通す。"""
        self.ledger(("検索が効かない", "重い", "未修正"))
        self.assertEqual(self.stop([user("先に表を直して")] + self.edit(), last="★ 直しました。\n🔵 担当: ユーザーの指示で表を先にしました。"), (0, ""))
        self.assertEqual(self.stop([user("足して")] + self.edit(), stop_hook_active=True), (0, ""))
        self.assertEqual(self.stop([user("親のセッションから分けた 1 本です。セッションやルーティンを作らない。")] + self.edit()), (0, ""))
        self.assertEqual(self.stop([user("足して")] + self.edit(), BUG_SQUAD_OFF="1"), (0, ""))

    def test_leaves_the_turn_to_bug_gate(self):
        """bug_gate.py が差し戻すターン（致命的が残るのに別の編集）では黙り、同じターンに 2 行を出さない。"""
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True, capture_output=True)
        self.ledger(("起動しない", "致命的", "未修正"))
        self.assertEqual(self.stop([user("並べ替えを足して")] + self.edit()), (0, ""))
        self.assertEqual(self.stop([user("起動しない")] + self.bash(self.ADD))[0], 2)  # 帳簿に書いたターンは bug_gate.py が通すので、こちらが言う


class Registered(unittest.TestCase):
    def test_gate_is_registered_on_stop_through_the_launcher(self):
        """手元の settings.json と配るひな形の両方の Stop に、起動役を通して登録してある。"""
        want = '"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/run.sh" .claude/skills/bug-squad/hooks/squad_gate.py'
        for s in SETTINGS:
            if not s.is_file():
                continue
            hooks = json.loads(s.read_text(encoding="utf-8")).get("hooks", {})
            cmds = {ev: [h.get("command", "") for g in gs for h in g.get("hooks", [])] for ev, gs in hooks.items()}
            self.assertIn(want, cmds.get("Stop", []), s)
            self.assertEqual(sum(c.count("squad_gate.py") for cs in cmds.values() for c in cs), 1, s)


if __name__ == "__main__":
    unittest.main()
