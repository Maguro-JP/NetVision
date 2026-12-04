#!/usr/bin/env python3
"""Ciel の CLAUDE.md の「ユーザーの決めたこと」を、対象のリポジトリの CLAUDE.md に写す。

スキルを配るたびに、同じ決まりを手で足していた（配布のたびに使い捨ての台本を書き、末尾の空行で precheck が落ちた）。
行の先頭（最初の「。」か「（」まで）を鍵にして、対象に無い行は節の末尾に足し、鍵が同じで文言が変わった行は置き換える。
対象の節にだけある行（そのリポジトリ固有の決まり）は触らない。節が無いリポジトリは触らない。

先頭の語ごと書き換えた決まりは、鍵が変わるので、そのままでは配り先に古い行が残り、新しい行が末尾に足される
（古い「必ず確認する」と新しい「毎回聞かない」が並び、配り先のセッションが古い行に従う）。そこで、古い鍵と新しい鍵の
対応（references/retired-rules.txt）を読み、古い鍵の行は新しい行に替える。新しい行が既にあれば古い行を消す。

使い方: rules_sync.py <対象のパス> [--ciel <Ciel>] [--apply]
  --apply が無ければ、足す行と置き換える行を出すだけ。終了コードは、差分があれば 1、無ければ 0
"""

import argparse
import re
import sys
from pathlib import Path

SEC = re.compile(r"^## ユーザーの決めたこと\n(.*?)(?=^## |\Z)", re.S | re.M)


def key(line: str) -> str:
    body = line[2:] if line.startswith("- ") else line
    return re.split(r"[。（]", body, 1)[0].strip()


def section(text: str):
    m = SEC.search(text)
    return m, ([l for l in m.group(1).splitlines() if l.startswith("- ")] if m else [])


TOKEN = re.compile(r"\b[a-z][a-z0-9]*-[a-z0-9-]+\b")  # vuln-watch、session-watch のようなスキルの名前


def token(line: str):
    """先頭の語の直後の（）の中にあるスキルの名前。行の先頭や本文に出る名前は、行の見分けに使わない。
    本文に出ただけの名前で探すと、先頭の語が違う別の行（そのリポジトリ固有の決まり）を、Ciel の行で上書きする。"""
    rest = line[2:] if line.startswith("- ") else line
    k = key(line)
    if not rest.startswith(k) or not rest[len(k):].startswith("（"):
        return None
    m = TOKEN.search(rest[len(k) + 1:].split("）", 1)[0])
    return m.group(0) if m else None


def load_retired(ciel_root) -> dict:
    """古い鍵から新しい鍵への対応。新しい鍵が空なら、その決まりは無くなった。ファイルが無ければ空。"""
    p = Path(ciel_root) / ".claude" / "skills" / "skill-sync" / "references" / "retired-rules.txt"
    out = {}
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=>" not in line:
            continue
        old, new = line.split("=>", 1)
        out[old.strip()] = new.strip()
    return out


def plan(ciel_md: str, target_md: str, retired=None):
    """(足す行, (古い行, 新しい行) の一覧)。先頭の語で同じ行を探し、無ければ最初に出るスキルの名前で探す（先頭の語ごと書き換わった行のため）。"""
    _, src = section(ciel_md)
    m, dst = section(target_md)
    if m is None:
        return None, None
    have = {key(l): l for l in dst}
    by_token = {}
    for l in dst:
        t = token(l)
        if t:
            by_token.setdefault(t, []).append(l)
    used = set()
    add, replace = [], []
    for l in src:
        k = key(l)
        old = have.get(k)
        if old is None:
            t = token(l)
            cands = [c for c in by_token.get(t, []) if c not in used and key(c) not in {key(x) for x in src}] if t else []
            old = cands[0] if len(cands) == 1 else None
        if old is None:
            add.append(l)
        elif old != l:
            replace.append((old, l))
        if old is not None:
            used.add(old)
    # 先頭の語ごと書き換えた決まりの古い行。新しい行がまだ無ければその場所で替え、既にあれば古い行を消す（"" に替える）
    src_by_key = {key(l): l for l in src}
    for l in dst:
        k = key(l)
        if k not in (retired or {}) or l in used or k in src_by_key:
            continue
        new = src_by_key.get(retired[k])
        if new is not None and new in add:
            add.remove(new)
            replace.append((l, new))
        else:
            replace.append((l, ""))
    return add, replace


def apply(target: Path, add, replace) -> str:
    s = target.read_text(encoding="utf-8")
    m = SEC.search(s)
    # 置き換えは節の中だけ。ファイル全体で探すと、節の外にある同文の行を先に書き換えてしまう
    body = m.group(1)
    for old, new in replace:
        if new:
            body = body.replace(old, new, 1)
        else:  # 古い決まりの行を、行ごと消す
            body = body.replace(old + "\n", "", 1) if old + "\n" in body else body.replace(old, "", 1)
    body = body.rstrip("\n")
    tail = s[m.end(1):]
    new_body = body + ("\n" + "\n".join(add) if add else "") + "\n" + ("\n" if tail.startswith("## ") or not tail else "")
    s = s[:m.start(1)] + new_body + tail
    if not s.endswith("\n"):
        s += "\n"
    s = re.sub(r"\n{3,}\Z", "\n\n", s) if tail.startswith("## ") else re.sub(r"\n{2,}\Z", "\n", s)
    target.write_text(s, encoding="utf-8")
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("target")
    ap.add_argument("--ciel", default=str(Path(__file__).resolve().parents[4]))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    target = Path(a.target) / "CLAUDE.md"
    if not target.exists():
        print("CLAUDE.md: 無い")
        return 0
    add, replace = plan((Path(a.ciel) / "CLAUDE.md").read_text(encoding="utf-8"), target.read_text(encoding="utf-8"), load_retired(a.ciel))
    if add is None:
        print("CLAUDE.md: 「ユーザーの決めたこと」の節が無いので触らない")
        return 0
    for l in add:
        print(f"  + {key(l)}")
    for old, new in replace:
        print(f"  ~ {key(new)}" if new else f"  - {key(old)}（古い決まり）")
    if not add and not replace:
        print("CLAUDE.md: 既にある")
        return 0
    if a.apply:
        apply(target, add, replace)
        gone = sum(1 for _, new in replace if not new)
        print(f"CLAUDE.md: {len(add)} 行足し、{len(replace) - gone} 行置き換えた" + (f"、古い決まりを {gone} 行消した" if gone else ""))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
