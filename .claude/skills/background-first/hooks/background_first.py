#!/usr/bin/env python3
"""PreToolUse フック: 長いコマンドを前面で動かすのを止め、ターンが長いときに裏へ出すよう知らせる。

ユーザーが優先。ターンが動いている間、ユーザーの一言は次のターンまで届かない。だから長い処理は裏で動かし、ターンを短く終える。
- Bash で長いコマンド（precheck、validate、テスト一式、npm や pip、clone、scan、ビルド、配布）を run_in_background 無しで呼んだら止める（exit 2）。
  裏で動かし、出力はファイルに書く。終わると通知が来るので、待つ間は sleep も polling もしない
- このターンのツール呼び出しが 12 回を超えるごとに、残りを裏（run_in_background、subagent）に出して 🔵 で終えるよう知らせる（additionalContext）。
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
    r"|python3?\s+(?:-[A-Za-z]+\s+)*\S*sync\.py\s[^\n]*--apply"
    r"|(?:bash\s+|sh\s+|\./)?\S*validate\.sh"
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


def calls_this_turn(path: str, tail_bytes: int = 400_000) -> int:
    """transcript の末尾から、最後の人の発言より後のツール呼び出しの数。"""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    n = 0
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        c = e.get("message", {}).get("content", [])
        if e.get("type") == "user":
            if isinstance(c, str) or not any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
                break
        elif e.get("type") == "assistant" and not isinstance(c, str):
            n += sum(1 for x in c if isinstance(x, dict) and x.get("type") == "tool_use")
    return n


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
        n = calls_this_turn(path)
        if n and n % every == 0:
            # 2 回目からは、裏に出すだけでなく分ける。長いターンを 1 本で進めるのが、開発の遅さの元
            how = ("独立した残りは子のセッションに分ける（feedback-session の fanout.py plan）。難易度でモデルを選ぶ。分けたら 🔵 1 行で終える" if n >= every * 2
                   else "残りは裏（run_in_background、Agent の run_in_background、子のセッション）に出し、🔵 1 行で終える")
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
                  f"このターンのツール呼び出しが {n} 回。ユーザーの一言はターンが終わるまで届かない。{how}（background-first）"}},
                  ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
