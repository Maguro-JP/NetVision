#!/usr/bin/env python3
"""together.py（作業の宣言と、だれが動いているかの一覧）のテスト。本物のリモートには何も送らない（一時の bare のリポジトリを使う）。

確かめること（設計: 始める前に「何を・どこで・いつまで」を見せ合い、同じ所を同時に変えない。宣言は、期限で切れる）:
  - 宣言は、専用のブランチに載って、ほかの clone から見える。ほかの AI の、生きている宣言と重なる宣言は、載せずに終了コード 3
  - 重ならない宣言と、外したあと・期限が切れたあとの同じ所の宣言は、載る。check は、ほかの AI の宣言だけを見る
  - 同時に出た宣言は、先の方（時刻、同じなら ID）を残す
  - public のリポジトリでは、非公開の名前を含む宣言を載せない
  - who は、宣言と、この数時間に動いたブランチを出す
  - フックは、ほかの AI が宣言しているファイルを書く前と、一言の前に、1 回だけ知らせる（止めない）
"""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "handoff-talk" / "scripts"))
sys.path.insert(0, str(HERE))
import ht_testlib as lib  # noqa: E402
import together  # noqa: E402

HOOK = HERE.parent / "hooks" / "together_gate.py"
LESSONS = ".claude/skills/lessons/**"


