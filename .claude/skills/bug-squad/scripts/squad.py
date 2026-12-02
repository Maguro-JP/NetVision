#!/usr/bin/env python3
"""バグの帳簿（docs/reports/bugs.md）の 1 件に 1 本の担当を着けるための道具。

ユーザーの決まり: 不具合やバグの直しは確実に、そしてスピードで。一事象につき一人の担当を着けて直させる。
親が 1 件ずつ順に直すと、件数の分だけ待たせる。1 件に 1 本の担当（Agent ツールのエージェント）を並列で立てれば、
いちばん遅い 1 件の時間で全部がそろう。帳簿の読み書きは bug-first の bugs.py を使い、ここでは担当の欄だけを持つ。

使い方:
  squad.py --open                     未修正・修正中の一覧（担当の欄つき）
  squad.py --prompts [--base BRANCH]  担当の無い未修正の各件に、1 行の JSON {"id","重さ","題","prompt"}
  squad.py --assign B-NNN <担当名>    その節に「- 担当: <名>（<日本時間>）」を書く。既に担当があれば書かずに 1 で終わる
  squad.py --check                    致命的か重いの未修正で担当の無い物を 1 件 1 行で出し、あれば 1 で終わる
  どれも --root DIR で帳簿のあるリポジトリの根を指せる（デフォルトは git の根）
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
BUG_FIRST = SKILL.parent / "bug-first" / "scripts"
sys.path.insert(0, str(BUG_FIRST))
try:
    import bugs  # noqa: E402  帳簿の形と読み書きは bug-first の 1 か所に置く
except ImportError:  # bug-first が無いリポジトリでは、帳簿の形が分からない
    bugs = None

FIELD = "担当"
ORDER = {"致命的": 0, "重い": 1, "軽い": 2}


def _need_bug_first() -> None:
    if bugs is None:
        print("bug-first（帳簿の bugs.py）がありません。bug-squad は bug-first の帳簿の上で動きます", file=sys.stderr)
        sys.exit(2)


def owner_of(text: str) -> dict:
    """帳簿の文から、節の番号ごとの担当の欄。HTML のコメントの中（ひな形の見本）は bugs._parts が飛ばす。"""
    out = {}
    for part in bugs._parts(text):
        m = re.match(r"## +(B-\d+)", part)
        if m:
            v = re.search(rf"^- {FIELD}[:：][ \t]*(.*)$", part, re.MULTILINE)
            out[m.group(1)] = v.group(1).strip() if v else ""
    return out


def load(root: Path) -> list:
    """帳簿の節に、担当の欄を足した列。帳簿が無ければ空。"""
    try:
        text = (root / bugs.FILE).read_text(encoding="utf-8")
    except OSError:
        return []
    owners = owner_of(text)
    rows = bugs.parse(text)
    for b in rows:
        b[FIELD] = owners.get(b["id"], "")
    return rows


def unfixed(b: dict) -> bool:
    """未修正か。状態の欄が空や書き損じの節も未修正に数える（bugs.is_open と同じく、黙って抜けるより数え過ぎる方が安全）。"""
    return bugs.is_open(b) and not b["状態"].startswith(("修正中", "確認待ち"))


def heavy(b: dict) -> bool:
    """致命的か重いか。重さの欄が空や書き損じの節は、迷ったら重い側（bug-first の 4）に倒す。"""
    return not b["重さ"].startswith("軽い")


def unassigned(rows: list) -> list:
    """担当の無い未修正。重さの順（致命的が先）。"""
    def rank(b: dict) -> tuple:
        # 重さが書き損じの節は、重いの位置に並べる
        return next((v for k, v in ORDER.items() if b["重さ"].startswith(k)), 1), b["id"]

    return sorted((b for b in rows if unfixed(b) and not b[FIELD]), key=rank)


def missing(rows: list) -> list:
    """フックと --check が止める物。担当の無い、致命的か重いの未修正。"""
    return [b for b in unassigned(rows) if heavy(b)]


def _git(root: Path, *args) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def default_branch(root: Path) -> str:
    """origin の既定のブランチ。分からなければ main。"""
    ref = _git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return ref.split("/", 1)[1] if ref.startswith("origin/") else "main"


def checks(root: Path, start: str) -> list:
    """そのリポジトリにある検査のコマンド。無い物は書かない（担当が存在しない物を探して止まらないように）。"""
    found = []
    if (root / "scripts" / "validate.sh").is_file():
        found.append("./scripts/validate.sh")
    for rel, cmd in ((".claude/skills/code-check/scripts/code_check.py", f"python3 .claude/skills/code-check/scripts/code_check.py --diff {start}"),
                     (".claude/skills/secret-leak-check/scripts/scan.py", "python3 .claude/skills/secret-leak-check/scripts/scan.py --diff"),
                     (".claude/skills/content-audit/scripts/audit.py", "python3 .claude/skills/content-audit/scripts/audit.py --diff")):
        if (root / rel).is_file():
            found.append(cmd)
    return found


def prompt_for(b: dict, root: Path, base: str = "") -> str:
    """担当がそのまま使える全文。再現、原因、再現のテストを先に、最小の修正、検査、push、帳簿の書き戻し。"""
    bid = b["id"]
    date = datetime.now(bugs.JST).strftime("%Y%m%d")
    branch = f"claude/FIX-{bid.lower()}-{date}"
    if base:
        start, why = f"origin/{base}", f"親が指定した {base} ブランチから切ります"
    elif b["重さ"].startswith("致命的"):
        main = default_branch(root)
        start, why = f"origin/{main}", f"{main} ブランチから切ります（致命的なので、修正版を出せるように。bug-first の 5 の 3）"
    else:
        start, why = "HEAD", "今の HEAD（親の作業の上）から切ります"
    fetch = f"git fetch origin {start.split('/', 1)[1]} && " if start.startswith("origin/") else ""
    found = checks(root, start)
    run = "、".join(f"`{c}`" for c in found) if found else "このリポジトリのテストと lint"
    ledger = root / bugs.FILE
    tool = Path(bugs.__file__).resolve()
    repro = b["再現の手順"] or "帳簿に書いてありません。症状から手順を作り、最初に動かして確かめます"
    lines = [
        f"バグ {bid}「{b['title']}」の担当です。親のセッションから、この 1 件だけを任されています。",
        "ほかのバグや別の作業には手を出しません。セッションやルーティンを作らず、Agent も立てず、質問しません。PR は作りません。",
        "推測で直しません。根拠が取れずに決められないことは、最後の報告に書きます。",
        "",
        f"帳簿（{ledger} の {bid}）:",
        f"- 重さ: {b['重さ'] or '書いてありません'}",
        f"- 症状: {b['症状'] or b['title']}",
        f"- 再現の手順: {repro}",
        f"- 知った所: {b['知った所'] or '書いてありません'}",
        "",
        "手順（bug-first の 5 の 4〜6 と同じ順番です。飛ばしません）:",
        f"0. 作業のブランチを{why}。`{fetch}git switch -c {branch} {start}`",
        "1. 再現します。再現の手順を動かし、症状が出ることを出力で見ます。再現できないときは直さず、試したことと足りない情報（版、環境、手順、データ）を最後の報告に書いて終えます",
        "2. 原因を探します。出力とコードから原因の場所を特定します。推測で済ませず、根拠（ファイルと行、出力）を最後の報告に書きます",
        "3. 再現するテストを先に書き、動かして落ちるのを見ます。落ちた理由がバグそのものであることを出力で確かめます（import の誤りや準備の失敗で落ちたテストは再現ではありません）",
        ("4. 最小の修正をします。原因を直し、症状を隠す手当て（例外の握りつぶし、再試行で包む、機能を外す、テストを弱める）で終えません。"
         "ついでの整理、名前の変更、関係の無い変更を混ぜません。気づいた別の不具合は直さず、最後の報告に書きます"),
        f"5. 検査します。3 のテストが通ること、テスト一式が通ること、1 の再現の手順で症状が出なくなったことを出力で見ます。そのあと、{run} を通します",
        (f"6. コミットして push します。コミットメッセージの先頭は「FIX {bid}: <何を直したか 1 行>」にし、リポジトリの CLAUDE.md の決まり（public での書き方、末尾の行）に従います。"
         f"`git push origin HEAD:refs/heads/{branch}` で push します。force push はしません"),
        (f"7. 帳簿の状態を書き戻します。終わったときに 1 回だけ `python3 {tool} --root {root} --set {bid} --state 確認待ち --commit <コミット>` を動かします。"
         "このパスが無い環境では、書き戻す内容を最後の報告の 1 行目に書きます。再現できなかったときは状態を変えません"),
        "",
        f"最後の報告（親が取り込みます）: ブランチ {branch} とコミット、原因、動かしたコマンドと結果（通った・落ちた）、動かしていない物、気づいた別の不具合を短く書きます。",
    ]
    return "\n".join(lines)


def assign(root: Path, bug_id: str, name: str):
    """担当を書く。(終了コード, 文)。既に担当がある節は上書きしない（同じ件に 2 本を着けない）。"""
    rows = {b["id"]: b for b in load(root)}
    b = rows.get(bug_id)
    if b is None:
        return 1, f"{bug_id} の節が {bugs.FILE} にありません"
    if b[FIELD]:
        return 1, f"{bug_id} には担当がいます（{b[FIELD]}）。同じ件に 2 本を着けません"
    name = re.sub(r"\s+", " ", name).strip()
    if not name:
        return 2, "担当名が空です"
    bugs.set_fields(root, bug_id, {FIELD: f"{name}（{bugs.now()}）"})
    return 0, f"{bug_id} の担当を {name} にしました: {bugs.FILE}"


def line(b: dict) -> str:
    return f"{b['id']}  {b['重さ'] or '重さなし':<4} {b['状態'] or '状態なし':<5} {b[FIELD] or '担当なし'}  {b['title']}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--prompts", action="store_true")
    ap.add_argument("--assign", nargs=2, metavar=("B-NNN", "担当名"))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--base", default="", help="--prompts の担当が切る元のブランチ（デフォルトは、致命的は main ブランチ、ほかは今の HEAD）")
    ap.add_argument("--root")
    a = ap.parse_args()
    _need_bug_first()
    root = bugs.root_of(a.root)

    if a.assign:
        code, msg = assign(root, a.assign[0], a.assign[1])
        print(msg, file=sys.stderr if code else sys.stdout)
        return code
    rows = load(root)
    if a.prompts:
        for b in unassigned(rows):
            print(json.dumps({"id": b["id"], "重さ": b["重さ"], "題": b["title"], "prompt": prompt_for(b, root, a.base)}, ensure_ascii=False))
        return 0
    if a.check:
        bad = missing(rows)
        for b in bad:
            print(line(b))
        return 1 if bad else 0
    if a.open:
        for b in rows:
            if bugs.is_open(b) and not b["状態"].startswith("確認待ち"):
                print(line(b))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
