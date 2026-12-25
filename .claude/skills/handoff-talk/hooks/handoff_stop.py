#!/usr/bin/env python3
"""Stop フック: 作業をしたターンの終わりに、前の引き継ぎから間が空いていたら、裏で引き継ぎを書かせる。

引き継ぎを AI が書くのを待つと、書き忘れる。週の上限やコンテナの入れ替えは、書く前に来る。
作業をしたターンの終わりに機械で書いておけば、途中で止まっても、最後の区切りの状態が専用のブランチに残る。

- 差し戻さない（いつも終了コード 0）。何も出さない
- push を待たない。切り離したプロセスで handoff.py write を動かし、失敗は、次の一言のフック（talk_prompt.py）が 1 行で知らせる
- 前の引き継ぎから EVERY_MINUTES 分を過ぎていないターンは、手元の小さい記録を 1 つ読むだけで終える
- 作業をしたかは、会話の記録の終わりの TAIL バイトだけを読んで決める（長い記録を全部読まない）。
  作業は、ファイルを書くツールと、git の commit・push・merge・rebase・cherry-pick

環境変数: HANDOFF_TALK_OFF=1 で止める。
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

EVERY_MINUTES = 30   # 引き継ぎを書く間隔（私の推測）
TAIL = 400_000       # 会話の記録の終わりから読むバイト数（私の推測）
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
GIT_WORK = re.compile(r"\bgit\b[^\n;&|]*\b(?:commit|push|merge|rebase|cherry-pick)\b")


def is_prompt(row: dict) -> bool:
    """人の一言（ターンの始まり）か。ツールの結果も user の行なので、分ける。"""
    if row.get("type") != "user":
        return False
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        kinds = {b.get("type") for b in content if isinstance(b, dict)}
        return "tool_result" not in kinds and "text" in kinds
    return False


def worked(transcript: str) -> bool:
    """このターンに作業をしたか。記録の終わりから、人の一言まで遡る。"""
    try:
        with open(transcript, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - TAIL))
            data = f.read()
    except OSError:
        return False
    rows = data.split(b"\n")
    if size > TAIL:
        rows = rows[1:]  # 途中から始まる行は捨てる
    for raw in reversed(rows):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if is_prompt(row):
            return False
        if row.get("type") != "assistant":
            continue
        content = (row.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            if b.get("name") in WRITE_TOOLS:
                return True
            cmd = (b.get("input") or {}).get("command") if b.get("name") == "Bash" else ""
            if isinstance(cmd, str) and GIT_WORK.search(cmd):
                return True
    return False


def main() -> int:
    import htstore as store
    if store.hook_off() or store.read_only():  # 読むだけの設定（検査や計測の道具が動かしている）では、裏の書き込みを起こさない
        return 0
    ev = store.hook_event()
    sid = ev.get("session_id")
    if not isinstance(sid, str) or not sid:
        return 0
    root = store.find_root()
    if not store.is_repo(root) or not store.remote_name(root):
        return 0
    name = store.name_of(sid)
    st = store.load_state(root, name)
    last = max(float(st.get("last_handoff") or 0), float(st.get("handoff_started") or 0))
    if store.now() - last < EVERY_MINUTES * 60:
        return 0
    path = ev.get("transcript_path")
    if not isinstance(path, str) or not worked(path):
        return 0
    script = Path(__file__).resolve().parent.parent / "scripts" / "handoff.py"
    if store.spawn([str(script), "--root", str(root), "--from", name, "--session", sid, "write", "--auto"], root):
        store.update_state(root, name, handoff_started=store.now())  # 失敗しても、次のターンで続けて起こさない
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 フックの失敗で、ターンの終わりを止めない
        sys.exit(0)
