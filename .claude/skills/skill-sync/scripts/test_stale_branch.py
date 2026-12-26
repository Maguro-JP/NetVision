#!/usr/bin/env python3
"""stale_branch.py を、一時のリポジトリ（手元のリモートと、その clone）で確かめる。

確かめるのは、知らせる場面（デフォルトのブランチの側でスキルやフックが変わった）と、知らせてはいけない場面（変わったのが別の場所、
同じ中身を持っている、取り込み済み、同じ知らせの 2 回目）、取りに行く処理がフックを待たせず、origin の参照を書き換えないこと。
ネットワークは使わない。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "stale_branch.py"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@users.noreply.github.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@users.noreply.github.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
SKILL = ".claude/skills/demo/SKILL.md"


class Case(unittest.TestCase):
    default = "main"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "state"
        self.up = self.dir / "up"          # デフォルトのブランチを進める側の作業の木
        self.remote = self.dir / "remote.git"
        self.work = self.dir / "work"      # セッションの作業の木
        self.git(self.dir, "init", "-q", "-b", self.default, str(self.up))
        self.put(self.up, SKILL, "v1\n")
        self.put(self.up, "README.md", "v1\n")
        self.commit(self.up, "base")
        self.git(self.dir, "clone", "-q", "--bare", str(self.up), str(self.remote))
        self.git(self.up, "remote", "add", "origin", str(self.remote))
        self.git(self.dir, "clone", "-q", str(self.remote), str(self.work))
        self.git(self.work, "switch", "-q", "-c", "claude/DEV-x")

    def tearDown(self):
        # フックが切り離して動かした取りに行く処理は、試験が終わったあとも、一時のリポジトリに書いていることがある
        # （検査を並べて動かして遅いとき）。書いている最中に消すと「Directory not empty」で落ちるので、消せるまで待つ
        for _ in range(200):
            try:
                shutil.rmtree(self.tmp.name)
                break
            except OSError:
                if not os.path.exists(self.tmp.name):
                    break
                time.sleep(0.05)
        self.tmp.cleanup()  # 待っても消せなかったときは、ここで、消せない理由を出して落ちる

    def git(self, cwd, *args, ok=True):
        r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, env=dict(os.environ, **GIT_ENV))
        if ok and r.returncode != 0:
            raise AssertionError(f"git {' '.join(args)}: {r.stderr}")
        return r.stdout.strip()

    def put(self, root, rel, text):
        p = Path(root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def commit(self, root, msg):
        self.git(root, "add", "-A")
        self.git(root, "commit", "-q", "-m", msg)

    def advance(self, rel=SKILL, text="v2\n"):
        """デフォルトのブランチの側を 1 つ進めて、リモートに置く。"""
        self.put(self.up, rel, text)
        self.commit(self.up, "advance")
        self.git(self.up, "push", "-q", "origin", f"HEAD:{self.default}")

    def hook(self, event="SessionStart", cwd=None, **env):
        e = dict(os.environ, **GIT_ENV, SKILL_SYNC_STATE=str(self.state), SKILL_SYNC_STALE_SETTLE="0", **env)
        if "SKILL_SYNC_STALE_OFF" not in env:
            e.pop("SKILL_SYNC_STALE_OFF", None)
        t = time.time()
        r = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps({"hook_event_name": event, "session_id": "s1", "prompt": "続けて"}),
                           capture_output=True, text=True, cwd=str(cwd or self.work), env=e, timeout=30)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.took = time.time() - t
        return r.stdout

    def wait_fetch(self, want):
        """切り離した取りに行く処理が、自分用の参照を want にするまで待つ。"""
        for _ in range(100):
            if self.git(self.work, "rev-parse", "--verify", "--quiet", "refs/skill-sync/default", ok=False) == want:
                return
            time.sleep(0.05)
        self.fail("取りに行く処理が、自分用の参照を進めなかった")

    def tip(self):
        return self.git(self.up, "rev-parse", "HEAD")


class Known(Case):
    """手元の origin/<デフォルト> が、もう進んでいるとき（git fetch のあと）。"""

    def test_changed_skill_on_default_is_told_in_one_line(self):
        self.advance()
        self.advance(".claude/hooks/run.sh", "#!/bin/sh\n")
        self.advance(".claude/settings.json", "{}\n")
        self.git(self.work, "fetch", "-q", "origin")
        out = self.hook()
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("ファイル 3 個（demo、hooks/run.sh、settings.json）", out)
        self.assertIn("`git merge origin/main`", out)
        self.assertLessEqual(len(out), 400)

    def test_nothing_to_tell_is_silent(self):
        self.assertEqual(self.hook(), "")
        self.advance("README.md", "v2\n")  # スキルとフックの外の変更
        self.git(self.work, "fetch", "-q", "origin")
        self.assertEqual(self.hook(), "")

    def test_same_content_on_the_branch_is_not_stale(self):
        self.advance()
        self.git(self.work, "fetch", "-q", "origin")
        self.put(self.work, SKILL, "v2\n")  # 同じ中身を、作業のブランチでも持っている（配布を両方に当てた）
        self.commit(self.work, "same")
        self.assertEqual(self.hook(), "")

    def test_merged_branch_is_not_stale(self):
        self.advance()
        self.git(self.work, "fetch", "-q", "origin")
        self.assertIn("スキルとフックが古い", self.hook())
        self.git(self.work, "merge", "-q", "origin/main")
        self.assertEqual(self.hook(), "")

    def test_own_newer_skill_is_not_stale(self):
        self.put(self.work, SKILL, "作業のブランチで直した\n")  # デフォルトのブランチの側は変わっていない
        self.commit(self.work, "mine")
        self.assertEqual(self.hook(), "")

    def test_prompt_is_told_once_per_default_tip(self):
        self.advance()
        self.git(self.work, "fetch", "-q", "origin")
        self.assertIn("スキルとフックが古い", self.hook())
        self.assertEqual(self.hook("UserPromptSubmit"), "")  # 同じ文を繰り返さない
        self.assertIn("スキルとフックが古い", self.hook())  # 開き直したセッションには、もう 1 回出す
        self.advance(text="v3\n")
        # デフォルトのブランチが進んだ。間隔を 0 にして取りに行かせ、結果は、そのあとの一言で見る
        self.assertEqual(self.hook("UserPromptSubmit", SKILL_SYNC_STALE_HOURS="0"), "")
        self.wait_fetch(self.tip())
        self.assertIn("スキルとフックが古い", self.hook("UserPromptSubmit"))
        self.assertEqual(self.hook("UserPromptSubmit"), "")

    def test_many_files_stay_within_the_limit(self):
        for i in range(12):
            self.put(self.up, f".claude/skills/skill-with-a-long-name-{i:02d}/SKILL.md", "x\n")
        self.advance()
        self.git(self.work, "fetch", "-q", "origin")
        out = self.hook()
        self.assertIn("ファイル 13 個", out)
        self.assertIn("ほか 10 件", out)
        self.assertLessEqual(len(out), 401)

    def test_switches_and_other_inputs(self):
        self.advance()
        self.git(self.work, "fetch", "-q", "origin")
        self.assertEqual(self.hook(SKILL_SYNC_STALE_OFF="1"), "")
        self.assertEqual(self.hook("Stop"), "")
        self.assertEqual(self.hook(cwd=self.dir), "")  # git のリポジトリではない場所
        for raw in ("{broken", "[]", ""):
            r = subprocess.run([sys.executable, "-I", str(HOOK)], input=raw, capture_output=True, text=True, cwd=str(self.work),
                               env=dict(os.environ, SKILL_SYNC_STATE=str(self.state)), timeout=30)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


class Fetched(Case):
    """手元の origin/<デフォルト> が古いまま。フックが取りに行って知る。"""

    def test_fetch_is_detached_and_keeps_origin_refs(self):
        self.advance()
        before = self.git(self.work, "rev-parse", "origin/main")
        self.assertEqual(self.hook(), "")  # まだ知らない。取りに行く処理は切り離して動く
        self.assertLess(self.took, 5)
        self.wait_fetch(self.tip())
        self.assertEqual(self.git(self.work, "rev-parse", "origin/main"), before)  # origin の参照は、ユーザーの git の物。書き換えない
        self.assertFalse((self.work / ".git" / "FETCH_HEAD").exists())
        out = self.hook("UserPromptSubmit")
        self.assertIn("ファイル 1 個（demo）", out)
        self.assertIn("`git fetch origin main && git merge origin/main`", out)  # 手元の origin/main は古いので、取ってから取り込む

    def test_fetch_is_not_repeated_within_the_interval(self):
        self.hook()
        self.wait_fetch(self.tip())
        self.advance()
        self.hook("UserPromptSubmit")
        self.hook("UserPromptSubmit")
        time.sleep(0.5)
        self.assertNotEqual(self.git(self.work, "rev-parse", "refs/skill-sync/default"), self.tip())  # 間隔の中では取りに行かない

    def test_fetch_can_be_switched_off(self):
        self.advance()
        self.assertEqual(self.hook(SKILL_SYNC_STALE_FETCH="0"), "")
        self.assertEqual(self.hook("UserPromptSubmit", SKILL_SYNC_STALE_FETCH="0", SKILL_SYNC_STALE_HOURS="0"), "")
        time.sleep(0.5)
        self.assertEqual(self.git(self.work, "rev-parse", "--verify", "--quiet", "refs/skill-sync/default", ok=False), "")

    def test_failed_fetch_is_silent(self):
        self.git(self.work, "remote", "set-url", "origin", str(self.dir / "no-such-remote.git"))
        self.assertEqual(self.hook(), "")
        time.sleep(0.5)
        self.assertEqual(self.hook("UserPromptSubmit"), "")


class OtherDefault(Case):
    """origin/HEAD が無く、デフォルトのブランチが main ではないリポジトリ。"""
    default = "develop"

    def test_default_is_found_without_origin_head(self):
        self.git(self.work, "remote", "set-head", "origin", "--delete")
        self.advance()
        self.git(self.work, "fetch", "-q", "origin")
        self.assertIn("`git merge origin/develop`", self.hook())

    def test_no_common_ancestor_uses_the_newer_side(self):
        # 浅い clone で、共通の祖先が手元に無いとき。デフォルトのブランチの側の最後の変更が新しければ知らせる
        self.advance()
        shallow = self.dir / "shallow"
        self.git(self.dir, "clone", "-q", "--depth", "1", "--no-single-branch", f"file://{self.remote}", str(shallow))
        self.git(shallow, "switch", "-q", "--orphan", "claude/DEV-y")
        self.put(shallow, SKILL, "v1\n")
        subprocess.run(["git", "add", "-A"], cwd=str(shallow), check=True, capture_output=True)
        old = dict(os.environ, **GIT_ENV, GIT_AUTHOR_DATE="2020-01-01T00:00:00", GIT_COMMITTER_DATE="2020-01-01T00:00:00")
        subprocess.run(["git", "commit", "-q", "-m", "old"], cwd=str(shallow), check=True, capture_output=True, env=old)
        self.assertIn("ファイル 1 個（demo）", self.hook(cwd=shallow))


if __name__ == "__main__":
    unittest.main()
