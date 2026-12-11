#!/usr/bin/env python3
"""エージェント（Agent ツールの担当）の終わりの入力を読む部品。

Stop フックは、親のセッションの終わりにしか動かない。作業の多くをエージェントがすると、エージェントの報告（通った、直した）は
どの検査も通らずに親へ届き、親はそれを根拠にして完了を書ける。エージェントの終わりにも、同じ検査を掛けるための部品。
使うのは、done_check.py、no-fake の fake_gate.py、common-sense の guess_gate.py の 3 本（会話の形の検査は、報告には掛けない）。

エージェントの終わりは 2 つの形で来る（公式の文書 https://code.claude.com/docs/en/hooks と Claude Code 2.1.345 の記録で確かめた。2026-12-12）。
  1. SubagentStop      入力に stop_hook_active、agent_id、agent_type、agent_transcript_path（エージェントの記録）、last_assistant_message（最後の文）。
                       transcript_path は親の記録。終了コード 2 で、標準エラーの文がエージェントに届き、エージェントは続ける
  2. PreToolUse（tool_name が SubagentHandback）
                       自動のモードのエージェントは、報告をこのツールで親に渡す（2.1.271 から）。報告は tool_input.message に入り、
                       SubagentStop の last_assistant_message には入らない。終了コード 2 で、報告は届かず、エージェントに出し直しが求められる。
                       差し戻しが 3 回続くと、報告が届かないままエージェントが終わるので、1 回しか差し戻さない
エージェントの記録は、親の記録の隣の <親の記録の名前>/subagents/agent-<agent_id>.jsonl にある。どの行も isSidechain が真で、
最初の行（文字列の user）が親の渡した仕事、SubagentHandback の結果は「Report delivered」、フックが止めた呼び出しの結果は is_error が真。

差し戻しは 1 回だけにする（エージェントが止まれなくなる輪を作らない）。
  - SubagentStop は、stop_hook_active が真なら見ない。最後の呼び出しが SubagentHandback なら見ない（報告は 2 の形で見ている）
  - SubagentHandback は、すぐ前の SubagentHandback が止められていたら見ない（差し戻したあとの出し直し）。届いたあとの、次の仕事の報告は見る
  - agent_type が空の SubagentStop は見ない（入力の候補を作るなどの、Claude Code の中のエージェント）
"""

import json
import os
import re

HANDBACK = "SubagentHandback"
SKIP = ("", "")
EVENTS = ("SubagentStop", "PreToolUse")


def transcript(d: dict) -> str:
    """エージェントの記録のパス。無ければ空。"""
    given = d.get("agent_transcript_path")
    if isinstance(given, str) and given:
        given = os.path.expanduser(given)
        if os.path.isfile(given):
            return given
    main, agent = d.get("transcript_path"), d.get("agent_id")
    if not (isinstance(main, str) and main.endswith(".jsonl") and isinstance(agent, str) and agent):
        return ""
    agent = re.sub(r"[^A-Za-z0-9_-]", "", agent)
    agent = agent[len("agent-"):] if agent.startswith("agent-") else agent
    path = os.path.join(os.path.expanduser(main)[:-len(".jsonl")], "subagents", f"agent-{agent}.jsonl")
    return path if agent and os.path.isfile(path) else ""


def rows(path: str):
    """記録の行（dict）を順に返す。壊れた行は飛ばす。"""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                yield e


def calls(path: str) -> list:
    """記録の中のツール呼び出しを順に。[{"name", "id", "answered"（結果があるか）, "error"（結果が失敗か）}]"""
    found, by_id = [], {}
    for e in rows(path):
        msg = e.get("message")
        c = msg.get("content") if isinstance(msg, dict) else None
        for x in c if isinstance(c, list) else []:
            if not isinstance(x, dict):
                continue
            if x.get("type") == "tool_use":
                call = {"name": str(x.get("name", "")), "id": x.get("id"), "answered": False, "error": False}
                found.append(call)
                if isinstance(x.get("id"), str):
                    by_id[x["id"]] = call
            elif x.get("type") == "tool_result" and x.get("tool_use_id") in by_id:
                by_id[x["tool_use_id"]].update(answered=True, error=bool(x.get("is_error")))
    return found


def view(d):
    """フックの入力を、(エージェントの記録のパス, 報告の文) にする。

    エージェントの終わりではない入力（Stop など）は None。エージェントの終わりでも見ずに通す入力は SKIP（("", "")）。
    """
    if not isinstance(d, dict) or d.get("hook_event_name") not in EVENTS:
        return None
    if d["hook_event_name"] == "PreToolUse" and d.get("tool_name") != HANDBACK:
        return SKIP  # ほかのツールの呼び出し。記録を読む前に通す
    try:
        path = transcript(d)
        if not path:
            return SKIP
        made = calls(path)
        if d["hook_event_name"] == "SubagentStop":
            last = d.get("last_assistant_message")
            if d.get("stop_hook_active") or not d.get("agent_type") or (made and made[-1]["name"] == HANDBACK):
                return SKIP
            return path, last if isinstance(last, str) else ""
        inp = d.get("tool_input")
        report = inp.get("message") if isinstance(inp, dict) else None
        before = [c for c in made if c["name"] == HANDBACK and c["answered"]]
        if not isinstance(report, str) or (before and before[-1]["error"]):
            return SKIP
        return path, report
    except OSError:
        return SKIP
