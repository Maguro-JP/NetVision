#!/usr/bin/env python3
"""UserPromptSubmit フック: ユーザーの指示と訂正を保持し、毎ターン差し込む。

CLAUDE.md やスキルに書いた決まりは、長い会話や圧縮のあとで効かなくなる。
ユーザーがこのセッションで言ったことも同じで、数ターン後には自分の判断が上に来てしまう。
そこで、指示や訂正らしい一言だけをファイルに残し、毎ターン差し込む。
訂正の合図があったターンには、認めて言われた通りに直す手順を差し込む。

指示ごとに、実装が済んだかを持つ。新しい 3 件だけを残す形では、4 件目の指示が来たときに、実装していない指示を忘れた。
実装していない指示は、済みにするまで残し、差し込みの先頭に「（未実装）」を付けて並べる。
済みにし忘れると未実装が溜まるので、do_gate.py が実装の跡のあるターンに残したマーク（ask）があれば、次のターンに 1 回だけ「済んだか」を聞く。

引数があるときだけ、CLI として動く（標準入力を読まない）。
  directives.py --open                 実装していない指示を「番号 文」で 1 行ずつ出す。無ければ何も出さず、終了コード 1
  directives.py --done <番号か、文の頭>  済みにする。当たらなければ 1、文の頭が 2 件以上に当たれば、どれも済みにせず 2
  directives.py --list                 全部を「番号 未実装か済み 文」で出す
  --session <id> で、読むセッションを選ぶ。無ければ環境変数 CLAUDE_CODE_SESSION_ID のセッション、それも無ければ、今の場所で使われた一番新しいファイル

環境変数:
  FOLLOW_INSTRUCTIONS_OFF=1      フックを止める（CLI は動く）
  FOLLOW_INSTRUCTIONS_STATE=dir  保持先（既定は ~/.claude/state/follow-instructions）
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

KEEP = 3          # 差し込む件数と、残しておく済みの件数。多いと毎ターンの無駄になる
OPEN_MAX = 30     # 残しておく未実装の件数。これを超えたら古い順に落とす（30 は私の推測）
MAX_LEN = 80      # 1件の長さ
PASTE_LEN = 400   # これより長い一言は貼り付けとみなして保持しない

# 訂正の合図。「直して」「改善して」は普通の依頼にも多いので入れない
CORRECTION = re.compile(
    r"違う|ちがう|やめて|やめろ|勝手に|言った(?:通り|とおり|のに|だろ|でしょ|はず)|言ってる|言ってない"
    r"|聞いて(?:ない|いない|た\?|たか)|聞け|聞かない|それじゃない|そうじゃない|じゃなくて|ではなくて"
    r"|戻して|元に戻|しないで|するな|使うな|やるな|書くな|禁止|またか|また同じ|何度も|何回|何度"
    r"|イライラ|優先しない|従わ|改めない|貫く|センスがない|頼んでない|余計な"  # content-audit: ignore（検出語の一覧）
)
# 指示の合図。質問だけの一言は保持しない
DIRECTIVE = re.compile(
    r"[てで](?:ください|下さい|くれ|ね|よ|ほしい|欲しい)?$|[ろせ]$|すること|必ず|常に|毎回|今後|これから|以後|次から"
    r"|だけに|のみ|以外|使わない|しない|にして|で統一|優先|最初に|先に|お願い|頼む|にしろ|やめ"
)
SYSTEMISH = re.compile(r"^\s*<|wake reason|task-notification|SYSTEM NOTIFICATION|This session is being continued")
# 1つの塊（空白か句点で切る）が指示で終わる形。「〜しろ」「〜して」「〜するな」「〜で」
IMPERATIVE = re.compile(r"(?:しろ|せよ|やれ|やめろ|なさい|ください|下さい|くれ|しとけ|とけ|すること|ように|して|で|な|[ろけせてねめれげべ])$")


def state_path(session_id: str) -> Path:
    base = os.environ.get("FOLLOW_INSTRUCTIONS_STATE")
    root = Path(base) if base else Path.home() / ".claude" / "state" / "follow-instructions"
    root.mkdir(parents=True, exist_ok=True)
    sid = re.sub(r"[^A-Za-z0-9_-]", "", session_id or "") or "default"
    return root / f"{sid}.json"


def load(path: Path) -> dict:
    """保存の形は {"turns", "cwd", "ask", "entries": [{"n", "t", "c", "ts", "done", "done_ts", "asked"}]}。
    ask は、do_gate.py が残すマーク（実装の跡があって通ったターンの、未実装のままの指示の番号）。asked は、その指示をもう聞いたか。
    done の無い古い形の指示は、実装していない物として読む（済んだかどうかが分からないので、忘れない側に倒す）。"""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = None
    if not isinstance(d, dict):
        return {"turns": 0, "entries": []}
    if not isinstance(d.get("turns"), int):
        d["turns"] = 0
    rows = d.get("entries")
    d["entries"] = [e for e in rows if isinstance(e, dict) and isinstance(e.get("t"), str)] if isinstance(rows, list) else []
    return d


def save(path: Path, st: dict) -> bool:
    try:
        path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return False
    return True


def is_done(e: dict) -> bool:
    return bool(e.get("done"))


def trim(entries: list) -> list:
    """残す指示。未実装は済むまで残し、済みは新しい KEEP 件だけにする。"""
    opened = [e for e in entries if not is_done(e)][-OPEN_MAX:]
    done = [e for e in entries if is_done(e)][-KEEP:]
    return sorted(opened + done, key=lambda e: e.get("n", 0))


def shown(entries: list):
    """(差し込む指示, 差し込みに入らなかった未実装の数)。未実装が先で、それぞれ新しい順。"""
    opened = [e for e in reversed(entries) if not is_done(e)]
    done = [e for e in reversed(entries) if is_done(e)]
    return (opened + done)[:KEEP], max(0, len(opened) - KEEP)


def label(e: dict) -> str:
    return f"{e.get('n', 0)}{'（済み）' if is_done(e) else '（未実装）'}{'（訂正）' if e.get('c') else ''}{e['t']}"


def classify(prompt: str):
    """(保持するか, 訂正か)。"""
    if not prompt or SYSTEMISH.search(prompt) or len(prompt) > PASTE_LEN:
        return False, False
    correction = bool(CORRECTION.search(prompt))
    if correction:
        return True, True
    if prompt.rstrip().endswith(("?", "？")):
        return False, False
    return bool(DIRECTIVE.search(prompt)), False


def count_directives(prompt: str) -> int:
    """空白か句点で切った塊のうち、指示の形で終わるものの数。一部だけやって残りを落とすのを防ぐため。"""
    parts = [p for p in re.split(r"[\s。]+", prompt) if p]
    return sum(1 for p in parts if IMPERATIVE.search(p))


def main() -> int:
    if os.environ.get("FOLLOW_INSTRUCTIONS_OFF") == "1":
        return 0
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    prompt = re.sub(r"\s+", " ", (data.get("prompt") or "")).strip()
    if SYSTEMISH.search(prompt):
        return 0  # 通知のターンには何も差し込まない
    path = state_path(data.get("session_id") or "")
    st = load(path)
    st["turns"] += 1
    ask = st.pop("ask", None)  # 聞くのは 1 回だけ。下の save で、マークを消した形を書く
    if isinstance(data.get("cwd"), str):
        st["cwd"] = data["cwd"]  # CLI が、セッションの ID の無い環境で、今の場所のファイルを選ぶのに使う
    keep, correction = classify(prompt)
    if keep:
        st["entries"].append({"n": st["turns"], "t": prompt[:MAX_LEN], "c": correction, "ts": int(time.time()), "done": False, "done_ts": 0})
        st["entries"] = trim(st["entries"])
    save(path, st)

    lines = []
    if correction:
        lines.append(
            "訂正を受けた。1文で認める。言われた通りに直し、自分の案を混ぜない。理由と言い訳を書かない。"
            "直したものを ↩ で出す。代案は直したあとに ❓ で1行だけ（follow-instructions）。"
        )
        k = sum(1 for e in st["entries"] if e.get("c"))
        if k >= 2:
            lines.append(f"このセッションで訂正は {k} 回目。CLAUDE.md の「ユーザーの決めたこと」に1行足し、足したことを ↩ に書く。")
    n = count_directives(prompt) if (prompt and not SYSTEMISH.search(prompt) and len(prompt) <= PASTE_LEN) else 0
    if n >= 2:
        lines.append(f"この一言には指示が {n} 個ある。分けて並べ、それぞれに ★ か ↩ を1行ずつ返す。やらなかったものは「やっていない」と書く。")
    if ask is not None and any(e.get("n") == ask and not is_done(e) for e in st["entries"]):
        lines.append(f"前の指示（{ask}）は実装が済んだか。済んだなら directives.py --done {ask}")
    if st["entries"]:
        rows, rest = shown(st["entries"])
        opened = any(not is_done(e) for e in rows)
        # 済みにする手順は、行ごとではなく、見出しに 1 回だけ付ける（毎ターンの文字を増やさない）
        lines.append("このセッションの指示（未実装が先。済んだら directives.py --done <番号>）:" if opened else "このセッションの指示（新しい順）:")
        lines.extend(f"- {label(e)}" for e in rows)
        if rest:
            lines.append(f"ほかに未実装が {rest} 件ある（directives.py --open）")
    if lines:
        print("\n".join(lines))
    return 0


def current_file(session):
    """CLI が読むファイル。セッションが分かればそのファイルだけ（指示が無いセッションで、ほかのセッションの指示を出さない）。"""
    sid = session or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if sid:
        p = state_path(sid)
        return p if p.is_file() else None
    files = [p for p in state_path("x").parent.glob("*.json") if p.is_file()]
    here = os.path.realpath(os.getcwd())

    def used_here(p: Path) -> bool:
        cwd = load(p).get("cwd")
        if not isinstance(cwd, str) or not cwd:
            return False
        root = os.path.realpath(cwd)
        return here == root or here.startswith(root + os.sep)  # worktree は、元のリポジトリの中にある

    near = [p for p in files if used_here(p)]
    return max(near or files, key=lambda p: p.stat().st_mtime, default=None)


def find(entries: list, target: str) -> list:
    """番号か、文の頭に当たる指示。番号は済みの物にも当たる（2 回済みにしても困らない）。文の頭は未実装だけを探す。"""
    if target.isdigit():
        hit = [e for e in entries if e.get("n") == int(target)]
        if hit:
            return hit
    return [e for e in entries if not is_done(e) and e["t"].startswith(target)]


def cli(argv: list) -> int:
    ap = argparse.ArgumentParser(description="このセッションの指示の、実装が済んだかを見る・済みにする")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--open", action="store_true", help="実装していない指示を 1 行ずつ出す。無ければ終了コード 1")
    g.add_argument("--done", nargs="+", metavar="番号か文の頭", help="済みにする")
    g.add_argument("--list", action="store_true", help="全部を出す")
    ap.add_argument("--session", help="セッションの ID（デフォルトは CLAUDE_CODE_SESSION_ID）")
    args = ap.parse_args(argv)
    path = current_file(args.session)
    st = load(path) if path else {"turns": 0, "entries": []}
    entries = st["entries"]
    if args.open:
        opened = [e for e in entries if not is_done(e)]
        for e in opened:
            print(f"{e.get('n', 0)} {e['t']}")
        return 0 if opened else 1
    if args.list:
        for e in entries:
            print(f"{e.get('n', 0)} {'済み' if is_done(e) else '未実装'} {e['t']}")
        return 0
    # 番号だけなら 1 つずつ、そうでなければ、空白の入った 1 つの文の頭として読む
    targets = args.done if all(a.isdigit() for a in args.done) else [" ".join(args.done)]
    marked = []
    for target in targets:
        hit = find(entries, target)
        if len(hit) > 1:
            print(f"「{target}」は {len(hit)} 件に当たる。番号で選ぶ:", file=sys.stderr)
            for e in hit:
                print(f"{e.get('n', 0)} {e['t']}", file=sys.stderr)
            return 2
        if not hit:
            print(f"「{target}」に当たる指示が無い（directives.py --list で番号を見る）", file=sys.stderr)
            return 1
        marked.append(hit[0])
    for e in marked:
        e["done"], e["done_ts"] = True, int(time.time())
    st["entries"] = trim(entries)
    if not save(path, st):
        print(f"書けない: {path}", file=sys.stderr)
        return 1
    for e in marked:
        print(f"済みにした: {e.get('n', 0)} {e['t']}")
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]) if len(sys.argv) > 1 else main())
