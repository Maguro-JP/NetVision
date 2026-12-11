#!/usr/bin/env python3
"""エージェントの消費を、会話の記録から数える。エージェントの予算（hooks/agent_budget.py）が、この数え方を使う。

エージェントは、ツールを 1 回呼ぶたびに、そこまでの文脈を全部読み直す。消費は「往復の数 × 文脈の大きさ」で増える。
親も同じで、エージェントの通知で起きるたびに、親の文脈を全部読み直す。
立てた数だけを見ても、どこで消えたかは分からないので、記録にある使用量（usage）を、親とエージェントごとに足して表にする。

  agent_cost.py                      今のセッション（一番新しい記録）の全部
  agent_cost.py --hours 24           この 24 時間
  agent_cost.py --transcript FILE    記録を名指しする
  agent_cost.py --top 20 --json

読む物: 親の記録（<名前>.jsonl）と、エージェントの記録（<名前>/subagents/agent-<id>.jsonl）。
  形は Claude Code 2.1.241 と 2.1.345 の本物の記録で確かめた（2026-12-12）。使用量は、type が assistant の行の message.usage にある。
  同じ message.id の行が続くので、1 回の往復として数える（出力の一番大きい行を使う）。
重み（私の推測）: 入力 1、キャッシュの書き込み 2（1 時間のキャッシュ）、キャッシュの読み直し 0.1、出力 5。
  API の値段の比（https://platform.claude.com/docs/en/build-with-claude/prompt-caching 。2026-12-12 に読んだ）を写した。
  週の上限が、この比で数えられているかは、公開されていないので分からない。割合を出すための物差しとして使う。
  モデルの違い（値段の差）は、重みに入れていない。表にモデルの名前を出す。

予算の値（私の推測。ユーザーが言えば変える。環境変数は、テストと一時の上書きのため）:
  MAX_DAY      24 時間に立てるエージェントと子のセッションの数   AGENT_BUDGET_MAX_DAY
  MAX_ROUNDS   1 本のエージェントの往復の数                     AGENT_BUDGET_MAX_ROUNDS
  GRACE        往復の上限のあと、片付け（コミット、push、報告）に使える往復  AGENT_BUDGET_GRACE
  MAX_CONTEXT  終わったエージェントを起こしてよい文脈の大きさ（トークン）   AGENT_BUDGET_MAX_CONTEXT

サブの値（ユーザーの決まり）: サブ（AI が作るエージェントと子のセッション）は、指定が無い限り、モデルは opus、
  エフォートは標準（medium）以下で、できるだけ最低（low）にする。haiku と sonnet は使わない。親より上のサブは立てない。
  effort の標準は、モデルの既定の値（https://code.claude.com/docs/en/model-config を 2026-12-12 に読んだ:
  Fable 5.2・Opus 5.5・Sonnet 5.5・Haiku 5.5 は medium。effort を省いたサブは、親と同じモデルなら、親のエフォートで動く）。
  決まりから外れた値は off_standard で見分ける。
"""

import argparse
import glob
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

W_IN, W_WRITE, W_READ, W_OUT = 1.0, 2.0, 0.1, 5.0
DEFAULTS = {"MAX_DAY": 6, "MAX_ROUNDS": 40, "GRACE": 8, "MAX_CONTEXT": 80000}
# 道具の代わりに動く、小さいエージェント。数に入れない（ページを読むだけ、設定を 1 つ書くだけ）
EXEMPT_TYPES = ("web-fetch", "statusline-setup")
SUB_MODEL = "opus"  # サブのモデル（ユーザーの決まり: haiku と sonnet は使わない。親より上のサブも立てない）
SUB_EFFORTS = ("low", "medium")  # 標準（medium）以下。できるだけ最低（low）


def limit(name: str) -> int:
    try:
        return int(os.environ.get(f"AGENT_BUDGET_{name}", "")) if os.environ.get(f"AGENT_BUDGET_{name}") else DEFAULTS[name]
    except ValueError:
        return DEFAULTS[name]


def off_standard(model: str, effort: str, kind: str = "") -> bool:
    """ユーザーの決まりから外れた値か（opus でないモデル、標準より上のエフォート、fork）。fork は、親と同じモデルと親のエフォートで動く。"""
    return kind == "fork" or SUB_MODEL not in (model or "").lower() or (effort or "").lower() not in SUB_EFFORTS


def ts_of(s) -> float:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0.0


