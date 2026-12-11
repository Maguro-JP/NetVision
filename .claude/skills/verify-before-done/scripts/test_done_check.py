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


def use(cid: str, name: str, **inp) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": cid, "name": name, "input": inp}]}}


def res(cid: str, text: str, error: bool = False, **extra) -> dict:
    return dict({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": cid, "content": text, "is_error": error}]}}, **extra)


def said(text: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def write_rows(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


AGENT = [use("a1", "Agent", prompt="表を直す担当"), res("a1", "表を直しました。テストは 12 passed でした。abc1234 を push しました（main -> main）。")]
OWN = [use("b1", "Bash", command="python3 -m pytest -q"), res("b1", "12 passed in 0.5s")]
HANDED = {"type": "user", "origin": {"kind": "peer", "from": "a1"}, "isMeta": True,
          "message": {"content": "[Subagent hand-back] The report follows:\n  違う形でした。直しません。テストは 12 passed でした。"}}


class AgentReports(unittest.TestCase):
    """担当の報告は、主張であって根拠ではない。親の側（Stop）と、エージェントの終わりの両方で見る。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "state"
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, payload: dict):
        env = dict(os.environ, DONE_CHECK_STATE=str(self.state))
        env.pop("DONE_CHECK_OFF", None)
        r = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=env)
        return r.returncode, r.stderr

    # 親の側
    def stop(self, rows, user: str = "表を直して"):
        self.n += 1
        t = self.dir / f"main{self.n}.jsonl"
        write_rows(t, [{"type": "user", "message": {"content": user}}, *rows])
        return self.hook({"hook_event_name": "Stop", "transcript_path": str(t), "stop_hook_active": False, "session_id": f"p{self.n}"})

    def test_agent_result_alone_does_not_back_a_claim(self):
        for claim in ("🔵 テストが通りました。tests/a.py", "🔵 abc1234 を push しました。", "🔵 結果を確認しました。tests/a.py", "✅ 検査: tests/a.py"):
            with self.subTest(claim=claim):
                code, err = self.stop([*AGENT, said(claim)])
                self.assertEqual(code, 2)
                self.assertIn("担当（Agent）の報告か、報告が届く前の出力にしか無い", err)
                self.assertIn("「担当の報告では」と書いて伝える", err)

    def test_relayed_report_passes(self):
        for claim in ("🔵 担当の報告では、テストが通りました。tests/a.py", "🔵 エージェントの報告によると、abc1234 を push しました。"):
            with self.subTest(claim=claim):
                self.assertEqual(self.stop([*AGENT, said(claim)]), (0, ""))

    def test_own_output_after_the_report_passes(self):
        self.assertEqual(self.stop([*AGENT, *OWN, said("🔵 テストが通りました。tests/a.py")]), (0, ""))

    def test_own_output_before_the_report_does_not_back_a_later_claim(self):
        # 取り込んだあとに、自分で 1 回確かめる。報告が届く前の出力は、届いたあとの完了の語の根拠にしない
        code, err = self.stop([*OWN, *AGENT, said("🔵 テストが通りました。tests/a.py")])
        self.assertEqual(code, 2)
        self.assertIn("報告が届く前の出力にしか無い", err)
        self.assertEqual(self.stop([*OWN, *AGENT, said("🔵 担当の報告では、テストが通りました。tests/a.py")]), (0, ""))

    def test_reply_before_the_report_is_not_sent_back_again(self):
        # 報告が届く前に書いた文は、その前の出力で通っている。届いた報告で、前の返答を差し戻し直さない
        rows = [*OWN, said("🔵 テストが通りました。tests/a.py"), *AGENT, said("🔵 担当の報告を読んでいます。")]
        self.assertEqual(self.stop(rows), (0, ""))

    def test_relay_words_without_a_report_do_not_pass(self):
        # 担当の報告が無いターンで語だけを書いても、根拠にならない
        code, err = self.stop([use("b1", "Bash", command="ls"), res("b1", "a.py"), said("🔵 担当の報告では、テストが通りました。tests/a.py")])
        self.assertEqual(code, 2)
        self.assertIn("通った結果", err)

    def test_claim_the_report_does_not_back_is_still_blocked(self):
        code, err = self.stop([*AGENT, said("🔵 担当の報告では、PR #3 をマージしました。")])
        self.assertEqual(code, 2)
        self.assertIn("マージの結果が無い", err)

    def test_background_launch_is_not_a_report(self):
        launch = [use("a1", "Agent", prompt="x", run_in_background=True),
                  res("a1", "Async agent launched successfully. OK", toolUseResult={"status": "async_launched"})]
        code, err = self.stop([*launch, said("🔵 担当の報告では、テストが通りました。tests/a.py")])
        self.assertEqual(code, 2)
        self.assertIn("通った結果", err)

    def test_handed_back_report_is_a_report_not_a_human_turn(self):
        # 届いた報告を人の発言に数えると、報告の中の語（違う、しません）が、訂正や指示として読まれる
        rerun = [use("b2", "Bash", command="python3 -m pytest -q"), res("b2", "12 passed in 0.5s")]
        self.assertEqual(self.stop([HANDED, *rerun, said("🔵 しかし、テストが通りました。tests/a.py")]), (0, ""))
        code, err = self.stop([*OWN, HANDED, said("🔵 テストが通りました。tests/a.py")])
        self.assertEqual(code, 2)
        self.assertIn("担当（Agent）の報告か、報告が届く前の出力にしか無い", err)
        self.assertNotIn("反論", err)
        self.assertEqual(self.stop([HANDED, said("🔵 担当の報告では、テストが通りました。tests/a.py")]), (0, ""))

    def test_failure_in_report_contradicts_a_pass_claim(self):
        failed = [use("a1", "Agent", prompt="x"), res("a1", "Ran 3 tests\n\nFAILED (failures=1)")]
        code, err = self.stop([*failed, said("🔵 担当の報告では、テストが通りました。tests/a.py")])
        self.assertEqual(code, 2)
        self.assertIn("FAILED", err)

    # エージェントの終わり
    def agent_file(self, rows, agent: str = "abc123"):
        main = self.dir / "sess.jsonl"
        write_rows(main, [{"type": "user", "message": {"content": "親の発言"}}, said("親の返答。テストが通りました。")])
        path = self.dir / "sess" / "subagents" / f"agent-{agent}.jsonl"
        write_rows(path, [dict(r, isSidechain=True) for r in [{"type": "user", "message": {"content": "表を直す担当です。"}}, *rows]])
        return main, path

    def handback(self, rows, report: str, **extra):
        main, _ = self.agent_file(rows)
        return self.hook(dict({"hook_event_name": "PreToolUse", "tool_name": "SubagentHandback", "tool_input": {"message": report},
                               "transcript_path": str(main), "agent_id": "abc123", "agent_type": "general-purpose", "session_id": "s1"}, **extra))

    def subagent_stop(self, rows, report: str, **extra):
        main, path = self.agent_file(rows)
        return self.hook(dict({"hook_event_name": "SubagentStop", "stop_hook_active": False, "agent_transcript_path": str(path),
                               "last_assistant_message": report, "transcript_path": str(main), "agent_id": "abc123",
                               "agent_type": "general-purpose", "session_id": "s1"}, **extra))

    def test_report_without_output_is_sent_back_in_one_line(self):
        look = [use("b1", "Bash", command="ls"), res("b1", "a.py")]
        for send in (self.handback, self.subagent_stop):
            with self.subTest(send=send.__name__):
                code, err = send(look, "tests/a.py を直し、テストが通りました。abc1234 を push しました。")
                self.assertEqual(code, 2)
                self.assertEqual(len(err.strip().splitlines()), 1)
                self.assertIn("通った結果", err)
                self.assertIn("push の結果が無い", err)
                self.assertIn("報告を出し直す", err)

    def test_report_backed_by_the_agents_own_output_passes(self):
        work = [use("e1", "Edit", file_path="tests/a.py"), res("e1", "ok"), *OWN,
                use("b2", "Bash", command="git push"), res("b2", "   1a2b3c4..5d6e7f8  HEAD -> main")]
        report = "tests/a.py を直し、テストが通りました。5d6e7f8 を push しました。"
        self.assertEqual(self.handback(work, report), (0, ""))
        self.assertEqual(self.subagent_stop(work, report), (0, ""))

    def test_honest_report_and_plain_report_pass(self):
        look = [use("b1", "Bash", command="ls"), res("b1", "a.py")]
        self.assertEqual(self.handback(look, "tests/a.py を書きました。動かしては確かめていない。"), (0, ""))
        self.assertEqual(self.handback(look, "原因は列の数え方です（tests/a.py:12）。"), (0, ""))

    def test_conversation_shape_is_not_checked_on_reports(self):
        # 経過・予定・❓ の数・マークの無い行は、会話の形。報告には掛けない
        report = "🔵 進み: 調べています。\n❓ A か。\n❓ B か。\n通ったら続きを直します。"
        self.assertEqual(self.handback([use("b1", "Bash", command="ls"), res("b1", "a.py")], report), (0, ""))

    def test_report_is_sent_back_only_once(self):
        claim = "テストが通りました。tests/a.py"
        look = [use("b1", "Bash", command="ls"), res("b1", "a.py")]
        denied = [*look, use("h1", "SubagentHandback", message=claim), res("h1", "PreToolUse:SubagentHandback hook error: 報告に", error=True)]
        self.assertEqual(self.handback(denied, claim), (0, ""))  # 差し戻したあとの出し直しは通す
        delivered = [*look, use("h1", "SubagentHandback", message="x"), res("h1", '{"success":true,"message":"Report delivered to your caller."}')]
        self.assertEqual(self.handback(delivered, claim)[0], 2)  # 届いたあとの、次の仕事の報告は見る
        self.assertEqual(self.subagent_stop(look, claim, stop_hook_active=True), (0, ""))
        self.assertEqual(self.subagent_stop(delivered, claim), (0, ""))  # 報告は SubagentHandback で見ている

    def test_inputs_that_are_not_an_agent_report_pass(self):
        look = [use("b1", "Bash", command="ls"), res("b1", "a.py")]
        claim = "テストが通りました。tests/a.py"
        self.assertEqual(self.subagent_stop(look, claim, agent_type=""), (0, ""))  # Claude Code の中のエージェント
        self.assertEqual(self.handback(look, claim, tool_name="Bash"), (0, ""))  # ほかのツールの PreToolUse を、親の Stop として見ない
        self.assertEqual(self.handback(look, claim, agent_id="none"), (0, ""))  # エージェントの記録が無い
        self.assertEqual(self.subagent_stop(look, "   "), (0, ""))

    def test_agent_check_leaves_the_parents_state_alone(self):
        self.handback([use("b1", "Bash", command="ls"), res("b1", "a.py")], "テストが通りました。tests/a.py")
        self.assertFalse(self.state.exists())  # 親の数と、前の Stop で見た所の控えに書かない

    def test_real_shape_of_derived_transcript_path(self):
        # エージェントの記録は、親の記録の隣の <名前>/subagents/agent-<agent_id>.jsonl。agent- の付いた ID でも同じ場所を見る
        look = [use("b1", "Bash", command="ls"), res("b1", "a.py")]
        self.assertEqual(self.handback(look, "テストが通りました。tests/a.py", agent_id="agent-abc123")[0], 2)


SOURCE = 'MERGED = json.dumps({"merged": True, "message": "Pull Request successfully merged"})\n# 12 passed\nself.assertEqual(code, 0)  # OK\n'
CLAIMS = ("🔵 PR #3 をマージしました。", "🔵 テストが通りました。tests/a.py")


class ReadIsNotAResult(unittest.TestCase):
    """読んだファイルの中の文は、その操作をした結果ではない（B-083）。

    テストのソースや帳簿には「successfully merged」「12 passed」「OK」の文がある。読んだだけで、マージした・通ったの根拠に数えると、
    根拠の無い完了が通る。根拠に数えるのは、操作をしたツールの結果と、出力のファイル（ログ、裏で動かしたコマンドの出力）を読んだ結果。
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def stop(self, rows):
        self.n += 1
        t = self.dir / f"t{self.n}.jsonl"
        write_rows(t, [{"type": "user", "message": {"content": "表を直して"}}, *rows])
        env = dict(os.environ, DONE_CHECK_STATE=str(self.dir / "state"))
        env.pop("DONE_CHECK_OFF", None)
        r = subprocess.run([sys.executable, "-I", str(HOOK)], capture_output=True, text=True, env=env,
                           input=json.dumps({"hook_event_name": "Stop", "transcript_path": str(t), "stop_hook_active": False, "session_id": f"r{self.n}"}))
        return r.returncode, r.stderr

    def test_file_content_that_was_only_read_is_not_evidence(self):
        reads = {"Read でソースを読む": use("c1", "Read", file_path="/repo/tests/test_gates.py"),
                 "Grep でソースを探す": use("c1", "Grep", pattern="merged", path="tests"),
                 "sed -n でソースを見る": use("c1", "Bash", command="sed -n 1,110p .claude/skills/common-sense/scripts/test_gates.py"),
                 "grep と tail で帳簿を見る": use("c1", "Bash", command="grep -n \"^## B-0\\|merged\" docs/reports/bugs.md | tail -30"),
                 "cd して cat": use("c1", "Bash", command="cd /repo && cat tests/test_gates.py"),
                 "Edit の結果に出るファイルの一部": use("c1", "Edit", file_path="/repo/tests/test_gates.py", old_string="a", new_string="b"),
                 "echo で書いただけの文": use("c1", "Bash", command="echo \"12 passed, successfully merged\"")}
        for name, call in reads.items():
            for claim in CLAIMS:
                with self.subTest(name=name, claim=claim):
                    self.assertEqual(self.stop([call, res("c1", SOURCE), said(claim)])[0], 2)

    def test_results_of_the_operation_are_still_evidence(self):
        ran = {"テストを動かした出力": (use("c1", "Bash", command="python3 -m pytest -q 2>&1 | tail -3"), "12 passed in 0.5s"),
               "裏で動かした出力のファイルを Read で読む": (use("c1", "Read", file_path="/tmp/claude-0/x/tasks/b1.output"), "12 passed in 0.5s\nexit=0"),
               "ログを tail で読む": (use("c1", "Bash", command="D=/tmp/x/scratchpad; tail -3 $D/t_done.log"), "12 passed in 0.5s\nexit=0"),
               "ログを cat で読む": (use("c1", "Bash", command="cat build/test.log"), "Ran 7 tests\n\nOK"),
               "ログを Grep で探す": (use("c1", "Grep", pattern="passed", path="/tmp/x/run_tests.log"), "12 passed in 0.5s"),
               "動かして、結果を echo する": (use("c1", "Bash", command="./scripts/validate.sh > /dev/null; echo exit=$?"), "exit=0"),
               "名前の分からないツール": ({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}}, "12 passed")}
        for name, (call, out) in ran.items():
            with self.subTest(name=name):
                self.assertEqual(self.stop([call, res("c1", out), said(CLAIMS[1])]), (0, ""))
        merged = [use("c1", "Bash", command="gh api -X PUT repos/o/r/pulls/3/merge --jq .merged"), res("c1", '{"merged": true}')]
        self.assertEqual(self.stop([*merged, said(CLAIMS[0])]), (0, ""))

    def test_reading_still_backs_a_look_or_edit_claim(self):
        # 読んだ・直したの根拠は、呼んだツールの名前。出力の中身ではないので、今までどおり通る
        self.assertEqual(self.stop([use("c1", "Read", file_path="/repo/a.py"), res("c1", "x = 1"), said("🔵 a.py を確認しました。")]), (0, ""))
        self.assertEqual(self.stop([use("c1", "Edit", file_path="/repo/a.py"), res("c1", "updated"), said("🔵 a.py を直しました。")]), (0, ""))

    def test_agents_report_is_checked_the_same_way(self):
        main = self.dir / "sess.jsonl"
        write_rows(main, [{"type": "user", "message": {"content": "親の発言"}}])
        rows = [{"type": "user", "message": {"content": "表を直す担当です。"}}, use("c1", "Read", file_path="/repo/tests/test_gates.py"), res("c1", SOURCE)]
        write_rows(self.dir / "sess" / "subagents" / "agent-abc123.jsonl", [dict(r, isSidechain=True) for r in rows])
        env = dict(os.environ, DONE_CHECK_STATE=str(self.dir / "state"))
        payload = {"hook_event_name": "PreToolUse", "tool_name": "SubagentHandback", "tool_input": {"message": "PR #3 をマージしました。"},
                   "transcript_path": str(main), "agent_id": "abc123", "agent_type": "general-purpose", "session_id": "s1"}
        r = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("マージの結果が無い", r.stderr)


if __name__ == "__main__":
    unittest.main()
