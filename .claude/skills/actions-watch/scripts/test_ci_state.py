#!/usr/bin/env python3
"""ci_state.py と 3 つのフックを、作った会話の記録で確かめる。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ci_state  # noqa: E402

HOOKS = HERE.parent / "hooks"
PR = "Owner/Repo#12"
SHA = "3083043ba9006abe971f2d5b8a1d29218abb5d1d"


def user(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def result(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": text}]}}


def assistant(text="", tools=()):
    c = [{"type": "text", "text": text}] if text else []
    for n, (name, inp) in enumerate(tools):
        c.append({"type": "tool_use", "id": f"toolu_{name[-12:]}_{n}", "name": name, "input": inp})
    return {"type": "assistant", "message": {"role": "assistant", "content": c}}


def tool_result(tool_use_id, text, is_error=False):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "is_error": is_error, "content": text}]}}


def event(kind, conclusion=None, sha=SHA, pr=PR):
    body = {"head_sha": sha, "pr": pr}
    if conclusion:
        body["conclusion"] = conclusion
    return (f'<wake reason="external-event"><event source="github" kind="{kind}" from="system" trust="relay">\n'
            f"<!-- No third-party check suite is still running or failed. -->\n{json.dumps(body)}\n</event></wake>")


def write(lines):
    d = tempfile.mkdtemp()
    p = Path(d) / "t.jsonl"
    p.write_text("\n".join(json.dumps(l, ensure_ascii=False) for l in lines) + "\n", encoding="utf-8")
    return str(p)


def run_hook(name, payload):
    r = subprocess.run([sys.executable, str(HOOKS / name)], input=json.dumps(payload), capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, ACTIONS_WATCH_OFF="0"))
    return r.returncode, r.stdout + r.stderr


class State(unittest.TestCase):
    def test_reads_events_from_user_and_tool_result(self):
        p = write([user("hi"), user(event("check_suite.completed")), result(event("workflow_run.completed", "failure", pr="Owner/Repo#13"))])
        st = ci_state.read(p)
        self.assertEqual([(e["pr"], e["status"]) for e in st["events"]], [(PR, "通った"), ("Owner/Repo#13", "落ちた")])
        self.assertEqual(ci_state.latest(st, 12)["status"], "通った")
        self.assertEqual(ci_state.latest(st, 13)["status"], "落ちた")
        self.assertEqual(ci_state.latest(st, 99), {})

    def test_push_after_event_is_stale(self):
        p = write([user("go"), user(event("check_suite.completed")), assistant("", [("Bash", {"command": "git push origin x"})])])
        self.assertTrue(ci_state.latest(ci_state.read(p), 12)["stale"])

    def test_a_repository_whose_name_only_starts_the_same_is_another_repository(self):
        # B-065: リポジトリの照合が前方一致で、Owner/Repo-web の通知を、Owner/Repo の同じ番号の PR の通知として読んでいた
        p = write([user("go"), user(event("check_suite.completed", pr="Owner/Repo-web#12"))])
        st = ci_state.read(p)
        self.assertEqual(ci_state.latest(st, 12, "Owner/Repo"), {})
        self.assertEqual(ci_state.latest(st, 12, "Owner/Repo-web")["status"], "通った")
        # 大文字と小文字の違いは、同じリポジトリとして読む（GitHub は区別しない）
        self.assertEqual(ci_state.latest(st, 12, "owner/REPO-web")["status"], "通った")
        # リポジトリを言わない呼び出し（番号だけ）は、これまでどおり番号で見る
        self.assertEqual(ci_state.latest(st, 12)["status"], "通った")

    def test_a_call_on_another_repository_is_not_a_push_to_this_pr(self):
        # B-065: 通知のあとの push の判定がリポジトリを見ず、別のリポジトリの同じ番号の PR への呼び出しで、通った通知を古いと読んでいた
        def after_event(inp):
            call = ("mcp__github__update_pull_request_branch", inp)
            tid = assistant("", [call])["message"]["content"][0]["id"]
            return ci_state.read(write([user("go"), user(event("check_suite.completed")), assistant("", [call]), tool_result(tid, "ok")]))

        st = after_event({"owner": "Other", "repo": "Lib", "pullNumber": 12})
        self.assertFalse(ci_state.latest(st, 12, "Owner/Repo")["stale"])
        self.assertFalse(ci_state.latest(st, 12)["stale"])
        # 同じリポジトリへの呼び出しは、大文字と小文字が違っても古い
        self.assertTrue(ci_state.latest(after_event({"owner": "owner", "repo": "repo", "pullNumber": 12}), 12, "Owner/Repo")["stale"])
        # リポジトリの分からない呼び出し（owner と repo の無い物）は、これまでどおり番号で数える
        self.assertTrue(ci_state.latest(after_event({"pullNumber": 12}), 12, "Owner/Repo")["stale"])

    def test_a_branch_push_without_a_pr_number_is_a_push_after_the_event(self):
        # B-071: push_files と create_or_update_file はブランチに push するので PR の番号を持たず、通知のあとの push に数えられていなかった
        def stale_after(name, inp):
            call = (name, inp)
            tid = assistant("", [call])["message"]["content"][0]["id"]
            p = write([user("go"), user(event("check_suite.completed")), assistant("", [call]), tool_result(tid, "ok")])
            return ci_state.latest(ci_state.read(p), 12, "Owner/Repo")["stale"]

        self.assertTrue(stale_after("mcp__github__push_files", {"owner": "Owner", "repo": "Repo", "branch": "fix"}))
        self.assertTrue(stale_after("mcp__github__create_or_update_file", {"owner": "owner", "repo": "repo", "branch": "fix", "path": "a.txt"}))
        # 別のリポジトリのブランチへの push は、この PR への push ではない
        self.assertFalse(stale_after("mcp__github__push_files", {"owner": "Other", "repo": "Lib", "branch": "fix"}))
        # PR の作成は push ではないので、番号が無くても数えない（これまでどおり）
        self.assertFalse(stale_after("mcp__github__create_pull_request", {"owner": "Owner", "repo": "Repo", "head": "other"}))

    def test_event_without_sha_does_not_swallow_the_next_one(self):
        ready = ('<wake reason="external-event"><event source="github" kind="pull_request.ready_for_review" from="system" trust="relay">\n'
                 '<!-- The PR was marked ready for review. -->\n{"actor":"someone","pr":"Owner/Repo#12"}\n</event></wake>')
        # 1 回の読み取りに、完了・ready・完了が続けて入る形（通知を読むツールの結果）
        p = write([user("go"), result(event("check_suite.completed", sha="1" * 40) + "\n" + ready + "\n" + event("check_suite.completed"))])
        st = ci_state.read(p)
        self.assertEqual([(e["kind"], e["sha"][:4], e["status"]) for e in st["events"]],
                         [("check_suite.completed", "1111", "通った"), ("check_suite.completed", SHA[:4], "通った")])
        self.assertEqual(ci_state.latest(st, 12)["status"], "通った")

    def test_in_progress(self):
        p = write([user(event("check_suite.requested"))])
        self.assertEqual(ci_state.read(p)["events"][0]["status"], "動いている")

    def test_cancelled_is_failed(self):
        p = write([user(event("check_suite.completed", "cancelled"))])
        self.assertEqual(ci_state.read(p)["events"][0]["status"], "落ちた")
        self.assertEqual(ci_state.latest(ci_state.read(p), 12)["status"], "落ちた")


class Gate(unittest.TestCase):
    def stop(self, lines):
        return run_hook("ci_gate.py", {"transcript_path": write(lines), "stop_hook_active": False})

    def test_created_without_subscribe(self):
        code, out = self.stop([user("PR を作って"), assistant("★ PR #12 を作りました", [("mcp__github__create_pull_request", {"owner": "Owner", "repo": "Repo"})])])
        self.assertEqual(code, 2)
        self.assertIn("購読", out)
        code, out = self.stop([user("PR を作って"), assistant("★ PR #12", [("mcp__github__create_pull_request", {}), ("mcp__Claude_Code_Remote__subscribe_pr_activity", {})])])
        self.assertEqual(code, 0, out)

    def test_notification_between_create_and_stop_does_not_hide_the_missing_subscribe(self):
        tool = ("mcp__github__create_pull_request", {"owner": "Owner", "repo": "Repo"})
        tid = assistant("", [tool])["message"]["content"][0]["id"]
        # PR を作ったあとに、通知と Stop フックの差し戻しが挟まる。どちらも人の発言ではないので、作成は同じターンの中
        for between in ("<task-notification><task-type>queued-remote-notifications</task-type>", "Stop hook feedback:\n[command hook 9]: 疑いの行が無い"):
            code, out = self.stop([user("PR を作って"), assistant("", [tool]), tool_result(tid, '{"number": 12}'), assistant("★ PR #12"),
                                   user(between), assistant("🟡 疑い: 無し")])
            self.assertEqual(code, 2, between)
            self.assertIn("購読", out)

    def test_blocked_create_is_not_counted(self):
        tool = ("mcp__github__create_pull_request", {"owner": "Owner", "repo": "Repo"})
        tid = assistant("", [tool])["message"]["content"][0]["id"]
        # フックに止められた作成（エラー）。PR は無いので差し戻さない
        code, out = self.stop([user("PR を作って"), assistant("", [tool]), tool_result(tid, "PreToolUse:mcp__github__create_pull_request hook error: blocked", True),
                               assistant("🔵 作成は止められた。")])
        self.assertEqual(code, 0, out)
        # is_error が付かずに文だけが hook error の形でも同じ
        code, out = self.stop([user("PR を作って"), assistant("", [tool]), tool_result(tid, "hook error: pr_gate blocked", False), assistant("🔵 止められた。")])
        self.assertEqual(code, 0, out)
        # 成功した作成で購読が無ければ差し戻す
        code, out = self.stop([user("PR を作って"), assistant("", [tool]), tool_result(tid, '{"number": 12}'), assistant("★ PR #12")])
        self.assertEqual(code, 2)
        self.assertIn("購読", out)
        # 成功した作成でも購読があれば通る
        sub = ("mcp__github__subscribe_pr_activity", {})
        code, out = self.stop([user("PR を作って"), assistant("", [tool, sub]), tool_result(tid, '{"number": 12}'), assistant("★ PR #12")])
        self.assertEqual(code, 0, out)

    def test_acts_skip_failed_calls(self):
        push = ("Bash", {"command": "git push origin x"})
        tid = assistant("", [push])["message"]["content"][0]["id"]
        p = write([user("go"), user(event("check_suite.completed")), assistant("", [push]), tool_result(tid, "rejected", True)])
        st = ci_state.read(p)
        self.assertEqual(st["acts"], [])
        self.assertFalse(ci_state.latest(st, 12)["stale"])

    def test_the_merge_call_being_judged_is_not_a_push_after_the_event(self):
        # マージの前のフックが動くとき、記録には、判定している最中のマージの呼び出し（結果はまだ無い）が入っていることがある。
        # それを「通知のあとの push」に数えると、通った PR のマージが 1 回止まり、同じ呼び出しの 2 回目で通る
        merge = ("mcp__github__merge_pull_request", {"owner": "Owner", "repo": "Repo", "pullNumber": 12})
        p = write([user("マージして"), user(event("check_suite.completed")), assistant("", [merge])])
        st = ci_state.read(p)
        self.assertEqual(len(st["acts"]), 1)  # 出来事としては残る（ほかの判定が使う）
        self.assertFalse(ci_state.latest(st, 12)["stale"])
        # 結果が出たマージ（成功）のあとは、これまでどおり古い
        tid = assistant("", [merge])["message"]["content"][0]["id"]
        p = write([user("マージして"), user(event("check_suite.completed")), assistant("", [merge]), tool_result(tid, '{"merged": true}')])
        self.assertTrue(ci_state.latest(ci_state.read(p), 12)["stale"])
        # 同じ発言の中で、結果の無い push とマージが並ぶときは、push があるので古い
        push = ("mcp__github__push_files", {"owner": "Owner", "repo": "Repo", "pullNumber": 12})
        p = write([user("マージして"), user(event("check_suite.completed")), assistant("", [push, merge])])
        self.assertTrue(ci_state.latest(ci_state.read(p), 12)["stale"])
        # ほかの PR の、結果の無いマージは、この PR の判定に関わらない（これまでどおり）
        other = ("mcp__github__merge_pull_request", {"owner": "Owner", "repo": "Repo", "pullNumber": 13})
        p = write([user("マージして"), user(event("check_suite.completed")), assistant("", [other])])
        self.assertFalse(ci_state.latest(ci_state.read(p), 12)["stale"])

    def test_merge_question_before_actions(self):
        code, out = self.stop([user("進めて"), assistant("❓ Repo: PR #12 をマージしてよいですか。")])
        self.assertEqual(code, 2)
        self.assertIn("終わっていない", out)
        code, out = self.stop([user("進めて"), assistant("❓ Repo: PR にして main にマージしてよいですか。")])
        self.assertEqual(code, 2)
        self.assertIn("番号", out)

    def test_merge_question_after_actions_ok(self):
        code, out = self.stop([user(event("check_suite.completed")), assistant("✅ Actions: PR #12 は通りました。\n❓ Repo: PR #12 をマージしてよいですか。")])
        self.assertEqual(code, 0, out)

    def test_merge_question_naming_the_repository_needs_that_repositorys_event(self):
        # B-065: マージの ❓ にリポジトリを書いていても番号だけで照合し、別のリポジトリの同じ番号の PR の通知で通していた
        done = user(event("check_suite.completed", pr="Owner/Repo-web#12"))
        code, out = self.stop([done, assistant("✅ Actions: Owner/Repo-web#12 は通りました。\n❓ Owner/Repo#12 をマージしてよいですか。")])
        self.assertEqual(code, 2, out)
        self.assertIn("通知がまだ無い", out)
        code, out = self.stop([done, assistant("✅ Actions: Owner/Repo-web#12 は通りました。\n❓ owner/repo-web#12 をマージしてよいですか。")])
        self.assertEqual(code, 0, out)

    def test_merge_question_after_push_is_blocked(self):
        code, out = self.stop([user(event("check_suite.completed")), user("直して"), assistant("直しました", [("Bash", {"command": "git push origin fix"})]),
                               assistant("✅ Actions: 通った\n❓ Repo: PR #12 をマージしてよいですか。")])
        self.assertEqual(code, 2)
        self.assertIn("push", out)

    def test_mentioning_merge_later_is_not_a_merge_question(self):
        code, out = self.stop([user("進めて"), assistant("❓ Repo: ブランチを PR にしてよいですか。作ったら購読し、Actions の結果が来てからマージの ❓ を出します。")])
        self.assertEqual(code, 0, out)

    def test_no_actions_escape(self):
        code, out = self.stop([user("進めて"), assistant("❓ Repo: PR #12 をマージしてよいですか（Actions は無い）。")])
        self.assertEqual(code, 0, out)

    def test_result_not_written(self):
        code, out = self.stop([user(event("check_suite.completed")), assistant("🔵 通知を読みました。")])
        self.assertEqual(code, 2)
        self.assertIn("結果", out)
        code, out = self.stop([user(event("workflow_run.completed", "failure")), assistant("❌ Actions: PR #12 は落ちました。ci-triage で見ます。")])
        self.assertEqual(code, 0, out)

    def test_stop_hook_active_passes(self):
        code, _ = run_hook("ci_gate.py", {"transcript_path": write([user("x"), assistant("❓ PR #12 をマージ")]), "stop_hook_active": True})
        self.assertEqual(code, 0)


class MergeGate(unittest.TestCase):
    def pre(self, lines, n=12):
        return run_hook("ci_merge_gate.py", {"tool_name": "mcp__github__merge_pull_request", "tool_input": {"owner": "Owner", "repo": "Repo", "pullNumber": n},
                                             "transcript_path": write(lines)})

    def test_blocks_without_event_and_passes_with(self):
        code, out = self.pre([user("マージして")])
        self.assertEqual(code, 2)
        self.assertIn("通知がまだ無い", out)
        code, out = self.pre([user(event("check_suite.completed")), user("お願い")])
        self.assertEqual(code, 0, out)
        code, out = self.pre([user(event("check_suite.completed", "failure")), user("お願い")])
        self.assertEqual(code, 2)
        code, out = self.pre([assistant("❓ Repo: PR #12 をマージしてよいですか（Actions は無い）"), user("お願い")])
        self.assertEqual(code, 0, out)

    def test_passes_when_the_transcript_already_holds_the_call_being_judged(self):
        merge = ("mcp__github__merge_pull_request", {"owner": "Owner", "repo": "Repo", "pullNumber": 12})
        code, out = self.pre([user(event("check_suite.completed")), user("お願い"), assistant("", [merge])])
        self.assertEqual(code, 0, out)
        push = ("Bash", {"command": "git push origin x"})
        code, out = self.pre([user(event("check_suite.completed")), user("お願い"), assistant("", [push]), assistant("", [merge])])
        self.assertEqual(code, 2)  # 通知のあとの push は、これまでどおり止める
        self.assertIn("通知のあとに push している", out)

    def test_event_of_another_repository_does_not_pass_the_merge(self):
        # B-065: 名前の頭が同じ別のリポジトリ（Owner/Repo-web）の通った通知で、Owner/Repo の PR のマージを通していた
        code, out = self.pre([user(event("check_suite.completed", pr="Owner/Repo-web#12")), user("お願い")])
        self.assertEqual(code, 2, out)
        self.assertIn("通知がまだ無い", out)
        # 大文字と小文字が違うだけの通知は、同じリポジトリの通知として通す
        code, out = self.pre([user(event("check_suite.completed", pr="owner/repo#12")), user("お願い")])
        self.assertEqual(code, 0, out)
        # 別のリポジトリの同じ番号の PR をマージしたあとでも、この PR の通った通知は古くならない
        other = ("mcp__github__merge_pull_request", {"owner": "Other", "repo": "Lib", "pullNumber": 12})
        tid = assistant("", [other])["message"]["content"][0]["id"]
        code, out = self.pre([user(event("check_suite.completed")), user("お願い"), assistant("", [other]), tool_result(tid, '{"merged": true}')])
        self.assertEqual(code, 0, out)

    def test_push_files_after_the_event_blocks_the_merge(self):
        # B-071: 通った通知のあとに push_files で中身を変えても、マージの前のフックが通していた
        push = ("mcp__github__push_files", {"owner": "Owner", "repo": "Repo", "branch": "fix"})
        tid = assistant("", [push])["message"]["content"][0]["id"]
        code, out = self.pre([user(event("check_suite.completed")), user("お願い"), assistant("", [push]), tool_result(tid, "ok")])
        self.assertEqual(code, 2, out)
        self.assertIn("通知のあとに push している", out)


def bash(tid, cmd):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": cmd}}]}}


MERGE = "gh api -X PUT repos/Owner/Repo/pulls/12/merge -f merge_method=squash"
RUNS = "gh api repos/Owner/Repo/commits/{sha}/check-runs"
NONE = '{"total_count":0,"check_runs":[]}'


def runs(*pairs):
    return json.dumps({"total_count": len(pairs), "check_runs": [{"name": f"c{i}", "status": s, "conclusion": c} for i, (s, c) in enumerate(pairs)]})


class NoActions(unittest.TestCase):
    def pre(self, lines, cmd=f"{MERGE} -f sha={SHA}"):
        # 判定している最中のマージの呼び出し（結果の無い tool_use）も、記録の最後に入れておく
        return run_hook("ci_merge_gate.py", {"tool_name": "Bash", "tool_input": {"command": cmd}, "transcript_path": write(lines + [bash("toolu_m", cmd)])})

    def test_check_runs_read_in_the_same_turn_pass_without_a_written_line(self):
        # B-017: 「Actions は無い」の文の行が記録に無くても、同じターンで読んだ head の check-runs が 0 件なら通す
        code, out = self.pre([user("マージして"), bash("toolu_r", RUNS.format(sha=SHA)), tool_result("toolu_r", NONE)])
        self.assertEqual(code, 0, out)

    def test_the_gates_own_message_is_not_a_no_actions_line(self):
        # 差し戻しの文は「PR の番号」と「Actions は無い」を含んでいたので、それを書いた行と読むと、止めたマージが 2 回目に必ず通る
        msg = "PR #12 の Actions が終わって通った通知が無い（通知がまだ無い）。Actions の無いリポジトリなら、PR の番号と「Actions は無い」を 🔵 の行に書く（actions-watch）"
        blocked = tool_result("toolu_m1", f"PreToolUse:Bash hook error: [command hook 4]: {msg}", True)
        blocked["toolUseResult"] = f"Error: PreToolUse:Bash hook error: [command hook 4]: {msg}"
        code, out = self.pre([user("マージして"), bash("toolu_m1", MERGE), blocked], MERGE)
        self.assertEqual(code, 2, out)

    def test_check_runs_count_only_for_the_head_with_nothing_running_or_failed(self):
        ok = [user("マージして"), bash("toolu_r", RUNS.format(sha=SHA)), tool_result("toolu_r", runs(("completed", "success"), ("completed", "skipped")))]
        self.assertEqual(self.pre(ok)[0], 0)
        jq = [user("マージして"), bash("toolu_r", RUNS.format(sha=SHA) + " --jq '.total_count'"), tool_result("toolu_r", "0\n")]
        self.assertEqual(self.pre(jq)[0], 0)
        # Bash の結果の終わりにツールが足す 1 行は外して読む。ほかの出力が前に混ざった結果は読まない
        reset = [user("マージして"), bash("toolu_r", RUNS.format(sha=SHA)), tool_result("toolu_r", NONE + "\nShell cwd was reset to /home/user/x")]
        self.assertEqual(self.pre(reset)[0], 0)
        mixed = [user("マージして"), bash("toolu_r", "echo 0; " + RUNS.format(sha=SHA) + " --jq .total_count"), tool_result("toolu_r", "0\n3\n")]
        self.assertEqual(self.pre(mixed)[0], 2)
        for bad in (runs(("in_progress", None)), runs(("completed", "success"), ("completed", "failure")), "gh: Not Found (HTTP 404)"):
            self.assertEqual(self.pre([user("マージして"), bash("toolu_r", RUNS.format(sha=SHA)), tool_result("toolu_r", bad)])[0], 2, bad)
        # 別の commit、別のリポジトリ、head の分からないマージは根拠にしない
        self.assertEqual(self.pre([user("マージして"), bash("toolu_r", RUNS.format(sha="1" * 40)), tool_result("toolu_r", NONE)])[0], 2)
        other = [user("マージして"), bash("toolu_r", f"gh api repos/Owner/Other/commits/{SHA}/check-runs"), tool_result("toolu_r", NONE)]
        self.assertEqual(self.pre(other)[0], 2)
        self.assertEqual(self.pre([user("マージして"), bash("toolu_r", RUNS.format(sha=SHA)), tool_result("toolu_r", NONE)], MERGE)[0], 2)
        # マージに sha が無くても、記録の中で読んだ PR の head と同じなら通す。読んだあとに push していれば通さない
        head = [user("マージして"), bash("toolu_h", "gh api repos/Owner/Repo/pulls/12 --jq .head.sha"), tool_result("toolu_h", SHA + "\n"),
                bash("toolu_r", RUNS.format(sha=SHA[:7])), tool_result("toolu_r", NONE)]
        self.assertEqual(self.pre(head, MERGE)[0], 0)
        pushed = head[:3] + [bash("toolu_p", "git push origin HEAD"), tool_result("toolu_p", "ok")] + head[3:]
        self.assertEqual(self.pre(pushed, MERGE)[0], 2)
        # 読んだあとに落ちた通知が来ていれば、読んだ結果は古い
        late = [user("マージして"), bash("toolu_r", RUNS.format(sha=SHA)), tool_result("toolu_r", NONE), user(event("check_suite.completed", "failure"))]
        self.assertEqual(self.pre(late)[0], 2)

    def test_a_merge_on_another_repository_does_not_age_the_head_read_here(self):
        # B-065: PR の head を読んだあとの push の判定がリポジトリを見ず、別のリポジトリの同じ番号の PR のマージで、読んだ head を古いと読んでいた
        head = [user("マージして"), bash("toolu_h", "gh api repos/Owner/Repo/pulls/12 --jq .head.sha"), tool_result("toolu_h", SHA + "\n")]
        read_runs = [bash("toolu_r", RUNS.format(sha=SHA)), tool_result("toolu_r", NONE)]
        other = [bash("toolu_o", "gh api -X PUT repos/Other/Lib/pulls/12/merge"), tool_result("toolu_o", '{"merged":true}')]
        self.assertEqual(self.pre(head + other + read_runs, MERGE)[0], 0)
        # 同じリポジトリの同じ PR への、結果の出たマージのあとは、これまでどおり古い
        same = [bash("toolu_o", MERGE), tool_result("toolu_o", '{"merged":true}')]
        self.assertEqual(self.pre(head + same + read_runs, MERGE)[0], 2)


class Prompt(unittest.TestCase):
    def test_cancelled_is_announced_as_failed(self):
        code, out = run_hook("ci_prompt.py", {"prompt": 'kind="check_suite.completed" "conclusion": "cancelled"'})
        self.assertIn("落ちた", out)
        self.assertNotIn("通った", out)

    def ask(self, prompt):
        code, out = run_hook("ci_prompt.py", {"prompt": prompt})
        return out

    def test_messages(self):
        self.assertIn("ReadNotifications", self.ask("<task-notification><task-type>queued-remote-notifications</task-type>"))
        self.assertIn("通った", self.ask(event("check_suite.completed")))
        self.assertIn("ci-triage", self.ask(event("workflow_run.completed", "failure")))
        self.assertIn("待つ", self.ask(event("check_suite.requested")))
        self.assertEqual(self.ask("普通の一言"), "")


if __name__ == "__main__":
    unittest.main()
