#!/usr/bin/env python3
"""バグの帳簿（docs/reports/bugs.md）の 1 件に 1 本の担当を着けるための道具。

ユーザーの決まり: 不具合やバグの直しは確実に、そしてスピードで。一事象につき一人の担当を着けて直させる。
親が 1 件ずつ順に直すと、件数の分だけ待たせる。1 件に 1 本の担当（Agent ツールのエージェント）を並列で立てれば、
いちばん遅い 1 件の時間で全部がそろう。帳簿の読み書きは bug-first の bugs.py を使い、ここでは担当の欄だけを持つ。

担当の名前を書いただけでは、直らない。担当の欄の時刻から、状態が未修正か修正中のまま期限を過ぎた節は、担当が止まっている物として、
担当の無い物と同じに扱う（--check とフックが止め、--prompts が出し、--assign が着け直せる）。
期限は、致命的は 3 時間、重いは 24 時間、軽いは 7 日（値は私の推測）。担当の欄に時刻が無い節は、見つけた日から数える。
担当の欄が空のまま、状態だけを修正中にした節も、担当の無い物として扱う（状態を書き換えただけで、だれも直していない節を通さない）。

使い方:
  squad.py --open                     未修正・修正中の一覧（担当の欄つき。止まっている担当にはマークを付け、最後に数を出す）
  squad.py --prompts [--base BRANCH]  担当の欄が空の未修正・修正中と、担当が止まっている各件に、1 行の JSON {"id","重さ","題","prompt"}
  squad.py --assign B-NNN <担当名>    その節に「- 担当: <名>（<日本時間>）」を書く。止まっていない担当があれば書かずに 1 で終わる。
                                      止まっている担当の節には着け直し、前の担当を「、前: <名>（<時刻>）」で欄に残す
  squad.py --check                    致命的か重いで、担当の欄が空の未修正・修正中と、担当が止まっている物を 1 件 1 行で出し、あれば 1 で終わる
  どれも --root DIR で帳簿のあるリポジトリの根を指せる（デフォルトは git の根）。
  --now "YYYY-MM-DD HH:MM"（日本時間）で、期限を数える今の時刻を渡せる（確かめるときに使う）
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
# 担当を着けてから、状態が未修正か修正中のままこの時間を過ぎた節は、担当が止まっている物として扱う（値は私の推測）
LIMIT_HOURS = {"致命的": 3, "重い": 24, "軽い": 7 * 24}
OWNER_TIME = re.compile(r"[（(]\s*(\d{4}-\d\d-\d\d \d\d:\d\d)\s*[）)]")
PREV = "、前: "  # 着け直した節の欄は「<今の担当>（<時刻>）、前: <前の担当>（<時刻>）」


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


def heavy(b: dict) -> bool:
    """致命的か重いか。重さの欄が空や書き損じの節は、迷ったら重い側（bug-first の 4）に倒す。"""
    return not b["重さ"].startswith("軽い")


def now_jst(arg: str = "") -> datetime:
    """今の日本時間（帳簿の時刻と同じく、時刻の帯を持たない形）。arg（YYYY-MM-DD HH:MM）があれば、その時刻。"""
    if arg:
        return datetime.strptime(arg.strip(), "%Y-%m-%d %H:%M")
    return datetime.now(bugs.JST).replace(tzinfo=None)


def span(hours: int) -> str:
    """期限の書き方。2 日以上で割り切れる物は日で書く（168 時間より、7 日の方が読める）。"""
    return f"{hours // 24} 日" if hours >= 48 and hours % 24 == 0 else f"{hours} 時間"


def current_owner(field: str) -> str:
    """担当の欄のうち、今の担当の部分（前の担当の履歴を除く）。"""
    return field.split(PREV, 1)[0].strip()


def working(b: dict) -> bool:
    """担当が要る状態か。直していない節のうち、確認待ち（直しが済んで、取り込みを待っている）を除く。"""
    return bugs.is_open(b) and not b["状態"].startswith("確認待ち")


def stalled(b: dict, now: datetime = None) -> str:
    """担当が止まっている節なら、その理由（「担当を着けてから 30 時間。期限は 24 時間」）。止まっていなければ空。
    見るのは、担当の欄があり、状態が未修正か修正中の節。確認待ちは、直しが済んで取り込みを待っているので見ない。
    担当の欄に時刻が無い節は、見つけた日から数える。どちらも読めない節は、止まっている側に数える（名前だけを書いた節が、ずっと通り続けないように）。"""
    if not b.get(FIELD) or not working(b):
        return ""
    limit = next((h for k, h in LIMIT_HOURS.items() if b["重さ"].startswith(k)), LIMIT_HOURS["重い"])
    m = OWNER_TIME.search(current_owner(b[FIELD]))
    since = bugs._when(m.group(1)) if m else bugs._when(b["見つけた日"])
    if since is None:
        return "担当を着けた時刻が読めない"
    hours = ((now or now_jst()) - since).total_seconds() / 3600
    if hours <= limit:
        return ""
    return f"{'担当を着けてから' if m else '見つけた日から'} {int(hours)} 時間。期限は {span(limit)}"


def unassigned(rows: list, now: datetime = None) -> list:
    """担当の要る物。担当の欄が空の未修正・修正中と、担当が止まっている物。重さの順（致命的が先）。"""
    def rank(b: dict) -> tuple:
        # 重さが書き損じの節は、重いの位置に並べる
        return next((v for k, v in ORDER.items() if b["重さ"].startswith(k)), 1), b["id"]

    now = now or now_jst()
    return sorted((b for b in rows if (working(b) and not b[FIELD]) or stalled(b, now)), key=rank)


def missing(rows: list, now: datetime = None) -> list:
    """フックと --check が止める物。致命的か重いで、担当の欄が空の未修正・修正中と、担当が止まっている物。"""
    return [b for b in unassigned(rows, now) if heavy(b)]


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
    for rel, cmd in ((".claude/skills/code-check/scripts/code_check.py", f"python3 .claude/skills/code-check/scripts/code_check.py --diff {start}"),
                     (".claude/skills/no-fake/scripts/fake_scan.py", f"python3 .claude/skills/no-fake/scripts/fake_scan.py --diff {start}"),
                     (".claude/skills/secret-leak-check/scripts/scan.py", "python3 .claude/skills/secret-leak-check/scripts/scan.py --diff"),
                     (".claude/skills/content-audit/scripts/audit.py", "python3 .claude/skills/content-audit/scripts/audit.py --diff")):
        if (root / rel).is_file():
            found.append(cmd)
    return found


def prompt_for(b: dict, root: Path, base: str = "", now: datetime = None) -> str:
    """担当がそのまま使える全文。再現、原因、再現のテストを先に、最小の修正、検査、push、帳簿の書き戻し。"""
    bid = b["id"]
    now = now or now_jst()
    before = current_owner(b.get(FIELD, ""))  # 前の担当。あるのにここへ来るのは、止まっている節だけ
    # 前の担当のブランチと同じ名前にしない（同じ日に着け直すと、切るときに失敗する）
    branch = f"claude/FIX-{bid.lower()}-{now.strftime('%Y%m%d')}" + (f"-{now.strftime('%H%M')}" if before else "")
    number, item = bugs.issue_of(b) if hasattr(bugs, "issue_of") else (0, "")
    if base:
        start, why = f"origin/{base}", f"親が指定した {base} ブランチから切ります"
    elif b["重さ"].startswith("致命的"):
        main = default_branch(root)
        start, why = f"origin/{main}", f"{main} ブランチから切ります（致命的なので、修正版を出せるように。bug-first の 5 の 3）"
    else:
        start, why = "HEAD", "今の HEAD（親の作業の上）から切ります"
    fetch = f"git fetch origin {start.split('/', 1)[1]} && " if start.startswith("origin/") else ""
    # 検査の基は、切った時点のコミットで渡す。HEAD のままでは、担当がコミットしたあとに動かすと、差分が空になって何も見ない
    since = (_git(root, "rev-parse", "--short=12", "HEAD") or start) if start == "HEAD" else start
    found = checks(root, since)
    run = "、".join(f"`{c}`" for c in found) if found else "このリポジトリのテストと lint"
    ledger = root / bugs.FILE
    tool = Path(bugs.__file__).resolve()
    repro = b["再現の手順"] or "帳簿に書いてありません。症状から手順を作り、最初に動かして確かめます"
    lines = [
        f"バグ {bid}「{b['title']}」の担当です。親のセッションから、この 1 件だけを任されています。",
        "ほかのバグや別の作業には手を出しません。セッションやルーティンを作らず、Agent も立てず、質問しません。PR は作りません。",
        "推測で直しません。根拠が取れずに決められないことは、最後の報告に書きます。",
        "リポジトリ全体の検査（validate.sh、precheck、テスト一式）は、親が取り込んだあとに 1 回通します。担当は、書いた再現のテストと、下の検査だけを動かします。",
        "ツールの往復には上限があります（フックが数え、近づくと知らせます）。ファイルは探してから要る範囲だけ読み、報告は 10 行までにします。",
        "",
        f"帳簿（{ledger} の {bid}）:",
        f"- 重さ: {b['重さ'] or '書いてありません'}",
        f"- 症状: {b['症状'] or b['title']}",
        f"- 再現の手順: {repro}",
        f"- 知った所: {b['知った所'] or '書いてありません'}",
    ]
    if number:
        lines.append(f"- Issue: #{number}" + (f" の {item}（入れ物の中の 1 項目です。Fixes は書きません）" if item else ""))
    if before:
        lines += ["", (f"前の担当（{before}）は、期限を過ぎても状態を進めていません。`git branch --list 'claude/FIX-{bid.lower()}-*'`（手元）と `git ls-remote --heads origin 'claude/FIX-{bid.lower()}-*'`（リモート）で"
                       "前の作業のブランチを探し、あれば差分を読んで、使える所から続けます（無ければ最初から進めます）。")]
    fixes = (f"この件の Issue は #{number} です。コミットメッセージの本文に `Fixes #{number}` を 1 行書きます（マージで Issue が閉じます。Issue にコメントしない・API で閉じない）。"
             if number and not item else "")
    lines += [
        "",
        "手順（bug-first の 5 の 4〜6 と同じ順番です。飛ばしません）:",
        f"0. 作業のブランチを{why}。`{fetch}git switch -c {branch} {start}`",
        ("1. 再現します。再現の手順を動かし、症状が出ることを出力で見ます。再現できないときは直さず、試したことと足りない情報（版、環境、手順、データ）を最後の報告に書いて終えます。"
         "手順は動くのに症状が出ず、すでに直っているとき（再現するテストを書いても最初から通る）は、直さずに、根拠を帳簿に書いて終えます: "
         f"`python3 {tool} --root {root} --set {bid} --state 確認待ち --evidence \"<動かしたコマンドと、出力の要点>\"`"),
        "2. 原因を探します。出力とコードから原因の場所を特定します。推測で済ませず、根拠（ファイルと行、出力）を最後の報告に書きます",
        "3. 再現するテストを先に書き、動かして落ちるのを見ます。落ちた理由がバグそのものであることを出力で確かめます（import の誤りや準備の失敗で落ちたテストは再現ではありません）",
        ("4. 最小の修正をします。原因を直し、症状を隠す手当て（例外の握りつぶし、再試行で包む、機能を外す、テストを弱める）で終えません。"
         "ついでの整理、名前の変更、関係の無い変更を混ぜません。気づいた別の不具合は直さず、最後の報告に書きます"),
        f"5. 検査します。3 のテストが通ること、1 の再現の手順で症状が出なくなったことを出力で見ます。そのあと、{run} を通します",
        (f"6. コミットします（push は、下の決まりで分けます）。コミットメッセージの先頭は「FIX {bid}: <何を直したか 1 行>」にし、リポジトリの CLAUDE.md の決まり（public での書き方、末尾の行）に従います。"
         "コミットメッセージの末尾は Co-Authored-By の行だけにし、セッションの URL の行（Claude-Session:）は書きません（公開のブランチに、セッションの ID を出さないため）。"
         f"{fixes}push は、親と別の機械で動いているときだけにします。`git rev-parse --git-dir` と `git rev-parse --git-common-dir` の出力が違うとき"
         "（親と同じリポジトリの作業の木）は push しません。親が手元のブランチから取り込みます（取り込んだあとに消せないリモートのブランチを増やさないためです）。"
         f"同じとき（別の機械の子のセッション）は `git push origin HEAD:refs/heads/{branch}` で push します。force push はしません"),
        (f"7. 帳簿の状態を書き戻します。終わったときに 1 回だけ `python3 {tool} --root {root} --set {bid} --state 確認待ち --commit <コミット>` を動かします。"
         "このパスが無い環境では、書き戻す内容を最後の報告の 1 行目に書きます。再現できなかったときは状態を変えません（すでに直っていたときは、1 の書き方で済んでいます）"),
        "",
        f"最後の報告（親が取り込みます）: ブランチ {branch} とコミット、原因、動かしたコマンドと結果（通った・落ちた）、動かしていない物、気づいた別の不具合を短く書きます。",
    ]
    return "\n".join(lines)


def assign(root: Path, bug_id: str, name: str, now: datetime = None):
    """担当を書く。(終了コード, 文)。止まっていない担当がある節は上書きしない（同じ件に 2 本を着けない）。
    止まっている担当の節には着け直し、前の担当を欄に 1 つだけ残す（その前の物は、返す文に出す）。"""
    now = now or now_jst()
    rows = {b["id"]: b for b in load(root)}
    b = rows.get(bug_id)
    if b is None:
        return 1, f"{bug_id} の節が {bugs.FILE} にありません"
    why = stalled(b, now)
    if b[FIELD] and not why:
        return 1, f"{bug_id} には担当がいます（{b[FIELD]}）。同じ件に 2 本を着けません"
    name = re.sub(r"\s+", " ", name).replace(PREV.strip(), "、").strip()
    if not name:
        return 2, "担当名が空です"
    stamp = now.strftime("%Y-%m-%d %H:%M")
    if not b[FIELD]:
        bugs.set_fields(root, bug_id, {FIELD: f"{name}（{stamp}）"})
        return 0, f"{bug_id} の担当を {name} にしました: {bugs.FILE}"
    bugs.set_fields(root, bug_id, {FIELD: f"{name}（{stamp}）{PREV}{current_owner(b[FIELD])}"})
    return 0, f"{bug_id} の担当を {name} に着け直しました（{why}）。前の担当: {b[FIELD]}"


def line(b: dict, now: datetime = None) -> str:
    why = stalled(b, now)
    mark = f"【止まっている: {why}】" if why else ""
    return f"{b['id']}  {b['重さ'] or '重さなし':<4} {b['状態'] or '状態なし':<5} {b[FIELD] or '担当なし'}{mark}  {b['title']}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--prompts", action="store_true")
    ap.add_argument("--assign", nargs=2, metavar=("B-NNN", "担当名"))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--base", default="", help="--prompts の担当が切る元のブランチ（デフォルトは、致命的は main ブランチ、ほかは今の HEAD）")
    ap.add_argument("--now", default="", metavar="YYYY-MM-DD HH:MM", help="期限を数える今の時刻（日本時間。確かめるときに使う）")
    ap.add_argument("--root")
    a = ap.parse_args()
    _need_bug_first()
    root = bugs.root_of(a.root)
    try:
        now = now_jst(a.now)
    except ValueError:
        print(f"--now は YYYY-MM-DD HH:MM の形で渡す（{a.now[:30]}）", file=sys.stderr)
        return 2

    if a.assign:
        code, msg = assign(root, a.assign[0], a.assign[1], now)
        print(msg, file=sys.stderr if code else sys.stdout)
        return code
    rows = load(root)
    if a.prompts:
        for b in unassigned(rows, now):
            print(json.dumps({"id": b["id"], "重さ": b["重さ"], "題": b["title"], "prompt": prompt_for(b, root, a.base, now)}, ensure_ascii=False))
        return 0
    if a.check:
        bad = missing(rows, now)
        for b in bad:
            print(line(b, now))
        return 1 if bad else 0
    if a.open:
        for b in rows:
            if bugs.is_open(b) and not b["状態"].startswith("確認待ち"):
                print(line(b, now))
        stuck = [b for b in rows if stalled(b, now)]
        if stuck:
            limits = "、".join(f"{k}は {span(h)}" for k, h in LIMIT_HOURS.items())
            print(f"止まっている担当: {len(stuck)} 件（期限は、{limits}）。squad.py --prompts で 1 件 1 本を立て直し、--assign で着け直す")
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
