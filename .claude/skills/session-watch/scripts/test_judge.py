#!/usr/bin/env python3
"""judge.py を、作った一覧と一時的なリポジトリで確かめる。"""

import datetime as dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from judge import judge, load, repo_of, window_days  # noqa: E402

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)  # commits_since は git log --since で実際の今から数えるので、作る clone の日付も今から数える


def sess(id, title, status="SESSION_STATUS_IDLE", bucket="SESSION_STATUS_BUCKET_COMPLETED", days=0, **kw):
    return {"id": id, "title": title, "session_status": status, "status_bucket": bucket,
            "updated_at": (NOW - dt.timedelta(days=days)).isoformat().replace("+00:00", "Z"), **kw}


def trig(id, sid, prompt, enabled=True, last="ROUTINE_RUN_STATUS_SUCCEEDED", cron="0 0 * * *"):
    return {"id": id, "name": prompt, "persistent_session_id": sid, "enabled": enabled, "cron_expression": cron, "derived_state": {"prompt": prompt}, "last_run": {"status": last}}


def make_clone(root: Path, name: str, days_ago: int):
    repo = root / name
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    date = (NOW - dt.timedelta(days=days_ago)).isoformat()
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "a"],
                   check=True, env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date, "PATH": "/usr/bin:/bin"})
    subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/main", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"], check=True)
    return repo


