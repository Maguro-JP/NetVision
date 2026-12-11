#!/usr/bin/env python3
"""observe.py を、一時的に作った 2 つのリポジトリで確かめる。"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from observe import heads, observe, observe_talk, talk_store  # noqa: E402


def g(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout


def make_repo(root: Path, name: str, lessons: str, pending: str, subjects):
    bare = root / f"{name}.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    repo = root / name
    subprocess.run(["git", "clone", "-q", str(bare), str(repo)], check=True, capture_output=True)
    g(repo, "config", "user.email", "t@example.invalid"), g(repo, "config", "user.name", "t")
    (repo / ".claude/skills/lessons").mkdir(parents=True)
    (repo / ".claude/skills/lessons/LESSONS.md").write_text(lessons, encoding="utf-8")
    (repo / "docs/reports").mkdir(parents=True)
    (repo / "docs/reports/pending.md").write_text(pending, encoding="utf-8")
    for s in subjects:
        g(repo, "add", "-A"), g(repo, "commit", "-q", "--allow-empty", "-m", s)
    g(repo, "push", "-q", "origin", "main")
    g(repo, "remote", "set-head", "origin", "main")
    return repo


class Observe(unittest.TestCase):
    def test_counts_and_extra_lessons(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = make_repo(root, "a", "# 失敗の記録\n\n## 2026-10-01 共通の題\n場面: x\n\n## 2026-10-02 この repo だけの題\n場面: y\n",
                             "# 判断待ち\n\n## 2026-10-01 色\n- 決めてほしいこと: 赤か青か\n\n## 2026-10-02 形\n- 決めてほしいこと: 丸か四角か\n- 答え（2026-10-02）: 丸\n",
                             ["DEV 20261025: a (#3)", "SYNC: skills", "FB 身体: 回1 (#4)", "plain"])
            o = observe(repo, "2000-01-01", {"2026-10-01 共通の題"})
            self.assertEqual((o["commits"], o["merges"], o["DEV"], o["SYNC"], o["FB"]), (4, 2, 1, 1, 1))
            self.assertEqual(o["lessons_extra"], ["2026-10-02 この repo だけの題"])
            self.assertEqual(o["pending_open"], 1)
            self.assertEqual(heads("## a\n## b\n"), ["a", "b"])


class Talk(unittest.TestCase):
    def test_collects_messages_to_the_distributor_and_rejects_from_handoffs(self):
        # 配った先の専用のブランチから、配る側宛ての連絡（返事待ちの数）と、引き継ぎにある差し戻しの数を拾う
        import os
        st = talk_store()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = make_repo(root, "a", "# 失敗の記録\n", "# 判断待ち\n", ["plain"])
            self.assertIsNone(observe_talk(repo, "2000-01-01"))  # 専用のブランチが無いリポジトリ
            old = dict(os.environ)
            os.environ["HANDOFF_TALK_STATE"] = str(root / "state")
            try:
                now = int(st.now())
                files = {
                    "talk/2026-12/q.md": st.render({"id": "q1", "from": "aaaaaa", "to": "Ciel", "kind": "質問", "subject": "フックが入っていない", "ts": now}, "x"),
                    "talk/2026-12/n.md": st.render({"id": "n1", "from": "aaaaaa", "to": "skill-upkeep", "kind": "知らせ", "subject": "配布を取り込んだ", "ts": now}, "x"),
                    "talk/2026-12/o.md": st.render({"id": "o1", "from": "aaaaaa", "to": "all", "kind": "質問", "subject": "ほかの宛先", "ts": now}, "x"),
                    "handoff/aaaaaa.md": st.render({"name": "aaaaaa", "state": "引き継ぎ待ち", "ts": now},
                                                   "## 残っている物\n- この 7 日にフックに差し戻された数: 5（do_gate.py 3、guess_gate.py 2）"),
                }
                self.assertTrue(st.publish(repo, files, "m")[1])
                t = observe_talk(repo, "2000-01-01", "Ciel")
            finally:
                os.environ.clear()
                os.environ.update(old)
            self.assertEqual(t["to_ciel"], 2)
            self.assertEqual(t["waiting"], [("q1", "質問", "フックが入っていない")])
            self.assertEqual((t["handoffs"], t["handoffs_waiting"]), (1, 1))
            self.assertEqual((t["rejects"], t["rejects_by"]), (5, {"do_gate.py": 3, "guess_gate.py": 2}))


class Similar(unittest.TestCase):
    def test_reworded_title_is_known_and_new_title_is_not(self):
        import importlib.util
        from pathlib import Path as _P
        spec = importlib.util.spec_from_file_location("observe_mod", _P(__file__).resolve().parent / "observe.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ciel = [mod.norm("2026-10-18 終わりを待つ pgrep -f が自分自身に当たった"), mod.norm("2026-10 long-dev を会話中のセッションに紐づけて起こした")]
        self.assertTrue(mod.known("2026-10-18 処理の終わりを待つ pgrep が自分自身に当たった", ciel))
        self.assertTrue(mod.known("2026-10 long-dev を会話中のセッションに結びつけて起こした", ciel))
        self.assertFalse(mod.known("2026-11-08 squash マージの本文に [skip ci] が入った", ciel))



if __name__ == "__main__":
    unittest.main()
