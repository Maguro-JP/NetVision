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
HAS_ISSUES = (SKILL.parent / "auto-dev" / "scripts" / "issues.py").is_file()
sys.path.insert(0, str(SKILL / "scripts"))
import squad  # noqa: E402

if HAS_ISSUES:
    sys.path.insert(0, str(SKILL.parent / "auto-dev" / "scripts"))
    import issues  # noqa: E402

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


class Stalled(Base):
    """担当の名前を書いたまま、期限を過ぎても状態が進まない節。今の時刻は --now で渡す。"""

    def setUp(self):
        super().setUp()
        self.ledger(("起動しない", "致命的", "未修正"), ("並びが逆", "重い", "修正中"), ("文言が古い", "軽い", "未修正"), ("検索が効かない", "重い", "確認待ち"))
        for i in range(1, 5):
            bugs.set_fields(self.root, f"B-{i:03d}", {"担当": "Agent sonnet（2026-12-01 10:00）"})

    def ids(self, *args):
        code, out, _ = self.squad(*args)
        return code, [(json.loads(ln)["id"] if ln.startswith("{") else ln.split()[0]) for ln in out.splitlines()]

    def test_limits_by_severity(self):
        """致命的は 3 時間、重いは 24 時間、軽いは 7 日。過ぎた節は --check と --prompts に出る。軽いは --check では止めない。確認待ちは見ない。"""
        self.assertEqual(self.ids("--check", "--now", "2026-12-01 12:59"), (0, []))
        self.assertEqual(self.ids("--check", "--now", "2026-12-01 13:01"), (1, ["B-001"]))
        self.assertEqual(self.ids("--check", "--now", "2026-12-02 10:01"), (1, ["B-001", "B-002"]))  # 修正中のままの重いも、止まっている
        self.assertEqual(self.ids("--check", "--now", "2026-12-09 10:00"), (1, ["B-001", "B-002"]))
        self.assertEqual(self.ids("--prompts", "--now", "2026-12-08 10:00"), (0, ["B-001", "B-002"]))
        self.assertEqual(self.ids("--prompts", "--now", "2026-12-08 10:01"), (0, ["B-001", "B-002", "B-003"]))

    def test_open_marks_them_and_gives_the_count(self):
        out = self.squad("--open", "--now", "2026-12-02 10:01")[1]
        self.assertRegex(out, r"B-001 .*Agent sonnet（2026-12-01 10:00）【止まっている: 担当を着けてから 24 時間。期限は 3 時間】")
        self.assertNotRegex(out, r"B-003 .*止まっている")
        self.assertIn("止まっている担当: 2 件", out.splitlines()[-1])
        self.assertNotIn("止まっている", self.squad("--open", "--now", "2026-12-01 11:00")[1])

    def test_reassign_keeps_the_previous_owner_in_the_field(self):
        """止まっている担当の節には着け直せる。前の担当は欄に残る。着け直した担当は止まっていないので、もう 1 本は着けられない。"""
        code, out, _ = self.squad("--assign", "B-002", "Agent opus", "--now", "2026-12-03 09:00")
        self.assertEqual(code, 0)
        self.assertIn("着け直しました", out)
        self.assertIn("前の担当: Agent sonnet（2026-12-01 10:00）", out)
        text = (self.root / bugs.FILE).read_text(encoding="utf-8")
        self.assertIn("- 担当: Agent opus（2026-12-03 09:00）、前: Agent sonnet（2026-12-01 10:00）", text)
        self.assertEqual(text.count("- 担当:"), 4)
        self.assertEqual(self.squad("--assign", "B-002", "Agent haiku", "--now", "2026-12-03 10:00")[0], 1)
        self.assertEqual(self.ids("--check", "--now", "2026-12-03 10:00"), (1, ["B-001"]))  # 期限は、今の担当の時刻から数える
        # 2 回目の着け直しでは、欄に残すのは直前の 1 人だけ
        self.assertEqual(self.squad("--assign", "B-002", "Agent haiku", "--now", "2026-12-05 09:00")[0], 0)
        self.assertIn("- 担当: Agent haiku（2026-12-05 09:00）、前: Agent opus（2026-12-03 09:00）\n", (self.root / bugs.FILE).read_text(encoding="utf-8"))

    def test_an_owner_without_a_time_counts_from_the_found_date(self):
        """時刻の無い担当の欄（手で名前だけを書いた節）は、見つけた日から数える。名前だけで、ずっと通り続けない。"""
        bugs.set_fields(self.root, "B-002", {"担当": "Agent sonnet", "見つけた日": "2026-12-01 10:00"})
        self.assertEqual(self.ids("--check", "--now", "2026-12-02 09:00"), (1, ["B-001"]))
        self.assertEqual(self.ids("--check", "--now", "2026-12-02 10:01"), (1, ["B-001", "B-002"]))

    def test_prompt_for_a_stalled_bug_points_at_the_earlier_work(self):
        code, out, _ = self.squad("--prompts", "--now", "2026-12-01 14:00")
        p = json.loads(out.splitlines()[0])["prompt"]
        self.assertIn("前の担当（Agent sonnet（2026-12-01 10:00））は、期限を過ぎても状態を進めていません", p)
        self.assertIn("git switch -c claude/FIX-b-001-20261201-1400 ", p)  # 前の担当のブランチと同じ名前にしない


