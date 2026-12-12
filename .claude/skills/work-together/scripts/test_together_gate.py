#!/usr/bin/env python3
"""together_gate.py（同時に作業する人や AI の物を、巻き込まない・捨てない・上書きしない・消さないためのフック）のテスト。

確かめること（設計: 止めるのは、ほかの人や AI の物が実際にあるときだけ。自分の変更だけなら通す。ユーザーがはっきり指示した操作は通す）:
  - 自分が変えていない変更があるとき、git add -A / git add . / git commit -a と、そのファイルを名指しした add を止める。
    自分のファイルだけの add は通す。Write で書いたファイル、Bash の時間の窓に変わったファイル、自分の物と宣言したファイルは自分の物。
    別のアクターから見ると、こちらが書いたファイルは、相手の物
  - 自分が変えていない変更を消す操作（reset --hard、checkout --、restore、clean -f、stash）を止め、自分の変更だけなら通す。
    直前の人の発言がその操作を指示していれば通す
  - リモートのコミットを消す force push と、リモートを取っていない force push を止め、消える物が無い force push と、ふつうの push は通す
  - この AI が作っていない、main に入っていないブランチの削除と作り直しを止め、自分が作ったブランチと、main に入っているブランチは通す
  - cd と git -C で別の clone を触る操作は、その clone の変更で見る
  - 同じ作業の木のほかのアクターが書いたファイルを書く前に、1 回だけ知らせる（止めない）
  - 壊れた入力と、止める指定（WORK_TOGETHER_OFF）では、何も止めない
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOOK = HERE.parent / "hooks" / "together_gate.py"


def g(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr}")
    return r.stdout.strip()


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.env = dict(os.environ, WORK_TOGETHER_STATE=str(self.root / "state"), HOME=str(self.root / "home"),
                        HANDOFF_TALK_STATE=str(self.root / "ht"), HANDOFF_TALK_VISIBILITY="private", CLAUDE_GATES_STATE=str(self.root / "gates"))
        for k in ("WORK_TOGETHER_OFF", "CLAUDE_CODE_SESSION_ID", "HANDOFF_TALK_FROM"):
            self.env.pop(k, None)
        os.environ["WORK_TOGETHER_STATE"] = self.env["WORK_TOGETHER_STATE"]  # この試験が wtlib を直に呼ぶときの置き場
        self.hub = self.root / "hub.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.hub)], check=True)
        self.a = self.clone("a")
        (self.a / "base.txt").write_text("base\n", encoding="utf-8")
        (self.a / "other.txt").write_text("other\n", encoding="utf-8")
        (self.a / "mine.txt").write_text("mine\n", encoding="utf-8")
        g(self.a, "add", "."), g(self.a, "commit", "-q", "-m", "init"), g(self.a, "push", "-q", "origin", "HEAD:main")

    def tearDown(self):
        os.environ.pop("WORK_TOGETHER_STATE", None)
        self.tmp.cleanup()

    def clone(self, name):
        repo = self.root / name
        subprocess.run(["git", "clone", "-q", str(self.hub), str(repo)], check=True, capture_output=True)
        g(repo, "config", "user.email", "t@example.invalid"), g(repo, "config", "user.name", "t")
        return repo

    def hook(self, event, raw=None):
        r = subprocess.run([sys.executable, str(HOOK)], input=raw if raw is not None else json.dumps(event, ensure_ascii=False),
                           capture_output=True, text=True, env=self.env, cwd=str(self.a), timeout=60)
        said = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else ""
        return r.returncode, r.stderr.strip(), said

    def bash(self, command, actor="A", cwd=None, transcript="", run=True):
        """本物と同じ順で、PreToolUse、コマンド、PostToolUse を流す。(止めたか, 止めた理由)。止められたコマンドは動かさない。"""
        ev = {"session_id": actor, "cwd": str(cwd or self.a), "tool_name": "Bash", "tool_input": {"command": command}, "transcript_path": transcript}
        code, err, _ = self.hook(dict(ev, hook_event_name="PreToolUse"))
        if code == 0 and run:
            subprocess.run(command, shell=True, cwd=str(cwd or self.a), capture_output=True, text=True, env=self.env)
        if code == 0:
            self.hook(dict(ev, hook_event_name="PostToolUse"))
        return code, err

    def write(self, path, text, actor="A"):
        ev = {"session_id": actor, "cwd": str(self.a), "tool_name": "Write", "tool_input": {"file_path": str(path)}}
        _, _, said = self.hook(dict(ev, hook_event_name="PreToolUse"))
        Path(path).write_text(text, encoding="utf-8")
        self.hook(dict(ev, hook_event_name="PostToolUse"))
        return said

    def theirs(self, path, text="x\n"):
        """ほかの人や AI が、フックを通らずに変えたファイル（時間の窓の外の時刻にする）。"""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
        old = time.time() - 3600
        os.utime(path, (old, old))

    def said(self, text):
        t = self.root / "t.jsonl"
        t.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": text}}, ensure_ascii=False) + "\n"
                     + json.dumps({"type": "user", "message": {"role": "user", "content": "Stop hook feedback:\nforce で上書きして捨てて消して"}}, ensure_ascii=False) + "\n",
                     encoding="utf-8")
        return str(t)

    def test_sweeping_add_and_commit_do_not_take_what_is_not_mine(self):
        self.theirs(self.a / "other.txt", "changed by someone\n")
        self.write(self.a / "mine.txt", "changed by me\n")
        for cmd in ("git add -A", "git add .", "git add --all", "git commit -am x", "git add other.txt", "git commit other.txt -m x"):
            with self.subTest(cmd=cmd):
                code, err = self.bash(cmd)
                self.assertEqual(code, 2)
                self.assertIn("other.txt", err)
                self.assertIn("巻き込まない", err)
        self.assertEqual(self.bash("git add -A", transcript=self.said("変更は全部コミットして"), run=False)[0], 0)  # ユーザーが指示した
        self.assertEqual(self.bash("git add -A", transcript=self.said("全部のリポジトリに配って"), run=False)[0], 2)  # 別の話の「全部」では通さない
        self.assertEqual(self.bash("git add mine.txt")[0], 0)  # 自分のファイルの名指しは通す
        self.assertEqual(self.bash("echo made > made.txt")[0], 0)
        self.assertEqual(self.bash("git add made.txt && git commit -q -m mine")[0], 0)  # Bash の時間の窓に変わったファイルは自分の物
        self.assertEqual(self.bash("git add -A", actor="B")[0], 2)  # 別のアクターから見ると、other.txt は相手の物
        self.write(self.a / "b.txt", "by b\n", actor="B")
        code, err = self.bash("git add -A")
        self.assertEqual(code, 2)
        self.assertIn("b.txt", err)  # B が書いたファイルは、A から見ると相手の物
        self.assertEqual(self.bash(f"{sys.executable} {HERE / 'together.py'} mine other.txt b.txt")[0], 0)  # 中身を読んで、自分の物と宣言した
        self.assertEqual(self.bash("git add -A")[0], 0)
        self.assertEqual(self.bash("git add -A", actor="B")[0], 2)  # A の宣言は、B には効かない

    def test_files_my_command_renamed_or_placed_with_an_old_timestamp_are_mine(self):
        """名前の変更と、更新時刻を古いまま置く操作（cp -p、展開）は、更新時刻が自分のコマンドの時間の外になる。自分のコマンドがした物は、自分の物として通す。"""
        old = time.time() - 7200
        os.utime(self.a / "base.txt", (old, old))
        self.assertEqual(self.bash("git mv base.txt moved.txt")[0], 0)
        place = "import os, time; open('placed.txt', 'w').write('x'); os.utime('placed.txt', (time.time() - 7200,) * 2)"
        self.assertEqual(self.bash(f'{sys.executable} -c "{place}"')[0], 0)
        self.assertEqual(self.bash("git add -A", run=False), (0, ""))
        self.assertEqual(self.bash("git commit -q -am x", run=False), (0, ""))
        self.theirs(self.a / "other.txt", "changed by someone\n")  # コマンドの時間の外で、同じ形（古い更新時刻）に変わった物は、相手の物のまま
        code, err = self.bash("git add -A")
        self.assertEqual(code, 2)
        self.assertIn("other.txt", err)
        self.assertNotIn("moved.txt", err)
        self.assertNotIn("placed.txt", err)

    def test_a_stopped_command_is_not_time_i_was_working(self):
        """フックが止めたコマンドは、動いていない。止めたあとに、ほかの人が変えたファイルを、自分のコマンドの時間の物にしない。"""
        self.theirs(self.a / "other.txt", "changed by someone\n")
        self.assertEqual(self.bash("git add -A")[0], 2)
        (self.a / "late.txt").write_text("by someone, after the stop\n", encoding="utf-8")
        code, err = self.bash("git add -A")
        self.assertEqual(code, 2)
        self.assertIn("late.txt", err)

    def test_discarding_stops_only_when_someone_elses_change_would_go(self):
        self.theirs(self.a / "other.txt", "changed by someone\n")
        self.theirs(self.a / "junk" / "new.txt")
        self.write(self.a / "mine.txt", "changed by me\n")
        for cmd in ("git reset --hard", "git checkout -- .", "git checkout -- other.txt", "git checkout -f main", "git restore other.txt", "git restore .",
                    "git stash", "git stash push -u", "git clean -fd", "git switch --discard-changes main"):
            with self.subTest(cmd=cmd):
                code, err = self.bash(cmd)
                self.assertEqual(code, 2)
                self.assertIn("捨てない", err)
        for cmd in ("git clean -nd", "git restore mine.txt", "git stash list", "git reset other.txt", "git status"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.bash(cmd, run=False)[0], 0)
        self.assertEqual(self.bash("git reset --hard", transcript=self.said("この変更は全部捨てて、reset して"), run=False)[0], 0)  # ユーザーが指示した
        self.assertEqual(self.bash("git reset --hard", transcript=self.said("続けて"), run=False)[0], 2)  # フックの文は、人の発言に数えない
        g(self.a, "checkout", "--", "other.txt")
        (self.a / "junk" / "new.txt").unlink()
        self.assertEqual(self.bash("git reset --hard")[0], 0)  # 自分の変更だけなら通す

    def test_force_push_stops_when_remote_commits_would_be_lost(self):
        b = self.clone("b")
        g(b, "checkout", "-q", "-b", "work"), (b / "b.txt").write_text("b\n", encoding="utf-8")
        g(b, "add", "b.txt"), g(b, "commit", "-q", "-m", "by b"), g(b, "push", "-q", "origin", "work")
        g(self.a, "checkout", "-q", "-b", "work"), (self.a / "a.txt").write_text("a\n", encoding="utf-8")
        g(self.a, "add", "a.txt"), g(self.a, "commit", "-q", "-m", "by a")
        code, err = self.bash("git push --force origin work", run=False)
        self.assertEqual(code, 2)
        self.assertIn("取っていない", err)  # リモートを取っていないので、消える物があるかが分からない
        g(self.a, "fetch", "-q", "origin")
        for cmd in ("git push --force origin work", "git push -f origin work", "git push --force-with-lease origin work", "git push origin +work", "git push -f"):
            with self.subTest(cmd=cmd):
                code, err = self.bash(cmd, run=False)
                self.assertEqual(code, 2)
                self.assertIn("1 件を消す", err)
        self.assertEqual(self.bash("git push origin work", run=False)[0], 0)  # ふつうの push は、git が自分で断る
        self.assertEqual(self.bash("git push --force origin work", transcript=self.said("force push して"), run=False)[0], 0)
        g(self.a, "merge", "-q", "--no-edit", "origin/work")
        self.assertEqual(self.bash("git push --force origin work")[0], 0)  # 消える物が無ければ通す

    def test_branches_of_others_are_not_deleted_or_recreated(self):
        g(self.a, "branch", "theirs"), g(self.a, "checkout", "-q", "theirs")
        (self.a / "t.txt").write_text("t\n", encoding="utf-8")
        g(self.a, "add", "t.txt"), g(self.a, "commit", "-q", "-m", "theirs"), g(self.a, "checkout", "-q", "main"), g(self.a, "branch", "merged")
        for cmd in ("git branch -D theirs", "git checkout -B theirs main", "git switch -C theirs main"):
            with self.subTest(cmd=cmd):
                code, err = self.bash(cmd, run=False)
                self.assertEqual(code, 2)
                self.assertIn("theirs", err)
        self.assertEqual(self.bash("git branch -D merged")[0], 0)  # main に入っているブランチは、消しても何も失わない
        self.assertEqual(self.bash("git switch -q -c mine && git commit -q --allow-empty -m m && git switch -q main")[0], 0)
        self.assertEqual(self.bash("git branch -D mine")[0], 0)  # 自分が作ったブランチ

    def test_another_clone_is_judged_by_its_own_changes(self):
        b = self.clone("b")
        self.theirs(b / "other.txt", "changed in b\n")
        self.assertEqual(self.bash(f"cd {b} && git add -A", run=False)[0], 2)
        self.assertEqual(self.bash(f"git -C {b} add -A", run=False)[0], 2)
        self.assertEqual(self.bash("git add -A", run=False)[0], 0)  # 今の clone には、相手の変更が無い
        self.assertEqual(self.bash(f"cd {b} && echo mine > made.txt && git add made.txt")[0], 0)

    def test_writing_a_file_another_actor_just_wrote_is_told_once(self):
        self.write(self.a / "shared.txt", "by a\n", actor="A")
        said = self.write(self.a / "shared.txt", "by b\n", actor="B")
        self.assertIn("ほかの AI", said)
        self.assertEqual(self.write(self.a / "shared.txt", "by b again\n", actor="B"), "")  # 同じファイルは 1 回だけ
        self.assertEqual(self.write(self.a / "solo.txt", "x\n", actor="B"), "")

    def test_broken_input_and_off_switch_stop_nothing(self):
        self.assertEqual(self.hook(None, raw="{broken")[0], 0)
        self.assertEqual(self.hook({"hook_event_name": "Stop"})[0], 0)
        self.theirs(self.a / "other.txt", "changed\n")
        self.assertEqual(self.bash('git add -A "unclosed', run=False)[0], 0)  # 読めない形のコマンドでは止めない
        self.env["WORK_TOGETHER_OFF"] = "1"
        self.assertEqual(self.bash("git add -A", run=False)[0], 0)


if __name__ == "__main__":
    unittest.main()
