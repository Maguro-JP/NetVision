#!/usr/bin/env python3
"""会話の形の数を、ターンごとに 1 回だけ数える（週 1 回の skill-upkeep が、週報に書く数）。

done_check.py は、ターンの終わりの判定（Stop）のたびに、metrics.jsonl に 1 行を書く。1 つのターン（人の発言から、次の人の発言まで）の
間に、通知や差し戻しで判定が何回も動くと、同じターンの行が増える。行数（lines）・マーク以外の行（outside_marks）・❓（questions）は、
ターンの始めからの数なので、行を足し合わせると、同じ 1 行を何回も数える（1 行を 17、❓ 1 つを 7 と数えた週がある）。
ここでは、行をターンに分けて、ターンごとに 1 回だけ数える。予定の行と経過の行は、前の判定のあとに足された分だけが行に入るので、足し合わせる。

ターンの変わり目は、行に書かれていない。次の 2 つの印で決める。
  - 人の発言の時刻（user-emotion の metrics.jsonl。emotion.py が、一言ごとに書く）が、前の行と今の行の間にある
  - 同じセッションで、行数（lines）が前の行より減った
どちらの印も無い所は、同じターンとして扱う。人の発言の記録が読めないと、2 つのターンを 1 つに数えることがあり、数は小さく出る（そのことを 1 行で出す）。

使い方: reply_stats.py [--days 7] [--since YYYY-MM-DD] [--file <metrics.jsonl>] [--prompts <user-emotion の metrics.jsonl>]
終了コード: 0 数えた、2 引数が読めない、3 記録が読めない（0 件に見せない）
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))


def default(env: str, name: str) -> Path:
    base = os.environ.get(env)
    return (Path(base) if base else Path.home() / ".claude" / "state" / name) / "metrics.jsonl"


def rows(path: Path):
    """記録の行（時刻のある物）。読めなければ None。壊れた行は飛ばす。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    out = []
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and type(r.get("ts")) in (int, float):
            out.append(r)
    return out


def num(r: dict, key: str) -> int:
    v = r.get(key)
    return int(v) if type(v) in (int, float) else 0


def turns(stops: list, prompts: list) -> list:
    """判定の行を、ターンごとの並びに分ける。人の発言が、前の行の時刻から今の行の時刻の手前までにあれば、今の行から新しいターン。"""
    said = {}
    for p in prompts:
        said.setdefault(str(p.get("session")), []).append(p["ts"])
    out, cur = [], {}
    for r in sorted(stops, key=lambda r: r["ts"]):
        s = str(r.get("session"))
        t = cur.get(s)
        if t is None or num(r, "lines") < num(t[-1], "lines") or any(t[-1]["ts"] <= x < r["ts"] for x in said.get(s, ())):
            t = cur[s] = []
            out.append(t)
        t.append(r)
    return out


def count(ts: list) -> dict:
    def top(t: list, key: str) -> int:   # ターンの始めからの数は、いちばん大きい行が、そのターンの数
        return max(num(r, key) for r in t)

    def total(key: str) -> int:          # 前の判定のあとの分だけの数は、足し合わせる
        return sum(num(r, key) for t in ts for r in t)

    def hit(key: str) -> int:            # 真か偽かの印は、1 回でも付いたターンの数
        return sum(1 for t in ts if any(r.get(key) for r in t))

    return {"turns": len(ts), "stops": sum(len(t) for t in ts),
            "outside": sum(top(t, "outside_marks") for t in ts), "outside_turns": sum(1 for t in ts if top(t, "outside_marks")),
            "questions": sum(top(t, "questions") for t in ts), "many_questions": sum(1 for t in ts if top(t, "questions") >= 2),
            "bare": hit("claim_without_evidence"), "unbacked": hit("unbacked"), "contradiction": hit("contradiction"), "retraction": hit("retraction"),
            "plan": total("plan_lines"), "future": total("future_plan_lines"), "progress": total("progress_lines")}


def main() -> int:
    ap = argparse.ArgumentParser(description="会話の形の数を、ターンごとに 1 回だけ数える")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--since", help="YYYY-MM-DD（日本時間の 0:00 から）")
    ap.add_argument("--file", type=Path, default=default("DONE_CHECK_STATE", "verify-before-done"))
    ap.add_argument("--prompts", type=Path, default=default("USER_EMOTION_STATE", "user-emotion"))
    a = ap.parse_args()
    if a.since:
        try:
            since, label = datetime.strptime(a.since, "%Y-%m-%d").replace(tzinfo=JST).timestamp(), a.since + " から"
        except ValueError:
            print("--since は YYYY-MM-DD で書く", file=sys.stderr)
            return 2
    else:
        since, label = time.time() - a.days * 86400, f"この {a.days} 日"
    stops = rows(a.file)
    if stops is None:
        print(f"❌ 会話の形: 記録が読めない（{a.file}）", file=sys.stderr)
        return 3
    prompts = rows(a.prompts)
    c = count([t for t in turns(stops, prompts or []) if t[-1]["ts"] >= since])
    print(f"会話の形（{label}。ターンごとに 1 回だけ数える）: ターン {c['turns']}、ターンの終わりの判定 {c['stops']} 回")
    print(f"- マーク以外の行: {c['outside']}（{c['outside_turns']} ターン）")
    print(f"- ❓: {c['questions']}（2 つ以上のターン {c['many_questions']}）")
    print(f"- 根拠の無い完了: {c['bare']}、ツールの出力に根拠の無い主張 {c['unbacked']}、矛盾 {c['contradiction']}、撤回 {c['retraction']}")
    print(f"- 予定の行: {c['plan']}、先の予定の行 {c['future']}、経過の行 {c['progress']}")
    if prompts is None:
        print(f"- 人の発言の記録（{a.prompts}）が読めないので、ターンは行数の減り方だけで分けた（2 つのターンを 1 つに数えることがある）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