class Check(Base):
    def test_only_unassigned_heavy_and_fatal_unfixed(self):
        """--check はフックと同じ物（致命的か重いで、担当の欄が空の未修正・修正中）だけを 1 件 1 行で出し、あれば 1 で終わる。"""
        self.ledger(("起動しない", "致命的", "未修正"), ("検索が効かない", "重い", "未修正"), ("文言が古い", "軽い", "未修正"),
                    ("並びが逆", "重い", "修正中"), ("落ちる", "致命的", "確認待ち"), ("消えた", "致命的", "修正済み"))
        bugs.set_fields(self.root, "B-002", {"担当": f"Agent sonnet（{bugs.now()}）"})  # 着けたばかりの担当（期限の内）
        code, out, _ = self.squad("--check")
        self.assertEqual(code, 1)
        # B-004 は、担当の欄が空のまま状態だけを修正中にした節。状態を書き換えただけでは、担当が着いたことにならない
        self.assertEqual([ln.split()[0] for ln in out.splitlines()], ["B-001", "B-004"])
        bugs.set_fields(self.root, "B-001", {"担当": f"Agent opus（{bugs.now()}）"})
        self.assertEqual(self.squad("--assign", "B-004", "親のセッション")[0], 0)
        self.assertEqual(self.squad("--check")[:2], (0, ""))


