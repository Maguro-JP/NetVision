#!/usr/bin/env python3
"""skills.py を確かめる。地図・場面の表・フックの登録が今のリポジトリに合っていること（スキルを足して地図に書き忘れると、
そのスキルは地図に出ない）と、探す・要点・使われ方・一覧の見え方が、作ったリポジトリと会話の記録で正しく数えること。

会話の記録の形は、実際の記録に合わせた（assistant の tool_use、attachment の skill_listing、system の compact_boundary）。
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
_spec = importlib.util.spec_from_file_location("skills", SKILL / "scripts" / "skills.py")
sk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sk)

TEMPLATE = SKILL.parent / "repo-bootstrap" / "templates" / "settings.json"
IN_CIEL = (sk.ROOT / "scripts" / "validate.sh").is_file() and (sk.ROOT / "docs" / "GUIDELINES.md").is_file()
MATCHERS = {"SessionStart": None, "UserPromptSubmit": None,
            "PreToolUse": ("Bash", "Edit", "Write", "create_trigger", "create_session"), "PostToolUse": ("Skill", "Read", "ReadNotifications")}


def make_repo(tmp: Path, skills: dict, register: bool = True) -> Path:
    """skill-master の写しと、名前 → description のスキルを置く。scripts/skills.py の場所を返す。"""
    dst = tmp / ".claude" / "skills"
    for sub in ("scripts", "hooks", "references"):
        shutil.copytree(SKILL / sub, dst / "skill-master" / sub, ignore=shutil.ignore_patterns("__pycache__", "test_*"))
    shutil.copy2(SKILL / "SKILL.md", dst / "skill-master" / "SKILL.md")
    for name, desc in skills.items():
        (dst / name / "scripts").mkdir(parents=True)
        (dst / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\n## 出す前の検証\n\n手順。\n", encoding="utf-8")
        (dst / name / "scripts" / "tool.py").write_text("print(1)\n", encoding="utf-8")
        (dst / name / "scripts" / "test_tool.py").write_text("print(1)\n", encoding="utf-8")
    if register:
        groups = [{"hooks": [{"type": "command", "command": f'"x/run.sh" {sk.HOOK}'}]}]
        (tmp / ".claude" / "settings.json").write_text(json.dumps({"hooks": {ev: groups for ev in sk.EVENTS}}), encoding="utf-8")
    return dst / "skill-master" / "scripts" / "skills.py"


def tool_use(name: str, inp: dict) -> str:
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": name, "input": inp}]}}, ensure_ascii=False)


class Real(unittest.TestCase):
    """今のリポジトリの中身を見る。"""

    @unittest.skipUnless(IN_CIEL, "地図の元は Ciel。配った先には、スキルの一部だけが入ることがある")
    def test_map_names_are_real_and_unique(self):
        """地図（flow.tsv）に書いたスキルは、全部ある（名前の書き誤りが無い）。同じスキルが 2 か所に無い。skill-master 自身は地図にある。
        地図に無いスキルでは落とさない（ほかの PR が足したスキルは、地図の「ほか」に出て、validate.sh が注意で言う）。"""
        on_map = [n for _, ns in sk.flow() for n in ns]
        self.assertEqual(sorted(set(on_map)), sorted(on_map), "同じスキルが 2 か所にある")
        self.assertEqual([n for n in on_map if n not in sk.installed()], [], "地図にあるのに、入っていないスキル")
        self.assertIn("skill-master", on_map)
        self.assertEqual(sum(len(ln.split("→", 1)[1].split("・")) for ln in sk.map_lines()), len(sk.installed()), "地図の行に、入っているスキルが全部出る")

    def test_scene_rows_are_readable(self):
        """場面の表の行は、全部読める（種類、正規表現、場面、スキル）。Ciel では、書かれたスキルが全部ある。"""
        raw = sk.rows(sk.SCENES)
        self.assertGreater(len(raw), 0)
        self.assertEqual(len(sk.scenes()), len(raw), "読めない行がある（列の数、種類、正規表現）")
        if IN_CIEL:
            have = sk.installed()
            self.assertEqual([n for _, _, _, ns in sk.scenes() for n in ns if n not in have], [])

    def test_hook_is_registered(self):
        """フックは、登録が無いと動かない。ひな形（配る物）と、Ciel の手元の設定に、4 つのイベントの登録がある。"""
        files = [f for f in (TEMPLATE, sk.ROOT / ".claude" / "settings.json" if IN_CIEL else None) if f and f.is_file()]
        self.assertTrue(files or not IN_CIEL)
        for f in files:
            reg = json.loads(f.read_text(encoding="utf-8"))["hooks"]
            for ev, need in MATCHERS.items():
                mine = [g for g in reg.get(ev, []) if any(sk.HOOK in h.get("command", "") for h in g.get("hooks", []))]
                self.assertEqual(len(mine), 1, f"{f.name} の {ev}")
                for word in need or ():
                    self.assertIn(word, mine[0].get("matcher", ""), f"{f.name} の {ev} の matcher")

    @unittest.skipUnless(IN_CIEL, "Ciel の手元の設定を見る")
    def test_check_passes_here(self):
        """今のリポジトリで、検査（skills.py check）に誤りが無い。"""
        errors, _ = sk.check()
        self.assertEqual(errors, [])


class Made(unittest.TestCase):
    """作ったリポジトリで、道具を動かす。"""

    SKILLS = {"solo-pr-flow": "PR を作る前の確認から、マージまでを進めるとき。「マージして」と言われたときに使う。", "tidy": "散らかさないとき。",
              "local-thing": "このリポジトリだけの物。"}

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.tool = make_repo(self.tmp, self.SKILLS)
        self.env = dict(os.environ, SKILL_MASTER_STATE=str(self.tmp / "state"), HOME=str(self.tmp / "home"))

    def run_tool(self, *args, code=0):
        r = subprocess.run([sys.executable, "-I", str(self.tool), *args], capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def test_map_shows_what_is_installed(self):
        """地図は、入っているスキルだけを段ごとに出す。地図に無い物（そのリポジトリだけのスキル）は「ほか」に出す。"""
        out = self.run_tool("map")
        self.assertIn("出す→solo-pr-flow", out)
        self.assertIn("リポジトリを保つ→tidy", out)
        self.assertIn("ほか→local-thing", out)
        self.assertNotIn("scheduler", out)

    def test_find_and_show(self):
        """find は名前と description の語から探す。show は、description の全文と、見出しと、道具（試験は除く）を出す。"""
        self.assertTrue(self.run_tool("find", "マージ").startswith("solo-pr-flow: "))
        self.assertIn("当たるスキルは無い", self.run_tool("find", "存在しない語"))
        out = self.run_tool("show", "solo-pr-flow")
        self.assertIn("「マージして」と言われたときに使う。", out)
        self.assertIn("見出し: 出す前の検証", out)
        self.assertIn("scripts/tool.py", out)
        self.assertNotIn("test_tool.py", out)
        self.assertIn("入っていない", self.run_tool("show", "no-such", code=1))

    def test_description_forms(self):
        """description は、1 行の形と、続きを字下げした形の両方を読む。"""
        f = self.tmp / ".claude" / "skills" / "tidy" / "SKILL.md"
        f.write_text("---\nname: tidy\ndescription: >\n  1 行目。\n  2 行目。\nother: x\n---\n\n本文\n", encoding="utf-8")
        self.assertIn("tidy: 1 行目。 2 行目。", self.run_tool("show", "tidy"))

    def test_usage_counts_log_and_transcript(self):
        """使われ方は、フックの控え（知らせた・呼んだ）と、会話の記録（Skill、Read、道具）から数える。読む物が無ければ 3。"""
        self.assertIn("控えが無い", self.run_tool("usage", code=3))
        self.assertIn("会話の記録が読めない", self.run_tool("usage", "--transcript", str(self.tmp / "none.jsonl"), code=3))
        (self.tmp / "state").mkdir()
        import time
        now = round(time.time())
        (self.tmp / "state" / "log.jsonl").write_text("\n".join(json.dumps(r) for r in (
            {"ev": "told", "skill": "tidy", "scene": "一言", "t": now}, {"ev": "told", "skill": "solo-pr-flow", "scene": "マージ", "t": now},
            {"ev": "loaded", "skill": "solo-pr-flow", "via": "Skill", "t": now}, {"ev": "told", "skill": "tidy", "t": now - 30 * 86400})) + "\nこわれた行\n", encoding="utf-8")
        t = self.tmp / "t.jsonl"
        t.write_text("\n".join([
            json.dumps({"type": "system", "subtype": "compact_boundary"}),
            tool_use("Skill", {"skill": "solo-pr-flow"}),
            tool_use("Read", {"file_path": "/r/.claude/skills/local-thing/SKILL.md"}),
            tool_use("Bash", {"command": "python3 .claude/skills/local-thing/scripts/tool.py && sed -n 1,5p .claude/skills/local-thing/SKILL.md"}),
            tool_use("Bash", {"command": "python3 -I .claude/skills/tidy/scripts/tool.py --check"}),
            json.dumps({"type": "user", "message": {"role": "user", "content": "スキルを使え"}}), "こわれた行"]) + "\n", encoding="utf-8")
        out = self.run_tool("usage", "--transcript", str(t))
        self.assertIn("solo-pr-flow | 1 | 1 | 0 | 0", out)
        self.assertIn("local-thing | 0 | 0 | 2 | 1", out)
        self.assertIn("tidy | 1 | 0 | 0 | 1", out)   # 30 日前の行は数えない
        self.assertIn("控え（この 7 日）", out)
        self.assertIn("知らせたのに、呼ばれも読まれもしなかった: tidy", out)
        self.assertIn("読んだ（Read）だけで、呼んだ（Skill）が無い: local-thing", out)
        self.assertIn("道具は動かしているのに、呼ばれも読まれもしなかった: tidy", out)
        self.assertIn("ツールの呼び出し 4 回、まとめ直し 1 回", out)

    def test_seen_measures_the_listing(self):
        """一覧の見え方は、会話の記録のいちばん新しい一覧（attachment の skill_listing）と、description の全文を比べる。"""
        t = self.tmp / "t.jsonl"
        old = {"type": "attachment", "attachment": {"type": "skill_listing", "content": "- tidy: 古い一覧", "skillCount": 1, "isInitial": True}}
        new = {"type": "attachment", "attachment": {"type": "skill_listing", "isInitial": False, "skillCount": 3,
                                                    "content": "- solo-pr-flow: PR を作る前の確認から、…\n- tidy: 散らかさないとき。\n- other:x: Use when…"}}
        t.write_text(json.dumps(old, ensure_ascii=False) + "\n" + json.dumps(new, ensure_ascii=False) + "\n", encoding="utf-8")
        out = self.run_tool("seen", "--transcript", str(t))
        self.assertIn("一覧に出ているスキル 3 本（このリポジトリの物 2 本、ほか 1 本）", out)
        self.assertIn("途中で切れている物 1 本", out)
        self.assertIn(f"solo-pr-flow | {len('PR を作る前の確認から、')} | {len(self.SKILLS['solo-pr-flow'])}", out)
        self.assertIn("スキルの一覧が無い", self.run_tool("seen", "--transcript", str(self.tool), code=3))

    def test_check_finds_missing_registration_and_bad_rows(self):
        """検査は、フックの登録が無いこと（知らせが出ない）と、読めない場面の行を、誤りにする。地図に無いスキルは注意で出す。"""
        out = self.run_tool("check")
        self.assertIn("誤り 0", out)
        self.assertIn("地図（references/flow.tsv）に無いスキル: local-thing", out)
        (self.tmp / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": []}}), encoding="utf-8")
        out = self.run_tool("check", code=1)
        for ev in sk.EVENTS:
            self.assertIn(f"settings.json の {ev} に", out)
        scenes = self.tmp / ".claude" / "skills" / "skill-master" / "references" / "scenes.tsv"
        scenes.write_text(scenes.read_text(encoding="utf-8") + "cmd\t(\t壊れた行\ttidy\nfile\tx\n", encoding="utf-8")
        out = self.run_tool("check", code=1)
        self.assertIn("正規表現が読めない（壊れた行）", out)
        self.assertIn("行が読めない", out)

    def test_review_orders_what_to_look_at_and_keeps_a_record(self):
        """見直しは、記録の無い物、見直したあとに中身の変わった物、見直した日の古い物の順に出し、記録を残す。

        戻ると、使われているスキルだけが見直され、使われないスキルに、古い手順が残り続ける。
        """
        self.assertIn("記録の無い物 4", self.run_tool("review"))  # skill-master と、置いた 3 本
        self.assertNotIn("見直していないスキル", self.run_tool("check"))  # 記録の無いリポジトリ（配った先）では、見ない
        self.run_tool("review", "--mark", "tidy=2", "solo-pr-flow=0", "--day", "2020-01-05")
        self.run_tool("review", "--mark", "local-thing=1", "--day", "2020-01-01")
        record = (self.tmp / "docs" / "reports" / "skill-review.md").read_text(encoding="utf-8")
        self.assertRegex(record, r"\| tidy \| 2020-01-05 \| 2 \| [0-9a-f]{12} \|")
        skills = self.tmp / ".claude" / "skills"
        (skills / "tidy" / "scripts" / "tool.py").write_text("print(2)\n", encoding="utf-8")
        (skills / "solo-pr-flow" / "scripts" / "test_tool.py").write_text("print(2)\n", encoding="utf-8")  # 試験の変更は、中身の変更に数えない
        lines = self.run_tool("review").splitlines()
        self.assertEqual([x.split("\t")[0] for x in lines[:4]], ["skill-master", "tidy", "local-thing", "solo-pr-flow"])
        self.assertIn("中身が変わった", lines[1])
        self.assertIn("記録の無い物 1、見直したあとに変わった物 1", lines[-1])
        self.assertEqual(len(self.run_tool("review", "--top", "1").splitlines()), 2)
        self.assertIn("入っているスキルの名前", self.run_tool("review", "--mark", "no-such=1", code=2))
        out = self.run_tool("check")  # 長く見直していないスキルは、注意で出す（誤りにはしない）
        self.assertIn("日より前から見直していないスキル", out)
        self.assertIn("誤り 0", out)
        self.run_tool("review", "--mark", "skill-master=0", "tidy=0", "local-thing=0", "solo-pr-flow=0")
        self.assertNotIn("見直していないスキル", self.run_tool("check"))
        self.assertIn("記録の無い物 0、見直したあとに変わった物 0", self.run_tool("review"))


if __name__ == "__main__":
    unittest.main()
