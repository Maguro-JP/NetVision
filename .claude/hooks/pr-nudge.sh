#!/usr/bin/env bash
# PR を作った直後、または push した直後に「solo-pr-flow の判定に入る」を返す。
# PostToolUse の stdout は Claude に見えないので、additionalContext で返す。
set -uo pipefail
input="$(cat)"
python3 - "$input" <<'PY'
import json, re, sys
try:
    d = json.loads(sys.argv[1])
except Exception:
    sys.exit(0)
tool = d.get("tool_name", "")
cmd = str(d.get("tool_input", {}).get("command", ""))
hit = ("create_pull_request" in tool) or (tool == "Bash" and re.search(r"\bgh pr create\b|\bgit push\b", cmd))
if not hit:
    sys.exit(0)
msg = ("PR を作った、または push した。solo-pr-flow の判定に入る。"
       "マージの前に「出す前の検証」（今の HEAD の precheck の記録と、Actions があれば通った通知）があることを確かめる。通っていれば聞かずに進める。方針で人のレビューが要るときだけ ❓ を出して待つ。"
       "止まるなら条件名を挙げる。PR を作ったら同じターンで subscribe_pr_activity で購読し、Actions の完了の通知が来るまでマージしない（actions-watch）。")
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}, ensure_ascii=False))
PY
