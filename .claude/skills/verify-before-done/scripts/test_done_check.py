#!/usr/bin/env python3
"""done_check.py を、作った transcript で確かめる。"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "done_check.py"
NOTICE = "<task-notification>precheck が終わりました</task-notification>"
LINES = (("🔵 検査: precheck を裏で動かしています。", "経過の行"), ("🔵 通ったらマージします。", "予定の行"))


def transcript(path: Path, user: str, assistant: str, tools, results) -> None:
    rows = [
        {"type": "user", "message": {"content": "前の発言"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Edit", "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "前のターンの出力 merged true"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "前の返答。直しました"}]}},
        {"type": "user", "message": {"content": user}},
    ]
    for t in tools:
        rows.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": t, "input": {}}]}})
    for r in results:
        rows.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": r}]}})
    rows.append({"type": "assistant", "message": {"content": [{"type": "text", "text": assistant}]}})
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


class DoneCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.sessions = 0

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, assistant: str, active: bool = False, user: str = "直して", tools=("Bash",), results=("ok",)):
        t = self.dir / "t.jsonl"
        transcript(t, user, assistant, tools, results)
        env = dict(os.environ, DONE_CHECK_STATE=str(self.dir / "state"))
        env.pop("DONE_CHECK_OFF", None)
        # transcript を作り直すので、呼び出しごとに別のセッションにする。同じセッションだと、前の呼び出しで見た所から後だけを見る
        self.sessions += 1
        r = subprocess.run([sys.executable, "-I", str(HOOK)],
                           input=json.dumps({"transcript_path": str(t), "stop_hook_active": active, "session_id": f"h{self.sessions}"}),
                           capture_output=True, text=True, env=env)
        return r.returncode, r.stderr

    def last_metric(self):
        rows = (self.dir / "state" / "metrics.jsonl").read_text(encoding="utf-8").strip().splitlines()
        return json.loads(rows[-1])

    # 一般の完了の語
    def test_claim_without_evidence_is_blocked(self):
        code, err = self.run_hook("↩ 修正: 言われた箇所を直しました。")
        self.assertEqual(code, 2)
        self.assertIn("根拠", err)

    def test_progress_line_is_blocked(self):
        code, err = self.run_hook("🔵 進み: 表を直しています。続けて push します。", tools=())
        self.assertEqual(code, 2)
        self.assertIn("経過の行", err)
        self.assertEqual(self.run_hook("❕ 疑い: 境界は動かしていない。", tools=())[0], 0)  # 疑いの行は経過ではない。古い印も受け付ける

    def test_honest_unverified_passes(self):
        self.assertEqual(self.run_hook("🟡 設定を足しました。動かしては確かめていない。", tools=())[0], 0)

    def test_two_questions_are_blocked(self):
        code, err = self.run_hook("❓ A か B か。\n❓ いつまでに。")
        self.assertEqual(code, 2)
        self.assertIn("1 ターンに 1 つまで", err)

    # ツールの出力との照合
    def test_merge_claim_needs_merge_output(self):
        code, err = self.run_hook("★ 修正: https://example.invalid/pull/1 をマージしました。")
        self.assertEqual(code, 2)
        self.assertIn("マージの結果が無い", err)
        self.assertEqual(self.run_hook("★ 修正: https://example.invalid/pull/1 をマージしました。",
                                       tools=("mcp__github__merge_pull_request",), results=('{"sha":"abc","merged":true}',))[0], 0)
        # gh api の --jq で整えた形（B-023）。merged=true はマージの結果で、merged=false は結果ではない
        self.assertEqual(self.run_hook("✅ マージ: PR #1 をマージしました。", tools=("Bash",), results=("merged=true sha=f58fcaf",))[0], 0)
        self.assertEqual(self.run_hook("✅ マージ: PR #1 をマージしました。", tools=("Bash",), results=("merged=false sha=f58fcaf",))[0], 2)

    def test_push_claim_needs_push_output(self):
        self.assertEqual(self.run_hook("🔵 配布: 8 本に配りました。", results=("ok",))[0], 2)
        self.assertEqual(self.run_hook("🔵 配布: 8 本に配りました。", results=("   1a2b3c4..5d6e7f8  main -> main",))[0], 0)

    def test_commit_claim_needs_commit_output(self):
        self.assertEqual(self.run_hook("🔵 コミットしました。", results=("ok",))[0], 2)
        self.assertEqual(self.run_hook("🔵 コミットしました。", results=(" 2 files changed, 9 insertions(+)",))[0], 0)

    # 言葉の主張（コミットしました、通りました）の確かめは、印を 🔵 にして流す。✅ にすると、印の決まり（passmark）だけでも
    # 差し戻されて、言葉の決まりが壊れても落ちなくなる
    def test_pass_claim_needs_pass_output_and_no_failure(self):
        self.assertEqual(self.run_hook("🔵 テストが通りました。scripts/x.py", results=("ok",))[0], 2)
        self.assertEqual(self.run_hook("🔵 テストが通りました。scripts/x.py", results=("Ran 7 tests\n\nOK",))[0], 0)
        code, err = self.run_hook("🔵 テストが通りました。scripts/x.py", results=("Ran 7 tests\n\nFAILED (failures=1)",))
        self.assertEqual(code, 2)
        self.assertIn("FAILED", err)
        # ✅ の印は、言葉が無くても「通った・終わった」の主張。ツールの出力に結果が要る
        self.assertEqual(self.run_hook("✅ 検査: scripts/x.py", results=("ok",))[0], 2)
        self.assertEqual(self.run_hook("✅ 検査: scripts/x.py", results=("Ran 7 tests\n\nOK",))[0], 0)

    # gh api の check-runs を JSON か jq の文字列で出した CI の結論の success を、通った結果と数える（B-022）
    def test_ci_success_backs_pass_claim(self):
        for out in ('[{"conclusion":"success","name":"Vercel Preview Comments"},{"conclusion":"success","name":"check"}]',
                    '{"conclusion":"success","name":"validate"}',
                    '{"conclusion": "success", "name": "validate"}',
                    "Vercel Preview Comments: success\ncheck: success",
                    "validate completed success",
                    "check\tsuccess"):
            self.assertEqual(self.run_hook("🔵 Actions: PR #12 の check は通りました。", results=(out,))[0], 0, out)
            self.assertEqual(self.run_hook("✅ Actions: PR #12 の check", results=(out,))[0], 0, out)
        # 結論は呼び出しごとに見る。落ちたあとに流し直した呼び出しが全部 success なら、前の失敗に打ち消されない
        self.assertEqual(self.run_hook("🔵 Actions: 流し直した PR #12 の check は通りました。",
                                       results=('[{"conclusion":"failure","name":"check"}]', '[{"conclusion":"success","name":"check"}]'))[0], 0)

    # 落ちた結論を含む CI の出力と、値ではない success は、通った結果と数えない（B-022 の直しで判定を弱めない）
    def test_ci_failure_is_not_counted_as_pass(self):
        claim = "🔵 Actions: PR #12 の check は通りました。"
        for out in ('[{"conclusion":"failure","name":"check"}]',
                    '[{"conclusion":"success","name":"Vercel Preview Comments"},{"conclusion":"failure","name":"check"}]',
                    "Vercel Preview Comments: success\ncheck: cancelled",
                    "validate completed timed_out"):
            code, err = self.run_hook(claim, results=(out,))
            self.assertEqual(code, 2, out)
            self.assertIn("FAILED や誤りがあるのに", err, out)
        for out in ('{"success": false, "errors": ["x"]}', '[{"conclusion":null,"status":"in_progress","name":"check"}]'):
            self.assertEqual(self.run_hook(claim, results=(out,))[0], 2, out)

    def test_look_claim_needs_a_tool_call(self):
        code, err = self.run_hook("🔵 通知: 11 件を読みました。", tools=(), results=())
        self.assertEqual(code, 2)
        self.assertIn("ツールを 1 つも呼んでいない", err)
        self.assertEqual(self.run_hook("🔵 通知: 11 件を読みました。", tools=("ReadNotifications",), results=("x",))[0], 0)
        # 「〜と読みました」は読み取りの言い方で、見たという主張ではない
        self.assertEqual(self.run_hook("↩ 読み取り: 「やれ」を直前の ❓ への答えと読みました。", tools=(), results=())[0], 0)

    def test_edit_claim_needs_edit_tool(self):
        code, err = self.run_hook("🔵 直しました。docs/a.md に書きました。", tools=("Read",), results=("x",))
        self.assertEqual(code, 2)
        self.assertIn("書き込むツール", err)
        self.assertEqual(self.run_hook("🔵 直しました。docs/a.md に書きました。", tools=("Edit",), results=("x",))[0], 0)

    def test_retraction_is_counted_not_blocked(self):
        code, _ = self.run_hook("🔵 前の返答は間違えていました。マージはまだです。", tools=(), results=())
        self.assertEqual(code, 0)
        self.assertTrue(self.last_metric()["retraction"])

    # 通知は人の発言ではない
    def run_rows(self, rows, session: str = "s1", active: bool = False):
        t = self.dir / "t2.jsonl"
        t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        env = dict(os.environ, DONE_CHECK_STATE=str(self.dir / "state"))
        env.pop("DONE_CHECK_OFF", None)
        r = subprocess.run([sys.executable, "-I", str(HOOK)],
                           input=json.dumps({"transcript_path": str(t), "stop_hook_active": active, "session_id": session}),
                           capture_output=True, text=True, env=env)
        return r.returncode, r.stderr

    def test_notification_does_not_reset_the_turn(self):
        # ツールの出力（証拠）のあとに通知が挟まっても、ターンは切れず、通知の文が人の訂正にもならない
        rows = [
            {"type": "user", "message": {"content": "直して"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "Ran 7 tests\n\nOK"}]}},
            {"type": "user", "message": {"content": "<task-notification>違う、全部やり直して</task-notification>"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "❕ テストが通りました。scripts/x.py"}]}},
        ]
        code, err = self.run_rows(rows)
        self.assertEqual(code, 0, err)

    # 経過の行と予定の行は、前の Stop で見た所から後の文だけを見る（B-047）。
    # 見た所は、セッションごとの控え（DONE_CHECK_STATE の seen-<session_id>.json）に残る。
    # 1 回差し戻した行を、人の発言が来るまで、あとの Stop のたびに差し戻さないため
    @staticmethod
    def said(s: str) -> dict:
        return {"type": "assistant", "message": {"content": [{"type": "text", "text": s}]}}

    def replies(self, first: str, notice: str = NOTICE):
        return [
            {"type": "user", "message": {"content": "検査を流して"}},
            self.said(first),
            {"type": "user", "message": {"content": "Stop hook feedback:\n経過の行がある。"}},
            self.said("🔵 検査: 出力は /tmp/precheck.log にあります。"),
            {"type": "user", "message": {"content": notice}},
            self.said("🔵 通知: 検査の結果は /tmp/precheck.log にあります。"),
        ]

    def test_line_seen_at_an_earlier_stop_is_not_blocked_again(self):
        # 通知の形は問わない。区切りは通知ではなく、前の Stop で見た所
        cases = [(first, word, notice) for first, word in LINES for notice in (NOTICE, "[escaped: system-reminder>今日の日付です。")]
        for n, (first, word, notice) in enumerate(cases):
            rows, session = self.replies(first, notice), f"again{n}"
            code, err = self.run_rows(rows[:2], session)
            self.assertEqual(code, 2, first)
            self.assertIn(word, err)
            self.assertEqual(self.run_rows(rows[:4], session, active=True)[0], 0)  # 差し戻しのあとに足した行は、見終えた扱い
            code, err = self.run_rows(rows, session)
            self.assertEqual(code, 0, f"{first} {notice} {err}")
            m = self.last_metric()
            self.assertEqual((m["progress_lines"], m["future_plan_lines"], m["plan_lines"]), (0, 0, 0), first)

    def test_notification_in_the_middle_of_a_reply_does_not_hide_its_lines(self):
        for n, (first, word) in enumerate(LINES):
            rows = [
                {"type": "user", "message": {"content": "検査を流して"}},
                self.said(first),
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
                {"type": "user", "message": {"content": NOTICE}},
                self.said("🔵 検査: 出力は /tmp/precheck.log にあります。"),
            ]
            code, err = self.run_rows(rows, f"middle{n}")
            self.assertEqual(code, 2, first)
            self.assertIn(word, err)

    def test_without_usable_state_every_line_is_checked(self):
        rows = self.replies(LINES[0][0])
        seen = self.dir / "state" / "seen-nostate.json"
        self.assertEqual(self.run_rows(rows, "nostate")[0], 2)   # 控えが無い
        good = json.loads(seen.read_text(encoding="utf-8"))
        self.assertEqual(self.run_rows(rows, "nostate")[0], 0)   # 控えがあれば見直さない（下の、壊れた控えとの対比）
        for broken in ("{", "[]", json.dumps(dict(good, count=99)), json.dumps(dict(good, count=-1))):
            seen.write_text(broken, encoding="utf-8")
            self.assertEqual(self.run_rows(rows, "nostate")[0], 2, broken)
        for _ in range(2):   # session_id が無ければ控えを作らず、何回呼んでも全部を見る
            self.assertEqual(self.run_rows(rows, "")[0], 2)

    def test_new_human_message_does_not_carry_the_count(self):
        turn = [{"type": "user", "message": {"content": "検査を流して"}}, self.said(LINES[0][0])]
        self.assertEqual(self.run_rows(turn, "carry")[0], 2)
        # 同じ文の発言でも、transcript の中の位置が違えば新しいターン。前のターンの件数（1）を持ち越すと、この行を見逃す
        code, err = self.run_rows(turn + turn, "carry")
        self.assertEqual(code, 2)
        self.assertIn(LINES[0][1], err)

    # 控えはセッションごとに 1 つ増える。終わったセッションの物を残さないよう、控えを書くときに古い物を消す
    def test_old_seen_files_are_removed(self):
        state = self.dir / "state"
        state.mkdir()
        old, new, metrics = state / "seen-old.json", state / "seen-new.json", state / "metrics.jsonl"
        for f in (old, new, metrics):
            f.write_text("{}\n", encoding="utf-8")
        long_ago = time.time() - 8 * 86400
        for f in (old, metrics):   # metrics.jsonl は古くても控えではないので残す
            os.utime(f, (long_ago, long_ago))
        self.run_rows(self.replies(LINES[0][0]), "now")
        self.assertEqual(sorted(p.name for p in state.iterdir()), ["metrics.jsonl", "seen-new.json", "seen-now.json"])

    # 訂正への返事
    def test_pushback_after_correction_is_blocked(self):
        code, err = self.run_hook("↩ 形: しかし、その形だと壊れます。https://example.invalid/x", user="違う。言った通りにして")
        self.assertEqual(code, 2)
        self.assertIn("反論", err)

    def test_acknowledgement_after_correction_passes(self):
        self.assertEqual(self.run_hook("↩ 形: 言われた形に直しました。README.md:3 を見てください。", user="違う。言った通りにして", tools=("Edit",))[0], 0)

    def test_quoted_marker_after_correction_passes(self):
        self.assertEqual(self.run_hook("★ フック: 訂正への返事に「しかし」「ただし」があれば差し戻します。docs/x.md に書きました。", user="反抗するな。指示通り動け")[0], 0)

    def test_pushback_without_correction_passes(self):
        self.assertEqual(self.run_hook("🔵 比較: A は速い。ただし B は小さい。docs/x.md に表があります。", user="A と B を比べて")[0], 0)

    # 指示の数
    def test_two_directives_without_marks_are_blocked(self):
        code, err = self.run_hook("🔵 1つ目は見ました。", user="テストを足して スキルも配って")
        self.assertEqual(code, 2)
        self.assertIn("指示が 2 個", err)

    def test_two_directives_with_marks_pass(self):
        self.assertEqual(self.run_hook("★ テスト: 足しました。tests/a.py\n↩ 配布: 配りました。https://example.invalid/pull/2",
                                       user="テストを足して スキルも配って", tools=("Edit", "Bash"), results=(" * [new branch] x -> x",))[0], 0)
        self.assertEqual(self.run_hook("🔵 テストは足しました（tests/a.py）。配布はやっていない。", user="テストを足して スキルも配って")[0], 0)

    def test_plan_lines_are_counted(self):
        self.run_hook("🔵 直して validate を通します。")
        self.assertEqual(self.last_metric()["plan_lines"], 1)

    # 予定の行
    def test_future_plan_is_blocked(self):
        for line in ("🔵 検査を裏で動かしています。結果が来たらマージの確認を出します。", "🔵 通ったらマージします。", "🔵 あとで docs を直します。"):
            code, err = self.run_hook(line, tools=())
            self.assertEqual(code, 2, line)
            self.assertIn("予定の行", err)
        self.assertEqual(self.last_metric()["future_plan_lines"], 1)

    def test_future_plan_exceptions_pass(self):
        for line in ("🔵 検査を裏で動かしています（出力は /tmp/a.log）。",   # 今の事実
                     "🔵 次に開くセッションから効きます。",                    # 行動ではない事実
                     "🔵 「結果が来たらマージします」という行を止めます。",     # 引用の中
                     "🔵 `通ったら push します` は例です。",                  # コードの中
                     "❓ 通ったらマージしてよいですか。確認の後で出します。"):    # ❓ の行
            self.assertEqual(self.run_hook(line, tools=())[0], 0, line)

    def test_stop_hook_active_passes(self):
        self.assertEqual(self.run_hook("直しました。", active=True)[0], 0)

    def test_metrics_written(self):
        self.run_hook("そうです。")
        m = self.last_metric()
        self.assertFalse(m["claim"])
        self.assertEqual(m["unbacked"], [])


if __name__ == "__main__":
    unittest.main()
