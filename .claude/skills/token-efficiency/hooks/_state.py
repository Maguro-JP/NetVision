# 出典: denfry/claude-skills の skills/token-efficiency/hooks（MIT License, Copyright (c) 2026 denfry）。
# Ciel では文言を日本語にし、CORE.md の中身を Ciel の決まりに合わせた。仕組みは元のまま。
"""Shared per-session state for the token-efficiency hooks.

State is advisory, not authoritative: hooks fired by batched tool calls in the same
turn can race on read-modify-write, and an occasional lost update just means one
missed warning. Correctness of the session never depends on this file.
"""

import json
import os
import sys
import time
from pathlib import Path

STATE_DIR = Path.home() / ".claude" / "state" / "token-efficiency"
METRICS_FILE = STATE_DIR / "metrics.jsonl"
MAX_STATE_AGE_DAYS = 7

DEFAULT_STATE = {
    "turn": 0,
    "searches": 0,
    "reads": {},          # path -> [[start, end, turn], ...]
    "edited": {},         # path -> prompt_id of the last edit
    "commands": {},       # normalized command -> turn first seen
    "waste": {"reread": 0, "blind_read": 0, "recheck": 0},
    "warnings_emitted": 0,
    "reported_at": 0,     # waste total at the last Stop report
}


def disabled() -> bool:
    return os.environ.get("TOKEN_EFFICIENCY_OFF", "").strip() not in ("", "0", "false")


def read_event() -> dict:
    """Parse the hook payload from stdin. Never raises.

    Decoded from bytes explicitly: on Windows sys.stdin uses the locale codepage, which
    mangles non-ASCII prompts (and with them any non-English keyword matching).
    """
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def _safe(value: str) -> str:
    return "".join(c for c in str(value) if c.isalnum() or c in "-_")[:64]


def _path_for(session_id: str, agent_id: str = "") -> Path:
    """状態の置き場。エージェントは親と別の文脈で動くので、入力に agent_id があれば、エージェントごとに分ける。"""
    agent = _safe(agent_id or "")
    return STATE_DIR / f"{_safe(session_id) or 'unknown'}{'.' + agent if agent else ''}.json"


def load(session_id: str, agent_id: str = "") -> dict:
    state = json.loads(json.dumps(DEFAULT_STATE))  # deep copy
    try:
        with _path_for(session_id, agent_id).open(encoding="utf-8") as fh:
            state.update(json.load(fh))
    except (OSError, ValueError, TypeError):
        pass  # 状態は目安。ファイルが無い（最初のターン）、壊れている、辞書でないときは、初期値から始める
    return state


def save(session_id: str, state: dict, agent_id: str = "") -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        target = _path_for(session_id, agent_id)
        tmp = target.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, target)
    except (OSError, TypeError, ValueError):
        pass  # 書けなくても会話は止めない。失うのは次の知らせ 1 回分


def forget_read(session_id: str, path: str, agent_id: str = "") -> None:
    """編集されたファイルの読み込みの記録を、同じセッションのほかの文脈（親とほかのエージェント）からも外す。
    外さないと、ほかの文脈が変わった中身を読み直したときに「変わっていない」と知らせてしまう。"""
    agents = [f.name.split(".")[1] for f in STATE_DIR.glob(f"{_safe(session_id) or 'unknown'}.*.json")]
    for other in {"", *agents} - {_safe(agent_id or "")}:
        state = load(session_id, other)
        if state["reads"].pop(path, None) is not None:
            save(session_id, state, other)


def prune_old_state() -> None:
    """Drop state files from sessions that ended days ago."""
    cutoff = time.time() - MAX_STATE_AGE_DAYS * 86400
    try:
        for f in STATE_DIR.glob("*.json"):
            if f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
    except OSError:
        pass  # 古い状態の掃除は、できなければ次のセッションがする


def emit_context(event_name: str, text: str) -> None:
    """Inject text into Claude's context and exit cleanly."""
    payload = {
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": text,
        }
    }
    print(json.dumps(payload))
    sys.exit(0)


def append_metric(record: dict) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with METRICS_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except (OSError, TypeError, ValueError):
        pass  # 数の記録は、書けなくても会話を止めない


def note_crash(hook: str) -> None:
    """フックの中の予期しない例外を、黙って捨てずに残す。except の中から呼ぶ。
    フックは会話を止めてはいけないので、呼ぶ側は終了コード 0 で終える。ただ、捨てるだけだと、
    壊れたフックが一度も動いていないことに気づけない。標準エラーに 1 行と、metrics.jsonl に 1 行を残す。"""
    import traceback

    last = (traceback.format_exc(limit=1).strip().splitlines() or ["不明な例外"])[-1][:200]
    print(f"token-efficiency {hook}: {last}", file=sys.stderr)
    append_metric({"ts": int(time.time()), "event": "hook_error", "hook": hook, "error": last})
