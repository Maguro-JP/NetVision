#!/usr/bin/env python3
"""配布の対象を、覚えている一覧ではなく、機械で出す。

配布の対象を会話の記憶で持っていたとき、会話の要約をまたいで、いくつかのリポジトリが一覧から落ち、
1 つは、動いていないブランチ（デフォルトではないブランチ）に配り続けた。配った側は「全部に配った」と報告し、
落ちたリポジトリには新しい決まりが届かなかった。覚えている一覧は、長い会話では信じられない。
対象は、そのセッションに付いているリポジトリから毎回作り、ベースは、各リポジトリのデフォルトのブランチを API で読む。

使い方:
  targets.py --sources FILE [--self owner/repo] [--source-sha SHA] [--json OUT]
  targets.py --repos owner/a,owner/b [...]
    FILE は、get_session の結果を写したファイル（中の github.com/owner/repo を全部読む）か、
    owner/repo を 1 行に 1 つ書いたテキスト。--self は配る側のリポジトリ（対象から外す。デフォルトは origin の URL から）。
    --source-sha は、配る元のコミット（デフォルトは、このスクリプトのあるリポジトリの HEAD）。

出す物（1 リポジトリ 1 行）: リポジトリ、デフォルトのブランチ、スキルの数、最後に配った元のコミットと日付、出し方、状態。
  状態: 最新（最後に配った元が、配る元と同じ）、古い（配る）、跡なし（スキルはあるが、配った跡が見つからない。配る）、
        スキル無し・アーカイブ（対象外）、対象外（SKILL.md「入れないリポジトリ」の X2・X3・X4・X6。理由を括弧で出す）、読めない（権限か通信。対象外にしない）
  X6 は、このスクリプトのあるリポジトリの .claude/sync-exclude.txt（1 行に 1 つの owner/repo。# から後ろは読まない）から読む。
  出し方: 前に配ったときのコミットの題から読む。題の終わりが (#N) なら PR、そうでなければ push。跡が無ければ PR。

終了コード: 0 は配る物が無い、1 は配る物がある（古い・跡なし）、3 は読めない物がある（読めなかったことを、対象外に見せない。除外の一覧が読めないときも、配らずに止まる）。
外へは `gh api` の読み出し（GET）だけを行う。標準ライブラリだけで動く。
リポジトリの名前は画面と --json で指したファイルにだけ出す（public のリポジトリの中に、一覧を置かない）。

値のうち、配った跡を探すコミットの数（30）と、API の待ち時間（30 秒）は私の推測。
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

EXIT_STALE = 1
EXIT_FAILED = 3
COMMITS = 30
TIMEOUT = 30
REPO_URL = re.compile(r"github\.com[/:]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?=[\"'\s,}\]]|$)")
REPO_LINE = re.compile(r"^\s*([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\s*$")
# origin の URL の終わりの owner/repo。クラウドのセッションでは、origin が手元のプロキシの URL になる（github.com を含まない）ので、ホストを見ない
ORIGIN_TAIL = re.compile(r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
# 配ったときのコミットの題。今の形（SYNC: …）と、前の形（Ciel のスキルを更新 (<元>)）の両方を読む
SYNC_SUBJECT = re.compile(r"^SYNC[:：]|Ciel のスキルを(?:更新|最新に)")
SOURCE_SHA = re.compile(r"[（(]([0-9a-f]{7,40})[)）]")
PR_TAIL = re.compile(r"\(#\d+\)\s*$")
SKIP_STATES = ("スキル無し", "アーカイブ", "対象外")
EXCLUDE_FILE = Path(".claude") / "sync-exclude.txt"
SYNC_STATES = ("古い", "跡なし")


def gh(path: str):
    """gh api の読み出し。(値, 理由)。読めたら理由は空。404 は (None, "404")。"""
    exe = shutil.which("gh")
    if not exe:
        return None, "gh が無い"
    try:
        r = subprocess.run([exe, "api", path], capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, type(e).__name__
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        if "HTTP 404" in err or '"status":"404"' in err.replace(" ", ""):
            return None, "404"
        return None, (err.splitlines() or ["失敗"])[-1][:120]
    try:
        return json.loads(r.stdout), ""
    except ValueError:
        return None, "JSON ではない出力"


def repos_in(text: str) -> list:
    """文の中の owner/repo。URL の形と、1 行に 1 つの形を読む。大文字と小文字の違いは同じ物として、最初の書き方を残す。"""
    found, seen = [], set()
    pairs = [m.groups() for m in REPO_URL.finditer(text)]
    pairs += [m.groups() for line in text.splitlines() for m in [REPO_LINE.match(line)] if m]
    for owner, name in pairs:
        key = f"{owner}/{name}".lower()
        if key not in seen:
            seen.add(key)
            found.append(f"{owner}/{name}")
    return found


def excluded(root: Path) -> set:
    """除外の一覧（小文字の owner/repo）。ファイルが無ければ空。読めない行は、外すはずの物に配らないように ValueError にする。"""
    path = root / EXCLUDE_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    names = set()
    for n, line in enumerate(text.splitlines(), 1):
        entry = line.split("#", 1)[0].strip()
        if not entry:
            continue
        if not REPO_LINE.match(entry):
            raise ValueError(f"{n} 行目が owner/repo の形ではない")
        names.add(entry.lower())
    return names


def no_entry(info: dict) -> str:
    """API の答えから、入れない理由（SKILL.md「入れないリポジトリ」の X2・X3・X4）。入れてよければ空。"""
    if info.get("disabled"):
        return "X2 disabled"
    if info.get("fork"):
        return "X3 fork"
    if (info.get("permissions") or {}).get("push") is False:
        return "X4 push 権限が無い"
    return ""


def last_sync(commits: list) -> dict:
    """デフォルトのブランチの、スキルを触ったコミットの列（新しい順）から、最後に配った跡。無ければ空。"""
    for c in commits:
        message = str(((c.get("commit") or {}).get("message")) or "")
        subject = message.split("\n", 1)[0]
        if not SYNC_SUBJECT.search(subject):
            continue
        m = SOURCE_SHA.search(subject)
        date = str((((c.get("commit") or {}).get("committer")) or {}).get("date") or "")[:10]
        return {"source": m.group(1) if m else "", "date": date, "flow": "PR" if PR_TAIL.search(subject) else "push"}
    return {}


def same_commit(a: str, b: str) -> bool:
    """短い形と長い形のコミットの名前を比べる。どちらかが空なら違う物とする。"""
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def look(full: str, source_sha: str, exclude: set) -> dict:
    """1 つのリポジトリの今。読めなかった所は、状態を「読めない」にして理由を残す。"""
    row = {"repo": full, "default_branch": "", "skills": 0, "last_source": "", "last_date": "", "flow": "PR", "state": "", "why": ""}
    if full.lower() in exclude:
        row.update(state="対象外", why="X6 除外の一覧")
        return row
    info, why = gh(f"repos/{full}")
    if info is None:
        row.update(state="読めない", why="リポジトリ: " + why)
        return row
    row["repo"] = str(info.get("full_name") or full)
    row["default_branch"] = str(info.get("default_branch") or "")
    if info.get("archived"):
        row["state"] = "アーカイブ"
        return row
    reason = "X6 除外の一覧" if row["repo"].lower() in exclude else no_entry(info)
    if reason:
        row.update(state="対象外", why=reason)
        return row
    skills, why = gh(f"repos/{row['repo']}/contents/.claude/skills?ref={row['default_branch']}")
    if skills is None:
        row.update(state="スキル無し" if why == "404" else "読めない", why="" if why == "404" else "スキルの一覧: " + why)
        return row
    row["skills"] = len(skills) if isinstance(skills, list) else 0
    if not row["skills"]:
        row["state"] = "スキル無し"
        return row
    commits, why = gh(f"repos/{row['repo']}/commits?path=.claude/skills&per_page={COMMITS}&sha={row['default_branch']}")
    if commits is None:
        row.update(state="読めない", why="コミットの列: " + why)
        return row
    last = last_sync(commits if isinstance(commits, list) else [])
    if not last:
        row["state"] = "跡なし"
        return row
    row.update(last_source=last["source"], last_date=last["date"], flow=last["flow"])
    row["state"] = "最新" if same_commit(last["source"], source_sha) else "古い"
    return row


def git_out(root: Path, *args) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def main() -> int:
    ap = argparse.ArgumentParser(description="配布の対象を、セッションに付いているリポジトリから機械で出す")
    ap.add_argument("--sources", help="get_session の結果を写したファイルか、owner/repo を 1 行に 1 つ書いたテキスト")
    ap.add_argument("--repos", default="", help="owner/repo をコンマで区切った列")
    ap.add_argument("--self", dest="me", default="", help="配る側のリポジトリ（対象から外す）")
    ap.add_argument("--source-sha", default="", help="配る元のコミット（デフォルトは、このリポジトリの HEAD）")
    ap.add_argument("--json", dest="out", default="", help="結果を書くファイル（リポジトリの外に置く）")
    a = ap.parse_args()

    root = Path(__file__).resolve().parents[4]
    text = ""
    if a.sources:
        try:
            text = Path(a.sources).read_text(encoding="utf-8")
        except OSError as e:
            print(f"❌ 配布の対象: 読めない（{a.sources}: {e}）")
            return EXIT_FAILED
    text += "\n" + "\n".join(x.strip() for x in a.repos.split(",") if x.strip())
    names = repos_in(text)
    tail = ORIGIN_TAIL.search(git_out(root, "remote", "get-url", "origin"))
    me = a.me or (f"{tail.group(1)}/{tail.group(2)}" if tail else "")
    names = [n for n in names if n.lower() != me.lower()]
    if not names:
        print("❌ 配布の対象: リポジトリが 1 つも読めない（--sources か --repos を渡す）")
        return EXIT_FAILED
    source_sha = a.source_sha or git_out(root, "rev-parse", "HEAD")

    try:
        exclude = excluded(root)
    except (OSError, ValueError) as e:
        print(f"❌ 配布の対象: 除外の一覧が読めない（{EXCLUDE_FILE}: {e}）")
        return EXIT_FAILED

    rows = [look(n, source_sha, exclude) for n in names]
    print(f"配る元 {source_sha[:7] or '不明'}  リポジトリ {len(rows)}")
    print("| リポジトリ | デフォルトのブランチ | スキル | 最後に配った元 | 出し方 | 状態 |")
    print("|---|---|---|---|---|---|")
    for r in rows:
        last = f"{r['last_source'][:7]}（{r['last_date']}）" if r["last_source"] or r["last_date"] else ""
        state = r["state"] + (f"（{r['why']}）" if r["why"] else "")
        print(f"| {r['repo']} | {r['default_branch']} | {r['skills'] or ''} | {last} | {r['flow'] if r['skills'] else ''} | {state} |")
    todo = [r for r in rows if r["state"] in SYNC_STATES]
    failed = [r for r in rows if r["state"] == "読めない"]
    skipped = [r for r in rows if r["state"] in SKIP_STATES]
    print(f"配る {len(todo)}、最新 {sum(r['state'] == '最新' for r in rows)}、対象外 {len(skipped)}、読めない {len(failed)}")
    if a.out:
        Path(a.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    if failed:
        print(f"❌ 配布の対象: 読めない物が {len(failed)} 本ある。対象外にせず、権限を付けてから読み直す")
        return EXIT_FAILED
    return EXIT_STALE if todo else 0


if __name__ == "__main__":
    sys.exit(main())
