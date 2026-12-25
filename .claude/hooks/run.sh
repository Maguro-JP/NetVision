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
#   1 行:   {"t": <UNIX 秒>, "hook": "<スクリプトのファイル名>", "why": "<フックの文の始まり>"}
#   why は、フックが標準エラーに出した文の 1 行目から、引用と括弧の中を除いた、句点かコロンの前まで（数字は N に替え、30 文字まで。30 は私の推測）。
#   何を間違えて差し戻されたかを、次の返答の前に出すため（lessons の recall.py が読む）。数だけでは、同じ間違いをまた繰り返した。
#   会話の文（フックが引用した返答の一部、フックの入力）は書かない。文が無いときと、取れないときは、why を付けない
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
# フックの標準エラーを、一時のファイルに受けてから、そのまま返す（差し戻しの記録に、文の始まりを残すため）。
# 一時のファイルを作れないときは、今までどおり直に返す（why は残さない）
err="$(mktemp 2>/dev/null)" || err=""
# 受けた標準エラーを返して、一時のファイルを消す
back() { [ -z "$err" ] || { cat "$err" >&2; rm -f "$err"; err=""; }; }
# 裏で動かす子の標準入力は /dev/null に替わるので、元の標準入力を 3 番に写して渡す。
# 標準入力が閉じているときは空の入力を渡す（素の exec は、写せないとシェルごと終了コード 2 で終わり、フックでは「止める」になる）。
# 空の入力は /dev/null から読まない。/dev/null が普通のファイルになっている環境では、直前に捨てたエラーの文を読み返し、フックの入力に混ぜる。
# 改行 1 つのヒアドキュメントを開いて、その 1 行を先に読み捨てる（中身が空のヒアドキュメントは、bash が /dev/null を開く）
{ command exec 3<&0; } 2>/dev/null || {
  exec 3<<EOF

EOF
  read -r _ <&3
}
if [ -n "$err" ]; then
  case "$f" in
    *.py) python3 "$f" "$@" <&3 3<&- 2>"$err" & ;;
    *)    "$f" "$@" <&3 3<&- 2>"$err" & ;;
  esac
else
  case "$f" in
    *.py) python3 "$f" "$@" <&3 3<&- & ;;
    *)    "$f" "$@" <&3 3<&- & ;;
  esac
fi
pid=$!
exec 3<&-
trap 'kill "$pid" 2>/dev/null; back; exit 143' TERM INT HUP
wait "$pid"
code=$?
trap - TERM INT HUP
[ "$code" -eq 2 ] || { back; exit "$code"; }
why=""
[ -z "$err" ] || why="$(python3 -c 'import re, sys
line = (sys.stdin.buffer.read(4000).decode("utf-8", "replace").strip().splitlines() or [""])[0]
pair = r"[\u300c\u300e\uff08(\[][^\u300c\u300e\uff08(\[\u300d\u300f\uff09)\]]*[\u300d\u300f\uff09)\]]"
while re.search(pair, line):
    line = re.sub(pair, "", line)
line = re.split(r"[\u300c\u300e\uff08(\[\u3002:\uff1a]", line, maxsplit=1)[0]
line = re.sub(r"\d+", "N", re.sub(r"[^\w \u30fb\u3001\u30fc-]", "", line)).strip()
sys.stdout.buffer.write(line[:30].encode("utf-8"))' < "$err" 2>/dev/null)"
back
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
    if [ -n "$why" ]; then
      printf '{"t": %s, "hook": "%s", "why": "%s"}\n' "$now" "$name" "$why" >> "$log"
    else
      printf '{"t": %s, "hook": "%s"}\n' "$now" "$name" >> "$log"
    fi
  fi
} 2>/dev/null
exit 2
