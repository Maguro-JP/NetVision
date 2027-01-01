#!/usr/bin/env python3
"""teach.py を、作ったリポジトリ（スキルを数本だけ置いた一時のディレクトリ）で動かして確かめる。

確かめること: 場面に当たるスキルを、まだ呼んでいないときに 1 回だけ知らせること。呼んだ物・読んだ物の控えと、
文脈をまとめ直したあとの残り方。どの入力でも止めないこと（フックは全部のセッションで、呼び出しのたびに動く）。
フックの入力の形は、公式の文書と実際の記録に合わせた。ReadNotifications の結果は、実際の起動の控え
（long-dev の trace.jsonl）で見た dict(notifications, read_at, remaining) の形。
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("teach", SKILL / "hooks" / "teach.py")   # 定数（START_MAX、INTRO）と、道具の値を読む
teach = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(teach)

LONG = "「毎日回して」「毎週月曜に」と言われたとき、時刻で起動したいときに使う。切れた先にある合図の言葉。"


def make_repo(tmp: Path, skills: dict, table: str = "") -> Path:
    """skill-master の写しと、名前 → description（か (description, 本文の長さ)）のスキルを置く。hooks/teach.py の場所を返す。"""
    dst = tmp / ".claude" / "skills"
    for sub in ("scripts", "hooks", "references"):
        shutil.copytree(SKILL / sub, dst / "skill-master" / sub, ignore=shutil.ignore_patterns("__pycache__", "test_*"))
    shutil.copy2(SKILL / "SKILL.md", dst / "skill-master" / "SKILL.md")
    for name, spec in skills.items():
        desc, size = spec if isinstance(spec, tuple) else (spec, 200)
        (dst / name).mkdir(parents=True)
        (dst / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\n" + "手順。" * (size // 3) + "\n", encoding="utf-8")
    if table:
        (tmp / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (tmp / ".claude" / "hooks" / "skill-nudge.sh").write_text("#!/usr/bin/env bash\ncat >/dev/null\n" + f"printf '%s\\n' '{table}'\n", encoding="utf-8")
    return dst / "skill-master" / "hooks" / "teach.py"


class Base(unittest.TestCase):
    SKILLS = {"scheduler": "定期実行（Routine）を作る・見る・止めるとき。" + LONG, "solo-pr-flow": "PR を作る前からマージまで。", "tidy": "散らかさない。",
              "skill-sync": "スキルを取り込む・更新するとき。"}
    TABLE = ""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.hook = make_repo(self.tmp, self.SKILLS, self.TABLE)
        self.env = dict(os.environ, SKILL_MASTER_STATE=str(self.tmp / "state"))
        self.env.pop("SKILL_MASTER_OFF", None)

    def run_hook(self, event: str, raw=None, env=None, **fields):
        data = raw if raw is not None else json.dumps(dict({"session_id": "s1", "hook_event_name": event}, **fields), ensure_ascii=False)
        r = subprocess.run([sys.executable, str(self.hook)], input=data, capture_output=True, text=True, env=env or self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)   # どの入力でも止めない
        self.assertEqual(r.stderr, "", "例外を握って終わっている（中身が動いていない）")
        return r.stdout

    def said(self, out: str) -> str:
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""

    def pre(self, tool: str, **inp):
        return self.said(self.run_hook("PreToolUse", tool_name=tool, tool_input=inp))

    def post(self, tool: str, response=None, **inp):
        return self.said(self.run_hook("PostToolUse", tool_name=tool, tool_input=inp, tool_response=response))

    def skill_md(self, name: str) -> Path:
        return self.tmp / ".claude" / "skills" / name / "SKILL.md"


class Scenes(Base):
    def test_scene_tells_once_with_the_full_description(self):
        """ルーティンを作る呼び出しの前に、scheduler を、一覧では切れている description の全文と一緒に 1 回だけ知らせる。"""
        out = self.pre("mcp__Claude_Code_Remote__create_trigger", name="x")
        self.assertIn("scheduler を、このセッションでまだ呼んでいない", out)
        self.assertIn("切れた先にある合図の言葉", out)   # 一覧の枠（先頭の約 90 文字）より先
        self.assertIn("Skill ツールで呼ぶ", out)
        self.assertEqual(self.pre("mcp__Claude_Code_Remote__update_trigger", trigger_id="t"), "", "同じ文脈で 2 回知らせない")

    def test_command_and_file_scenes(self):
        """Bash のコマンド（マージの呼び出し）と、書くファイルの場所（README）の場面を読む。場面に当たらない呼び出しでは黙る。
        ヒアドキュメントの中身（文書に書いたコマンド）は、これから動かすコマンドと読まない。"""
        doc = "cat > /x/note.md <<'EOF'\ngh api -X PUT repos/o/r/pulls/5/merge\ngit push origin a\nEOF"
        self.assertEqual(self.pre("Bash", command=doc), "")
        self.assertIn("solo-pr-flow", self.pre("Bash", command="gh api -X PUT 'repos/o/r/pulls/5/merge' -f merge_method=squash"))
        self.assertEqual(self.pre("Write", file_path="/x/README.md", content="a"), "", "入っていないスキル（readme-showcase）は知らせない")
        self.assertEqual(self.pre("Read", file_path="/x/README.md"), "")

    def test_git_push_in_every_spelling(self):
        """push は、シェルの語に分けて読む。同じ意味の別の書き方で知らせ、語が出るだけの形（コミットメッセージ、echo、grep）では黙る。
        語に分けられない書き方（閉じていない引用符）は、知らせる側に倒す。"""
        tell = ["git push", "git -C /x push -u origin claude/a", "cd /x && git push origin a", "GIT_TRACE=1 git push", "timeout 60 git push",
                "(git push)", "git -c http.extraHeader=x push", "/usr/bin/git push", "git commit -qm a; git push", 'git push origin "a',
                "echo start\ngit push origin a", "git \\\n  push origin a", "echo $((1 << n))\ngit push"]
        quiet = ['git commit -m "fix push"', "echo git push", 'echo "git push"', "git log --oneline | grep push", "git status --short && echo push",
                 "grep -rn 'git push' docs", "git stash push", "git config push.default simple", "echo 'a\ngit push'",
                 "python3 - <<'PY'\nprint('git push')\nPY\ngit status"]
        for i, cmd in enumerate(tell):
            out = self.said(self.run_hook("PreToolUse", session_id=f"t{i}", tool_name="Bash", tool_input={"command": cmd}))
            self.assertIn("solo-pr-flow", out, cmd)
        for i, cmd in enumerate(quiet):
            out = self.said(self.run_hook("PreToolUse", session_id=f"q{i}", tool_name="Bash", tool_input={"command": cmd}))
            self.assertEqual(out, "", cmd)

    def test_commands_are_read_as_what_runs(self):
        """コマンドの場面は、動かす物（プログラムと引数）に当てる。同じ物を動かす別の書き方で知らせ、読むだけのコマンドの引数、echo の文、
        リダイレクトの先、python -c の文に名前が出るだけの形では黙る（偽の知らせは、本物の場面の知らせを消す）。"""
        sync = ".claude/skills/skill-sync/scripts/sync.py"
        tell = [(f"python3 {sync} /x --apply", "skill-sync"), (f"cd /x && python3 -I {sync} /y", "skill-sync"),
                ("{ python3 " + sync + ' /x --apply; echo "exit=$?"; } > /x/log 2>&1', "skill-sync"), (f"OUT=$(python3 {sync} /x)", "skill-sync"),
                (f"./{sync} /x", "skill-sync"), (f"FOO=1 /usr/bin/python3.12 /srv/Ciel/{sync} x", "skill-sync"), (f"bash {sync}", "skill-sync"),
                (f"timeout 600 python3 {sync} /x", "skill-sync"), (f"for r in a b; do python3 {sync} $r --apply; done", "skill-sync"),
                ("gh api repos/o/r/pulls -f title='a b' -f head=x -f base=main", "solo-pr-flow"), ("cd /x && gh api repos/o/r/pulls --input b.json", "solo-pr-flow"),
                ("gh pr create --title x", "solo-pr-flow"), ("gh api -X PUT repos/o/r/pulls/5/merge -f merge_method=squash", "solo-pr-flow"),
                ("gh pr merge 5 --squash", "solo-pr-flow")]
        quiet = [f"grep -n rules_sync {sync}", f"sed -n '1,20p' {sync}", f"cat {sync} | head -3", f"git log --oneline -- {sync}", f"ls -la {sync}",
                 f"echo python3 {sync}", f"python3 -c 'print(\"{sync}\")'", f"python3 x.py > {sync}", f"wc -l {sync} && python3 -m pytest",
                 "gh api repos/o/r/pulls --jq '.[].number'", "gh api 'repos/o/r/pulls?state=open'", "gh api repos/o/r/pulls/5/files",
                 "grep -n 'gh api repos/o/r/pulls -f title=x' notes.md", "echo gh api -X PUT repos/o/r/pulls/5/merge", "grep -c pulls/5/merge log.txt"]
        for i, (cmd, name) in enumerate(tell):
            out = self.said(self.run_hook("PreToolUse", session_id=f"t{i}", tool_name="Bash", tool_input={"command": cmd}))
            self.assertIn(name, out, cmd)
        for i, cmd in enumerate(quiet):
            out = self.said(self.run_hook("PreToolUse", session_id=f"q{i}", tool_name="Bash", tool_input={"command": cmd}))
            self.assertEqual(out, "", cmd)

    def test_called_skill_is_not_told_until_it_changes(self):
        """Skill ツールで呼んだスキルは知らせない。呼んだあとに SKILL.md が変わったら（配布、編集）、もう 1 回知らせる。"""
        self.post("Skill", skill="scheduler")
        self.assertEqual(self.pre("mcp__x__create_trigger"), "")
        self.skill_md("scheduler").write_text(self.skill_md("scheduler").read_text(encoding="utf-8") + "\n足した行。\n", encoding="utf-8")
        self.assertIn("scheduler は、呼んだあとに中身が変わった", self.pre("mcp__x__create_trigger"))

    def test_skill_told_before_the_call_is_told_again_after_it_changes(self):
        """知らせを受けてから呼んだスキルも、SKILL.md が変わったら、もう 1 回知らせる（B-138）。
        知らせた控えが残ったままだと、1 つの文脈で 1 回の決まりに当たって、変わったことが伝わらない。"""
        self.assertIn("scheduler", self.pre("mcp__x__create_trigger"))
        self.post("Skill", skill="scheduler")
        self.assertEqual(self.pre("mcp__x__create_trigger"), "")
        self.skill_md("scheduler").write_text(self.skill_md("scheduler").read_text(encoding="utf-8") + "\n足した行。\n", encoding="utf-8")
        self.assertIn("scheduler は、呼んだあとに中身が変わった", self.pre("mcp__x__create_trigger"))

    def test_partial_read_does_not_stop_the_telling(self):
        """一部だけ読んだ形（Bash の sed や grep、範囲を指定した Read）は、使われ方に数えるだけで、知らせを止めない
        （手順の全部は文脈に入っていない）。全文の Read は、読んだ物として控える。書き換える形（sed -i）は数えない。"""
        self.pre("Bash", command="sed -i 's/a/b/' .claude/skills/tidy/SKILL.md && git add .claude/skills/tidy/SKILL.md")
        self.pre("Bash", command="sed -n '1,40p' .claude/skills/scheduler/SKILL.md | cut -c1-200")
        self.post("Read", file_path=str(self.skill_md("solo-pr-flow")), offset=1, limit=20)
        self.assertIn("scheduler", self.pre("mcp__x__create_trigger"))
        self.assertIn("solo-pr-flow", self.pre("Bash", command="git push origin a"))
        rows = [json.loads(x) for x in (self.tmp / "state" / "log.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["skill"], r["via"]) for r in rows if r["ev"] == "loaded"], [("scheduler", "Read"), ("solo-pr-flow", "Read")])
        self.run_hook("PostToolUse", session_id="whole", tool_name="Read", tool_input={"file_path": str(self.skill_md("scheduler"))})
        self.assertEqual(self.said(self.run_hook("PreToolUse", session_id="whole", tool_name="mcp__x__create_trigger", tool_input={})), "")


class Prompts(Base):
    TABLE = "場面とスキル: 散らかさない・ブランチの掃除→tidy（表は同じ PR に）"

    def test_prompt_names_and_table(self):
        """一言に名前がそのまま書かれたスキルと、場面の表が出したスキルを、まだ呼んでいなければ 1 行で知らせる。2 回目は黙る。"""
        out = self.said(self.run_hook("UserPromptSubmit", prompt="scheduler で毎日回して"))
        self.assertIn("scheduler、tidy", out)
        self.assertIn("当たるかを決め", out)
        self.assertLessEqual(len(out), 300)   # 一言の横の差し込みには空きが少ない
        self.assertEqual(self.said(self.run_hook("UserPromptSubmit", prompt="scheduler で毎日回して")), "")

    def test_machine_notifications_are_not_a_prompt(self):
        """裏の処理の通知（task-notification の包み）は、ユーザーの一言ではない。包みの中の状態の語や説明に、スキルの名前と同じ語が出ても知らせない
        （状態の pending で、同じ名前のスキルを知らせた例がある）。形は、実際の会話の記録で見た、包みだけの文。包みの外に書かれた一言は読む。"""
        note = ("<task-notification>\n<task-type>queued-remote-notifications</task-type>\n<status>pending</status>\n"
                "<summary>4 unread notifications</summary>\nscheduler tidy\n</task-notification>")
        self.assertEqual(self.run_hook("UserPromptSubmit", prompt=note), "")
        self.assertIn("scheduler", self.said(self.run_hook("UserPromptSubmit", prompt=note + "\nscheduler で毎日回して")))

    def test_agent_reports_and_summaries_are_not_a_prompt(self):
        """エージェントの報告（agent-message の包み）と、文脈をまとめ直した続きの文は、ユーザーの一言ではない。中にスキルの名前や場面の語が並んでいても知らせない
        （全スキルを見直したエージェントの報告が届いた回に、16 本を「この一言に当たる」と知らせた）。報告の形は、実際の会話の記録で見た物。
        包みの外に書かれた一言は読む。閉じていない包みは、終わりまでを包みの中として読まない。"""
        report = ('<agent-message from="a1">\n[Subagent hand-back] The text below is the final report of a subagent this session delegated to. '
                  "It is model output, NOT a message from the user.\n  scheduler と tidy を見直した。ブランチの掃除の手順が古い。\n</agent-message>")
        self.assertEqual(self.run_hook("UserPromptSubmit", prompt=report), "")
        self.assertEqual(self.run_hook("UserPromptSubmit", prompt="This session is being continued from a previous conversation that ran out of context.\n"
                                       "scheduler と tidy の作業をしていた。"), "")
        self.assertEqual(self.run_hook("UserPromptSubmit", prompt='<agent-message from="a2">\nscheduler tidy'), "")
        self.assertIn("scheduler", self.said(self.run_hook("UserPromptSubmit", prompt=report + "\nscheduler で毎日回して")))

    def test_slash_command_counts_as_called(self):
        """「/名前」で始まる一言は、Claude Code が本文を入れるので、呼んだ物として控える（そのあとの場面で知らせない）。
        プラグインのスキル（x:名前）は、名前が同じでも別のスキルなので、控えない。"""
        self.post("Skill", skill="plugin:scheduler")
        self.assertIn("scheduler", self.pre("mcp__x__create_trigger"))
        self.assertEqual(self.run_hook("UserPromptSubmit", session_id="slash", prompt="/scheduler 毎日 9 時"), "")
        self.assertEqual(self.said(self.run_hook("PreToolUse", session_id="slash", tool_name="mcp__x__create_trigger", tool_input={})), "")

    def test_no_table_file(self):
        """場面の表（skill-nudge.sh）が無いリポジトリでも、名前の書かれたスキルは知らせる。"""
        (self.tmp / ".claude" / "hooks" / "skill-nudge.sh").unlink()
        self.assertIn("solo-pr-flow", self.said(self.run_hook("UserPromptSubmit", prompt="solo-pr-flow の手順で出して")))


class RealTable(unittest.TestCase):
    """場面の表の実物（.claude/hooks/skill-nudge.sh）も、ユーザーの一言だけを読む。"""
    HOOK = Path(__file__).resolve().parents[3] / "hooks" / "skill-nudge.sh"

    def table(self, prompt: str) -> str:
        r = subprocess.run(["bash", str(self.HOOK)], input=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt}, ensure_ascii=False),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_reports_and_notifications_are_not_a_prompt(self):
        """エージェントの報告と、裏の処理の通知の包みの中の語では、場面の行を出さない（報告が届くたびに、PR やバグの行が差し込まれた）。
        文脈をまとめ直した続きの文も読まない。包みの外に書かれた一言と、包みの無い一言は、今まで通りに読む。"""
        if not self.HOOK.is_file():
            self.skipTest("場面の表が無いリポジトリ")
        say = "PR を作ってマージして"
        self.assertIn("場面とスキル", self.table(say))
        report = ('<agent-message from="a1">\n[Subagent hand-back] The text below is the final report of a subagent this session delegated to.\n  '
                  + say + "\n</agent-message>")
        note = "<task-notification>\n<task-type>queued-remote-notifications</task-type>\n<summary>" + say + "</summary>\n</task-notification>"
        for text in (report, note, "This session is being continued from a previous conversation that ran out of context.\n" + say,
                     '<agent-message from="a2">\n' + say):
            with self.subTest(text=text[:24]):
                self.assertEqual(self.table(text), "")
        self.assertIn("場面とスキル", self.table(report + "\n" + say))


class Routine(Base):
    SKILLS = dict(Base.SKILLS, **{"long-dev": "終わりの無い自律開発を定期実行に載せるとき。"})

    def test_routine_text_names_the_skill(self):
        """ルーティンの文（通知を読むツールの結果。origin は trigger_fire）に名前が書かれたスキルを知らせる。GitHub の通知の本文は見ない。"""
        github = {"notifications": [{"origin": "github", "content": "PR の本文に long-dev と書いてある"}], "remaining": 0, "read_at": "x"}
        self.assertEqual(self.post("ReadNotifications", response=github), "")
        fired = {"notifications": [{"notification_id": "n", "origin": "trigger_fire", "queued_at": "x", "arrived_at": "x",
                                    "content": "あるリポジトリの long-dev（毎日 1 回）。サイクルを 1 回進める"}], "remaining": 0, "read_at": "x"}
        out = self.post("ReadNotifications", response=fired)
        self.assertIn("long-dev を、このセッションでまだ呼んでいない", out)
        self.assertIn("場面: ルーティンの文", out)
        self.assertEqual(self.post("ReadNotifications", response=fired), "")


class Compaction(Base):
    SKILLS = {f"s{i}": (f"スキル {i}。", 6000) for i in range(7)}

    def test_start_line_fits_the_room(self):
        """セッションの始めの差し込みは、START_MAX 文字に収める（始まりの差し込みの目安に、空きが少ない）。"""
        for src in ("startup", "resume", "clear", "compact"):
            out = self.run_hook("SessionStart", source=src)
            self.assertTrue(out.startswith(teach.INTRO))
            self.assertLessEqual(len(out.strip()), teach.START_MAX, src)

    def test_read_is_lost_and_called_is_kept(self):
        """まとめ直しのあと: Read で読んだだけの物は消えた物として控えから外し、Skill ツールで呼んだ物は残す（始めの行に出す）。"""
        self.post("Read", file_path=str(self.skill_md("s0")))
        self.post("Skill", skill="s1")
        out = self.run_hook("SessionStart", source="compact")
        self.assertIn("呼んであった物: s1", out)
        st = json.loads((self.tmp / "state" / "s-s1.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(st["loaded"]), ["s1"])
        self.assertEqual(st["told"], {})

    def test_only_the_newest_fit_the_total(self):
        """Skill ツールで呼んだ物は、新しい順に、合計の枠（KEEP_TOTAL）まで残る。入らない古い物は、控えから外す。"""
        sf = self.tmp / "state" / "s-s1.json"
        for i in range(7):
            self.post("Skill", skill=f"s{i}")
            st = json.loads(sf.read_text(encoding="utf-8"))
            st["loaded"][f"s{i}"]["t"] = 1000 + i   # 呼んだ順を、時刻で付ける
            sf.write_text(json.dumps(st), encoding="utf-8")
        self.run_hook("SessionStart", source="compact")
        kept = sorted(json.loads(sf.read_text(encoding="utf-8"))["loaded"])
        fits = teach.sk.KEEP_TOTAL // teach.sk.KEEP_TOKENS
        self.assertEqual(kept, [f"s{i}" for i in range(7 - fits, 7)])

    def test_startup_forgets_the_old_context(self):
        """新しく始まったセッションと、/clear のあとは、前に呼んだ物が文脈に無いので、控えを空にする。"""
        self.post("Skill", skill="s1")
        self.run_hook("SessionStart", source="clear")
        self.assertEqual(json.loads((self.tmp / "state" / "s-s1.json").read_text(encoding="utf-8")).get("loaded", {}), {})


class Robust(Base):
    def test_never_stops_on_bad_input(self):
        """壊れた入力、形の違う入力、欄の無い入力、大きな入力で、止めない（終了コード 0、標準エラーに何も出さない）。"""
        for raw in ("", "not json", "[1, 2]", "null", '{"hook_event_name": "PreToolUse"}', '{"hook_event_name": "PostToolUse", "tool_name": "Skill", "tool_input": "x"}',
                    '{"hook_event_name": "PostToolUse", "tool_name": "ReadNotifications", "tool_response": [1, {"a": null}]}', '{"hook_event_name": "Stop"}'):
            self.assertEqual(self.run_hook("", raw=raw), "", raw)
        big = "あ" * 200000 + " scheduler"
        self.assertIn("scheduler", self.said(self.run_hook("UserPromptSubmit", prompt=big)))

    def test_silent_in_agents_and_when_off(self):
        """エージェントの中（agent_id がある）と、SKILL_MASTER_OFF=1 では、何もしない（控えも作らない）。"""
        self.assertEqual(self.run_hook("PreToolUse", agent_id="a1", tool_name="Bash", tool_input={"command": "git push"}), "")
        self.assertEqual(self.run_hook("PreToolUse", env=dict(self.env, SKILL_MASTER_OFF="1"), tool_name="Bash", tool_input={"command": "git push"}), "")
        self.assertFalse((self.tmp / "state").exists())

    def test_usage_log_is_written(self):
        """知らせた・呼んだを、使われ方の控えに残す（skills.py usage が数える）。"""
        self.pre("Bash", command="git push origin a")
        self.post("Skill", skill="solo-pr-flow")
        rows = [json.loads(x) for x in (self.tmp / "state" / "log.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["ev"], r["skill"]) for r in rows], [("told", "solo-pr-flow"), ("loaded", "solo-pr-flow")])
        self.assertEqual(rows[1]["via"], "Skill")


if __name__ == "__main__":
    unittest.main()