class Prompts(Base):
    def test_one_full_prompt_per_unassigned_bug(self):
        """--prompts は担当の無い未修正・修正中の各件に 1 行の JSON を出し、prompt に再現のテストを先に・push・帳簿の書き戻しがある。"""
        self.ledger(("文言が古い", "軽い", "未修正"), ("起動しない", "致命的", "未修正"), ("並びが逆", "重い", "修正中"), ("検索が効かない", "重い", "確認待ち"))
        code, out, _ = self.squad("--prompts")
        self.assertEqual(code, 0)
        rows = [json.loads(ln) for ln in out.splitlines()]
        self.assertEqual([r["id"] for r in rows], ["B-002", "B-003", "B-001"])  # 致命的が先。担当の欄が空の修正中も出す。確認待ちは出さない
        self.assertEqual(set(rows[0]), {"id", "重さ", "題", "prompt"})
        p = rows[0]["prompt"]
        for want in ("B-002", "再現するテストを先に書き", "最小の修正", "git push origin HEAD:refs/heads/claude/FIX-b-002-",
                     "git rev-parse --git-common-dir",  # 親と同じリポジトリの作業の木では push させない（消せないリモートのブランチを増やさない）
                     "--set B-002 --state 確認待ち", str(self.root), "セッションやルーティンを作らず"):
            self.assertIn(want, p)
        self.assertNotIn("Fixes #", p)  # Issue の無い節には、閉じる行を書かせない

    def test_prompt_names_the_checks_the_repo_has_with_a_base_that_survives_a_commit(self):
        """担当が返す前に回す検査。そのリポジトリにある物だけを書き、見せかけの確認（fake_scan）も入れる（担当の直しを取り込んだあとに、握りつぶしの形が見つかった）。
        基は切った時点のコミットで渡す（HEAD のままでは、担当がコミットしたあとに動かすと、差分が空になって何も見ない）。"""
        self.ledger(("並びが逆", "重い", "未修正"))

        def prompt(*args):
            return json.loads(self.squad("--prompts", *args)[1].splitlines()[0])["prompt"]

        plain = prompt()
        self.assertNotIn("fake_scan.py", plain)  # 無い物は書かない
        self.assertIn("このリポジトリのテストと lint", plain)
        tools = (".claude/skills/code-check/scripts/code_check.py", ".claude/skills/no-fake/scripts/fake_scan.py")
        for rel in tools:
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text("", encoding="utf-8")
        git = ["git", "-C", str(self.root), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        subprocess.run([*git, "add", *tools], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "a"], check=True)
        sha = subprocess.run([*git, "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        cut = prompt()
        for want in (f"code_check.py --diff {sha}", f"fake_scan.py --diff {sha}"):
            self.assertIn(want, cut)
        self.assertNotIn("--diff HEAD", cut)
        self.assertNotIn("audit.py", cut)
        self.assertIn("fake_scan.py --diff origin/main", prompt("--base", "main"))  # 親がブランチを指定したときは、そのブランチとの分かれ目から

    def test_prompt_forbids_the_session_line_in_commit_messages(self):
        """担当のコミットに付いたセッションの URL の行が、取り込んだあとの push で、公開のブランチに出た。決まりを、リポジトリの文に任せず、プロンプトに書く。"""
        self.ledger(("起動しない", "致命的", "未修正"))
        code, out, _ = self.squad("--prompts")
        self.assertEqual(code, 0)
        p = json.loads(out.splitlines()[0])["prompt"]
        self.assertIn("Co-Authored-By の行だけ", p)
        self.assertIn("Claude-Session:", p)

    def test_prompt_carries_the_issue_number_and_the_already_fixed_path(self):
        """Issue のある節の prompt は、コミットメッセージに Fixes #N を書かせる。入れ物の項目には書かせない。すでに直っていた物は、根拠を帳簿に書いて状態を進められる。"""
        self.ledger(("起動しない", "致命的", "未修正"), ("並びが逆", "重い", "未修正"))
        bugs.set_fields(self.root, "B-001", {"Issue": "#12"})
        bugs.set_fields(self.root, "B-002", {"知った所": "Issue #103 の 2"})
        rows = {r["id"]: r["prompt"] for r in map(json.loads, self.squad("--prompts")[1].splitlines())}
        self.assertIn("- Issue: #12\n", rows["B-001"])
        self.assertIn("コミットメッセージの本文に `Fixes #12` を 1 行書きます", rows["B-001"])
        self.assertIn("--set B-001 --state 確認待ち --evidence", rows["B-001"])
        self.assertIn("- Issue: #103 の 2（入れ物の中の 1 項目です", rows["B-002"])
        self.assertNotIn("Fixes #103", rows["B-002"])
        # 担当が書く形のコマンドが、実際に帳簿の状態と根拠を書ける
        r = subprocess.run([sys.executable, "-I", str(Path(bugs.__file__)), "--root", str(self.root), "--set", "B-001", "--state", "確認待ち",
                            "--evidence", "pytest tests/test_boot.py -q は 3 passed。再現の手順でも起動した"], capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        row = bugs.load(self.root)[0]
        self.assertEqual((row["状態"], row["根拠"]), ("確認待ち", "pytest tests/test_boot.py -q は 3 passed。再現の手順でも起動した"))


class GateBase(Base):
    """フックに、作った会話の記録を渡して動かす部品。"""

    def stop(self, lines, last="★ 足しました。", **payload):
        t = Path(self.tmp.name) / "t.jsonl"
        t.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")
        d = {"hook_event_name": "Stop", "session_id": "s1", "transcript_path": str(t), "stop_hook_active": False, "last_assistant_message": last}
        d.update(payload)
        env = {k: v for k, v in os.environ.items() if k not in ("BUG_FIRST_OFF", "BUG_SQUAD_OFF", "BUG_ISSUE_OFF", "AUTO_DEV_STATE")}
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


@unittest.skipUnless(HAS_CS, "common-sense（会話の記録の読み手）が無い")
class Gate(GateBase):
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
        """担当のある件（未修正でも修正中でも）と、軽い件では止めない。担当の欄が空のまま状態だけを修正中にした重い件は、止める。"""
        self.ledger(("検索が効かない", "重い", "未修正"), ("文言が古い", "軽い", "未修正"), ("並びが逆", "重い", "修正中"))
        bugs.set_fields(self.root, "B-001", {"担当": f"Agent sonnet（{bugs.now()}）"})
        code, err = self.stop([user("足して")] + self.edit())
        self.assertEqual(code, 2)
        self.assertIn("担当の無い重いバグ（B-003 並びが逆）", err)
        bugs.set_fields(self.root, "B-003", {"担当": f"親のセッション（{bugs.now()}）"})
        self.assertEqual(self.stop([user("足して")] + self.edit()), (0, ""))

    def test_an_owner_past_the_limit_is_sent_back(self):
        """担当の名前を書いたまま期限を過ぎた重いバグは、担当の無い物と同じに差し戻す。番号入りの Agent を立て直せば通す。"""
        self.ledger(("検索が効かない", "重い", "未修正"))
        bugs.set_fields(self.root, "B-001", {"担当": "Agent sonnet（2026-01-01 10:00）"})
        code, err = self.stop([user("足して")] + self.edit())
        self.assertEqual(code, 2)
        self.assertEqual(len(err.splitlines()), 1)
        self.assertIn("担当が止まっている重いバグ（B-001 検索が効かない）", err)
        self.assertEqual(self.stop([user("直して")] + self.edit() + self.agent("バグ B-001「検索が効かない」の担当です。")), (0, ""))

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


@unittest.skipUnless(HAS_CS and HAS_ISSUES, "common-sense か、auto-dev の issues.py が無い")
class IssueGate(GateBase):
    """Issue の無いバグを残して終えるターンの差し戻し。担当は着けたばかりにして、Issue の側だけを見る。"""

    FILE = "python3 .claude/skills/auto-dev/scripts/issues.py file --all"

    def setUp(self):
        super().setUp()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.root), "remote", "add", "origin", "https://github.invalid/o/r.git"], check=True, capture_output=True)
        self.ledger(("検索が効かない", "重い", "未修正"))
        bugs.set_fields(self.root, "B-001", {"担当": f"Agent sonnet（{bugs.now()}）"})

    def test_work_with_an_unfiled_bug_is_sent_back_in_one_line(self):
        code, err = self.stop([user("足して")] + self.edit())
        self.assertEqual(code, 2)
        self.assertEqual(len(err.splitlines()), 1)
        self.assertIn("Issue の無いバグ（B-001 検索が効かない）", err)
        self.assertIn("issues.py file --all", err)
        self.assertNotIn("担当", err)
        # 読むだけのターンは止めない
        self.assertEqual(self.stop([user("状況は?")] + self.bash("git status", out="clean")), (0, ""))

    def test_a_number_in_the_ledger_passes(self):
        """「Issue」の欄に番号がある節と、「知った所」が Issue の節（Issue から写した物、入れ物の項目）は、Issue に残っている。"""
        bugs.set_fields(self.root, "B-001", {"Issue": "#12"})
        self.assertEqual(self.stop([user("足して")] + self.edit()), (0, ""))
        bugs.set_fields(self.root, "B-001", {"Issue": "", "知った所": "Issue #103 の 2"})
        self.assertEqual(self.stop([user("足して")] + self.edit()), (0, ""))
        bugs.set_fields(self.root, "B-001", {"知った所": "ユーザーの発言"})
        self.assertEqual(self.stop([user("足して")] + self.edit())[0], 2)

    def test_only_a_successful_filing_or_a_failure_line_passes(self):
        made = "B-001: Issue #5 を作りました（[バグ][重い] B-001 検索が効かない）"
        self.assertEqual(self.stop([user("足して")] + self.edit() + self.bash(self.FILE, out=made)), (0, ""))
        linked = "B-001: 既にある Issue #5（open）を帳簿に書きました"
        self.assertEqual(self.stop([user("足して")] + self.edit() + self.bash(self.FILE, out=linked)), (0, ""))
        # 作れなかった呼び出しは、成功に数えない。返答に作れなかった行があれば通す（作れなかったことが、ユーザーに見える）
        failed = "❌ Issue: 作れない（gh が無い）（issues.py file。終了コード 3。作れなかった節の Issue の欄は空のまま）"
        self.assertEqual(self.stop([user("足して")] + self.edit() + self.bash(self.FILE + "; echo exit=$?", out=failed))[0], 2)
        self.assertEqual(self.stop([user("足して")] + self.edit(), last="★ 足しました。\n❌ Issue: 作れない（gh が無い）"), (0, ""))
        # 作る予定を出しただけ（--dry-run）は、作ったことにしない
        self.assertEqual(self.stop([user("足して")] + self.edit() + self.bash(self.FILE + " --dry-run", out="B-001: 作る予定（ラベル bug）"))[0], 2)

    def test_repositories_without_issues_pass(self):
        """Issue が切られていると file が記録したリポジトリ、origin の無いリポジトリ、BUG_ISSUE_OFF では差し戻さない。"""
        self.assertEqual(self.stop([user("足して")] + self.edit(), BUG_ISSUE_OFF="1"), (0, ""))
        state = Path(self.tmp.name) / ".claude" / "state" / "auto-dev" / "issues" / "o__r.json"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"repo": "o/r", "issues_off": {"at": "2000-01-01T00:00:00Z"}}), encoding="utf-8")
        self.assertEqual(self.stop([user("足して")] + self.edit())[0], 2)  # 古い記録は信じない
        state.write_text(json.dumps({"repo": "o/r", "issues_off": {"at": issues.iso(issues.now_utc())}}), encoding="utf-8")
        self.assertEqual(self.stop([user("足して")] + self.edit()), (0, ""))
        state.unlink()
        subprocess.run(["git", "-C", str(self.root), "remote", "remove", "origin"], check=True, capture_output=True)
        self.assertEqual(self.stop([user("足して")] + self.edit()), (0, ""))

    def test_owner_and_issue_come_in_one_line(self):
        """担当も Issue も無いときは、1 行にまとめて出す（同じターンに 2 行を出さない）。担当だけを直しても、Issue の分は残る。"""
        self.ledger(("並びが逆", "重い", "未修正"))
        code, err = self.stop([user("足して")] + self.edit())
        self.assertEqual(code, 2)
        self.assertEqual(len(err.splitlines()), 1)
        self.assertIn("担当の無い重いバグ（B-002 並びが逆）", err)
        self.assertIn("Issue の無いバグ（B-001 検索が効かない ほか 1 件）", err)
        code, err = self.stop([user("直して")] + self.edit() + self.agent("バグ B-002「並びが逆」の担当です。"))
        self.assertEqual(code, 2)
        self.assertNotIn("担当の無い", err)
        self.assertIn("Issue の無いバグ", err)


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