class Judge(unittest.TestCase):
    def test_classes_and_actions(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make_clone(root, "Lazy", days_ago=10)
            make_clone(root, "Busy", days_ago=1)
            make_clone(root, "Weekly", days_ago=6)
            sessions = [
                sess("s_lazy", "Lazy 長期開発", days=1, origin="ios"),  # 人が開いたが、ルーティンの動きは見る
                sess("s_busy", "Busy 長期開発", days=1, origin="claude_code_mcp_seed"),
                sess("s_weekly", "Weekly 長期開発", days=1, parent_session_id="p"),  # 週 1 回のルーティン。6 日前のコミットで回っている
                sess("s_limit", "Limit", bucket="SESSION_STATUS_BUCKET_FAILED", days=1, parent_session_id="p", post_turn_summary={"status_detail": "You've hit your weekly limit"}),
                sess("s_fail", "Fail", bucket="SESSION_STATUS_BUCKET_FAILED", days=1, origin="ios", post_turn_summary={"status_detail": "error"}),
                sess("s_aifail", "AI 落ちた", bucket="SESSION_STATUS_BUCKET_FAILED", days=1, parent_session_id="p", post_turn_summary={"status_detail": "error"}),
                sess("s_oldfail", "Old fail", bucket="SESSION_STATUS_BUCKET_FAILED", days=90, origin="ios"),
                sess("s_block", "Block", bucket="SESSION_STATUS_BUCKET_BLOCKED", days=2, origin="ios", post_turn_summary={"needs_action": "答えて"}),
                sess("s_aiblock", "AI 答え待ち", bucket="SESSION_STATUS_BUCKET_BLOCKED", days=2, parent_session_id="p", post_turn_summary={"needs_action": "どちらにするか答えて"}),
                sess("s_aipr", "AI PR 待ち", bucket="SESSION_STATUS_BUCKET_BLOCKED", days=2, parent_session_id="p", post_turn_summary={"needs_action": "PR #3 をマージしてよいか"}),
                sess("s_run", "AI 動いたまま", status="SESSION_STATUS_RUNNING", bucket="SESSION_STATUS_BUCKET_WORKING", days=5, parent_session_id="p"),
                sess("s_run1", "AI 動いて 1 日", status="SESSION_STATUS_RUNNING", bucket="SESSION_STATUS_BUCKET_WORKING", days=1, parent_session_id="p"),
                sess("s_ai", "AI 子", days=5, parent_session_id="p"),
                sess("s_keep", "AI 残す", days=5, parent_session_id="p", tags=["feedback-session:keep"]),
                sess("s_ainew", "AI 新しい", days=1, parent_session_id="p"),
                sess("s_old", "人の古い", days=40, origin="ios"),
                sess("s_new", "人の新しい", days=2, origin="ios"),
                sess("s_arch", "済み", status="SESSION_STATUS_ARCHIVED", days=50, parent_session_id="p"),
                sess("s_harch", "人の済み", status="SESSION_STATUS_ARCHIVED", days=50, origin="ios"),
            ]
            triggers = [trig("t1", "s_lazy", "Maguro-JP/Lazy の long-dev"), trig("t2", "s_busy", "Maguro-JP/Busy の long-dev"),
                        trig("t3", "s_fail", "Maguro-JP/Fail の long-dev"), trig("t4", "s_limit", "Maguro-JP/Limit"),
                        trig("t5", "s_arch", "Maguro-JP/Gone の週 1 回"), trig("t6", "s_gone", "Maguro-JP/Gone2", enabled=False),
                        trig("t7", "s_harch", "人の済みの週 1 回"), trig("t8", "s_nowhere", "一覧に無い"),
                        trig("t9", "s_weekly", "Maguro-JP/Weekly の long-dev", cron="CRON_TZ=Asia/Tokyo 0 9 * * 0")]
            rows, actions = judge(sessions, triggers, NOW, clones=root, days=3, fetch=False)
            v = {r[0]: r[2] for r in rows}
            act = {r[0]: r[4] for r in rows}
            self.assertEqual(v["Lazy 長期開発"], "サボり")
            self.assertEqual(v["Busy 長期開発"], "回っている")
            self.assertEqual(v["Weekly 長期開発"], "回っている")  # 週 1 回は 8 日の窓で見る
            self.assertEqual(window_days("CRON_TZ=Asia/Tokyo 0 9 * * 0", 3), 8)
            self.assertEqual(window_days("0 0 1 * *", 3), 32)
            self.assertEqual(window_days("0 22 * * *", 3), 3)
            self.assertEqual(window_days("", 3), 3)
            self.assertEqual(v["Limit"], "上限で止まった")
            self.assertEqual(v["Fail"], "落ちた")
            self.assertEqual(v["AI 落ちた"], "落ちた")
            self.assertEqual(v["AI 答え待ち"], "答え待ち")
            self.assertTrue(act["AI 答え待ち"].startswith("催促"))
            self.assertEqual(v["AI PR 待ち"], "答え待ち")
            self.assertTrue(act["AI PR 待ち"].startswith("待機"))
            self.assertEqual(v["AI 動いたまま"], "動いたまま止まっている")
            self.assertTrue(act["AI 動いて 1 日"].startswith("待機"))
            self.assertEqual(v["AI 子"], "無駄")
            self.assertEqual(v["AI 残す"], "待機")
            self.assertEqual(v["AI 新しい"], "待機")
            for human in ("Old fail", "Block", "人の古い", "人の新しい", "済み", "人の済み"):
                self.assertNotIn(human, v)  # 人が開いたセッションは見ない・聞かない・知らせない
            self.assertEqual(actions["human_skipped"], 4)
            self.assertEqual([a["id"] for a in actions["archive"]], ["s_ai"])
            nudged = {a["id"]: a for a in actions["nudge"]}
            self.assertEqual(sorted(nudged), ["s_aiblock", "s_aifail", "s_fail", "s_lazy", "s_run"])
            self.assertEqual(nudged["s_lazy"]["trigger"], "t1")
            self.assertIsNone(nudged["s_aiblock"]["trigger"])
            self.assertTrue(nudged["s_run"]["interrupt"] and not nudged["s_lazy"]["interrupt"])
            self.assertIn("コミット 0", nudged["s_lazy"]["text"])
            self.assertEqual([a["id"] for a in actions["disable"]], ["t5"])  # AI が立てて消したセッションのルーティンだけ無効にする
            self.assertEqual(v["Maguro-JP/Gone の週 1 回"], "宙に浮いたルーティン")
            self.assertTrue(act["人の済みの週 1 回"].startswith("待機"))
            self.assertTrue(act["一覧に無い"].startswith("待機"))
            self.assertNotIn("Maguro-JP/Gone2", v)  # 無効なものは見ない
            for a in actions["archive"] + actions["nudge"] + actions["disable"]:
                self.assertNotIn(a["id"], ("s_old", "s_oldfail", "s_block", "t7", "t8"))

    def test_load_and_repo_of(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text(json.dumps({"ccr": {"data": [{"id": "x"}]}}), encoding="utf-8")
            self.assertEqual(load(str(p)), [{"id": "x"}])
            p.write_text(json.dumps([{"id": "y"}]), encoding="utf-8")
            self.assertEqual(load(str(p)), [{"id": "y"}])
        self.assertEqual(repo_of("Maguro-JP/Repo-A の long-dev。docs/ROADMAP.md を読む"), "Repo-A")
        self.assertIsNone(repo_of("docs/ROADMAP.md だけ"))

    def test_limit_stop_without_a_routine_is_archived_after_the_limit_returns(self):
        # 上限は 1 週間で戻る。起こすルーティンが無いセッションは、戻っても動かない。待機のまま残すと、止まったセッションが溜まる
        lim = {"status_detail": "You've hit your weekly limit"}
        failed = dict(bucket="SESSION_STATUS_BUCKET_FAILED", parent_session_id="p", post_turn_summary=lim)
        sessions = [sess("s_dead", "上限のまま 20 日", days=20, **failed), sess("s_new", "上限で止まったばかり", days=2, **failed),
                    sess("s_bound", "ルーティンが起こす", days=20, **failed), sess("s_keep", "残す印", days=20, tags=["feedback-session:keep"], **failed),
                    sess("s_off", "無効のルーティンだけ", days=20, **failed)]
        triggers = [trig("t1", "s_bound", "Maguro-JP/Demo の long-dev"), trig("t2", "s_off", "Maguro-JP/Demo の long-dev", enabled=False)]
        rows, actions = judge(sessions, triggers, NOW)
        self.assertEqual(sorted(a["id"] for a in actions["archive"]), ["s_dead", "s_off"])
        got = {r[0]: r[2] for r in rows}
        self.assertEqual([got[k] for k in ("上限で止まったばかり", "ルーティンが起こす", "残す印")], ["上限で止まった"] * 3)
        self.assertEqual(actions["nudge"], [])

    def test_read_only_clone_one_level_down_is_found(self):
        # 読むだけで取った clone は <owner>/<repo> に置かれる。直下しか探さないと「clone 無し」のまま毎回待機になる
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "owner").mkdir()
            make_clone(root / "owner", "Deep", 10)
            rows, _ = judge([sess("s1", "深い所の clone")], [trig("t1", "s1", "Maguro-JP/Deep の long-dev")], NOW, clones=root)
            self.assertEqual({r[0]: r[2] for r in rows}["深い所の clone"], "サボり")

    def test_failed_without_a_reason_is_checked_before_nudging(self):
        # 一覧には落ちた理由（post_turn_summary.status_detail）が無いことがある。見ずに催促すると、週の上限で止まったセッションを起こそうとする
        sessions = [sess("s_nolimit", "理由の無い落ちた", bucket="SESSION_STATUS_BUCKET_FAILED", days=1, parent_session_id="p"),
                    sess("s_known", "理由のある落ちた", bucket="SESSION_STATUS_BUCKET_FAILED", days=1, parent_session_id="p", post_turn_summary={"status_detail": "error"})]
        triggers = [trig("t1", "s_nolimit", "Maguro-JP/Demo の long-dev"), trig("t2", "s_known", "Maguro-JP/Demo の long-dev")]
        rows, actions = judge(sessions, triggers, NOW)
        self.assertEqual([a["id"] for a in actions["check"]], ["s_nolimit"])
        self.assertEqual([a["id"] for a in actions["nudge"]], ["s_known"])  # 理由が一覧にあれば、これまでどおり
        # 上限の文は、週の上限のほかに、5 時間の上限の形でも届く。上限と読めないと、上限で止まったセッションを催促する
        for detail, verdict in (("You've hit your weekly limit", "上限で止まった"), ("rejected", "上限で止まった"), ("tool error: exit 1", "落ちた"),
                                ("You've hit your 5-hour limit · resets 4:20pm (UTC)", "上限で止まった"), ("usage limit reached", "上限で止まった"),
                                ("the time limit of the test was 5 hours", "落ちた")):
            rows, actions = judge(sessions, triggers, NOW, details={"s_nolimit": detail})
            self.assertEqual({r[0]: r[2] for r in rows}["理由の無い落ちた"], verdict, detail)
            self.assertEqual(actions["check"], [], detail)
            self.assertEqual("s_nolimit" in [a["id"] for a in actions["nudge"]], verdict == "落ちた", detail)
        # 本物の入り口（--details のファイル）でも同じ
        with tempfile.TemporaryDirectory() as d:
            s, t, out, det = (Path(d) / n for n in ("s.json", "t.json", "a.json", "d.json"))
            s.write_text(json.dumps(sessions[:1]), encoding="utf-8")
            t.write_text(json.dumps(triggers[:1]), encoding="utf-8")
            det.write_text(json.dumps({"s_nolimit": {"post_turn_summary": {"status_detail": "weekly limit"}}}), encoding="utf-8")
            base = [sys.executable, str(HERE / "judge.py"), "--sessions", str(s), "--triggers", str(t), "--json", str(out)]
            self.assertIn("理由を見る 1", subprocess.run(base, capture_output=True, text=True, check=True).stdout)
            r = subprocess.run(base + ["--details", str(det)], capture_output=True, text=True, check=True)
            self.assertIn("上限で止まった", r.stdout)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["nudge"], [])


if __name__ == "__main__":
    unittest.main()
