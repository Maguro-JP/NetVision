#!/usr/bin/env python3
"""ルーティンの文に残った古い決まりの文だけを、今の決まりの文に替えた全文を出します。

ルーティンの文は、作ったときの決まりのまま保存されます。今のひな形に手で書き直すと、ユーザーがそのリポジトリ用に書いた行
（優先、守ること、検証のコマンド、作業の順）まで書き換えたり落としたりするので、文は直されないままになりました。
ここでは、古い決まりの形に当たった文だけを替え、ほかの文は 1 文字も変えません。出した全文を、そのルーティンが書き込む会話が
update_trigger の prompt に渡します（このツールは update_trigger を呼びません。ルーティンを書き換えられるのは、その会話だけです）。

替える所は、フック hooks/stale_routine.py と同じ表（RULES と FIXES）です。表は 1 か所にあり、ここから読みます。
  マージの確認  「PR を作る前とマージの前に確認が要る」「返事が無ければ PR を作らず PR 待ちと書く」の文を、今のひな形の文に替えます
  マーク        白いマークの 4 種類を、今の 7 種類に替えます
  エージェント  指示が無い文に、ひな形の 1 行を足します（「会話に出す行は」の行の前。その行が無ければ終わり）
古い形に当たっても、今の決まりを書いている文（方針で人の返事が要るときだけ聞く、など）は替えません（当てない文）。
古い形に当たるのに表の直し方で直らない文（1 文の中に、古い決まりとそのリポジトリ用の指示が混ざっていて、途中で切れない形）は、
直さずに「!」の行で出します。その文は、手で今の決まりに書き直します。

使い方:
  routine_fix.py <ファイル>          直した全文を標準出力に、差分と結果の行を標準エラーに出します
  routine_fix.py -                   標準入力の文を直します
  routine_fix.py --last              この会話に届いた古い文（フックが残した控え。無ければ会話の記録）を直します
  routine_fix.py --last --out FILE   直した全文を FILE に書き、差分と結果の行を標準出力に出します
  routine_fix.py --check <ファイル>  全文を出さず、差分と結果の行だけを標準出力に出します

差分の行:
  - 古い文   + 替えた文（今の文が前にあるときは、古い文を消します）   + 足した行
  = 当てない文（今の決まりを書いている文）   ! 直せない文

出す前に自分で確かめること（落ちたら、全文を出さずに終了コード 2 で終わります）:
  1. 直した文に、もう 1 回かけても同じ結果になる
  2. 直した文に、stale_routine.py の古い形が残っていない（残ってよいのは「!」で出した文の項目だけ）
  3. 古い形に当たらなかった行と文が、元の順のまま、1 文字も変わらずに残っている

終了コード: 0 直した（替える所が無いときも）。1 直せない文が残った（ほかは直してあります）。2 入力が無い・自分の確かめに落ちた

控えは 24 時間より古いと使いません（私の推測。古い控えを直して渡すと、そのあとにユーザーが書き換えた文を上書きします）。
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import stale_routine as sr  # noqa: E402  古い決まりの表（RULES、FIXES）は、フックの中の 1 か所にあります

SENTENCE = re.compile(r"[^。\n]+")  # 文は「。」と改行で切ります（フックの stale_items と同じ切り方です）
MARK_LINE = re.compile(r"(?m)^会話に出す行は")
RULES = {name: (shapes, skip) for name, shapes, skip in sr.COMPILED}
FIXES = {name: tuple((re.compile(pat), new, how) for pat, new, how in rows) for name, rows in sr.FIXES.items()}
LAST_HOURS = 24


def is_old(name: str, s: str) -> bool:
    shapes, skip = RULES[name]
    return any(p.search(s) for p in shapes) and not (skip and skip.search(s))


def fix_sentence(s: str, before: str, after: str, log: dict):
    """1 文を直します。返すのは直した文（消すときは None）です。log に、替えた・当てない・直せないを足します。"""
    cur = s
    for name, (shapes, skip) in RULES.items():
        if not any(p.search(cur) for p in shapes):
            continue
        if skip and skip.search(cur):
            log["kept"].append(cur.strip())
            continue
        new = cur
        for pat, rep, how in FIXES.get(name, ()):
            if how == "文":
                m = re.fullmatch(r"(\s*)(?:" + pat.pattern + r")(\s*)", new)
                if m:
                    if rep in before or rep in after:  # 今の文がすでにあります。同じ文を 2 つ並べません
                        log["changed"].append((s.strip(), None))
                        return None
                    new = m.group(1) + rep + m.group(2)
                    break
            else:
                new = pat.sub(rep, new)
        if is_old(name, new) or new == cur:
            log["stuck"].append((name, cur.strip()))  # 句だけ替えても古い形が残る文は、半分だけ直さず、元のままにします
            continue
        cur = new
    if cur != s:
        log["changed"].append((s.strip(), cur.strip()))
    return cur


def fix(text: str) -> dict:
    """古い決まりの文だけを替えた全文と、何を替えたかを返します。"""
    log = {"changed": [], "kept": [], "stuck": [], "added": []}
    if not sr.DEV.search(text):
        return dict(log, text=text, routine=False)
    out, pos = [], 0
    for m in SENTENCE.finditer(text):
        out.append(text[pos:m.start()])
        pos = m.end()
        new = fix_sentence(m.group(0), "".join(out), text[pos:], log)
        if new is None:
            pos += 1 if text[pos:pos + 1] == "。" else 0
            alone = out[-1].endswith("\n") or not "".join(out)
            pos += 1 if alone and text[pos:pos + 1] == "\n" else 0  # 消した文だけの行は、空の行を残しません
            continue
        out.append(new)
    out.append(text[pos:])
    fixed = "".join(out)
    routine = sr.HEAD.search(fixed) or sr.AUTO_HEAD.search(fixed)
    if routine and not sr.AGENT.search(fixed):
        line = sr.AGENT_LINES["long-dev" in fixed]
        at = MARK_LINE.search(fixed)
        if at:
            fixed = fixed[:at.start()] + line + "\n" + fixed[at.start():]
        else:
            fixed = fixed + line + "\n" if fixed.endswith("\n") else fixed + "\n" + line
        log["added"].append(line)
    return dict(log, text=fixed, routine=True)


def clean(parts: list) -> list:
    """古い形に 1 つも当たらない行や文を返します（ユーザーがそのリポジトリ用に書いた物は、ここに入ります）。"""
    every = [p for shapes, _ in RULES.values() for p in shapes]
    return [x for x in parts if x.strip() and not any(p.search(x) for p in every)]


def kept_in_order(old: list, new: list) -> list:
    """old の物が、元の順のまま、1 文字も変わらずに new に残っているかを見ます。残っていない物を返します。"""
    rest = iter(new)
    return [x for x in old if not any(x == r for r in rest)]


def problems(text: str, res: dict) -> list:
    """自分で確かめます。落ちた所を 1 行ずつ返します（空なら通りました）。"""
    bad = []
    again = fix(res["text"])
    if again["text"] != res["text"] or again["changed"] or again["added"]:
        bad.append("もう 1 回かけると結果が変わる")
    allowed = {name for name, _ in res["stuck"]}
    left = [i for i in sr.stale_items(res["text"], True) if i not in allowed] if res["routine"] else []
    if left:
        bad.append("直した文に古い形が残っている（" + "、".join(left) + "）")
    lost = (kept_in_order(clean(text.split("\n")), res["text"].split("\n"))
            or kept_in_order(clean(SENTENCE.findall(text)), SENTENCE.findall(res["text"])))
    if lost:
        bad.append("古い形に当たらない行か文が変わった（" + lost[0].strip()[:40] + "）")
    return bad


def report(res: dict, bad: list, trigger_id: str = "", where: str = "") -> str:
    lines = [f"読んだ文: {where}"] if where else []
    for old, new in res["changed"]:
        lines += ["- " + old, "+ " + (new if new is not None else "（消した。今の文が前にある）")]
    lines += ["+ 足した行: " + a for a in res["added"]]
    lines += ["= 当てない文（今の決まりを書いている）: " + k for k in res["kept"]]
    lines += [f"! 直せない文（{name}）: {s}" for name, s in res["stuck"]]
    count = f"替えた文 {len(res['changed'])}、足した行 {len(res['added'])}、当てない文 {len(res['kept'])}"
    if bad:
        lines.append("❌ 自分の確かめに落ちたので、全文を出さない: " + "。".join(bad))
    elif not res["routine"]:
        lines.append("✅ long-dev・auto-dev のルーティンの文ではないので、替えていない（ほかのルーティンには、そのルーティンの決まりがある）")
    elif res["stuck"]:
        lines.append(f"❌ 直せない文が {len(res['stuck'])} つ残った（上の ! の行。手で今の決まりに書き直す）。ほかは直してある。{count}")
    elif not (res["changed"] or res["added"]):
        lines.append("✅ 替える所は無い。古い決まりは残っていない")
    else:
        lines.append(f"✅ {count}。古い決まりは残っていない。もう 1 回かけても同じ。ほかの行は変えていない")
        lines.append("次: この全文を update_trigger の prompt に渡す" + (f"（trigger_id: {trigger_id}）" if trigger_id else ""))
    return "\n".join(lines)


def transcript() -> str:
    """この会話の記録の場所を返します。プロジェクトのディレクトリの名前から作ったディレクトリの、いちばん新しい .jsonl です。"""
    roots = {os.environ.get("CLAUDE_PROJECT_DIR") or "", os.getcwd()}
    found = []
    for root in filter(None, roots):
        d = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(root))
        found += list(d.glob("*.jsonl")) if d.is_dir() else []
    return str(max(found, key=lambda p: p.stat().st_mtime)) if found else ""


def last_routine(path: str = ""):
    """この会話に届いた古い文を (文, ルーティンの ID, どこから読んだか) で返します。フックが残した控えが先で、無ければ会話の記録のこのターンです。"""
    if not path:
        notes = sorted(sr.state_dir().glob("last-*.json"), key=lambda p: p.stat().st_mtime) if sr.state_dir().is_dir() else []
        if notes and time.time() - notes[-1].stat().st_mtime <= LAST_HOURS * 3600:
            try:
                rows = json.loads(notes[-1].read_text(encoding="utf-8")).get("routines") or []
            except (OSError, ValueError):
                rows = []
            if rows:
                return str(rows[0].get("text") or ""), str(rows[0].get("trigger_id") or ""), "フックの控え"
        path = transcript()
    if not path or not os.path.isfile(path):
        return "", "", ""
    import stale_routine_gate as gate  # 会話の記録の読み方は、Stop のフックと同じ物を使います
    rows = sr.found(gate.scan(gate.turn_rows(path))["texts"])["routines"]
    return (rows[0]["text"], rows[0]["trigger_id"], "会話の記録") if rows else ("", "", "")


def main() -> int:
    ap = argparse.ArgumentParser(description="ルーティンの文に残った古い決まりの文だけを、今の決まりの文に替える")
    ap.add_argument("file", nargs="?", help="ルーティンの文のファイル。- は標準入力")
    ap.add_argument("--last", action="store_true", help="この会話に届いた古い文を直す")
    ap.add_argument("--transcript", default="", help="--last で読む会話の記録（控えを使わない）")
    ap.add_argument("--out", default="", help="直した全文を書くファイル（差分は標準出力に出す）")
    ap.add_argument("--check", action="store_true", help="全文を出さず、差分と結果の行だけを出す")
    a = ap.parse_args()
    trigger_id = where = ""
    if a.last:
        text, trigger_id, where = last_routine(a.transcript)
        if not text:
            print("❌ この会話に届いた古いルーティンの文が見つからない。文をファイルに書いて、routine_fix.py <ファイル> で渡す", file=sys.stderr)
            return 2
    elif a.file == "-":
        text = sys.stdin.read()
    elif a.file and os.path.isfile(a.file):
        text = Path(a.file).read_text(encoding="utf-8")
    else:
        print("❌ ルーティンの文が無い。routine_fix.py <ファイル>、routine_fix.py -（標準入力）、routine_fix.py --last のどれかで渡す", file=sys.stderr)
        return 2
    res = fix(text)
    bad = problems(text, res)
    note = report(res, bad, trigger_id, where)
    if bad:
        print(note, file=sys.stderr)
        return 2
    if a.out:
        Path(a.out).write_text(res["text"], encoding="utf-8")
        print(note)
        print(f"全文: {a.out}")
    elif a.check:
        print(note)
    else:
        sys.stdout.write(res["text"])
        sys.stdout.flush()
        print(("" if res["text"].endswith("\n") else "\n") + note, file=sys.stderr)
    return 1 if res["stuck"] else 0


if __name__ == "__main__":
    sys.exit(main())
