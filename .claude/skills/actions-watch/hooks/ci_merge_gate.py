#!/usr/bin/env python3
"""PreToolUse フック（merge_pull_request）: Actions の完了の通知が無い PR をマージしない。

pr_gate.py が「❓ への返事」を見るのに対し、ここは「その PR の Actions が終わって通ったか」を会話の記録の通知で見る。
終わっていない PR、通知のあとに push した PR、落ちた PR のマージを止める。

Actions の無いリポジトリは通知が来ないので、次のどちらかがあれば通す。
  - 事実: 記録の中で、その PR の head の check-runs を読んだ結果が、0 件か全部 success・skipped（ci_state.checks_clear）。
    head は、マージに付けた sha（-f sha=<sha>）か、記録の中で読んだ PR の head。同じターンで読んだ結果も見える
  - 文: 自分の返答の文に、印のあとに PR の番号と「Actions は無い」を書いた行（ci_state.says_no_actions）。
    文の行は、マージの前に書き終えていなければ記録に無い。ツールの結果（この差し戻しの文を含む）は数えない

gh api の PR の作成とマージは、pr_gate.py が見ない形なので、ここで 2 つを足して見る。
  - 方針（.claude/policy）で人の返事が要るリポジトリのマージは、最後の人の発言がそのマージを認めているか
  - 出す先頭（作成はブランチの先頭、マージは -f sha=）で、precheck が通った記録があるか（ci_state.stamp_for）。
    手元にそのリポジトリの木が無いとき、先頭が分からないときは、判定できないので止めない。
    落ちた記録を知って出すときは、コマンドの末尾に「# precheck 94/95」（記録と同じ数）を書けば通す

環境変数:
  ACTIONS_WATCH_OFF=1   止める
  PR_GATE_STATE=dir     precheck の記録の置き場（既定は ~/.claude/state/pr-gate）
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import ci_state  # noqa: E402


def unchecked(repo: str, sha: str, cwd: str, cmd: str) -> str:
    """その先頭で precheck が通った記録が無ければ、理由。あれば空。
    手元にそのリポジトリの木が無いとき、先頭が分からないときは、判定できないので空（分からないことで止めない）。
    落ちた記録は、コマンドに落ちた数の注記（# precheck 94/95。記録と同じ数）があれば止めない（黙って出すことだけを止める）。"""
    if not sha or not ci_state.tree_for(repo, cwd):
        return ""
    ok, why = ci_state.stamp_for(repo, sha)
    count = ci_state.stamp_count(repo)
    if ok or (why.startswith("落ちた") and ci_state.acknowledged(cmd, count)):
        return ""
    if why.startswith("落ちた") and count:
        why += f"。直すか、結果を知って出すなら、コマンドの末尾に「# precheck {count}」と書き、返答の最後に「❌ precheck: …」の行を書く"
    return why


def create_gate(d: dict, repo: str, cmd: str) -> int:
    """gh api の PR の作成: 出すブランチの先頭で precheck が通った記録が無ければ止める。
    pr_gate.py は MCP と gh pr の形しか見ないので、gh api の作成はここで見ないと、検査なしで出せる（B-015）。"""
    cwd = str(d.get("cwd") or os.getcwd())
    tree = ci_state.tree_for(repo, cwd)
    branch = ci_state.created_head(cmd)
    sha = ci_state.branch_sha(tree, branch) if tree and branch else ""
    if not sha:
        return 0
    why = unchecked(repo, sha, cwd, cmd)
    if why:
        print(f"出すブランチ {branch} の先頭（{sha[:7]}）で precheck が通った記録が無い（{why}）。その先頭で precheck.py を動かしてから PR を作る（verify-before-done）",
              file=sys.stderr)
        return 2
    return 0


TOGETHER = ("push やほかの書き込みと、マージを 1 つのコマンドに並べない（判定のあとに先頭が変わり、通知の無い先頭がマージされる）。"
            "push は別のコマンドで行い、その先頭の通知を待ってから、マージだけのコマンドを出す（actions-watch）")


