#!/usr/bin/env python3
"""PreToolUse フック: 長いコマンドを前面で動かすのを止め、ターンが長いときに裏へ出すよう知らせる。

ユーザーが優先。ターンが動いている間、ユーザーの一言は次のターンまで届かない。だから長い処理は裏で動かし、ターンを短く終える。
- Bash で長いコマンド（precheck、validate、テスト一式、npm や pip、clone、scan、ビルド、配布）を run_in_background 無しで呼んだら止める（exit 2）。
  裏で動かし、出力はファイルに書く。終わると通知が来るので、待つ間は sleep も polling もしない
- このターンのツール呼び出しが 12 回を超えるごとに、残りを裏（run_in_background、subagent）に出して 🔵 で終えるよう知らせる（additionalContext）。
  自律のサイクル（印 .claude/quiet がある、通知やルーティンの文で始まったターン）では知らせない。待っている人がいないのに終えさせると、サイクルが止まる。
  24 回からは、独立した残りを子のセッションに分ける（fanout.py plan）よう知らせる

環境変数:
  BACKGROUND_FIRST_OFF=1   止める
  BACKGROUND_FIRST_EVERY=N 知らせる間隔（既定 12）
"""

import json
import os
import re
import sys

# コマンドの先頭（;、&&、||、| の区切りのあと。cd と環境変数の指定は飛ばす）に当てる
LONG = re.compile(
    r"^(?:"
    r"python3?\s+(?:-[A-Za-z]+\s+)*\S*(?:precheck|vuln-watch/scripts/(?:scan|bump)|distribute|syncrepo\d*)\.py"  # secret-leak-check の scan.py は速い
    r"|python3?\s+(?:-[A-Za-z]+\s+)*(?:\S*/)?sync\.py\s[^\n]*--apply"  # 名前が sync.py の物だけ。rules_sync.py は 1 秒で終わる
    r"|(?:bash\s+|sh\s+|\./)?\S*validate\.sh"
    r"|(?:python3?\s+(?:-[A-Za-z]+\s+)*)?\S*run-tests\.py\b(?![^\n]*\s--list\b)"  # スキルのテストを全部回す。一覧を出すだけ（--list）は速い
    r"|python3?\s+-m\s+(?:pytest|unittest\s+discover)|pytest\b"
    r"|npm\s+(?:test|ci|install|i\b|run\s+(?:build|test|e2e))|pnpm\s+(?:test|install|i\b|build)|yarn\s+(?:test|install|build)"
    r"|npx\s+(?:playwright|vitest|jest|tsc)|vitest\b|jest\b|tsc\b"
    r"|pip3?\s+install|uv\s+(?:pip\s+install|sync)|poetry\s+install|apt(?:-get)?\s+install"
    r"|git\s+clone|git\s+fetch\s+--all"
    r"|cargo\s+(?:build|test)|go\s+(?:test|build)|docker\s+(?:build|compose)|make\b"
    r")"
)
PREFIX = re.compile(r"^(?:cd\s+\S+\s*(?:&&|;)\s*|[A-Za-z_][A-Za-z0-9_]*=\S*\s+|time\s+|nohup\s+)+")
SPLIT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")

# heredoc（<<'EOF' から EOF の行まで）。1 は <<'EOF' から行の終わりまで、2 は EOF を囲む引用符、3 は EOF の語
HEREDOC = re.compile(r"((?<!<)<<-?[ \t]*(['\"]?)\\?(\w+)\2[^\n]*)\n.*?^[ \t]*\3[ \t]*$", re.DOTALL | re.MULTILINE)
# 区切る前に見る字の並び: エスケープ、コメント、"…"（改行をまたぐ）、'…'
TOKEN = re.compile(r"\\.|(?:(?<=[\s;&|(])|^)#[^\n]*|\"(?:[^\"\\]|\\.)*\"|'[^']*'", re.DOTALL | re.MULTILINE)
QUOTED_LINE = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
SH = r"(?:\S*/)?(?:ba|z|da|k)?sh"  # bash、sh、zsh、/bin/bash
FEEDS_SHELL = re.compile(r"(?:^|[\s;&|(])(?:" + SH + r"|ssh)(?=$|[\s;&|)<>])")  # bash <<EOF、cat <<EOF | sh、ssh host <<EOF
RUNS_QUOTED = re.compile(r"(?:^|[\s;&|(])(?:" + SH + r"(?:\s+-\S+)*(?:\s+-[A-Za-z]*c[A-Za-z]*\s+|\s*<<<\s*)|eval\s+|ssh(?:\s+\S+)+\s+)$")


