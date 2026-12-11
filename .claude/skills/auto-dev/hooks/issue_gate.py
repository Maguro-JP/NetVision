#!/usr/bin/env python3
"""Stop フック: long-dev と auto-dev のサイクルの中で、open の Issue を読まないまま作業を進めて終えるのを差し戻す。

サイクルの調査に「open の issue と PR」と書いてあっても、読んだ記録が無ければ、読まなかったサイクルを誰も見分けられない。
報告されたバグは、返事も帳簿の節も無いまま何週間も残った。文で書いた手順は長いサイクルの中で抜けるので、最後に機械で見る。

見るのは、次が全部そろったとき。サイクルのターンの見分け（1〜3）は agent_gate.py と同じで、記録の読み手（scan）も共に使う。
  1. リポジトリの根にマーカー .claude/quiet がある（auto-dev と long-dev がサイクルの始めに置き、全体を止めるときに外す）
  2. このターンを始めたのが、人の一言ではない物（エージェントの終わりの通知、予約の起動、ルーティンの通知）か、
     long-dev・auto-dev を起動する一言。人がほかの話をしたターンと、そのあとの通知で起きたターン（ユーザーが指示した作業の続き）は見ない
  3. 親のセッションから分けた子ではない
  4. このターンに作業をした（リポジトリの中の編集、git の commit・push の、成功した呼び出し）。読むだけのターンは止めない
差し戻すのは、そのリポジトリの Issue を読んだ記録（scripts/issues.py の mark が書く）が 24 時間より古いか、無いとき。
通すのは、次のどれか。
  - 読もうとして読めなかった。このターンに issues.py が終了コード 3 で終わっているか、読めなかった記録が 6 時間以内にある
    （gh の無い環境で、作業のたびに同じ失敗を流し直させない。6 時間は私の推測）
  - 返答に「❌ Issue: 読めない（理由）」の行がある（マークは 🔵 と 🟡 でもよい）
  - 返答に「❌ auto-dev 停止: …」がある（全体を止めた）
  - origin の URL から owner/repo を取れない（GitHub の Issue を読めない場所）
フックの中ではネットワークを使わない。読むのは、読んだ記録のファイルと会話の記録だけ。
agent_gate.py が同じターンを差し戻すとき（エージェントが 0 本、担当の無いバグ）も黙らない。直し方が別なので、1 回の差し戻しで両方を直せる方が早い。

会話の記録の形は、Claude Code 2.1.337 の記録で確かめた（2026-12-05）。
  - 0 以外で終わった Bash の結果は、is_error が真で、文が「Exit code N」で始まる
  - コマンドの中で終了コードを受けた形（; echo exit=$?）では is_error が付かないので、issues.py が出す行（issues.FAILED_LINE）でも見分ける

環境変数:
  ISSUE_GATE_OFF=1      止める
  ISSUE_GATE_HOURS=N    読んだ記録を、この時間より古いと読んでいないと見る（デフォルトは 24）
  AUTO_DEV_STATE=dir    読んだ記録の置き場（issues.py と同じ。デフォルトは ~/.claude/state/auto-dev）
"""

import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
GIT_WRITE = re.compile(r"\bgit\b[^\n;|&]*?\s(?:commit|push)\b")
# PreToolUse のフックに止められた呼び出しの結果。is_error が付かない形でも文に出る。起きていない作業は数えない
BLOCKED = re.compile(r"hook error|PreToolUse[^\n]{0,60}(?:blocked|denied|returned)|blocking hook|<tool_use_error>", re.I)
ESCAPE = re.compile(r"(?m)^\s*[❌🔵🟡❕❗]\s*Issue[:：]\s*読めない\s*[（(]\s*[^）)\s]")
# 読む側のコマンドだけを見る。file（Issue を作る）と fixes（閉じる行を出す）が 3 で終わっても、Issue を読もうとしたことにはならない
RAN = re.compile(r"issues\.py\b(?![^\n;|&]*\s(?:file|fixes)\b)")
EXIT_3 = re.compile(r"\s*Exit code 3\b")
FAILED_HOURS = 6


