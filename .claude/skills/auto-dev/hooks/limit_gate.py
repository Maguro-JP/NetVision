#!/usr/bin/env python3
"""フック: 上限に当たっているあいだ、自律のサイクルに、エージェントとセッションを立てさせない。再開のときに、作業の控えを 1 回見せる。

ユーザーの決まり: 実行中のタスクが中断されたときの対策を用意する。自律で無駄にトークンを使わない。
無駄は、上限で止まるエージェントのことで、指示されたことと実装を、止める・待つ・放置する理由にしない。
上限に当たったあとに立てたエージェントは、最初の数手で止まり、そこまでのトークンが無駄になる（直しの途中で担当が止まり、親が引き取った）。
上限の状態は get_session でしか分からず、読むのを忘れると、止まるまで気づかない。
そこで、止まった知らせの文から状態を覚え、自律のサイクルの立てる呼び出しを機械で止める。立てられないあいだは、親が自分で実装を続ける。
再開のときは、控えの 4 行を見せて、調べ直しを無くす。

イベントごとの動き（hook_event_name で分ける）:
  UserPromptSubmit  このターンを始めた文に、上限で止まった知らせ（You've hit your … limit · resets …）があれば、
                    状態を rejected と覚え、1 行で知らせる。人が書いた文の中の語（rate_limit の話）には当てない
  PreToolUse        Agent と create_session の呼び出しを、覚えている状態が rejected のとき、
                    自律のサイクルの中なら 1 行で止め（exit 2）、ユーザーが指示した作業なら 1 行の注意を出して通す
  SessionStart      作業の控え（scripts/checkpoint.py）があれば見せる。上限に当たっていれば 1 行足す
自律のサイクルの中と見るのは、リポジトリの根にマーカー .claude/quiet があり、会話の記録の最後の区切りが、サイクルの起動
（long-dev・auto-dev を起動する一言、ルーティンのプロンプト）のとき。見分けは agent_gate.py の scan と directed を使う。
最後の区切りが人のほかの一言なら、そのあとの通知・wake・差し戻しで起きたターンも、ユーザーが指示した作業と見る。
会話の記録が読めない・区切りが見つからないときは、止めない（節約の決まりで、指示された作業を止めない）。
覚えた状態は、書いてから 60 分だけ信じる（checkpoint.py の TRUST_MINUTES）。上限は、知らせにある戻る時刻より前に戻ることがある。
フックの中ではネットワークを使わない。状態のファイルと、会話の記録と、標準入力の JSON だけを読む。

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
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))

# 上限で止まった知らせの形。「You've hit your weekly limit · resets Dec 11, 3pm (UTC)」（Claude Code 2.1 の文。2026-12-05 に見た）
HIT = re.compile(r"You['’]ve hit your [\w -]{0,40}limit[^\n]{0,40}?resets?\b([^\n]{0,60})", re.I)
# 知らせを書くのはハーネスで、形は 2 つ。終わっていない task-notification の中の文と、機械の印（error type rate_limit、HTTP 429）のある行
BLOCK = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
COMPLETED = re.compile(r"<status>\s*completed\s*</status>")
MACHINE = re.compile(r"error type rate_limit|HTTP 429")
# エージェントや別のセッションの報告（モデルが書いた文）。中に写された知らせは、このセッションの上限ではない
AGENT_MESSAGE = re.compile(r"<agent-message\b.*?</agent-message>", re.S)
WHEN = re.compile(r"(?:(?P<mon>[A-Z][a-z]{2})[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+)?(?P<hour>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<ap>am|pm)\s*\(UTC\)", re.I)
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
SPAWN = re.compile(r"^(?:Agent|Task)$|create_session$")
# 立てられないあいだにすること。待たせない・実装を止めさせない（どの文にも入れる）
CARRY_ON = "親が自分で実装を続ける（待たない）"
RECHECK = "get_session を読み直して allowed か allowed_warning なら checkpoint.py limit <状態> で解く"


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


def in_cycle(d: dict) -> bool:
    """この呼び出しが、自律のサイクルの中か。そうと分かったときだけ True（分からないときは、ユーザーが指示した作業と同じに通す）。"""
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    path = d.get("transcript_path")
    try:
        import agent_gate
        if not (root / agent_gate.MARKER).is_file() or not path or not os.path.isfile(path):
            return False
        return agent_gate.scan(path)["directed"] is False
    except (ImportError, OSError):
        return False


def notice(prompt: str):
    """このセッションの作業が上限で止まった知らせ（HIT の一致）か None。
    エージェントの報告が、ほかのセッションの古い知らせを引用しただけで、このセッションの上限を rejected と覚えた（2026-12-26）。
    報告の中（agent-message）と、終わった（completed）task-notification の中と、機械の印の無い行の引用には当てない。"""
    text = AGENT_MESSAGE.sub("", prompt)
    for block in BLOCK.findall(text):
        m = None if COMPLETED.search(block) else HIT.search(block)
        if m:
            return m
    for line in BLOCK.sub("", text).splitlines():
        m = HIT.search(line) if MACHINE.search(line) else None
        if m:
            return m
    return None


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
        m = notice(str(d.get("prompt") or ""))
        if not m:
            return 0
        checkpoint.record_limit("rejected", reset_epoch(m.group(1), now), now)
        print(f"{checkpoint.limit_line(checkpoint.limit_state(now))}。自律のサイクルでは、エージェントとセッションを立てずに、{CARRY_ON}。"
              f"止まった作業は、checkpoint.py show と git status で読んで親が引き取る。{RECHECK}（auto-dev「中断されたとき」）")
        return 0

    if event == "PreToolUse":
        if not SPAWN.search(str(d.get("tool_name") or "")):
            return 0
        st = checkpoint.limit_state(now)
        if st["status"] != "rejected":
            return 0
        if not in_cycle(d):
            # ユーザーが指示した作業は止めない。PreToolUse で Claude に見せる文は、additionalContext で返す（background-first のフックと同じ形）
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
                  f"{checkpoint.limit_line(st)}。ユーザーが指示した作業の、立てる呼び出しは止めない。立てた物が上限で止まったら、{CARRY_ON}。"
                  f"{RECHECK}（auto-dev の limit_gate.py）"}}, ensure_ascii=False))
            return 0
        print(f"{checkpoint.limit_line(st)}。自律のサイクルでは、エージェントとセッションを立てずに、{CARRY_ON}。"
              f"立てても最初の数手で止まり、トークンが無駄になる。{RECHECK}（auto-dev の limit_gate.py）", file=sys.stderr)
        return 2

    if event == "SessionStart":
        root = checkpoint.find_root(os.environ.get("CLAUDE_PROJECT_DIR") or str(d.get("cwd") or ""))
        data = checkpoint.load(root)
        out = []
        if data:
            out += ["途中の作業の控え（checkpoint.py。調べ直さずに「次の一手」から続ける。終わったら clear）:"] + checkpoint.lines_of(data)
        st = checkpoint.limit_state(now)
        if st["status"] == "rejected":
            out.append(f"{checkpoint.limit_line(st)}。自律のサイクルでは立てずに、{CARRY_ON}。{RECHECK}")
        elif st["status"] != "allowed":
            out.append(f"{checkpoint.limit_line(st)}。本数を絞る（agents.py plan --limit）。バグの直しと開発（実装）は続ける")
        if out:
            print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