def command_part(cmd: str) -> str:
    """区切る前のコマンド。heredoc の中身は外し、引用の中の区切り（改行、セミコロン、&&、|）は空白にする。
    コミットメッセージや PR の本文の行頭の語（pytest など）を、前面の長いコマンドとみなさないため（B-020）。
    シェルが動かす中身（bash や ssh に渡す heredoc、bash -c・eval・ssh・bash <<< の引用）は、コマンドとして区切って見る。
    $( ) や ` を含む "…" と、<<EOF（引用符なし）で $( ) や ` を含む heredoc は、中でコマンドが動くので今までどおり区切る（判定を弱めない）。"""

    def body(m):
        line = m.string[m.string.rfind("\n", 0, m.start()) + 1:m.start()] + m.group(1)
        if FEEDS_SHELL.search(QUOTED_LINE.sub("", line)) or (not m.group(2) and re.search(r"\$\(|`", m.group(0))):
            return m.group(0)
        return m.group(1)

    def token(m):
        t = m.group(0)
        if t[0] == "#":
            return ""
        if t[0] in "'\"" and RUNS_QUOTED.search(m.string[max(0, m.start() - 200):m.start()]):
            return "\n" + command_part(t[1:-1]) + "\n"
        if t[0] == '"' and re.search(r"\$\(|`", t):
            return t
        return re.sub(r"[;&|\n]", " ", t)

    return TOKEN.sub(token, HEREDOC.sub(body, cmd))


def long_segments(cmd: str):
    out = []
    for seg in SPLIT.split(command_part(cmd or "")):
        s = PREFIX.sub("", seg.strip())
        s = re.sub(r"^(?:do|then|else)\s+", "", s)  # for … ; do <コマンド>; done の中も見る
        if LONG.search(s):
            out.append(s[:60])
    return out


def _walk(path: str, size: int, tail_bytes: int) -> tuple:
    """末尾の tail_bytes を後ろから読み、(始まりの行まで届いたか, ツール呼び出しの数, 始まりの文, ターンの起点)。"""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, size - tail_bytes))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return True, 0, "", ""
    n, origin = 0, ""
    for line in reversed(lines):
        if '"user"' not in line and '"assistant"' not in line:
            continue  # 添付や状態の行。読まない（長いターンでは、ここが大半を占める）
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or not isinstance(e.get("message"), dict):
            continue
        c = e["message"].get("content", [])
        if e.get("type") == "user":
            if isinstance(c, str) or not any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
                kind = e.get("turnOrigin") or (e["origin"].get("kind") if isinstance(e.get("origin"), dict) else "")
                origin = origin or str(kind or "").replace("-", "_")
                if e.get("isCompactSummary") or e.get("isMeta"):
                    continue
                text = c if isinstance(c, str) else "\n".join(str(x.get("text", "")) for x in c if isinstance(x, dict) and x.get("type") == "text")
                return True, n, text, origin
        elif e.get("type") == "assistant" and not isinstance(c, str):
            n += sum(1 for x in c if isinstance(x, dict) and x.get("type") == "tool_use")
    return False, n, "", origin