def done(st: dict, call: dict) -> bool:
    r = st["results"].get(call["id"])
    return bool(r) and not r["error"] and not BLOCKED.search(r["text"][:2000])


def inside(root: Path, path: str) -> bool:
    """リポジトリの中のファイルか。外（scratchpad、/tmp）への書き込みは、作業に数えない。"""
    if not path:
        return False
    p = Path(path)
    full = os.path.realpath(p if p.is_absolute() else root / p)
    base = os.path.realpath(root)
    return full == base or full.startswith(base + os.sep)


def worked(st: dict, root: Path) -> bool:
    """このターンに作業をしたか。リポジトリの中の編集と、git の commit・push の、成功した呼び出しで見る。"""
    for c in st["calls"]:
        if not done(st, c):
            continue
        if c["name"] in EDIT_TOOLS:
            if inside(root, c["input"]["file_path"]):
                return True
        elif c["name"] == "Bash" and GIT_WRITE.search(c["input"]["command"]):
            return True
    return False


def unreadable_this_turn(st: dict, failed_line: str) -> bool:
    """このターンに issues.py を流して、読めなかった（終了コード 3）で終わっているか。"""
    for c in st["calls"]:
        if c["name"] != "Bash" or not RAN.search(c["input"]["command"]):
            continue
        r = st["results"].get(c["id"])
        if r and (failed_line in r["text"] or (r["error"] and EXIT_3.match(r["text"]))):
            return True
    return False


def limit_hours() -> float:
    try:
        return max(0.0, float(os.environ.get("ISSUE_GATE_HOURS", "24")))
    except ValueError:
        return 24.0


def main() -> int:
    if os.environ.get("ISSUE_GATE_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(d, dict):
        return 0
    path = d.get("transcript_path")
    root = Path.cwd()  # 起動役（run.sh）がリポジトリの根に移してから動かす
    # stop_hook_active は、JSON として読んだ値で見る。入力の文字列の一致で見ると、空白の入った形で外れ、止めた直後にもう一度止める
    if d.get("stop_hook_active") or not path or not os.path.isfile(path) or not (root / ".claude" / "quiet").is_file():
        return 0
    try:
        import agent_gate
        import issues
    except ImportError:
        return 0  # agent_gate.py か issues.py が無いリポジトリでは、見分けも直し方も無い
    repo = issues.guess_repo(root)
    if not repo:
        return 0
    state = issues.load_state(repo)
    read_part = state.get("read") if isinstance(state.get("read"), dict) else {}
    failed_part = state.get("failed") if isinstance(state.get("failed"), dict) else {}
    since_read = issues.hours_since(read_part.get("at"))
    if since_read is not None and since_read <= limit_hours():
        return 0
    since_failed = issues.hours_since(failed_part.get("at"))
    if since_failed is not None and since_failed <= FAILED_HOURS:
        return 0
    try:
        st = agent_gate.scan(path)
    except OSError:
        return 0
    start = st["start"]
    if not start or agent_gate.CHILD.search(st["first_human"]) or agent_gate.CHILD.search(start["text"][:2000]):
        return 0
    if st["directed"]:
        return 0  # 人がほかの話をしたターンと、その続き（通知で起きたターン）。ユーザーの一言が先
    if not worked(st, root) or unreadable_this_turn(st, issues.FAILED_LINE):
        return 0
    last = d.get("last_assistant_message")
    said = "\n".join(st["said"]) + "\n" + (last if isinstance(last, str) else "")
    if agent_gate.STOPPED.search(said) or ESCAPE.search(said):
        return 0
    when = "読んだ記録が無い" if since_read is None else f"最後に読んだのは {int(since_read)} 時間前"
    print(f"long-dev・auto-dev のサイクルなのに、open の Issue を読んでいない（{when}）。issues.py list を流し、バグは帳簿に写して（issues.py ledger --apply）、"
          "読み終えたら issues.py mark。読めないときは「❌ Issue: 読めない（理由）」を 1 行足す（auto-dev）", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
