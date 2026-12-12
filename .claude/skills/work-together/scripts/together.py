#!/usr/bin/env python3
"""複数の AI や人が同時に作業するときの、作業の宣言と、だれが動いているかの一覧。

同じリポジトリで、2 つの AI が同じファイルを同時に直すと、あとから出した方の PR が重なり（merge conflict）、
片方の作業が無駄になるか、相手の変更を消す。始める前に「今、何を、どのファイルで、いつまで」を見せ合えば、重ならない。
宣言の置き場は、handoff-talk の専用のブランチ（claims/）。どのツールの AI も、git だけで読み書きできる。
宣言は、止める鍵ではない（相手のフックが、そのファイルを書く前に 1 回知らせるだけ）。期限が切れると、自動で消えた扱いになる
（止まったセッションの宣言が、ほかの作業をいつまでも止めないため）。

使い方:
  together.py who [--fetch] [--hours 2]       ほかの AI の宣言、同じ作業の木のほかのアクター、この N 時間に動いたブランチ、作業の木
  together.py claim "<何をするか>" [--paths <パスの模様> …] [--hours 4] [--no-push]
                                              作業を宣言する。ほかの AI の、生きている宣言と重なれば、宣言せずに終了コード 3
  together.py release [<ID>]                  自分の宣言を外す（ID が無ければ、自分の生きている宣言の全部）
  together.py claims [--all]                  生きている宣言の一覧（--all は、切れた物と外した物も）
  together.py check <パス> …                  そのパスを、ほかの AI が宣言しているか（していれば、終了コード 3 と 1 行）
  together.py mine <パス> …                   自分が変えていない変更に見えるファイルを、中身を読んだうえで、自分の物と宣言する
                                              （控えるのはフック。このコマンドは、差分の量を出す）
  どれも --root DIR、--session ID、--from 名乗り を取る（名乗りは handoff-talk と同じ）

終了コード: 0 は済んだ。2 は、使い方の誤りと、載せられない文。3 は、ほかの AI の宣言と重なった、または push できなかった。
public と、公開の範囲が分からないリポジトリでは、宣言の文とパスを、handoff-talk と同じ検査（非公開の名前、秘密）に通す。
"""

import argparse
import os
import re
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import wtlib  # noqa: E402

WHAT_MAX = 80
PATH_OK = re.compile(r"^[A-Za-z0-9_.*?\[\]/@+-]+$")


def fail(msg: str, code: int = 2) -> int:
    print(msg, file=sys.stderr)
    return code


def line(c: dict, st) -> str:
    where = "、".join(c["paths"]) or "場所の指定なし"
    return f"{c.get('from')}「{c.get('what')}」（{where}。{st.jst(c['until'], '%m-%d %H:%M')} まで。ID {c.get('id')}）"


def loses(mine: dict, all_claims: list):
    """自分の宣言より先に出ていた、重なる、生きている宣言。無ければ None。
    2 つの AI が同時に宣言すると、どちらも相手を見ずに書ける。書いたあとに読み直して、先の方（時刻、同じなら ID）を残す。"""
    for c in all_claims:
        if c.get("id") == mine["id"] or not c["live"] or c.get("from") == mine["from"]:
            continue
        if mine["paths"] and c["paths"] and wtlib.overlap(mine["paths"], c["paths"]) and (c["ts"], str(c.get("id"))) < (mine["ts"], mine["id"]):
            return c
    return None


def write_released(st, root, c: dict, do_push: bool = True):
    meta = {"id": c.get("id"), "from": c.get("from"), "role": c.get("role") or "session", "repo": c.get("repo") or "", "what": c.get("what") or "",
            "paths": ", ".join(c["paths"]), "at": c.get("at") or "", "ts": int(c["ts"]), "until": int(st.now()), "state": "外した"}
    return st.publish(root, {c["path"]: st.render(meta, c.get("body") or "")}, f"claim: {c.get('from')} が外した", do_push=do_push)