def turn_of(path: str, tail_bytes: int = 400_000, cap: int = 8_000_000) -> tuple:
    """transcript の末尾から、(最後の発言より後のツール呼び出しの数, このターンを始めた発言の文, ターンの起点)。
    起点は、行の turnOrigin か origin.kind（human、task_notification、auto_continuation。Claude Code 2.1.358 の記録で確かめた）。無い版では空。
    要約の行（isCompactSummary）と、途中に差し込まれた行（isMeta）は、ターンの始まりではないので飛ばす。
    要約の行を始まりと読むと、通知で始まったターンが要約で続いたあと、人が待っているターンに見える。要約の行にも、そのターンの起点が入っている。
    長いターンでは、始まりの行が末尾の tail_bytes に入らない（実物では、始まりが 3.7MB 前、最後の要約が 0.9MB 前だった）。
    届かなければ、読む範囲を 4 倍ずつ cap まで広げる。それでも届かないときは、数は読めた範囲の分で、起点は途中の要約の行の物。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0, "", ""
    while True:
        found, n, text, origin = _walk(path, size, tail_bytes)
        if found or tail_bytes >= size or tail_bytes >= cap:
            return n, text, origin
        tail_bytes *= 4


def calls_this_turn(path: str, tail_bytes: int = 400_000) -> int:
    """transcript の末尾から、最後の人の発言より後のツール呼び出しの数。"""
    return turn_of(path, tail_bytes)[0]


# 待っている人がいないターン: 通知・予約・差し戻しで始まったターンと、long-dev・auto-dev を起動する一言（ルーティンの文を含む）で始まったターン
NO_ONE_WAITS = re.compile(r"^\s*(?:Stop hook feedback|<task-notification>|<wake\b|<event\b|<system-reminder>|\[SYSTEM NOTIFICATION)"
                          r"|の long-dev。|\A\s*\S{1,80} の long-dev（[^（）\n]{1,300}）。"
                          r"|(?:^|\s)/(?:auto-dev|long-dev)\b|(?:auto-dev|long-dev)\s*(?:[LE]=|PR=|を(?:回|使|起動|続|再開))")


def autonomous(start_text: str, cwd: str, origin: str = "") -> bool:
    """自律のサイクルの中か。印（.claude/quiet）があるか、このターンを始めたのが人の一言ではない（起点が通知か、始まりの文が通知や起動の形）。
    待っている人がいないのに、回数でターンを終えさせると、long-dev と auto-dev のサイクルが 12 回ごとに止まる。
    起点が auto_continuation（途中で切れたターンの続き）のときは、元の一言を待っている人がいるかもしれないので、文の形だけで見る。"""
    return (os.path.isfile(os.path.join(cwd or ".", ".claude", "quiet")) or origin == "task_notification"
            or bool(NO_ONE_WAITS.search(start_text or "")))


def main() -> int:
    if os.environ.get("BACKGROUND_FIRST_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    tool, ti = d.get("tool_name", ""), d.get("tool_input") or {}
    if tool == "Bash" and not ti.get("run_in_background"):
        found = long_segments(str(ti.get("command", "")))
        if found:
            print(f"長いコマンド「{found[0]}」を前面で動かしている。run_in_background: true で裏に出し、出力は `> <scratchpad>/<名前>.log 2>&1; echo exit=$?` でファイルに書く。"
                  "終わると通知が来るので、待たずに 🔵 1 行でターンを終える。ユーザーの一言が先（background-first）", file=sys.stderr)
            return 2
    try:
        every = max(1, int(os.environ.get("BACKGROUND_FIRST_EVERY", "12")))
    except ValueError:
        every = 12
    path = d.get("transcript_path")
    if path and os.path.isfile(path):
        n, start, origin = turn_of(path)
        if n and n % every == 0 and not autonomous(start, str(d.get("cwd") or os.getcwd()), origin):
            # 2 回目からは、裏に出すだけでなく分ける。長いターンを 1 本で進めるのが、開発の遅さの元
            how = ("独立した残りは子のセッションに分ける（feedback-session の fanout.py plan）。難易度でモデルを選ぶ。分けたら 🔵 1 行で終える" if n >= every * 2
                   else "残りは裏（run_in_background、Agent の run_in_background、子のセッション）に出し、🔵 1 行で終える")
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
                  f"このターンのツール呼び出しが {n} 回。ユーザーの一言はターンが終わるまで届かない。{how}（background-first）"}},
                  ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
