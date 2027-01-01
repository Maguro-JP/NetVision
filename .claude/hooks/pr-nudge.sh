#!/usr/bin/env bash
# PR を作った直後、または push した直後に「solo-pr-flow の判定に入る」を返す。
# PostToolUse の stdout は Claude に見えないので、additionalContext で返す。
set -uo pipefail
input="$(cat)"
# 入力は標準入力で渡す。引数で渡すと、約 128KB を超えた入力で python3 が起動できず、126 で終わって検査が黙って外れる（B-029）
read -r -d '' code <<'PY'
import json, re, sys
RAW = sys.stdin.read()
try:
    d = json.loads(RAW)
except Exception:
    sys.exit(0)
tool = d.get("tool_name", "")
cmd = str(d.get("tool_input", {}).get("command", ""))
# ヒアドキュメントと引用符の中は、動くコマンドではなく文章なので外す。文に書いた git push で知らせないため（B-052）
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n[ \t]*\1[ \t]*(?=\n|$)", re.S)
QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
run = QUOTED.sub("", HEREDOC.sub("", cmd))
# gh api で作る形（repos/<owner>/<repo>/pulls に値を送る）も見る。一覧を読むだけの形、本文の更新、マージは見ない
API = r"\bgh api\b(?=(?:\\\n|[^\n;|&])*\s(?:-[fF]|--field|--raw-field|--input)\b)(?:\\\n|[^\n;|&])*/pulls(?=\s|$)"
hit = ("create_pull_request" in tool) or (tool == "Bash" and re.search(r"\bgh pr create\b|\bgit push\b|" + API, run))
if not hit:
    sys.exit(0)
msg = ("PR を作った、または push した。solo-pr-flow の判定に入る。"
       "マージの前に「出す前の検証」（今の HEAD の precheck の記録と、Actions があれば通った通知）があることを確かめる。通っていれば聞かずに進める。方針で人のレビューが要るときだけ ❓ を出して待つ。"
       "止まるなら条件名を挙げる。PR を作ったら同じターンで subscribe_pr_activity で購読し、Actions の完了の通知が来るまでマージしない（actions-watch）。")
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}, ensure_ascii=False))
PY
printf '%s' "$input" | python3 -c "$code"