def rounds(path, since: float = 0.0) -> list:
    """1 本の記録の、API の往復の一覧。[(時刻, モデル, 入力, 書き込み, 読み直し, 出力)]。読めなければ空。"""
    best, order = {}, []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"usage"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                m = o.get("message") if isinstance(o, dict) and o.get("type") == "assistant" else None
                u = m.get("usage") if isinstance(m, dict) else None
                if not isinstance(u, dict) or m.get("model") == "<synthetic>":
                    continue
                row = (ts_of(o.get("timestamp")), str(m.get("model") or ""), int(u.get("input_tokens") or 0),
                       int(u.get("cache_creation_input_tokens") or 0), int(u.get("cache_read_input_tokens") or 0), int(u.get("output_tokens") or 0))
                mid = m.get("id") or o.get("uuid") or len(order)
                if mid not in best:
                    order.append(mid)
                if mid not in best or row[5] >= best[mid][5]:
                    best[mid] = row
    except OSError:
        return []
    return [best[k] for k in order if best[k][0] >= since]


def summary(rows: list) -> dict:
    """往復の一覧を 1 行にまとめる。context は、最後の往復で読んだ文脈の大きさ。"""
    out = {"rounds": len(rows), "input": 0, "write": 0, "read": 0, "output": 0, "context": 0, "model": "", "first": 0.0, "last": 0.0}
    for ts, model, i, w, r, o in rows:
        out["input"] += i
        out["write"] += w
        out["read"] += r
        out["output"] += o
    if rows:
        out["context"] = rows[-1][2] + rows[-1][3] + rows[-1][4]
        out["model"] = rows[-1][1]
        out["first"], out["last"] = rows[0][0], rows[-1][0]
    out["weighted"] = out["input"] * W_IN + out["write"] * W_WRITE + out["read"] * W_READ + out["output"] * W_OUT
    return out


def agents_dir(transcript) -> Path:
    p = Path(str(transcript))
    return p.with_suffix("") / "subagents" if p.suffix == ".jsonl" else p / "subagents"


def agent_path(transcript, agent_id: str) -> Path:
    name = agent_id if str(agent_id).startswith("agent-") else f"agent-{agent_id}"
    return agents_dir(transcript) / f"{name}.jsonl"


def launches(transcript, since: float = 0.0) -> list:
    """親の記録にある、立てたエージェント（Agent）と子のセッション（create_session）。[{ts, id, model, effort, type, description, top}]。
    top は、決まり（opus の low か medium）から外れた物。道具の代わりの種類は入れない。子のセッションは、呼び出しを数える（結果の行に、立ったことを見分ける印が無い）。"""
    uses, out = {}, []
    try:
        with open(transcript, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"Agent"' not in line and '"agentId"' not in line and "create_session" not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(o, dict) or o.get("isSidechain"):
                    continue
                content = (o.get("message") or {}).get("content") if isinstance(o.get("message"), dict) else None
                blocks = content if isinstance(content, list) else []
                ts = ts_of(o.get("timestamp"))
                if o.get("type") == "assistant":
                    for b in blocks:
                        if not (isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("input"), dict)):
                            continue
                        inp = b["input"]
                        if b.get("name") in ("Agent", "Task"):
                            uses[b.get("id")] = inp
                        elif str(b.get("name") or "").endswith("create_session") and ts >= since:
                            model, effort = str(inp.get("model") or ""), str(inp.get("effort") or "")
                            out.append({"ts": ts, "id": "", "model": model, "effort": effort, "type": "session",
                                        "description": str(inp.get("title") or "")[:40], "top": off_standard(model, effort)})
                    continue
                r = o.get("toolUseResult")
                if not isinstance(r, dict) or not r.get("agentId"):
                    continue
                tid = next((b.get("tool_use_id") for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"), None)
                if tid not in uses:
                    continue  # Agent の呼び出しの結果ではない（SendMessage などの結果にも agentId がある）
                inp = uses.pop(tid)
                kind = str(inp.get("subagent_type") or "")
                if kind in EXEMPT_TYPES or ts < since:
                    continue
                model, effort = str(r.get("resolvedModel") or inp.get("model") or ""), str(inp.get("effort") or "")
                out.append({"ts": ts, "id": str(r["agentId"]), "model": model, "type": kind, "effort": effort,
                            "description": str(inp.get("description") or r.get("description") or "")[:40],
                            "top": off_standard(model, effort, kind)})
    except OSError:
        return []
    return out


def finished(path, quiet_seconds: float = 15.0) -> bool:
    """エージェントが答え終えているか。記録がしばらく書かれておらず、最後の assistant の行が、報告（SubagentHandback）か、
    ツールを呼ばない答えのとき（本物の記録は、報告の結果の行で終わる）。起こすと、文脈を全部読み直して動き出す。"""
    last = None
    try:
        if time.time() - os.path.getmtime(path) < quiet_seconds:
            return False
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400000))
            for raw in f.read().decode("utf-8", "replace").splitlines():
                try:
                    o = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(o, dict) and o.get("type") == "assistant":
                    last = o
    except OSError:
        return False
    if not last:
        return False
    content = (last.get("message") or {}).get("content")
    tools = [b.get("name") for b in (content if isinstance(content, list) else []) if isinstance(b, dict) and b.get("type") == "tool_use"]
    return not tools or "SubagentHandback" in tools


