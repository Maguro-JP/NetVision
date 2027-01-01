#!/usr/bin/env python3
"""sync.py のフックの登録の扱いと、教訓（LESSONS.md）の扱いと、起動役（.claude/hooks/run.sh）を確かめる。"""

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
ROOT = HERE.parents[3]
sys.path.insert(0, str(HERE))
import sync  # noqa: E402

RUN = '"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/run.sh" '


class Registration(unittest.TestCase):
    def test_core_ignores_how_the_hook_is_started(self):
        new = RUN + ".claude/skills/x/hooks/y.py --flag"
        self.assertEqual(sync.core(new), ".claude/skills/x/hooks/y.py --flag")
        self.assertEqual(sync.core("python3 .claude/skills/x/hooks/y.py --flag"), sync.core(new))
        self.assertEqual(sync.core(".claude/hooks/lang-rule.sh"), sync.core(RUN + ".claude/hooks/lang-rule.sh"))
        self.assertNotEqual(sync.core("python3 .claude/skills/x/hooks/z.py"), sync.core(new))

    def test_reanchor_replaces_old_form_without_duplicating(self):
        tpl = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": RUN + ".claude/skills/x/hooks/y.py"}]}]}}
        cur = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python3 .claude/skills/x/hooks/y.py"},
                                                {"type": "command", "command": "python3 .claude/own/hook.py"}]}]}}
        self.assertEqual(sync.reanchor(cur, tpl), 1)
        cmds = [h["command"] for h in cur["hooks"]["Stop"][0]["hooks"]]
        self.assertEqual(cmds, [RUN + ".claude/skills/x/hooks/y.py", "python3 .claude/own/hook.py"])  # そのリポジトリ自身のフックには触らない
        self.assertEqual(sync.reanchor(cur, tpl), 0)

    def test_superseded_registration_is_dropped_only_when_its_successor_exists(self):
        old = "cat .claude/skills/work-style/SKILL.md 2>/dev/null || true"
        new = 'cd "${CLAUDE_PROJECT_DIR:-.}" && awk \'1\' .claude/skills/work-style/SKILL.md 2>/dev/null || true'
        own = "cat docs/notes.md"
        cur = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": old}]},
                                           {"hooks": [{"type": "command", "command": new}, {"type": "command", "command": own}]}]}}
        self.assertEqual(sync.drop_superseded(cur), 1)
        self.assertEqual([h["command"] for g in cur["hooks"]["SessionStart"] for h in g["hooks"]], [new, own])  # 空になった組も消える
        self.assertEqual(sync.drop_superseded(cur), 0)
        alone = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": old}]}]}}
        self.assertEqual(sync.drop_superseded(alone), 0)  # 後継が無ければ残す
        self.assertEqual(len(alone["hooks"]["SessionStart"][0]["hooks"]), 1)