def cmd_claim(a, st, root, me) -> int:
    what = st.clean(a.what)
    if not what or len(what) > WHAT_MAX:
        return fail(f"何をするかは、1〜{WHAT_MAX} 文字の 1 行")
    paths = [wtlib.norm(p) for p in (a.paths or []) if wtlib.norm(p)]
    if len(paths) > 10 or any(not PATH_OK.match(p) or ".." in p for p in paths):
        return fail("パスの模様は 10 個まで。リポジトリの根からの相対で、英数字と . _ - / * ? [ ] だけ")
    if not 0 < a.hours <= wtlib.CLAIM_MAX_HOURS:
        return fail(f"長さは、0 より大きく {wtlib.CLAIM_MAX_HOURS} 時間まで（長い作業は、切れる前に宣言し直す）")
    if not a.no_fetch:
        st.fetch(root)
    for c in wtlib.claims(root, st):
        if c["live"] and c.get("from") != me["name"] and paths and c["paths"] and wtlib.overlap(paths, c["paths"]):
            return fail(f"❌ 宣言: ほかの AI の宣言と重なっている: {line(c, st)}。同じ所を同時に変えない。"
                        "別の作業を先にするか、連絡する（handoff-talk の talk.py）", 3)
    strict = st.visibility(root) != "private"
    guard, why = st.text_guard(root, strict)
    if why:
        return fail(f"宣言しない: public か、公開の範囲が分からないリポジトリで、非公開の名前の一覧を作れない（{why}）。"
                    "名前を検査できない文は、公開のブランチに載せない")
    hits = guard(f"{what}\n{' '.join(paths)}\n{a.note}")
    if hits:
        return fail("宣言しない: 文かパスが検査に当たった（" + "、".join(hits[:4]) + "）。その箇所を外して宣言し直す")
    now, ident = st.now(), uuid.uuid4().hex[:8]
    meta = {"id": ident, "from": me["name"], "role": me.get("role") or "session", "repo": st.repo_name(root), "what": what,
            "paths": ", ".join(paths), "at": f"{st.jst(now)}（日本時間）", "ts": int(now), "until": int(now + a.hours * 3600), "state": "作業中"}
    path = f"claims/{me['name']}-{ident}.md"
    try:
        _, ok, why = st.publish(root, {path: st.render(meta, a.note)}, f"claim: {me['name']} が宣言した", do_push=not a.no_push)
    except st.StoreError as x:
        return fail(f"❌ 宣言: 書けない（{x}）", 3)
    if not ok and not a.no_push:
        return fail(f"❌ 宣言: push できない（{why}）。ほかの AI には見えていない。手元に残した（handoff-talk の talk.py sync で送り直す）", 3)
    mine = dict(meta, paths=paths, ts=float(meta["ts"]), path=path, body=a.note, live=True)
    first = loses(mine, wtlib.claims(root, st))
    if first is not None:
        try:
            write_released(st, root, mine, do_push=not a.no_push)
        except st.StoreError:
            pass
        return fail(f"❌ 宣言: 同時に出た、先の宣言と重なったので、取り下げた: {line(first, st)}。別の作業を先にするか、連絡する", 3)
    print(f"✅ 宣言: {what}（{'、'.join(paths) or '場所の指定なし'}。{st.jst(meta['until'], '%m-%d %H:%M')} まで。ID {ident}）。"
          f"終わったら together.py release {ident}")
    return 0


def cmd_release(a, st, root, me) -> int:
    st.fetch(root)
    mine = [c for c in wtlib.claims(root, st) if c["live"] and c.get("from") == me["name"] and (not a.id or c.get("id") == a.id)]
    if not mine:
        print("宣言: 外す物は無い（自分の、生きている宣言が無い）")
        return 0
    for c in mine:
        try:
            _, ok, why = write_released(st, root, c)
        except st.StoreError as x:
            return fail(f"❌ 宣言: 書けない（{x}）", 3)
        if not ok:
            return fail(f"❌ 宣言: push できない（{why}）。手元では外した（handoff-talk の talk.py sync で送り直す）", 3)
    print(f"✅ 宣言: {len(mine)} 件を外した")
    return 0


def cmd_claims(a, st, root, me) -> int:
    if not a.no_fetch:
        st.fetch(root)
    rows = [c for c in wtlib.claims(root, st) if a.all or c["live"]]
    if not rows:
        print("宣言: 生きている宣言は無い")
        return 0
    for c in rows:
        mark = "自分" if c.get("from") == me["name"] else "ほか"
        state = "作業中" if c["live"] else ("外した" if c.get("state") == "外した" else "期限切れ")
        print(f"{mark}  {state}  {line(c, st)}")
    return 0


def cmd_check(a, st, root, me) -> int:
    live = [c for c in wtlib.claims(root, st) if c["live"] and c.get("from") != me["name"] and c["paths"]]
    hit = []
    for p in a.paths:
        rel = os.path.relpath(os.path.realpath(p if os.path.isabs(p) else os.path.join(os.getcwd(), p)), os.path.realpath(str(root)))
        hit += [f"{rel}: {line(c, st)}" for c in live if wtlib.covers(c["paths"], rel)]
    if hit:
        return fail("❌ 宣言: ほかの AI が宣言している: " + " ／ ".join(hit[:3]), 3)
    print("宣言: ほかの AI の宣言と重なっていない")
    return 0


