#!/usr/bin/env python3
"""月に 1 回の整理整頓で片付けるものを集めて、Markdown で出す。消すのは人（か、この出力を読んだ Claude）が行う。

集めるもの: デフォルトブランチに入った（消せる）リモートブランチ、開いている PR のブランチ（残す）、
リポジトリに入っている余計なファイル（キャッシュ、OS のごみ、ログ、大きなファイル）、空のディレクトリ、
docs の検査（docs-upkeep があれば）、30 日より古い判断待ち、14 日より古い開いている PR、90 日より古い開いている Issue。

使い方: tidy_report.py [--days-pr 14] [--days-pending 30] [--days-issue 90]   リポジトリの root で
"""

import importlib.util
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # 下の import で、片付ける対象の __pycache__ を自分で作らない
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tidy  # noqa: E402  消せるブランチの判定（judge）を、tidy.py と同じにする

JUNK = re.compile(r"(^|/)(__pycache__|\.DS_Store|Thumbs\.db|\.pytest_cache|\.mypy_cache|node_modules)(/|$)|\.(pyc|pyo|orig|rej|log|tmp|swp)$")
BIG = 5 * 1024 * 1024


def sh(cmd, timeout=120):
    try:
        # errors="replace": -z で受けた一覧に UTF-8 でない名前が 1 つあっても、そこで落ちずに、ほかのファイルを見る
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, errors="replace", timeout=timeout)  # code-check: ignore 固定の文字列（ユーザーの入力は入らない）
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def rest(path):
    """REST の一覧を全部のページで読む。(一覧, 読めなかった理由) を返し、読めたら理由は空にする。

    gh pr list と gh issue list は GraphQL を使い、クラウドのセッションでは 403 で断られるので使わない。
    """
    rows, page = [], 1
    while True:
        try:
            r = subprocess.run(["gh", "api", f"repos/{{owner}}/{{repo}}/{path}&per_page=100&page={page}"],
                               capture_output=True, text=True, errors="replace", timeout=120)
        except FileNotFoundError:
            return [], "gh が無い"
        except (OSError, subprocess.TimeoutExpired) as e:
            return [], f"gh が動かない: {type(e).__name__}"
        if r.returncode != 0:
            return [], ((r.stderr.strip().splitlines() or [f"gh api の終了コード {r.returncode}"])[0])[:120]
        try:
            chunk = json.loads(r.stdout)
        except ValueError:
            chunk = None
        if not isinstance(chunk, list):
            return [], "gh api の答えが一覧ではない"
        rows += chunk
        if len(chunk) < 100:
            return rows, ""
        page += 1


def from_fork(p):
    """フォークから出した PR か。ブランチ名が同じでも、このリポジトリのブランチの PR ではない。"""
    return ((p["head"].get("user") or {}).get("login")) != p["base"]["user"]["login"]


def arg(name, default):
    a = sys.argv[1:]
    return int(a[a.index(name) + 1]) if name in a and a.index(name) + 1 < len(a) else default


