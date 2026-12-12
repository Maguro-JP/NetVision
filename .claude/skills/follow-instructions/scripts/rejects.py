#!/usr/bin/env python3
"""フックが差し戻した回数を、フックごとに数える。

決まりをフックにしても、配った先で実際に差し戻しているかは、各フックの記録を 1 本ずつ読まないと分からなかった。
フックの起動役（.claude/hooks/run.sh）が、フックが終了コード 2 で終わるたびに 1 行を残すので、それを数える。
多いフックは、決まりが守られていない所か、偽の差し戻しの多い所。0 のフックは、効いていないか、当たる場面が無い所。

使い方:
  rejects.py [--days 7]     この N 日の数を、多い順に 1 行ずつ出す（先頭の行は合計）
  rejects.py --json         同じ数を JSON で出す（{"days", "total", "hooks": {名前: 数}, "file", "found"}）

読む物: ~/.claude/state/gates/rejects.jsonl（環境変数 CLAUDE_GATES_STATE でディレクトリを変えられる）
  1 行: {"t": <UNIX 秒>, "hook": "<スクリプトのファイル名>", "why": "<フックの文の始まり>"}   会話の文は入っていない
  why は、何を間違えて差し戻されたか（lessons の recall.py が、次の返答の前に出す）。ここでは数えない。古い行には無い
記録のファイルが無いときは、0 回と見分けて「記録が無い」と出す（起動役が古い形のままか、まだ 1 回も差し戻していない）。
数えるのは、このコンテナ（この機械）の中の記録だけ。外には何も送らない。日数の 7 は私の推測。
"""

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

NAME = "rejects.jsonl"


def log_path() -> Path:
    base = os.environ.get("CLAUDE_GATES_STATE")
    return (Path(base) if base else Path.home() / ".claude" / "state" / "gates") / NAME


def count(path: Path, days: int, now: float = 0.0):
    """(フックごとの数, 記録のファイルがあるか)。壊れた行は飛ばす。"""
    since = (now or time.time()) - days * 86400
    n = Counter()
    try:
        rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return n, False
    for line in rows:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        t, hook = r.get("t"), r.get("hook")
        if isinstance(t, (int, float)) and not isinstance(t, bool) and t >= since and isinstance(hook, str) and hook:
            n[hook] += 1
    return n, True


def main() -> int:
    ap = argparse.ArgumentParser(description="フックが差し戻した回数を、フックごとに数える")
    ap.add_argument("--days", type=int, default=7, help="数える日数（デフォルトは 7）")
    ap.add_argument("--json", action="store_true", help="JSON で出す")
    a = ap.parse_args()
    path = log_path()
    n, found = count(path, a.days)
    total = sum(n.values())
    if a.json:
        print(json.dumps({"days": a.days, "total": total, "hooks": dict(n.most_common()), "file": str(path), "found": found}, ensure_ascii=False))
        return 0
    if not found:
        print(f"差し戻し: 記録が無い（{path}。起動役の run.sh が古い形のままか、まだ 1 回も差し戻していない）")
        return 0
    print(f"差し戻し: この {a.days} 日で {total} 回（フック {len(n)} 本）")
    for hook, k in sorted(n.items(), key=lambda x: (-x[1], x[0])):
        print(f"  {k:4d}  {hook}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