def cmd_who(a, st, root, me) -> int:
    top = wtlib.top_of(root) or str(root)
    if a.fetch:
        if wtlib.git(top, "fetch", "--quiet", "--prune", st.remote_name(top) or "origin", timeout=60)[0] != 0:
            print("❌ 取りに行けない（リモートの今の様子は、前に取った時点の物）", file=sys.stderr)
        st.fetch(top)
    live = [c for c in wtlib.claims(top, st) if c["live"]]
    print(f"作業の宣言（生きている物 {len(live)} 件）:")
    for c in live:
        print(f"  {'自分' if c.get('from') == me['name'] else 'ほか'}  {line(c, st)}")
    actor = wtlib.Actor(top, re.sub(r"[^A-Za-z0-9_-]", "", a.session or os.environ.get("CLAUDE_CODE_SESSION_ID") or "")[:80] or "none")
    others = actor.others()
    print(f"同じ作業の木で、この {wtlib.ACTIVE // 60} 分に動いたほかのアクター: {len(others)} 個")
    since = int(time.time() - a.hours * 3600)
    rc, out = wtlib.git(top, "for-each-ref", "--sort=-committerdate", "--format=%(refname) %(committerdate:unix)", "refs/remotes", timeout=20)
    moved = []
    for row in out.splitlines() if rc == 0 else []:
        ref, _, t = row.rpartition(" ")
        if not t.isdigit() or int(t) < since or ref.endswith("/HEAD") or "handoff-talk" in ref:
            continue  # refs/remotes/origin/HEAD は、ブランチではなく、デフォルトのブランチを指す印（短い名前にすると origin になり、見分けられない）
        ref = ref[len("refs/remotes/"):] if ref.startswith("refs/remotes/") else ref
        n = wtlib.git(top, "rev-list", "--count", f"--since={since}", ref, timeout=20)[1].strip()
        moved.append(f"{ref}（{n or '?'} 件、最後は {st.jst(int(t), '%H:%M')}）")
    print(f"この {a.hours:g} 時間に動いたブランチ（前に取った時点。--fetch で取り直す）: " + ("、".join(moved[:8]) if moved else "無い"))
    rc, out = wtlib.git(top, "worktree", "list", "--porcelain", timeout=20)
    trees = [ln.split(" ", 1)[1] for ln in out.splitlines() if ln.startswith("worktree ")] if rc == 0 else []
    print(f"作業の木: {len(trees)} 個" + (f"（ほかに {len(trees) - 1} 個。人や AI の作業の木には触らない）" if len(trees) > 1 else ""))
    return 0


def cmd_mine(a, st, root, me) -> int:
    top = wtlib.top_of(os.getcwd()) or str(root)
    rc, out = wtlib.git(top, "diff", "--stat", "HEAD", "--", *a.paths, timeout=30)
    print(out.rstrip() or "差分は無い（追跡していないファイルか、変更が無い）")
    print("自分の物として控えるのは、フック（together_gate.py）。この呼び出しのあとから、git add と、戻す操作が、これらのファイルを自分の物として扱う。"
          "中身を読んでいない物は、宣言しない")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="作業の宣言と、だれが動いているかの一覧（work-together）")
    ap.add_argument("--root", default="")
    ap.add_argument("--session", default="")
    ap.add_argument("--from", dest="as_name", default="", metavar="名乗り")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("who")
    p.add_argument("--fetch", action="store_true")
    p.add_argument("--hours", type=float, default=2)
    p = sub.add_parser("claim")
    p.add_argument("what")
    p.add_argument("--paths", nargs="*", default=[])
    p.add_argument("--hours", type=float, default=wtlib.CLAIM_HOURS)
    p.add_argument("--note", default="")
    p.add_argument("--no-push", action="store_true")
    p.add_argument("--no-fetch", action="store_true")
    p = sub.add_parser("release")
    p.add_argument("id", nargs="?", default="")
    p = sub.add_parser("claims")
    p.add_argument("--all", action="store_true")
    p.add_argument("--no-fetch", action="store_true")
    p = sub.add_parser("check")
    p.add_argument("paths", nargs="+")
    p = sub.add_parser("mine")
    p.add_argument("paths", nargs="+")
    a = ap.parse_args(argv)
    st = wtlib.store()
    if st is None:
        return fail("handoff-talk が入っていない（作業の宣言の置き場は、handoff-talk の専用のブランチ）。skill-sync でスキルを入れる")
    root = st.find_root(a.root)
    if not st.is_repo(root):
        return fail(f"git のリポジトリではない: {root}")
    try:
        me = st.whoami(root, a.session, a.as_name)
    except st.StoreError as x:
        return fail(str(x))
    return {"who": cmd_who, "claim": cmd_claim, "release": cmd_release, "claims": cmd_claims, "check": cmd_check, "mine": cmd_mine}[a.cmd](a, st, root, me)


if __name__ == "__main__":
    sys.exit(main())