def pending_lines(text: str) -> list:
    """答えの無い判断待ちの行。節（## ）で書かれた帳簿は、pending の pending.py で、答えの無い節の見出しだけを選ぶ
    （節の読み方は 1 か所に置く。答えのある節の見出しと、節の中の日付のある行を、1 件と数えない）。
    pending が無いリポジトリと、節の無い帳簿（表、箇条書き）は、見出し・表・箇条書きの行のうち「答え」の無い行を読む。"""
    p = Path(__file__).resolve().parents[2] / "pending" / "scripts" / "pending.py"
    if p.is_file() and re.search(r"^## ", text, re.M):
        spec = importlib.util.spec_from_file_location("_tidy_pending", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return ["## " + s["title"] for s in mod.open_items(text)]
    return [x for x in text.splitlines() if x.lstrip().startswith(("|", "-", "##")) and "答え" not in x]


def main() -> int:
    now = datetime.now(timezone.utc)
    code, ref = sh(["git", "symbolic-ref", "-q", "refs/remotes/origin/HEAD"])
    default = ref.replace("refs/remotes/origin/", "") if code == 0 and ref else "main"
    sh(["git", "fetch", "-q", "--prune", "origin"])
    out = [f"## 整理整頓（{now.astimezone(timezone(timedelta(hours=9))).strftime('%Y-%m-%d')} JST）", ""]

    # 開いている PR と、閉じた PR（squash でマージしたブランチは、git では分からず、PR の状態で分かる）
    pulls, pulls_err = rest("pulls?state=open")
    open_prs = [{"number": p["number"], "headRefName": p["head"]["ref"], "createdAt": p["created_at"], "title": p["title"],
                 "author": p["user"], "isDraft": p.get("draft")} for p in pulls]
    pr_heads = {p["headRefName"] for p in open_prs}
    closed, closed_err = rest("pulls?state=closed")
    closed_by_head = {}
    for p in closed:
        if not from_fork(p):
            closed_by_head.setdefault(p["head"]["ref"], []).append(p)
    prs_err = pulls_err or closed_err
    if prs_err:
        closed_by_head = {}  # 片方でも読めなければ、PR の状態では決めずに、git で分かる物だけを消せるに入れる

    # リモートブランチ
    code, merged = sh(["git", "branch", "-r", "--merged", f"origin/{default}"])
    code2, allb = sh(["git", "branch", "-r"])
    merged_names = [b.strip() for b in merged.splitlines() if b.strip() and "->" not in b]
    all_names = [b.strip() for b in allb.splitlines() if b.strip() and "->" not in b]
    names = [b[len("origin/"):] for b in all_names]
    contained = {b[len("origin/"):] for b in merged_names}
    kept, dropped = tidy.judge(names, default, pr_heads, contained, lambda b: closed_by_head.get(b, []))
    deletable, keep = [b for b, _ in dropped], [b for b, _ in kept]
    out.append("### リモートブランチ")
    why = f"{default} に入っている" if prs_err else f"PR がマージ済みか、{default} に入っている。開いている PR は無い"
    out.append(f"- 消せる（{why}）: " + ("、".join(f"`{b}`" for b in deletable) if deletable else "無し"))
    out.append("- 残す（未マージか、開いている PR がある）: " +("、".join(f"`{b}`" for b in keep) if keep else "無し"))
    if prs_err:
        out.append(f"- PR の状態は読めていない（{prs_err}）。消す前に、開いている PR が無いかを見る。squash でマージしたブランチは「残す」に入っている")
    out.append("")

    # 余計なファイル、大きなファイル、空のディレクトリ
    # -z で受ける。日本語などの名前に git が引用符を付けて出し、名前の終わりが合わず、大きさも取れずに、一覧から黙って抜けるため
    code, files = sh(["git", "ls-files", "-z"])
    tracked = [f for f in files.split("\0") if f]
    junk = [f for f in tracked if JUNK.search(f)]
    big = []
    for f in tracked:
        try:
            if Path(f).stat().st_size > BIG:
                big.append(f)
        except OSError:
            pass
    empties = [str(p) for p in Path(".").rglob("*") if p.is_dir() and ".git" not in p.parts and not any(p.iterdir())]
    out.append("### リポジトリの中")
    out.append("- 余計なファイル（キャッシュ、OS のごみ、ログ）: " + ("、".join(f"`{f}`" for f in junk[:30]) if junk else "無し"))
    out.append("- 大きなファイル（5MB 超）: " + ("、".join(f"`{f}`" for f in big[:20]) if big else "無し"))
    out.append("- 空のディレクトリ: " + ("、".join(f"`{d}`" for d in empties[:20]) if empties else "無し"))
    out.append("")

    # 文書
    dc = Path(".claude/skills/docs-upkeep/scripts/docs_check.py")
    if dc.exists():
        code, res = sh([sys.executable, str(dc)])
        out.append("### 文書（docs-upkeep）")
        out.append("- " + (res.splitlines()[-1].strip() if res else "動かなかった"))
        out.append("")

    # 判断待ち
    pend = Path("docs/reports/pending.md")
    if pend.exists():
        old = []
        for line in pending_lines(pend.read_text(encoding="utf-8", errors="replace")):
            m = re.search(r"(20\d\d-\d\d-\d\d)", line)
            if m:
                try:
                    d = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                if now - d > timedelta(days=arg("--days-pending", 30)):
                    old.append(line.strip()[:80])
        out.append("### 判断待ち")
        out.append(f"- {arg('--days-pending', 30)} 日より古いもの: " + (f"{len(old)} 件（" + " / ".join(old[:5]) + "）" if old else "無し"))
        out.append("")

    # PR と Issue
    out.append("### 開いている PR")
    if pulls_err:
        out.append(f"- 読めない（{pulls_err}）")
    else:
        lim = now - timedelta(days=arg("--days-pr", 14))
        stale = [p for p in open_prs if datetime.fromisoformat(p["createdAt"].replace("Z", "+00:00")) < lim]
        out.append(f"- {arg('--days-pr', 14)} 日より古いもの: " + ("、".join(f"#{p['number']}（{p['headRefName']}）" for p in stale) if stale else "無し"))
    out.append("")
    issues, issues_err = rest("issues?state=open")
    out.append("### 開いている Issue")
    if issues_err:
        out.append(f"- 読めない（{issues_err}）")
    else:
        lim = now - timedelta(days=arg("--days-issue", 90))
        # REST の Issue の一覧には PR も入るので外す
        stale = [i for i in issues if "pull_request" not in i and datetime.fromisoformat(i["created_at"].replace("Z", "+00:00")) < lim]
        out.append(f"- {arg('--days-issue', 90)} 日より古いもの: " + ("、".join(f"#{i['number']}" for i in stale) if stale else "無し"))
    out.append("")
    out.append("一回きりの Routine は `list_triggers`（recurring=false、include_completed=true）で見て、実行済みのものを消す。")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