class FirstRun(unittest.TestCase):
    def test_superseded_registration_is_dropped_on_the_first_run_too(self):
        # 古い登録だけがある対象に、1 回目の配布で後継を足す。足したあとに古い方が残らないこと
        d = Path(tempfile.mkdtemp())
        (d / ".claude" / "skills" / "work-style").mkdir(parents=True)
        (d / ".claude" / "skills" / "work-style" / "SKILL.md").write_text("# x\n", encoding="utf-8")
        old = "cat .claude/skills/work-style/SKILL.md 2>/dev/null || true"
        (d / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": old}]}]}}), encoding="utf-8")
        cur, missing = sync.settings_missing(d)
        self.assertTrue(any("work-style" in h["command"] for _, _, h in missing))  # 後継は、これから足す
        sync.apply_hooks(d, [], [], cur, missing)
        after = json.loads((d / ".claude" / "settings.json").read_text(encoding="utf-8"))
        cmds = [h["command"] for gs in after["hooks"].values() for g in gs for h in g["hooks"]]
        self.assertNotIn(old, cmds)
        self.assertEqual(sum("work-style/SKILL.md" in c for c in cmds), 1)


class EveryEvent(unittest.TestCase):
    """ひな形にある登録は、どのイベントの物も配る。イベントの名前を決め打ちにすると、あとから足したイベント
    （PreToolUse の確認のゲート、PostToolUseFailure の知らせ）の登録が、配った先に届かない。"""

    def test_registrations_of_every_event_are_added_with_their_matcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            tpl, target = Path(tmp) / "tpl", Path(tmp) / "target"
            hooks = {ev: [{"matcher": "Bash", "hooks": [{"type": "command", "command": RUN + f".claude/skills/x/hooks/{ev.lower()}.py"}]}]
                     for ev in ("SessionStart", "PreToolUse", "PostToolUseFailure", "SubagentStop")}
            (tpl / "hooks").mkdir(parents=True)
            (tpl / "settings.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
            for ev in hooks:
                f = target / ".claude/skills/x/hooks" / f"{ev.lower()}.py"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("", encoding="utf-8")
            (target / ".claude/skills/x/hooks/subagentstop.py").unlink()  # ファイルが無い登録は足さない
            old = sync.TEMPLATE
            sync.TEMPLATE = tpl
            try:
                cur, missing = sync.settings_missing(target)
                self.assertEqual(sorted(ev for ev, _, _ in missing), ["PostToolUseFailure", "PreToolUse", "SessionStart"])
                sync.apply_hooks(target, [], [], cur, missing)
                self.assertEqual(sync.settings_missing(target)[1], [])  # 2 回目は足す物が無い
            finally:
                sync.TEMPLATE = old
            got = json.loads((target / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
            self.assertEqual(sorted(got), ["PostToolUseFailure", "PreToolUse", "SessionStart"])
            self.assertEqual(got["PreToolUse"], hooks["PreToolUse"])  # matcher ごと

    def test_a_new_repository_gets_every_registration_whose_file_exists(self):
        # 配った先の形で見る。空のリポジトリに配ったあと、ひな形の登録のうち、ファイルがある物は全部入っていること
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, "-I", str(HERE / "sync.py"), tmp, "--apply"], capture_output=True, text=True, timeout=300)
            self.assertIn(r.returncode, (0, 1), r.stderr)
            tpl = json.loads((ROOT / ".claude/skills/repo-bootstrap/templates/settings.json").read_text(encoding="utf-8"))["hooks"]
            got = json.loads((Path(tmp) / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
            have = {(ev, g.get("matcher"), h["command"]) for ev, gs in got.items() for g in gs for h in g["hooks"]}
            lost = [(ev, h["command"]) for ev, gs in tpl.items() for g in gs for h in g["hooks"]
                    if sync._command_exists(h["command"], Path(tmp)) and (ev, g.get("matcher"), h["command"]) not in have]
            self.assertEqual(lost, [])
            self.assertIn("PreToolUse", got)
            # ほかの AI のツール向けの置き場と入口も入る（.agents/skills のリンクと、AGENTS.md のスキルの節）
            self.assertTrue((Path(tmp) / ".agents" / "skills" / "work-style").is_symlink())
            self.assertIn("name: work-style", (Path(tmp) / ".agents/skills/work-style/SKILL.md").read_text(encoding="utf-8"))
            self.assertIn("ciel-skills:start", (Path(tmp) / "AGENTS.md").read_text(encoding="utf-8"))
            # 配った直後の見るだけの実行は、差が無い。置き場（.agents）だけが欠けたときは、言って 1 で終わる（B-140。黙って 0 で終えると、欠けたまま気づけない）
            check = [sys.executable, "-I", str(HERE / "sync.py"), tmp]
            r = subprocess.run(check, capture_output=True, text=True, timeout=300)
            self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
            shutil.rmtree(Path(tmp) / ".agents")
            r = subprocess.run(check, capture_output=True, text=True, timeout=300)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("ほかの AI のツール向け", r.stdout)


class TemplateHooks(unittest.TestCase):
    def test_apply_copies_every_template_hook_to_a_new_repository(self):
        # 配った先に行くのは、ひな形の方。手元の .claude/hooks/ だけを直すと、配った先には古いフックが残る
        # （ひな形と手元が違うことは validate.sh が止める。ここは、配る動きで手元と同じ中身になることを見る）
        # 配った先の形で見る。空のリポジトリに置いたフックが、手元で動いているフックと同じ中身であること
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            add, upd = sync.hook_file_diffs(d)
            self.assertEqual(upd, [])
            self.assertIn("lang-rule.sh", add)
            sync.apply_hooks(d, add, upd, {}, [])
            for name in add:
                self.assertEqual((d / ".claude/hooks" / name).read_bytes(), (ROOT / ".claude/hooks" / name).read_bytes(), name)

    def test_only_updates_the_hook_named_after_the_skill_and_nothing_else(self):
        # --only lessons で配ると、lessons.sh（スキルと同じ名前のフック）も新しくなること。
        # 古いフックのままだと、配ったテスト test_lessons_hook.py が配った先で落ちる。ほかのフックは触らない
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            hooks = d / ".claude" / "hooks"
            hooks.mkdir(parents=True)
            (hooks / "lessons.sh").write_text("古いフック\n", encoding="utf-8")
            (hooks / "pr-nudge.sh").write_text("古いフック\n", encoding="utf-8")
            r = subprocess.run([sys.executable, str(HERE / "sync.py"), str(d), "--apply", "--only", "lessons"],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((hooks / "lessons.sh").read_bytes(), (ROOT / ".claude/hooks/lessons.sh").read_bytes())
            self.assertEqual((hooks / "pr-nudge.sh").read_text(encoding="utf-8"), "古いフック\n")

    def test_only_registers_the_hook_of_the_chosen_skill_and_no_other(self):
        # --only lessons で、lessons.sh の登録（settings.json）が欠けていれば足すこと。
        # 足さないと、ファイルが新しくても SessionStart で動かない。ほかのフック（pr-nudge.sh）の登録は、ファイルがあっても足さない
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            hooks = d / ".claude" / "hooks"
            hooks.mkdir(parents=True)
            for name in ("lessons.sh", "pr-nudge.sh"):
                (hooks / name).write_bytes((ROOT / ".claude/hooks" / name).read_bytes())
            r = subprocess.run([sys.executable, str(HERE / "sync.py"), str(d), "--apply", "--only", "lessons"],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stderr)
            cmds = [h["command"] for es in json.loads((d / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"].values()
                    for e in es for h in e["hooks"]]
            self.assertTrue(any(".claude/hooks/lessons.sh" in c for c in cmds), cmds)
            self.assertFalse(any("pr-nudge.sh" in c for c in cmds), cmds)


class StopGuard(unittest.TestCase):
    """bootstrap.sh は、既にあるファイルを上書きしない。配った先の test.sh と check.sh に古い 1 行（Stop の再入を、入力の
    文字の並びで見る）が残ると、空白の入った JSON で外れ、止めた直後にもう一度走る（B-028 の直しが届かない）。
    その 1 行だけを今の 1 行に替え、ほかの行（そのリポジトリのコマンド）には触らないことを見る。"""

    OLD = "case \"$input\" in *'\"stop_hook_active\":true'*) exit 0;; esac"
    BODY = "#!/usr/bin/env bash\nset -uo pipefail\ninput=\"$(cat)\"\n%s\necho own-command >&2; exit 2\n"
    SPACED = '{"session_id": "s",\n  "stop_hook_active": true}'

    def make(self, tmp, name, line):
        (Path(tmp) / ".claude/hooks").mkdir(parents=True, exist_ok=True)
        f = Path(tmp) / ".claude/hooks" / name
        f.write_text(self.BODY % line, encoding="utf-8")
        return f

    def run_hook(self, f, payload):
        """そのリポジトリのコマンドまで走れば 2、再入として止まれば 0。"""
        return subprocess.run(["bash", str(f)], input=payload, capture_output=True, text=True, cwd=f.parent).returncode

    def test_old_line_is_replaced_and_the_json_spacing_no_longer_matters(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = [self.make(tmp, n, self.OLD) for n in ("check.sh", "test.sh")]
            self.assertNotEqual(self.run_hook(files[0], self.SPACED), 0)  # 古い行は再入を見分けられず、後ろのコマンドまで走る
            self.assertEqual(sync.stale_stop_guards(Path(tmp)), ["check.sh", "test.sh"])
            sync.apply_stop_guards(Path(tmp), ["check.sh", "test.sh"])
            for f in files:
                self.assertEqual(self.run_hook(f, self.SPACED), 0)
                self.assertNotEqual(self.run_hook(f, '{"stop_hook_active":false}'), 0)  # 再入でないときは、これまで通り走る
                self.assertIn("own-command", f.read_text(encoding="utf-8"))  # そのリポジトリのコマンドは残る
            self.assertEqual(sync.stale_stop_guards(Path(tmp)), [])

    def test_files_without_the_old_line_are_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = self.make(tmp, "test.sh", "# 自分で書いた見分け")
            before = f.read_bytes()
            self.assertEqual(sync.stale_stop_guards(Path(tmp)), [])
            sync.apply_stop_guards(Path(tmp), ["test.sh"])
            self.assertEqual(f.read_bytes(), before)

    def test_new_line_is_what_bootstrap_writes(self):
        # 替える先の行が bootstrap.sh の出す行とずれると、新しく作ったリポジトリと配った先で見分け方が分かれる
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True, capture_output=True)
            (Path(tmp) / "Makefile").write_text("test:\n\t@true\n", encoding="utf-8")
            boot = ROOT / ".claude/skills/repo-bootstrap/scripts/bootstrap.sh"
            subprocess.run(["bash", str(boot), tmp], check=True, capture_output=True, timeout=120)
            self.assertIn(sync.NEW_STOP_GUARD, (Path(tmp) / ".claude/hooks/test.sh").read_text(encoding="utf-8").splitlines())


class Lessons(unittest.TestCase):
    """LESSONS.md は対象の記録なので、Ciel にしか無い項目を足すだけにしてきた。足すだけだと、Ciel で「次から」を直しても、
    配った先の同じ見出しの教訓には古い文が残り、セッションの始めに古い決まりが差し込まれ続ける。
    Ciel が前に配った古い文（retired-lessons.txt）のままの「次から」だけを替え、対象が自分で書いた物には触らないことを見る。"""

    OLD = "検査を通し、返事があるまで出さない"
    NOW = "検査を通したら、聞かずに出す"
    KEPT = "## 2026-10-25 言い直した\n場面: 報告\n起きたこと: Ciel の記録\n判定の誤り: Ciel の判定\n次から: 出力を見てから書く\n"
    CIEL = "# 失敗の記録\n\n" + f"## 2026-10-24 出したあとに直した\n場面: PR、確認\n起きたこと: Ciel の記録\n判定の誤り: Ciel の判定\n次から: {NOW}\n\n" + KEPT

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        listed = Path(self.tmp.name) / "retired-lessons.txt"
        listed.write_text(f"# Ciel が前に配った古い文\n{self.OLD}\n", encoding="utf-8")
        patch = mock.patch.object(sync, "RETIRED_LESSONS", listed)
        patch.start()
        self.addCleanup(patch.stop)

    def test_retired_next_step_is_renewed_and_the_rest_of_the_record_is_kept(self):
        # Ciel と同じ見出しの教訓の「次から」が、Ciel が前に配った文のまま残っている。その 1 行だけを Ciel の今の文に替える。
        # 起きたこと・判定の誤りは対象の記録（そのリポジトリで書き足した物）なので、Ciel の文で上書きしない
        mine = "## 2026-10-24 出したあとに直した\n場面: PR、確認\n起きたこと: このリポジトリで書き足した記録\n判定の誤り: Ciel の判定\n次から: "
        merged, n = sync.merge_lessons(self.CIEL, "# 失敗の記録\n\n" + mine + self.OLD + "\n")
        self.assertEqual(merged, "# 失敗の記録\n\n" + self.KEPT + "\n" + mine + self.NOW + "\n")
        self.assertEqual(n, 2)  # 足した 1 件（Ciel にしか無い教訓）と、替えた 1 件
        self.assertEqual(sync.merge_lessons(self.CIEL, merged), (merged, 0))  # 2 回目は、足す物も替える物も無い

    def test_a_heading_whose_only_difference_is_the_mark_is_the_same_record(self):
        # 見出しの ❔ を ❓ に替えた教訓は、配った先の古い見出しの項目と同じ記録として扱う。
        # 別の項目として足すと、同じ教訓が古い見出しと新しい見出しの 2 つに並ぶ
        ciel = "# 失敗の記録\n\n## 2026-11-15 確認の ❓ への返事が来る前に、PR を作った\n場面: PR\n起きたこと: a\n判定の誤り: b\n" f"次から: {self.NOW}\n"
        old = ciel.replace("❓", "❔").replace(self.NOW, self.OLD)
        merged, n = sync.merge_lessons(ciel, old)
        self.assertEqual(merged, ciel.replace("❓", "❔"))  # 見出しは対象のまま、「次から」だけが今の文
        self.assertEqual(n, 1)
        self.assertEqual(merged.count("## 2026-11-15"), 1)

    def test_records_written_in_the_target_are_never_rewritten(self):
        # 対象だけの教訓（Ciel に無い見出し）は、古い文と同じ「次から」でも触らない。
        # Ciel と同じ見出しでも、対象が自分で書き直した「次から」（古い文の表に無い）は触らない
        target = ("# 失敗の記録\n\n"
                  f"## 2026-11-30 このリポジトリだけの教訓\n場面: 画面\n起きたこと: p\n判定の誤り: q\n次から: {self.OLD}\n\n"
                  "## 2026-10-24 出したあとに直した\n場面: PR、確認\n起きたこと: Ciel の記録\n判定の誤り: Ciel の判定\n次から: このリポジトリで書き直した次の一手\n\n"
                  + self.KEPT)
        self.assertEqual(sync.merge_lessons(self.CIEL, target), (target, 0))

    def test_a_target_whose_only_difference_is_a_retired_next_step_counts_as_changed(self):
        # 足す項目が無い配り先でも、古い文が残っていれば差分ありと見る。見なければ sync.py は黙って何もせず、古い文が残り続ける
        s, d = Path(self.tmp.name) / "ciel", Path(self.tmp.name) / "target"
        for p, text in ((s, self.CIEL), (d, self.CIEL.replace(self.NOW, self.OLD))):
            p.mkdir()
            (p / "SKILL.md").write_text("# lessons\n", encoding="utf-8")
            (p / "LESSONS.md").write_text(text, encoding="utf-8")
        self.assertTrue(sync.lessons_changed(s, d))
        (d / "LESSONS.md").write_text(self.CIEL, encoding="utf-8")
        self.assertFalse(sync.lessons_changed(s, d))


class RetiredLessons(unittest.TestCase):
    REL = ".claude/skills/lessons/LESSONS.md"

    @staticmethod
    def next_steps(text):
        """{見出し: その項目の「次から」の文の集まり}"""
        out = {}
        for b in sync.split_entries(text)[1]:
            lines = b.splitlines()
            out.setdefault(lines[0].strip(), set()).update(l[len("次から:"):].strip() for l in lines[1:] if l.startswith("次から:"))
        return out

    def test_every_reworded_next_step_in_history_is_listed_as_retired(self):
        # Ciel の教訓の「次から」を書き直したら、古い文を retired-lessons.txt に足す。足し忘れると、配った先の同じ見出しの教訓は
        # 古い文のまま残る。逆に、表にある文が今の Ciel の「次から」に残っていてもいけない（Ciel の文の直し忘れ）
        md = ROOT / "CLAUDE.md"
        if not md.exists() or not md.read_text(encoding="utf-8").startswith("# Ciel"):
            self.skipTest("Ciel の中でだけ見る")
        now = self.next_steps((ROOT / self.REL).read_text(encoding="utf-8"))
        retired = sync.load_retired_lessons()
        self.assertEqual(sorted(x for xs in now.values() for x in xs if x in retired), [])
        r = subprocess.run(["git", "-C", str(ROOT), "log", "--format=%h", "--", self.REL], capture_output=True, text=True, encoding="utf-8")
        commits = r.stdout.split()
        if r.returncode != 0 or len(commits) < 2:
            self.skipTest("履歴が無い（浅い clone）")
        gone = set()
        for c in commits:
            t = subprocess.run(["git", "-C", str(ROOT), "show", f"{c}:{self.REL}"], capture_output=True, text=True, encoding="utf-8").stdout
            gone |= {x for title, xs in self.next_steps(t).items() if title in now for x in xs - now[title]}
        self.assertEqual(sorted(gone - retired), [])


class Launcher(unittest.TestCase):
    def run_from(self, cwd, *args, project=None):
        env = dict(os.environ)
        env["CLAUDE_PROJECT_DIR"] = str(project or ROOT)
        # 差し戻しの記録を、試験の場所に書かせる。渡さないと、起動役が本物の記録（~/.claude/state/gates）に、試験の行を足す
        env["CLAUDE_GATES_STATE"] = str(Path(cwd) / "gates")
        return subprocess.run([str(ROOT / ".claude/hooks/run.sh"), *args], cwd=cwd, input="{}", capture_output=True, text=True, env=env, timeout=30)

    def test_runs_from_another_directory(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "proj"
            (proj / ".claude").mkdir(parents=True)
            (proj / ".claude" / "h.py").write_text("import os\nprint(os.getcwd())\n", encoding="utf-8")
            other = Path(d) / "other"
            other.mkdir()
            r = self.run_from(other, ".claude/h.py", project=proj)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(Path(r.stdout.strip()).resolve(), proj.resolve())  # 根に戻ってから動かす

    def test_missing_hook_does_not_block(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_from(d, ".claude/skills/none/hooks/gone.py")
            self.assertEqual(r.returncode, 0)  # 2 を返すと全部のツールが止まる

    def test_exit_code_passes_through(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d)
            (proj / ".claude").mkdir()
            (proj / ".claude" / "stop.py").write_text("import sys\nprint('x', file=sys.stderr)\nsys.exit(2)\n", encoding="utf-8")
            r = self.run_from(d, ".claude/stop.py", project=proj)
            self.assertEqual(r.returncode, 2)  # 止める判定はそのまま伝える
            log = (proj / "gates" / "rejects.jsonl").read_text(encoding="utf-8")
            self.assertIn('"hook": "stop.py"', log)  # 差し戻しの記録は、渡した置き場に書く（本物の記録を汚さない）


if __name__ == "__main__":
    unittest.main()