def main() -> int:
    if os.environ.get("ACTIONS_WATCH_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    tool = str(d.get("tool_name", ""))
    ti = d.get("tool_input") or {}
    cmd = str(ti.get("command", "")) if tool == "Bash" else ""
    api = ci_state.gh_api_pr(cmd) if cmd else None
    prm = ci_state.gh_pr_merges(cmd) if cmd else []
    head_flag = "--match-head-commit <その sha>" if prm else "-f sha=<その sha>"
    if "merge_pull_request" in tool:
        n = ti.get("pullNumber") or ti.get("pull_number")
        repo = f"{ti.get('owner', '')}/{ti.get('repo', '')}"
        sha = str(ti.get("sha") or "")
    elif prm:
        # 手元の端末の形（gh pr merge）。pr_gate.py は、この形には人の返事しか見ないので、Actions の通知と precheck の記録は、gh api のマージと同じにここで見る
        if api or ci_state.writes_before_pr_merge(cmd):
            print(TOGETHER, file=sys.stderr)
            return 2
        if not prm[0]["number"]:
            print("gh pr merge の PR の番号を読めない。gh pr merge <番号> の形で、番号をそのまま書く（今のブランチの PR に任せない。ブランチの名前や変数にしない。actions-watch）",
                  file=sys.stderr)
            return 2
        n, sha = prm[0]["number"], prm[0]["sha"]
        repo = prm[0]["repo"] or ci_state.origin_of(str(d.get("cwd") or os.getcwd()))
    elif api and api[0] == "merge_pull_request":
        # GitHub の MCP が使えないときのマージ（gh api の PUT pulls/<n>/merge）と、マージの予約（pulls/<n>/ccr/auto_merge）も同じに見る
        n, repo = api[3], f"{api[1]}/{api[2]}"
        sha = ci_state.merge_sha(cmd)
        if ci_state.writes_before_merge(cmd):
            print(TOGETHER, file=sys.stderr)
            return 2
    elif api and api[0] == "create_pull_request":
        return create_gate(d, f"{api[1]}/{api[2]}", cmd)
    elif cmd and ci_state.vague_merge(cmd):
        print("gh api のマージの行き先から、リポジトリと PR の番号を読めない。repos/<owner>/<repo>/pulls/<番号>/merge の形で、"
              "owner と repo と番号をそのまま書く（{owner} や変数にしない。actions-watch）", file=sys.stderr)
        return 2
    else:
        return 0
    path = d.get("transcript_path")
    if not n or not path or not os.path.isfile(path):
        return 0
    try:
        st = ci_state.read(path)
    except OSError:
        return 0
    # 方針で人の返事が要るリポジトリは、Actions の判定の前に、人の発言にその PR の番号とマージの語があるかを見る。
    # pr_gate.py は MCP と gh pr の形しか見ないので、gh api のマージはここで止めないと返事なしで通る（B-015）
    cwd = str(d.get("cwd") or os.getcwd())
    try:
        pol = ci_state.policy_for(repo, cwd)
    except (OSError, ValueError) as e:
        print(f"方針が読めないので、今までどおり Actions だけで判定する（{type(e).__name__}）", file=sys.stderr)
        pol = None
    said = ci_state.human_said_merge(st, int(n))
    if pol and ci_state.needs_human(pol[1]) and not said:
        print(f"方針（{pol[0]}）で、人の返事が要る。PR #{n} のマージを ❓ で 1 行聞く", file=sys.stderr)
        return 2
    no_actions = ci_state.says_no_actions(st, int(n))
    last = {} if no_actions else ci_state.latest(st, int(n), repo)
    other = bool(last) and ci_state.other_head(last, sha)
    fresh = bool(last) and last["status"] == "通った" and not last.get("stale") and not other
    if no_actions or fresh or ci_state.checks_clear(st, int(n), repo, sha):
        # Actions が通っていても、その先頭で precheck を動かしていなければ、検査していない物が入る（PR を作ったあとに足したコミット）。
        # 人がその PR のマージを言っているときは、人の一言が検査の記録より上なので止めない
        # マージに先頭を書いていないときは、根拠にした通知の先頭か、記録の中で読んだ PR の先頭で見る（書かないだけで、記録の検査を外れられた）
        head = sha or (str(last.get("sha") or "") if fresh else "") or ci_state.read_head(st, int(n), repo)
        why = "" if said else unchecked(repo, head, cwd, cmd)
        if why:
            print(f"PR #{n} の先頭（{head[:7]}）で precheck が通った記録が無い（{why}）。その先頭で precheck.py を動かしてからマージする（verify-before-done）",
                  file=sys.stderr)
            return 2
        return 0
    why = ("通知がまだ無い" if not last else "通知のあとに push している" if last.get("stale")
           else f"最後の通知は別の先頭（{last['sha'][:7]}）の物で、マージする先頭（{sha[:7]}）の通知がまだ無い" if other else f"最後の通知が「{last['status']}」")
    print(f"PR #{n} の Actions が終わって通った通知が無い（{why}）。subscribe_pr_activity で購読し、完了の通知を待ってからマージする。"
          f"Actions の無いリポジトリなら、gh api repos/{repo}/commits/<head の sha>/check-runs を --jq なしで読み、0 件か全部 success・skipped なら、"
          f"マージに {head_flag} を付ける。"
          f"check が多くて出力が長いときは、gh api 'repos/{repo}/commits/<head の sha>/check-runs?per_page=100' --jq '{ci_state.SHORT_JQ}' だけを、パイプなしで動かして読む（actions-watch）",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
