#!/usr/bin/env python3
"""UserPromptSubmit フック: Actions の通知が届いたターンに、何をするかを 1 行差し込む。

通知を受け取っても読まない・結果を書かない、を無くすため。溜まっている通知があれば先に ReadNotifications を呼ばせ、
完了の通知なら結果を ✅ か ❌ で書かせ、通ったら聞かずにマージ（方針で要るときだけ ❓）、落ちたら ci-triage に進ませる。他の通知（bot のコメント）には何も出さない。

環境変数:
  ACTIONS_WATCH_OFF=1   止める
"""

import json
import os
import re
import sys


def main() -> int:
    if os.environ.get("ACTIONS_WATCH_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    p = str(d.get("prompt", ""))
    msg = ""
    if "queued-remote-notifications" in p:
        msg = "通知が溜まっている。先に ReadNotifications を呼ぶ。Actions の完了（check_suite）があれば通ったら ✅、落ちたら ❌ で結果を 1 行、通ったら聞かずにマージ（方針で人のレビューが要るときだけ PR の番号と結果を添えて ❓）、落ちたら ci-triage（actions-watch）"
    elif re.search(r"kind=\"?(check_suite\.completed|workflow_run\.completed|check_run\.completed)", p):
        failed = bool(re.search(r"\"conclusion\":\s*\"(failure|timed_out|action_required|startup_failure)\"", p))
        # 取り消された実行は、失敗ではない（新しい push で、古い実行が止まった形が多い。ci-triage）。通ったとも知らせない（マージさせない）
        cancelled = not failed and bool(re.search(r"\"conclusion\":\s*\"cancelled\"", p))
        passed = bool(re.search(r"\"conclusion\":\s*\"success\"", p))
        msg = ("Actions が落ちた通知。❌ で結果を 1 行書き、ci-triage で原因を特定して直す。マージも ❓ もしない（actions-watch）" if failed else
               "Actions の完了の通知。✅ Actions: 通った を 1 行書き、聞かずにマージする（方針で人のレビューが要るときだけ、PR の番号と結果を添えて ❓）。他の返事はしない（actions-watch）")
        if cancelled:
            msg = ("取り消された実行と、通った実行の通知。PR の今の先頭の sha の結果で書く（通っていれば ✅ を書いて聞かずにマージ。"
                   "先頭が取り消された側なら、❌ Actions: 取り消された を書いて、新しい実行の通知を待つ）（actions-watch）" if passed else
                   "Actions の実行が取り消された通知（失敗ではない）。❌ Actions: 取り消された を 1 行書き、同じ PR のより新しい実行があるかを見る。"
                   "あればその完了の通知を待ち、無ければ実行し直す（ci-triage）。マージも ❓ もしない（actions-watch）")
        if not failed and not cancelled and re.search(r"kind=\"?check_run\.completed", p) and not re.search(r"kind=\"?(?:check_suite|workflow_run)\.completed", p):
            # check の 1 つが通っただけでは、ほかの check が動いているかもしれない。ci_state.py も同じ通知を「動いている」と読む（読み方をそろえる）
            msg = ("check の 1 つが終わった通知。ほかの check がまだ動いているかもしれないので、全部の完了（check_suite）の通知を待つ。マージしない。"
                   "待てないときは、head の check-runs を --jq なしで 1 回読む（actions-watch）")
    elif re.search(r"kind=\"?(check_suite\.(requested|rerequested)|workflow_run\.(requested|in_progress))", p):
        msg = "Actions が動き始めた通知。待つ。sleep も polling もしない。完了の通知で ✅ か ❌ を出す（actions-watch）"
    if not msg:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