class Claims(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.env = lib.env_for(self.root, WORK_TOGETHER_STATE=self.root / "wt")
        self.hub = lib.make_hub(self.root)
        self.a = lib.make_clone(self.root, self.hub, "a")
        lib.seed(self.a)
        self.b = lib.make_clone(self.root, self.hub, "b")

    def tearDown(self):
        self.tmp.cleanup()

    def run_t(self, repo, session, *args, env=None):
        r = subprocess.run([sys.executable, str(HERE / "together.py"), "--root", str(repo), "--session", session, *args],
                           capture_output=True, text=True, env=env or self.env, cwd=str(repo), timeout=120)
        return r.returncode, r.stdout, r.stderr

    def hook(self, repo, event):
        r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event, ensure_ascii=False), capture_output=True, text=True,
                           env=self.env, cwd=str(repo), timeout=60)
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else ""

    def test_overlapping_claim_is_refused_until_released_or_expired(self):
        code, out, err = self.run_t(self.a, "A", "claim", "教訓のフックを直す", "--paths", LESSONS)
        self.assertEqual(code, 0, err)
        self.assertEqual(len([f for f in lib.hub_files(self.hub) if f.startswith("claims/")]), 1)  # 専用のブランチに載る
        code, _, err = self.run_t(self.b, "B", "claim", "同じ所を直す", "--paths", ".claude/skills/lessons/hooks/recall.py")
        self.assertEqual(code, 3)
        self.assertIn("教訓のフックを直す", err)  # 重なった相手の宣言を出す
        self.assertEqual(len([f for f in lib.hub_files(self.hub) if f.startswith("claims/")]), 1)  # 重なる宣言は載せない
        self.assertEqual(self.run_t(self.b, "B", "claim", "文書を直す", "--paths", "docs/**")[0], 0)  # 重ならない宣言は載る
        self.assertEqual(self.run_t(self.b, "B", "check", ".claude/skills/lessons/LESSONS.md")[0], 3)
        self.assertEqual(self.run_t(self.a, "A", "check", ".claude/skills/lessons/LESSONS.md")[0], 0)  # 自分の宣言には当たらない
        out = self.run_t(self.b, "B", "claims")[1]
        self.assertEqual((out.count("ほか  作業中"), out.count("自分  作業中")), (1, 1))
        self.assertEqual(self.run_t(self.a, "A", "release")[0], 0)
        self.assertEqual(self.run_t(self.b, "B", "claim", "同じ所を直す", "--paths", LESSONS)[0], 0)  # 外したあとは、宣言できる
        self.assertEqual(self.run_t(self.a, "A", "claim", "短い作業", "--paths", "src/**", "--hours", "0.0002")[0], 0)
        time.sleep(1.2)
        self.assertEqual(self.run_t(self.b, "B", "claim", "切れたあとの作業", "--paths", "src/a.py")[0], 0)  # 期限が切れた宣言は、止めない

    def test_the_earlier_of_two_simultaneous_claims_stays(self):
        mine = {"id": "bbbb", "from": "b", "paths": ["src/**"], "ts": 100.0}
        early = {"id": "aaaa", "from": "a", "paths": ["src/x.py"], "ts": 99.0, "live": True}
        late = dict(early, id="cccc", ts=101.0)
        same = dict(early, id="aaab", ts=100.0)
        self.assertIs(together.loses(mine, [early]), early)  # 先に出ていた宣言が残る
        self.assertIsNone(together.loses(mine, [late]))  # あとから出た宣言には譲らない（相手が取り下げる）
        self.assertIs(together.loses(mine, [same]), same)  # 同じ時刻なら、ID の小さい方
        self.assertIsNone(together.loses(mine, [dict(early, live=False), dict(early, paths=["docs/**"]), dict(early, **{"from": "b"})]))

    def test_public_repo_refuses_private_names(self):
        hub = lib.make_hub(self.root, "secret-proj")
        lib.make_clone(self.root, hub, "secret-proj")
        table = self.root / "gh-table.txt"
        table.write_text("secret-proj true\n", encoding="utf-8")
        env = dict(self.env, HT_FAKE_GH=str(table))
        self.assertEqual(self.run_t(self.a, "A", "claim", "secret-proj と同じ直し", "--paths", "src/**", env=env)[0], 2)
        self.assertEqual(self.run_t(self.a, "A", "claim", "直し", "--paths", "secret-proj/**", env=env)[0], 2)
        self.assertEqual([f for f in lib.hub_files(self.hub) if f.startswith("claims/")], [])
        self.assertEqual(self.run_t(self.a, "A", "claim", "直し", "--paths", "src/**", env=env)[0], 0)

    def test_who_shows_claims_and_branches_that_moved(self):
        self.assertEqual(self.run_t(self.a, "A", "claim", "教訓のフックを直す", "--paths", LESSONS)[0], 0)
        (self.b / "n.txt").write_text("n\n", encoding="utf-8")
        lib.g(self.b, "add", "n.txt"), lib.g(self.b, "commit", "-q", "-m", "n"), lib.g(self.b, "push", "-q", "origin", "HEAD:main")
        lib.g(self.a, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")  # git clone が作る、デフォルトのブランチを指す印
        code, out, err = self.run_t(self.a, "A", "who", "--fetch")
        self.assertEqual(code, 0, err)
        self.assertIn("自分  ", out)
        self.assertIn("教訓のフックを直す", out)
        self.assertIn(f"（{LESSONS}。", out)  # パスの先頭の点（.claude）を削らない
        self.assertRegex(out, r"origin/main（\d+ 件")
        self.assertNotRegex(out, r"origin（\d+ 件")  # リモートの HEAD の印（refs/remotes/origin/HEAD）を、ブランチとして数えない

    def test_hook_tells_once_about_a_file_another_ai_claimed(self):
        self.assertEqual(self.run_t(self.a, "A", "claim", "教訓のフックを直す", "--paths", LESSONS)[0], 0)
        self.run_t(self.b, "B", "claims")  # B が、専用のブランチを取る（本物では、handoff-talk のフックが取る）
        f = self.b / ".claude/skills/lessons/hooks/recall.py"
        f.parent.mkdir(parents=True)
        ev = {"hook_event_name": "PreToolUse", "session_id": "B", "cwd": str(self.b), "tool_name": "Write", "tool_input": {"file_path": str(f)}}
        said = self.hook(self.b, ev)
        self.assertIn("作業を宣言している", said)
        self.assertIn("教訓のフックを直す", said)
        self.assertEqual(self.hook(self.b, ev), "")  # 同じファイルは 1 回だけ
        self.assertEqual(self.hook(self.b, dict(ev, tool_input={"file_path": str(self.b / "docs/a.md")})), "")  # 宣言の外
        self.assertEqual(self.hook(self.a, dict(ev, session_id="A", cwd=str(self.a), tool_input={"file_path": str(self.a / ".claude/skills/lessons/x.py")})), "")  # 自分の宣言
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "B", "cwd": str(self.b), "prompt": "続けて"}
        self.assertIn("ほかの AI の作業の宣言", self.hook(self.b, prompt))
        self.assertEqual(self.hook(self.b, prompt), "")  # 前に出した物と同じなら、出さない


if __name__ == "__main__":
    unittest.main()
