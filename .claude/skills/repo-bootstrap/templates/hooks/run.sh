#!/bin/sh
# フックの起動役。作業ディレクトリをプロジェクトの根に戻してから、フックを動かす。
#
# フックは「今の作業ディレクトリ」で動く。会話の途中で cd すると、相対パスで登録したフックが見つからず、
# python3 が終了コード 2 を返す。2 はフックでは「止める」の意味なので、全部のツール呼び出しが止まり、
# cd で戻ることもできなくなる（子のセッションが開始 1 分で止まった）。
# 根は CLAUDE_PROJECT_DIR（セッションを始めた場所）。無ければ今の場所のまま動かす。
# 無いフックは何もせず 0 で終える（スキルを消したあとに残った登録で止まらないように）。
#
# フックが終了コード 2（差し戻し）で終わった回数を、1 行ずつ残す。配った先でフックが実際に差し戻しているかを、
# 各フックの記録を 1 本ずつ読まずに数えるため（数えるのは follow-instructions の scripts/rejects.py）。
#   置き場: ~/.claude/state/gates/rejects.jsonl（環境変数 CLAUDE_GATES_STATE でディレクトリを変えられる）
#   1 行:   {"t": <UNIX 秒>, "hook": "<スクリプトのファイル名>"}   会話の文は書かない
#   30 日より古い行は、書くときに捨てる（日数は私の推測）。書けないときは黙って通す
# 終了コードを受け取るために、exec で替わらずに子として動かす。標準入力・標準出力・標準エラー・終了コードは、そのまま渡して返す。
# 時間切れで起動役が止められたときは、子のフックも止める（残さない）。
#
# 使い方: "${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/run.sh" <根からのパス> [引数...]
cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
f="$1"
[ -n "$f" ] || exit 0
shift
[ -f "$f" ] || exit 0
# 裏で動かす子の標準入力は /dev/null に替わるので、元の標準入力を 3 番に写して渡す。
# 標準入力が閉じているときは /dev/null を渡す（素の exec は、写せないとシェルごと終了コード 2 で終わり、フックでは「止める」になる）
{ command exec 3<&0; } 2>/dev/null || exec 3</dev/null
case "$f" in
  *.py) python3 "$f" "$@" <&3 3<&- & ;;
  *)    "$f" "$@" <&3 3<&- & ;;
esac
pid=$!
exec 3<&-
trap 'kill "$pid" 2>/dev/null; exit 143' TERM INT HUP
wait "$pid"
code=$?
trap - TERM INT HUP
[ "$code" -eq 2 ] || exit "$code"
{
  d="${CLAUDE_GATES_STATE:-$HOME/.claude/state/gates}"
  log="$d/rejects.jsonl"
  name="$(printf '%s' "${f##*/}" | tr -cd 'A-Za-z0-9._-')"
  now="$(date +%s)"
  case "$now" in ''|*[!0-9]*) now="" ;; esac
  if [ -n "$name" ] && [ -n "$now" ] && mkdir -p "$d"; then
    old=$((now - 2592000))
    # 古い行を捨てるのは、先頭の行が古いときだけ（行は時刻の順に並ぶ。毎回は書き直さない）
    first=""
    [ -f "$log" ] && IFS= read -r first < "$log"
    t="${first#*\"t\": }"; t="${t%%[!0-9]*}"
    if [ -n "$t" ] && [ "$t" -lt "$old" ]; then
      awk -v min="$old" '{ t = $0; sub(/^.*"t": */, "", t); sub(/[^0-9].*$/, "", t); if (t + 0 >= min) print }' "$log" > "$log.$$" && mv "$log.$$" "$log"
    fi
    printf '{"t": %s, "hook": "%s"}\n' "$now" "$name" >> "$log"
  fi
} 2>/dev/null
exit 2
