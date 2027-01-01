"""targets.py のテスト。gh を偽物に替えて、配布の対象の出し方を確かめる。

確かめること:
- ベースは、覚えている名前ではなく、API が返すデフォルトのブランチになる（main ではないリポジトリに、main と決めて配らない）
- 最後に配った元が古いリポジトリは「古い」、配る元と同じなら「最新」になり、出し方は前に配ったコミットの題から読む
- 配った先が自分で直したコミットを、配った跡と読み違えない
- 読めないリポジトリを、対象外に見せない（終了コード 3）
- 入れないリポジトリ（SKILL.md の X2・X3・X4・X6）を、配る物に数えず、理由を出す
- セッションの結果の JSON から、配る側を外して、同じリポジトリを 2 回数えない
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "targets.py"
SOURCE = "abc1234def5678"

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
table = json.load(open(os.environ["GH_FAKE"], encoding="utf-8"))
path = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "api" else ""
hit = table.get(path)
if hit is None:
    sys.stderr.write("gh: Forbidden (HTTP 403)\\n"); sys.exit(1)
if hit == 404:
    sys.stderr.write("gh: Not Found (HTTP 404)\\n"); sys.exit(1)
sys.stdout.write(json.dumps(hit))
"""


def commit(subject: str, date: str = "2026-11-28T00:00:00Z") -> dict:
    return {"commit": {"message": subject + "\n\n本文", "committer": {"date": date}}}


def repo(table: dict, full: str, branch: str, commits, skills: int = 3, archived: bool = False) -> None:
    """偽物の gh に、1 つのリポジトリの答えを足す。commits が None なら、スキルの置き場が無い（404）。"""
    table[f"repos/{full}"] = {"full_name": full, "default_branch": branch, "archived": archived}
    if commits is None:
        table[f"repos/{full}/contents/.claude/skills?ref={branch}"] = 404
        return
    table[f"repos/{full}/contents/.claude/skills?ref={branch}"] = [{"name": f"s{i}"} for i in range(skills)]
    table[f"repos/{full}/commits?path=.claude/skills&per_page=30&sha={branch}"] = commits