def newest_transcript() -> str:
    files = glob.glob(str(Path.home() / ".claude" / "projects" / "*" / "*.jsonl"))
    return max(files, key=os.path.getmtime) if files else ""


def collect(transcript, since: float = 0.0) -> list:
    """親と、エージェントごとの行。重みの大きい順。"""
    names = {a["id"]: a for a in launches(transcript)}
    rows = [dict(summary(rounds(transcript, since)), who="親", description="このセッション")]
    for f in sorted(glob.glob(str(agents_dir(transcript) / "agent-*.jsonl"))):
        s = summary(rounds(f, since))
        if not s["rounds"]:
            continue
        aid = Path(f).stem[len("agent-"):]
        a = names.get(aid, {})
        rows.append(dict(s, who=aid[:8], description=a.get("description") or a.get("type") or ""))
    return sorted(rows, key=lambda r: -r["weighted"])


def mil(n) -> str:
    return f"{n / 1e6:.1f}"


def main() -> int:
    ap = argparse.ArgumentParser(description="エージェントの消費を、会話の記録から数える")
    ap.add_argument("--transcript", default="")
    ap.add_argument("--hours", type=float, default=0.0)
    ap.add_argument("--top", type=int, default=12)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    tp = a.transcript or newest_transcript()
    if not tp or not os.path.isfile(tp):
        print("記録が無い（--transcript で名指しする）", file=sys.stderr)
        return 3
    since = datetime.now().timestamp() - a.hours * 3600 if a.hours > 0 else 0.0
    rows = collect(tp, since)
    total = sum(r["weighted"] for r in rows) or 1.0
    spawned = launches(tp, since)
    if a.json:
        print(json.dumps({"rows": rows, "launched": len(spawned), "launched_top": sum(x["top"] for x in spawned)}, ensure_ascii=False))
        return 0
    agents = [r for r in rows if r["who"] != "親"]
    parent = next((r for r in rows if r["who"] == "親"), None)
    span = f"この {a.hours:g} 時間" if a.hours > 0 else "記録の全部"
    print(f"エージェントの消費（{span}。単位は百万トークン。重みは、入力 1・書き込み 2・読み直し 0.1・出力 5 の、私の推測）")
    print(f"立てたエージェントとセッション: {len(spawned)} 本（決まりの opus・medium 以下から外れた物 {sum(x['top'] for x in spawned)} 本）。記録のあるエージェント: {len(agents)} 本")
    print("誰 | モデル | 往復 | 最後の文脈 | 読み直し | 書き込み | 出力 | 重み | 割合 | 何")
    for r in rows[:max(1, a.top)]:
        print(f"{r['who']} | {r['model'].replace('claude-', '')} | {r['rounds']} | {mil(r['context'])} | {mil(r['read'])} | {mil(r['write'])} | "
              f"{mil(r['output'])} | {mil(r['weighted'])} | {r['weighted'] * 100 / total:.0f}% | {r['description']}")
    if len(rows) > a.top:
        rest = rows[a.top:]
        print(f"ほか {len(rest)} 本 | | {sum(r['rounds'] for r in rest)} | | {mil(sum(r['read'] for r in rest))} | {mil(sum(r['write'] for r in rest))} | "
              f"{mil(sum(r['output'] for r in rest))} | {mil(sum(r['weighted'] for r in rest))} | {sum(r['weighted'] for r in rest) * 100 / total:.0f}% |")
    aw = sum(r["weighted"] for r in agents)
    print(f"合計: 親 {mil(parent['weighted']) if parent else '0.0'}（{(parent['weighted'] if parent else 0) * 100 / total:.0f}%）、"
          f"エージェント {mil(aw)}（{aw * 100 / total:.0f}%）。往復は、親 {parent['rounds'] if parent else 0} 回、エージェント {sum(r['rounds'] for r in agents)} 回")
    return 0


if __name__ == "__main__":
    sys.exit(main())
