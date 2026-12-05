#!/usr/bin/env python3
"""フック: 上限に当たっているあいだ、エージェントとセッションを立てさせない。再開のときに、作業の控えを 1 回見せる。

ユーザーの決まり: 実行中のタスクが中断されたときの対策を用意する。自律で無駄にトークンを使わない。
上限に当たったあとに立てたエージェントは、最初の数手で止まり、そこまでのトークンが無駄になる（直しの途中で担当が止まり、親が引き取った）。
上限の状態は get_session でしか分からず、読むのを忘れると、止まるまで気づかない。
そこで、止まった知らせの文から状態を覚え、立てる呼び出しを機械で止める。再開のときは、控えの 4 行を見せて、調べ直しを無くす。

イベントごとの動き（hook_event_name で分ける）:
  UserPromptSubmit  このターンを始めた文に、上限で止まった知らせ（You've hit your … limit · resets …）があれば、
                    状態を rejected と覚え、1 行で知らせる。人が書いた文の中の語（rate_limit の話）には当てない
  PreToolUse        Agent と create_session の呼び出しを、覚えている状態が rejected で戻る時刻の前なら、1 行で止める（exit 2）
  SessionStart      作業の控え（scripts/checkpoint.py）があれば見せる。上限に当たっていれば 1 行足す
フックの中ではネットワークを使わない。状態のファイルと、標準入力の JSON だけを読む。
戻る時刻が文から読めないときは、1 時間だけ rejected として扱う（checkpoint.py の UNKNOWN_HOURS）。

環境変数: LIMIT_GATE_OFF=1 で止める。AUTO_DEV_STATE=dir は状態の置き場（checkpoint.py と同じ）。
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

# 上限で止まった知らせの形。「You've hit your weekly limit · resets Dec 11, 3pm (UTC)」（Claude Code 2.1 の文。2026-12-05 に見た）
HIT = re.compile(r"You['’]ve hit your [\w -]{0,40}limit[^\n]{0,40}?resets?\b([^\n]{0,60})", re.I)
WHEN = re.compile(r"(?:(?P<mon>[A-Z][a-z]{2})[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+)?(?P<hour>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<ap>am|pm)\s*\(UTC\)", re.I)
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
SPAWN = re.compile(r"^(?:Agent|Task)$|create_session$")


def reset_epoch(text: str, now: float) -> float:
    """「Dec 11, 3pm (UTC)」「3pm (UTC)」を epoch 秒にする。読めなければ 0。"""
    m = WHEN.search(text or "")
    if not m:
        return 0.0
    hour = int(m.group("hour")) % 12 + (12 if m.group("ap").lower() == "pm" else 0)
    minute = int(m.group("min") or 0)
    base = datetime.fromtimestamp(now, timezone.utc)
    try:
        if m.group("mon"):
            month = MONTHS.get(m.group("mon").lower())
            if not month:
                return 0.0
            when = datetime(base.year, month, int(m.group("day")), hour, minute, tzinfo=timezone.utc)
            if when.timestamp() < now - 86400:  # 年をまたぐ（12 月に「Jan 2」と出る）
                when = when.replace(year=base.year + 1)
        else:
            when = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if when.timestamp() <= now:
                when += timedelta(days=1)  # 時刻だけの形で、もう過ぎていれば次の日
    except ValueError:
        return 0.0
    return when.timestamp()


def main() -> int:
    if os.environ.get("LIMIT_GATE_OFF") == "1":
        return 0
    try:
        d = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if not isinstance(d, dict):
        return 0
    try:
        import checkpoint
    except ImportError:
        return 0
    event = d.get("hook_event_name") or ""
    now = time.time()

    if event == "UserPromptSubmit":
        m = HIT.search(str(d.get("prompt") or ""))
        if not m:
            return 0
        checkpoint.record_limit("rejected", reset_epoch(m.group(1), now), now)
        print(f"{checkpoint.limit_line(checkpoint.limit_state(now))}。エージェントとセッションを立てない。止まった作業は、"
              "checkpoint.py show と git status で読んで親が引き取るか、戻る時刻まで待つ（auto-dev「中断されたとき」）")
        return 0

    if event == "PreToolUse":
        if not SPAWN.search(str(d.get("tool_name") or "")):
            return 0
        st = checkpoint.limit_state(now)
        if st["status"] != "rejected":
            return 0
        print(f"{checkpoint.limit_line(st)}。エージェントとセッションは立てない（立てても最初の数手で止まり、トークンが無駄になる）。"
              "親が引き取るか、戻る時刻まで待つ。get_session で allowed を見たら checkpoint.py limit allowed（auto-dev の limit_gate.py）", file=sys.stderr)
        return 2

    if event == "SessionStart":
        root = checkpoint.find_root(os.environ.get("CLAUDE_PROJECT_DIR") or str(d.get("cwd") or ""))
        data = checkpoint.load(root)
        out = []
        if data:
            out += ["途中の作業の控え（checkpoint.py。調べ直さずに「次の一手」から続ける。終わったら clear）:"] + checkpoint.lines_of(data)
        st = checkpoint.limit_state(now)
        if st["status"] != "allowed":
            out.append(f"{checkpoint.limit_line(st)}。エージェントとセッションを立てない")
        if out:
            print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