class Targets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        gh = self.dir / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        self.table = {}

    def tearDown(self):
        self.tmp.cleanup()

    def run_targets(self, *args, script=SCRIPT):
        fake = self.dir / "gh.json"
        fake.write_text(json.dumps(self.table), encoding="utf-8")
        out = self.dir / "out.json"
        env = dict(os.environ, PATH=f"{self.dir / 'bin'}{os.pathsep}{os.environ['PATH']}", GH_FAKE=str(fake))
        r = subprocess.run([sys.executable, "-I", str(script), "--self", "me/dist", "--source-sha", SOURCE, "--json", str(out), *args],
                           capture_output=True, text=True, timeout=60, env=env)
        rows = {x["repo"]: x for x in json.loads(out.read_text(encoding="utf-8"))} if out.exists() else {}
        return r, rows

    def test_base_is_the_default_branch_the_api_returns(self):
        repo(self.table, "o/learn", "master", [commit("Ciel のスキルを更新 (f27eee0) (#53)")])
        r, rows = self.run_targets("--repos", "o/learn")
        self.assertEqual(rows["o/learn"]["default_branch"], "master")
        self.assertEqual(rows["o/learn"]["state"], "古い")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_state_and_flow_come_from_the_last_sync_commit(self):
        repo(self.table, "o/old", "main", [commit("Ciel のスキルを更新 (f27eee0) (#35)")])
        repo(self.table, "o/new", "main", [commit(f"SYNC: Ciel のスキルを最新にする（{SOURCE[:7]}）", "2026-12-12T00:00:00Z")])
        r, rows = self.run_targets("--repos", "o/old,o/new")
        self.assertEqual((rows["o/old"]["state"], rows["o/old"]["flow"], rows["o/old"]["last_source"]), ("古い", "PR", "f27eee0"))
        self.assertEqual((rows["o/new"]["state"], rows["o/new"]["flow"]), ("最新", "push"))
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_a_fix_made_in_the_target_is_not_read_as_a_sync(self):
        repo(self.table, "o/fixed", "main", [commit("Stop の再入の判定を直す (#9)", "2026-12-03T00:00:00Z"),
                                              commit(f"Ciel のスキルを更新 ({SOURCE[:7]}) (#7)")])
        r, rows = self.run_targets("--repos", "o/fixed")
        self.assertEqual((rows["o/fixed"]["state"], rows["o/fixed"]["last_date"]), ("最新", "2026-11-28"))
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_unreadable_repository_is_not_shown_as_skipped(self):
        repo(self.table, "o/ok", "main", [commit(f"SYNC: 配る（{SOURCE[:7]}）")])
        r, rows = self.run_targets("--repos", "o/ok,o/secret")  # o/secret は、偽物の gh が 403 を返す
        self.assertEqual(rows["o/secret"]["state"], "読めない")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("読めない物が 1 本", r.stdout)

    def test_repository_without_skills_and_archived_one_are_skipped(self):
        repo(self.table, "o/plain", "main", None)
        repo(self.table, "o/closed", "main", [commit("Ciel のスキルを更新 (f27eee0)")], archived=True)
        r, rows = self.run_targets("--repos", "o/plain,o/closed")
        self.assertEqual((rows["o/plain"]["state"], rows["o/closed"]["state"]), ("スキル無し", "アーカイブ"))
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_disabled_fork_and_no_push_are_skipped_with_the_reason(self):
        old = [commit("Ciel のスキルを更新 (f27eee0) (#35)")]
        cases = {"o/disabled": ("X2", {"disabled": True}), "o/fork": ("X3", {"fork": True}),
                 "o/readonly": ("X4", {"permissions": {"pull": True, "push": False}})}
        for full, (_, extra) in cases.items():
            repo(self.table, full, "main", old)
            self.table[f"repos/{full}"].update(extra)
        repo(self.table, "o/mine", "main", old)
        self.table["repos/o/mine"].update(disabled=False, fork=False, permissions={"pull": True, "push": True})
        r, rows = self.run_targets("--repos", ",".join([*cases, "o/mine"]))
        for full, (reason, _) in cases.items():
            self.assertEqual(rows[full]["state"], "対象外", full)
            self.assertIn(reason, rows[full]["why"])
            self.assertIn(f"対象外（{reason}", r.stdout)
        self.assertEqual(rows["o/mine"]["state"], "古い")
        self.assertIn("配る 1、最新 0、対象外 3、読めない 0", r.stdout)

    def copied_script(self) -> Path:
        """除外の一覧は、スクリプトのあるリポジトリから読む。本物の一覧に触らないように、一時の置き場に写して動かす。"""
        script = self.dir / "dist" / ".claude" / "skills" / "skill-sync" / "scripts" / "targets.py"
        script.parent.mkdir(parents=True)
        shutil.copy(SCRIPT, script)
        return script

    def test_repository_in_the_exclude_list_is_skipped(self):
        script = self.copied_script()
        (self.dir / "dist" / ".claude" / "sync-exclude.txt").write_text("# 外した物\n\nO/Out  # 理由\no/renamed\n", encoding="utf-8")
        for full in ("o/out", "o/renamed", "o/out-of-list"):
            repo(self.table, full, "main", [commit("Ciel のスキルを更新 (f27eee0) (#35)")])
        self.table["repos/o/before"] = self.table["repos/o/renamed"]  # 名前を変えたリポジトリは、API が今の名前を返す
        r, rows = self.run_targets("--repos", "o/out,o/before,o/out-of-list", script=script)
        self.assertEqual({k: v["state"] for k, v in rows.items()}, {"o/out": "対象外", "o/renamed": "対象外", "o/out-of-list": "古い"})
        self.assertIn("X6", rows["o/out"]["why"])
        self.assertIn("配る 1、最新 0、対象外 2、読めない 0", r.stdout)

    def test_unreadable_exclude_list_stops(self):
        script = self.copied_script()
        (self.dir / "dist" / ".claude" / "sync-exclude.txt").mkdir()  # ファイルとして読めない物
        repo(self.table, "o/app", "main", [commit("Ciel のスキルを更新 (f27eee0) (#35)")])
        r, rows = self.run_targets("--repos", "o/app", script=script)
        self.assertEqual((r.returncode, rows), (3, {}), r.stdout + r.stderr)

    def test_malformed_line_in_the_exclude_list_stops(self):
        script = self.copied_script()
        (self.dir / "dist" / ".claude" / "sync-exclude.txt").write_text("o/ok\napp\n", encoding="utf-8")
        repo(self.table, "o/app", "main", [commit("Ciel のスキルを更新 (f27eee0) (#35)")])
        r, rows = self.run_targets("--repos", "o/app", script=script)
        self.assertEqual((r.returncode, rows), (3, {}), r.stdout + r.stderr)
        self.assertIn("2 行目", r.stdout)

    def test_sources_file_drops_the_distributor_and_duplicates(self):
        repo(self.table, "o/app", "main", [commit(f"SYNC: 配る（{SOURCE[:7]}）")])
        session = {"ccr": {"session_context": {"sources": [
            {"git_repository": {"url": "https://github.com/Me/Dist", "revision": "refs/heads/main"}},
            {"git_repository": {"url": "https://github.com/o/app"}},
            {"git_repository": {"url": "https://github.com/O/App.git"}}]}}}
        src = self.dir / "session.json"
        src.write_text(json.dumps(session), encoding="utf-8")
        r, rows = self.run_targets("--sources", str(src))
        self.assertEqual(list(rows), ["o/app"])
        self.assertEqual(r.returncode, 0, r.stdout)


if __name__ == "__main__":
    unittest.main()
