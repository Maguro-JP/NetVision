#!/usr/bin/env python3
"""PreToolUse フック（merge_pull_request）: Actions の完了の通知が無い PR をマージしない。

pr_gate.py が「❓ への返事」を見るのに対し、ここは「その PR の Actions が終わって通ったか」を会話の記録の通知で見る。
終わっていない PR、通知のあとに push した PR、落ちた PR のマージを止める。

Actions の無いリポジトリは通知が来ないので、次のどちらかがあれば通す。
  - 事実: 記録の中で、その PR の head の check-runs を読んだ結果が、0 件か全部 success・skipped（ci_state.checks_clear）。
    head は、マージに付けた sha（-f sha=<sha>）か、記録の中で読んだ PR の head。同じターンで読んだ結果も見える
  - 文: 自分の返答の文に、印のあとに PR の番号と「Actions は無い」を書いた行（ci_state.says_no_actions）。
    文の行は、マージの前に書き終えていなければ記録に無い。ツールの結果（この差し戻しの文を含む）は数えない

環境変数:
  ACTIONS_WATCH_OFF=1   止める
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import ci_state  # noqa: E402


def main() -> int:
    if os.environ.get("ACTIONS_WATCH_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    tool = str(d.get("tool_name", ""))
    ti = d.get("tool_input") or {}
    if "merge_pull_request" in tool:
        n = ti.get("pullNumber") or ti.get("pull_number")
        repo = f"{ti.get('owner', '')}/{ti.get('repo', '')}"
        sha = str(ti.get("sha") or "")
    elif tool == "Bash" and (api := ci_state.gh_api_pr(str(ti.get("command", "")))) and api[0] == "merge_pull_request":
        # GitHub の MCP が使えないときのマージ（gh api の PUT pulls/<n>/merge）も同じに見る
        n, repo = api[3], f"{api[1]}/{api[2]}"
        sha = ci_state.merge_sha(str(ti.get("command", "")))
    else:
        return 0
    path = d.get("transcript_path")
    if not n or not path or not os.path.isfile(path):
        return 0
    try:
        st = ci_state.read(path)
    except OSError:
        return 0
    if ci_state.says_no_actions(st, int(n)):
        return 0
    last = ci_state.latest(st, int(n), repo)
    if last and last["status"] == "通った" and not last.get("stale"):
        return 0
    if ci_state.checks_clear(st, int(n), repo, sha):
        return 0
    why = "通知がまだ無い" if not last else ("通知のあとに push している" if last.get("stale") else f"最後の通知が「{last['status']}」")
    print(f"PR #{n} の Actions が終わって通った通知が無い（{why}）。subscribe_pr_activity で購読し、完了の通知を待ってからマージする。"
          f"Actions の無いリポジトリなら、gh api repos/{repo}/commits/<head の sha>/check-runs を --jq なしで読み、0 件か全部 success・skipped なら、"
          "マージに -f sha=<その sha> を付ける（actions-watch）", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
