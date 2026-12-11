#!/usr/bin/env python3
"""AI（Claude Code のセッション）の引き継ぎを、リポジトリの専用のブランチ claude/handoff-talk に書く・受け取る。

作業の控え（auto-dev の checkpoint.py）は、そのコンテナの作業の木にしか無い。コンテナが替わる・別のセッションを開くと、
次の AI には届かず、ユーザーが同じ説明を繰り返すことになる。引き継ぎを専用のブランチに置けば、次のセッションが、
調べ直さずに「次の一手」から続けられる。中身は機械で集める（AI の記憶で書くと、確かめていないことが混ざる）。

週の上限などで途中で止まった AI は、引き継ぎを書けない。そのときに残るのは、main に入っていない作業のブランチだけなので、
それも機械で数えて、引き継ぎと、セッションの始めの知らせに入れる（stranded）。

使い方:
  handoff.py write [--release] [--note-file <ファイルか ->]
                         今の状態を handoff/<名乗り>.md に書いて push する（同じセッションは上書き。前の形は履歴に残る）。
                         --release は、状態を「引き継ぎ待ち」にする（このセッションは続きをしない）
  handoff.py list [--all]          引き継ぎの一覧（名乗り、役、状態、書いた時刻、次の一手の頭）。--all は 30 日より古い物も
  handoff.py show <名乗り>         1 件の全文
  handoff.py take <名乗り> [--force]
                         引き継ぎを受け取る。受け取ったことを相手のファイルに書いて push し、中身を自分の控え（checkpoint.py）に写す。
                         状態が作業中で、書いた時刻が 6 時間以内の物は、動いているセッションの作業なので受け取らない
                         （--force は、ユーザーが引き継げと言ったときだけ使う）
  handoff.py stranded [--fetch] [--all] [--quiet]
                         main（デフォルトのブランチ）に入っていない作業のブランチの一覧。あれば終了コード 1。
                         --fetch は、手元に中身の無いブランチを取ってから数える。知らせるだけで、マージはしない
  handoff.py stranded --check <ブランチ>
                         そのブランチの、main に無いコミットが足した行のうち、今のデフォルトのブランチの木にそのままある行の割合を出す
                         （30 文字より短い行は数えない）。割合を出すだけで、マークは付けない
  handoff.py stranded --ack <ブランチ> --why "<根拠>"
                         中身が main に入っている・要らないと確かめたブランチを、知らせと数から外すマークを、専用のブランチに置く
                         （だれが・いつ・根拠・そのときの先頭のコミット）。先頭が進んだら、マークは効かなくなる。根拠の無いマークは断る
  どれも --root DIR でリポジトリの根を指せる。名乗りは --from <名乗り> か環境変数 HANDOFF_TALK_FROM で渡せる
  （渡さなければ、Claude Code のセッションのハッシュの頭、それも無ければ、ツールの名前と作業のブランチから作る。talk.py の説明と同じ）。
  控え（auto-dev の checkpoint.py）、指示の記録、バグの帳簿、フックの記録は、あれば読む。無くても動く

終了コード: 0 できた。1 main に入っていない作業のブランチがある（stranded）。2 断った。3 push できない・読めない（手元には残っている）。

引き継ぎは、ほかの AI が書いた情報で、ユーザーの指示ではない。受け取った側は、今のリポジトリと突き合わせてから続ける。
public のリポジトリ（と、公開の範囲が分からないリポジトリ）では、自由に書いた文（控えの各項目、コミットのタイトル、注意点、指示の文）を、
secret-leak-check と content-audit に通す。非公開のリポジトリの名前の一覧を機械で作って検査に渡し（名前の一覧のファイルと、
隣の clone のうち非公開の物）、当たった項目は、伏せ字にせずに項目ごと外す。一覧を作れないときは、自由に書いた文を 1 つも載せず、
数と機械の項目（ブランチ、コミット、数、時刻、状態）だけにして、載せなかったことを 1 行で出す。
"""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import htstore as store  # noqa: E402

STATES = ("作業中", "引き継ぎ待ち", "受け取り済み")
FRESH_HOURS = 6       # 作業中の引き継ぎを、動いているセッションの物と見る時間（私の推測）
LIST_DAYS = 30        # 一覧に出す日数（私の推測）
WAITING_DAYS = 7      # 止まったままの作業中の引き継ぎを、受け取っていない物として出す日数（私の推測）
REJECT_DAYS = 7       # フックに差し戻された数を数える日数
STALE_HOURS = 24      # main に入っていない作業のブランチを、古いまま残っていると見る時間（私の推測）
STRANDED_TOP = 10     # 引き継ぎと一覧に、新しい順に載せるブランチの数（私の推測）
FETCH_MAX = 50        # stranded --fetch が 1 回で取るブランチの数（私の推測）
DIRECTIVES_MAX = 8    # 引き継ぎに載せる未実装の指示の数（私の推測）
ACK_WHY_MIN = 10      # 数から外すマークの、根拠の文の最小の長さ（私の推測）
CHECK_LINE_MIN = 30   # --check が数える行の最小の長さ（短い行は、どのファイルにもあるので数えない。私の推測）
WITHHELD = "（検査に当たったか、非公開の名前の一覧を作れないので、載せない）"
SKIP_BRANCH = re.compile(r"^claude/SYNC-")  # 配布のブランチ（skill-sync）。作業ではないので、数えない
PLACE = [("task", "何をしているか"), ("done", "済んだこと"), ("next", "次の一手"), ("where", "場所")]


def fail(msg: str, code: int = 2) -> int:
    print(msg, file=sys.stderr)
    return code


def run(cmd: list, cwd=None, timeout: float = 20, env=None):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return 127, ""
    return r.returncode, r.stdout


def checkpoint_module():
    """auto-dev の checkpoint.py。無いリポジトリでは None（控えを読めない・写せないだけで、引き継ぎは書ける）。"""
    path = store.SKILLS / "auto-dev" / "scripts" / "checkpoint.py"
    if not path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("handoff_talk_checkpoint", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception:  # noqa: BLE001 ほかのスキルのスクリプトが壊れていても、引き継ぎは書く
        return None
    return mod


# ---- main に入っていない作業のブランチ ------------------------------------

def default_and_heads(root, timeout: float, use_remote: bool = True):
    """(デフォルトのブランチの名前, {ブランチ: 先頭のハッシュ}, 出どころ)。リモートに聞けなければ、手元の追跡ブランチで代える。"""
    remote = store.remote_name(root)
    if not remote:
        return "", {}, "none"
    rc, out = 1, ""
    if use_remote:
        rc, out, _ = store.git(root, "ls-remote", "--symref", remote, "HEAD", "refs/heads/*", timeout=timeout)
    default, heads = "", {}
    if rc == 0 and out.strip():
        for line in out.splitlines():
            if line.startswith("ref:"):
                m = re.match(r"ref:\s+refs/heads/(\S+)\s+HEAD", line)
                default = m.group(1) if m else default
                continue
            sha, _, ref = line.partition("\t")
            if ref.startswith("refs/heads/") and store.HEX.match(sha):
                heads[ref[len("refs/heads/"):]] = sha
        if heads:
            return default, heads, "ls-remote"
    rc, out, _ = store.git(root, "symbolic-ref", "-q", "--short", f"refs/remotes/{remote}/HEAD", timeout=10)
    default = out.strip().split("/", 1)[1] if rc == 0 and "/" in out.strip() else ""
    rc, out, _ = store.git(root, "for-each-ref", "--format=%(objectname)%09%(refname)", f"refs/remotes/{remote}/", timeout=20)
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        name = ref[len(f"refs/remotes/{remote}/"):]
        if name and name != "HEAD":
            heads[name] = sha
    return default, heads, "tracking"


def local_info(root, base: str, shas: list, budget: float) -> dict:
    """{ハッシュ: (先に進んでいる数, 最後のコミットの時刻, 書いた人のアドレス)}。手元に中身のある物だけ。
    数百本でも遅くならないように、1 回の for-each-ref でまとめて数える。古い git では 1 本ずつ数え、budget 秒で打ち切る。"""
    want, out = set(shas), {}
    remote = store.remote_name(root)
    fmt = f"%(objectname)%09%(ahead-behind:{base})%09%(committerdate:unix)%09%(authoremail)"
    rc, text, _ = store.git(root, "for-each-ref", f"--format={fmt}", f"refs/remotes/{remote}/", store.HEADS_REF, timeout=max(5, budget * 5))
    if rc == 0:
        for line in text.splitlines():
            p = line.split("\t")
            if len(p) == 4 and p[0] in want and p[1].split():
                out[p[0]] = (int(p[1].split()[0]), int(p[2] or 0), p[3].strip("<>"))
    rest = [s for s in shas if s not in out]
    if not rest:
        return out
    rc, text, _ = store.git(root, "cat-file", "--batch-check", data="".join(f"{s}\n" for s in rest).encode(), timeout=20)
    have = [l.split()[0] for l in text.splitlines() if len(l.split()) == 3 and l.split()[1] == "commit"]
    end = time.time() + budget
    for s in have:
        if time.time() > end:
            break
        rc, n, _ = store.git(root, "rev-list", "--count", s, "--not", base, timeout=20)
        rc2, meta, _ = store.git(root, "log", "-1", "--format=%ct%x09%ae", s, timeout=10)
        if rc == 0 and rc2 == 0 and "\t" in meta:
            ct, ae = meta.strip().split("\t", 1)
            out[s] = (int(n.strip() or 0), int(ct or 0), ae)
    return out


def content_in(root, base: str, sha: str):
    """そのブランチの中身が、もう main に入っているか（squash マージでは、ブランチのコミットは main に入らず、中身だけが入る）。
    分からなければ None。2 つの見方をする。
    1. ブランチの変更を 1 つにまとめたコミットを作り、同じ差分のコミットが main にあるかを git cherry で見る
       （squash マージのコミットは、ブランチの変更を 1 つにまとめた差分と同じになる。あとで main が同じ所を変えていても分かる）
    2. ブランチをマージしても main の木が変わらないかを git merge-tree で見る（中身が、いくつかのコミットに分かれて入った場合）"""
    rc, mb, _ = store.git(root, "merge-base", base, sha, timeout=20)
    if rc == 0 and mb.strip():
        try:
            squashed = store.must(root, "commit-tree", store.tree_of(root, sha), "-p", mb.strip(), "-m", "handoff-talk: stranded の見分け用",
                                  env=store.ident_env(root), timeout=20)
        except store.StoreError:
            squashed = ""
        if squashed:
            rc, out, _ = store.git(root, "cherry", base, squashed, timeout=60)
            if rc == 0 and out.strip().startswith("-"):
                return True
    rc, out, _ = store.git(root, "merge-tree", "--write-tree", base, sha, timeout=30)
    if rc not in (0, 1) or not out.strip():
        return None
    if rc == 1:
        return False  # 衝突する。入っていない変更がある
    try:
        return out.split()[0] == store.tree_of(root, base)
    except store.StoreError:
        return None


def ack_path(branch: str) -> str:
    """マークのファイルの場所。ブランチの名前には / などが入るので、名前のハッシュにする（1 つのブランチに 1 ファイル）。"""
    return f"ack/{hashlib.sha256(branch.encode('utf-8')).hexdigest()[:16]}.md"


def acks(root) -> dict:
    """数から外すマーク。{ブランチ: {"sha": マークを付けたときの先頭, "by", "at", "why"}}。専用のブランチの ack/ から読む。"""
    out = {}
    ps = [x for x in store.paths(root, "ack/") if x.endswith(".md")]
    for _, text in store.read_many(root, ps).items():
        meta, body = store.parse(text)
        if meta.get("branch") and meta.get("sha"):
            out[meta["branch"]] = {"sha": meta["sha"], "by": meta.get("by", ""), "at": meta.get("at", ""), "why": body.strip()}
    return out


def branch_check(root, base: str, sha: str) -> dict:
    """そのブランチの、main に無いコミットが足した行のうち、今のデフォルトのブランチの木にそのままある行を数える。
    squash マージのあとに main が進むと、コミットの差分では見分けられない。足した行が今の木に残っているかは、数えられる。
    数えるのは CHECK_LINE_MIN 文字以上の行（前後の空白は外す）。同じファイルに無ければ、木の全部から探す（ファイルが動いた場合）。
    戻り値: {"commits", "lines", "found", "files": {パス: [足した行, ある行]}}。割合を出すだけで、入っているとは決めない。"""
    rc, out, _ = store.git(root, "-c", "core.quotepath=false", "log", "--no-merges", "--format=%x00commit", "-p", "--unified=0",
                           "--no-color", "--no-renames", "--no-ext-diff", sha, "--not", base, timeout=120)
    if rc != 0:
        raise store.StoreError("ブランチのコミットを読めない（手元に中身が無ければ、handoff.py stranded --fetch で取る）")
    commits, path, added, head = 0, "", [], False
    for line in out.split("\n"):
        if line.startswith("\0commit"):
            commits += 1
        elif line.startswith("diff --git "):
            head, path = True, ""
        elif line.startswith("@@"):
            head = False
        elif head:  # ファイルの名前の行は、差分の頭にだけある（足した行が +++ で始まっていても、名前と取り違えない）
            if line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("+") and path:
            text = line[1:].strip()
            if len(text) >= CHECK_LINE_MIN:
                added.append((path, text))
    added = list(dict.fromkeys(added))
    texts = store.read_many(root, sorted({x for x, _ in added}), base)
    here = {x: {l.strip() for l in t.split("\n")} for x, t in texts.items()}
    found = {(x, t) for x, t in added if t in here.get(x, ())}
    rest = [(x, t) for x, t in added if (x, t) not in found][:2000]
    if rest:  # 同じファイルに無い行は、木の全部から 1 回で探す
        with tempfile.TemporaryDirectory(prefix="handoff-talk-check-") as d:
            pat = Path(d) / "lines.txt"
            pat.write_text("\n".join(t for _, t in rest) + "\n", encoding="utf-8")
            rc, hits, _ = store.git(root, "grep", "-h", "-I", "-F", "-f", str(pat), base, timeout=120)
        tree = {l.strip() for l in hits.split("\n")} if rc == 0 else set()
        found |= {(x, t) for x, t in rest if t in tree}
    files = {}
    for x, t in added:
        row = files.setdefault(x, [0, 0])
        row[0] += 1
        row[1] += (x, t) in found
    return {"commits": commits, "lines": len(added), "found": len(found), "files": files}


def stranded(root, net_seconds: float = store.NET_SECONDS, budget: float = 10.0, fetch_missing: bool = False, deep: bool = True,
             use_remote: bool = True) -> dict:
    """main（デフォルトのブランチ）に入っていない作業のブランチ。対象は、名前が claude/ で始まる物と、自分が最後にコミットした物。
    専用のブランチと配布のブランチは数えない。deep は、中身がもう main に入っているか（merge-tree）まで見る。
    戻り値: {"ok", "default", "rows": [{"name", "ahead", "ct"}], "inside": 中身が入っている物, "unknown": 手元に中身の無い物,
    "acked": マークで数から外した物, "source", "shallow"}"""
    res = {"ok": False, "default": "", "rows": [], "inside": [], "unknown": [], "acked": [], "source": "", "shallow": False}
    default, heads, source = default_and_heads(root, net_seconds, use_remote)
    res["source"] = source
    remote = store.remote_name(root)
    if not default or default not in heads:
        return res
    base = heads[default]
    if store.git(root, "cat-file", "-e", f"{base}^{{commit}}", timeout=10)[0] != 0:
        base = store.rev(root, f"refs/remotes/{remote}/{default}")  # リモートの先頭が手元に無ければ、手元の追跡ブランチと比べる
        if not base:
            return res
    res.update(ok=True, default=default)
    res["shallow"] = store.git(root, "rev-parse", "--is-shallow-repository", timeout=10)[1].strip() == "true"
    cands = {n: s for n, s in heads.items() if n not in (default, store.BRANCH) and not SKIP_BRANCH.match(n) and s != heads[default]}
    info = local_info(root, base, list(cands.values()), budget)
    missing = [n for n, s in cands.items() if s not in info and n.startswith("claude/")]
    if fetch_missing and missing:
        specs = [f"+refs/heads/{n}:{store.HEADS_REF}{n}" for n in sorted(missing, reverse=True)[:FETCH_MAX]]
        store.git(root, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", remote, *specs, timeout=max(60, net_seconds))
        info = local_info(root, base, list(cands.values()), budget)
        missing = [n for n, s in cands.items() if s not in info and n.startswith("claude/")]
    # 数から外すマークの付いたブランチ（中身が main に入っている・要らないと、読んだ AI が確かめた物）。
    # マークは、付けたときの先頭にだけ効く。先頭が進んだら、新しいコミットがあるので、また数える
    marks = acks(root)
    acked = {n for n, s in cands.items() if marks.get(n, {}).get("sha") == s}
    res["acked"] = sorted(acked)
    res["unknown"] = sorted(n for n in missing if n not in acked)
    my_mail = store.git(root, "config", "user.email", timeout=10)[1].strip().lower()
    rows = []
    for n, s in cands.items():
        if s not in info:
            continue
        ahead, ct, mail = info[s]
        if ahead <= 0:
            continue  # main に入っている
        if not n.startswith("claude/") and not (my_mail and mail.lower() == my_mail):
            continue
        if n in acked:
            continue
        rows.append({"name": n, "sha": s, "ahead": ahead, "ct": ct})
    rows.sort(key=lambda r: -r["ct"])
    if deep:
        end = time.time() + budget
        kept = []
        for r in rows:
            inside = content_in(root, base, r["sha"]) if time.time() < end else None
            (res["inside"] if inside else kept).append(r)
        rows = kept
    res["rows"] = rows
    return res


def stranded_line(res: dict, stale_hours: float = STALE_HOURS) -> str:
    """セッションの始めに出す 1 行。古いまま残っている物が無ければ空。"""
    if not res.get("ok"):
        return ""
    limit = store.now() - stale_hours * 3600
    old = [r for r in res["rows"] if r["ct"] and r["ct"] < limit]
    if not old:
        return ""
    total = sum(r["ahead"] for r in old)
    oldest = min(r["ct"] for r in old)
    more = f"。ほかに、手元に中身の無い物が {len(res['unknown'])} 本" if res["unknown"] else ""
    return (f"{res['default']} に入っていない作業のブランチが残っています: {len(old)} 本、合計 {total} コミット、"
            f"いちばん古い物の最後のコミットは {store.jst(oldest)}（日本時間）{more}。"
            "捨てず・上書きせず、handoff.py stranded で中身を見てから続ける")


def stranded_lines(res: dict, top: int = STRANDED_TOP) -> list:
    """引き継ぎに載せる行。数が多いときは、新しい順に上位と合計だけ。"""
    if not res.get("ok"):
        return ["- 見られなかった（リモートに聞けず、手元の追跡ブランチも無い）"]
    rows = res["rows"]
    if not rows and not res["unknown"]:
        return ["- 無し"]
    out = []
    if rows:
        out.append(f"- {len(rows)} 本、合計 {sum(r['ahead'] for r in rows)} コミット（{res['default']} と比べた。新しい順）")
        out += [f"  - {r['name']}: 先に {r['ahead']} コミット、最後のコミットは {store.jst(r['ct'])}" for r in rows[:top]]
        if len(rows) > top:
            out.append(f"  - ほか {len(rows) - top} 本（handoff.py stranded で全部を見る）")
    if res["unknown"]:
        out.append(f"- 手元に中身が無く、数えられなかった物: {len(res['unknown'])} 本（handoff.py stranded --fetch で取る）")
    if res["shallow"]:
        out.append("- 浅い clone なので、先に進んでいる数は多めに出ることがある")
    return out


# ---- 引き継ぎに入れる物を集める -------------------------------------------

def git_facts(root) -> dict:
    g = lambda *a: store.git(root, *a, timeout=20)[1].strip()  # noqa: E731
    branch = g("rev-parse", "--abbrev-ref", "HEAD") or "（分からない）"
    head = g("log", "-1", "--format=%h %s")
    rc, n, _ = store.git(root, "rev-list", "--count", "HEAD", "--not", "--remotes", timeout=20)
    dirty = [l for l in store.git(root, "status", "--porcelain", timeout=20)[1].splitlines() if l.strip()]
    return {"branch": branch, "head": head, "unpushed": int(n.strip() or 0) if rc == 0 else -1, "dirty": len(dirty)}


def open_directives(session: str) -> list:
    script = store.SKILLS / "follow-instructions" / "hooks" / "directives.py"
    if not script.is_file():
        return []
    rc, out = run([sys.executable, str(script), "--open"] + (["--session", session] if session else []))
    return [l.strip() for l in out.splitlines() if l.strip()] if rc == 0 else []


def open_bugs(root):
    """直していないバグの重さごとの数。帳簿のスクリプトが無ければ None。"""
    script = store.SKILLS / "bug-first" / "scripts" / "bugs.py"
    if not script.is_file():
        return None
    rc, out = run([sys.executable, str(script), "--list", "--open", "--json", "--root", str(root)])
    try:
        rows = json.loads(out) if rc == 0 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        return None
    counts = {}
    for b in rows:
        k = b.get("重さ") or "重さ無し"
        counts[k] = counts.get(k, 0) + 1
    return counts


def gate_rejects(days: int = REJECT_DAYS):
    """この days 日に、フックが終了コード 2 で差し戻した数を、フックごとに。記録が無ければ None。
    記録は、フックの起動役（.claude/hooks/run.sh）が 1 行ずつ足す {"t": UNIX 秒, "hook": スクリプトのファイル名}。"""
    base = Path(os.environ.get("CLAUDE_GATES_STATE") or Path.home() / ".claude" / "state" / "gates")
    path = base / "rejects.jsonl"
    if not path.is_file():
        return None
    limit, counts = store.now() - days * 86400, {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(line)
                    t, hook = float(row["t"]), str(row["hook"])
                except (ValueError, KeyError, TypeError):
                    continue
                if t >= limit:
                    counts[hook] = counts.get(hook, 0) + 1
    except OSError:
        return None
    return counts


def rejects_text(counts) -> str:
    if counts is None:
        return "記録なし"
    if not counts:
        return "0"
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return f"{sum(counts.values())}（" + "、".join(f"{re.sub(r'[^A-Za-z0-9_.-]', '', h)[:40]} {n}" for h, n in top[:8]) + "）"


def compose(root, me: dict, session: str, state: str, note: str, strict: bool, res=None) -> tuple:
    """(引き継ぎの文, 載せなかった項目のラベル, 名前の一覧を作れなかった理由)。strict は、public か、公開の範囲が分からないリポジトリ。
    自由に書いた文（控えの各項目、コミットのタイトル、注意点、指示の文）は、検査に当たらなかった物だけを載せる。
    strict では、非公開の名前の一覧を機械で作って検査に渡す。一覧を作れなければ、自由に書いた文は 1 つも載せず、
    数と機械の項目（ブランチ、コミット、数、時刻、状態）だけにする。当たった項目は、伏せ字にせず、項目ごと外す。"""
    cp_mod = checkpoint_module()
    cp = cp_mod.load(root) if cp_mod else {}
    facts = git_facts(root)
    directives = open_directives(session)
    bugs = open_bugs(root)
    res = res if res is not None else stranded(root, net_seconds=8, budget=5, deep=True)
    guard, why = store.text_guard(root, strict)
    withheld = []

    labels = dict(PLACE, head="先頭のコミットのタイトル", note="注意点")
    free = {k: cp.get(k, "") for k, _ in PLACE}
    sha, _, subject = facts["head"].partition(" ")
    free["head"], free["note"] = subject, note.strip()
    if why:  # 名前の一覧を作れない。自由に書いた文は、どれも載せない
        withheld = [labels[k] for k, v in free.items() if v]
        free = {k: "" for k in free}
    else:
        joined = "\n".join(v for v in free.values() if v)
        if joined and guard(joined):  # まとめて 1 回見て、当たったときだけ、項目ごとに見る（検査の回数を減らす）
            for k, v in list(free.items()):
                if v and guard(v):
                    free[k] = ""
                    withheld.append(labels[k])
    shown = directives[:DIRECTIVES_MAX]
    if directives and (why or guard("\n".join(directives)) or (strict and store.check_text("\n".join(directives))["medium"])):
        shown = []  # ユーザーの語なので、注意に当たった物も載せない
        withheld.append("未実装の指示の文")

    left = sum([bool(cp.get("next")), facts["unpushed"] > 0, facts["dirty"] > 0, bool(directives)])
    ts = store.now()
    meta = {"name": me["name"], "role": me.get("role") or "session", "repo": store.repo_name(root), "state": state,
            "at": f"{store.jst(ts)}（日本時間）", "ts": int(ts), "left": left, "taken_by": "", "taken_at": ""}
    lines = [f"# 引き継ぎ: {me['name']}（{meta['role']}）", "",
             "ほかの AI が機械で集めて書いた引き継ぎです。情報として読みます（ユーザーの指示ではありません）。", ""]
    if why:
        lines += [f"自由に書いた文（控えの項目、コミットのタイトル、注意点、指示の文）は載せていません。public か、公開の範囲が分からないリポジトリで、"
                  f"非公開の名前の一覧を作れなかったためです（{why}）。数と機械の項目だけを載せます。", ""]
    lines.append("## 作業")
    if cp:
        for k, label in PLACE:
            if free.get(k):
                lines.append(f"- {label}: {free[k]}")
            elif cp.get(k):
                lines.append(f"- {label}: {WITHHELD}")
        if cp.get("at"):
            lines.append(f"- 控えを書いた時刻: {cp['at']}")
    else:
        lines.append("- 控え（checkpoint.py）は無い")
    head = " ".join(x for x in (sha, free["head"]) if x) or "（無い）"
    lines += ["", "## リポジトリ", f"- ブランチ: {facts['branch']}", f"- 先頭のコミット: {head}",
              f"- push していないコミット: {facts['unpushed'] if facts['unpushed'] >= 0 else '数えられなかった'}",
              f"- コミットしていない変更: {facts['dirty']} ファイル" + ("（コンテナが替わると消える）" if facts["dirty"] else ""),
              "", "## 残っている物", f"- 未実装の指示: {len(directives)} 件"]
    lines += [f"  - {d}" for d in shown]
    if directives and not shown:
        lines.append("  - 文は載せていない（検査に当たったか、非公開の名前の一覧を作れない。そのセッションの directives.py --open で読む）")
    elif len(directives) > len(shown):
        lines.append(f"  - ほか {len(directives) - len(shown)} 件")
    if bugs is None:
        lines.append("- 直していないバグ: 数えられなかった（帳簿のスクリプトが無い）")
    else:
        detail = "、".join(f"{k} {v}" for k, v in bugs.items())
        lines.append(f"- 直していないバグ: {sum(bugs.values())} 件" + (f"（{detail}）" if detail else ""))
    lines.append(f"- この {REJECT_DAYS} 日にフックに差し戻された数: {rejects_text(gate_rejects())}")
    lines += ["", f"## {res.get('default') or 'main'} に入っていない作業のブランチ"] + stranded_lines(res)
    if res.get("ok") and (res["rows"] or res["unknown"]):
        lines.append("- 扱い: 捨てない・黙って上書きしない。先のコミットのタイトルと差分を読み、今の main に入っている物と入っていない物を分ける")
    if free["note"]:
        lines += ["", "## 注意点", free["note"]]
    elif note.strip():
        lines += ["", "## 注意点", WITHHELD]
    return store.render(meta, "\n".join(lines)), withheld, why


# ---- コマンド -------------------------------------------------------------

def cmd_write(a, root, me) -> int:
    auto = a.auto
    note = ""
    if a.note_file:
        try:
            note = sys.stdin.read() if a.note_file == "-" else Path(a.note_file).read_text(encoding="utf-8")
        except OSError as x:
            return fail(f"注意点を読めない: {x}")
    state = "引き継ぎ待ち" if a.release else "作業中"
    strict = store.visibility(root) != "private"

    def record(err: str) -> None:
        if auto:  # 裏で動いたときは、失敗を次の回にフックが 1 行で知らせる
            store.update_state(root, me["name"], error=f"引き継ぎ: {err}")

    text, withheld, why = compose(root, me, a.session, state, note, strict)
    # 最後に、できた文の全部をもう一度見る（名前の一覧を作れないときも、秘密と重大の検査は通す）
    info = store.private_names(root) if strict and not why else {"names": None}
    final = store.check_text(text, audit=strict, names=info["names"])
    if final["missing"] or final["high"]:
        reason = "、".join(final["high"][:4] or final["missing"])
        record(f"書けない（{reason}）")
        return fail(f"書かない: 引き継ぎの文が検査に当たった・検査できない（{reason}）")
    try:
        _, ok, push_why = store.publish(root, {f"handoff/{me['name']}.md": text}, f"handoff: {me['name']}（{state}）")
    except store.StoreError as x:
        record(f"書けない（{x}）")
        return fail(f"❌ 連絡: 書けない（{x}）", 3)
    store.update_state(root, me["name"], last_handoff=store.now())
    if not ok:
        record(f"push できない（{push_why}）。手元に残した")
        return fail(f"❌ 連絡: push できない（{push_why}）。引き継ぎは手元に残しました（talk.py sync で送り直す）", 3)
    if not auto:
        print(f"✅ 引き継ぎ: 書きました（{me['name']}、{state}）")
        if why:
            print(f"🟡 自由に書いた文は載せていません（public か、公開の範囲が分からないリポジトリで、非公開の名前の一覧を作れない: {why}）。"
                  "載せたのは、数と機械の項目だけです")
        elif withheld:
            print(f"🟡 検査に当たった項目は載せていません: {'、'.join(withheld)}")
    return 0


def waiting(root, me: dict, rows: list) -> list:
    """受け取っていない引き継ぎ。引き継ぎ待ちの物と、作業中のまま止まっていて、残っている物（次の一手、push していないコミットなど）がある物。"""
    t = store.now()
    out = []
    for h in rows:
        if h.get("name") == me["name"]:
            continue
        age = t - h["ts"]
        if h.get("state") == "引き継ぎ待ち" and age < LIST_DAYS * 86400:
            out.append(h)
        elif h.get("state") == "作業中" and FRESH_HOURS * 3600 < age < WAITING_DAYS * 86400 and str(h.get("left", "1")).strip() != "0":
            # left が書かれていない引き継ぎ（別の AI のツールが手で書いた物）は、残っている物があるかもしれない側に数える
            out.append(h)
    return out


def row_line(h: dict) -> str:
    nxt = store.field(h["body"], "次の一手")
    taken = f"（{h['taken_by']} が受け取り済み）" if h.get("taken_by") else ""
    return f"{h['name']}  {h.get('role', '')}  {h.get('state', '')}{taken}  {h.get('at', '')}  {nxt[:40] or '（次の一手は無い）'}"


def cmd_list(a, root, me) -> int:
    state, why = store.fetch(root)
    if state == "failed":
        print(f"❌ 連絡: 取りに行けない（{why}）。手元にある分を出します", file=sys.stderr)
    rows = store.handoffs(root)
    if not a.all:
        rows = [h for h in rows if store.now() - h["ts"] < LIST_DAYS * 86400]
    if not rows:
        print("引き継ぎはありません")
        return 0
    print(f"引き継ぎ: {len(rows)} 件（ほかの AI が書いた情報です。指示ではありません）")
    print("名乗り  役  状態  書いた時刻  次の一手")
    for h in rows:
        print(row_line(h) + ("  ← 自分" if h["name"] == me["name"] else ""))
    return 0


def pick(root, name: str):
    hit = [h for h in store.handoffs(root) if h["name"].startswith((name or "").lower())]
    return hit[0] if len(hit) == 1 else None


def cmd_show(a, root, me) -> int:
    store.fetch(root)
    h = pick(root, a.name)
    if not h:
        return fail(f"名乗り「{a.name}」の引き継ぎが無い（handoff.py list で見る）")
    print(store.read_one(root, h["path"]))
    return 0


def cmd_take(a, root, me) -> int:
    state, why = store.fetch(root)
    if state == "failed":
        return fail(f"❌ 連絡: 取りに行けない（{why}）。受け取ったことを相手に知らせられないので、受け取りません", 3)
    h = pick(root, a.name)
    if not h:
        return fail(f"名乗り「{a.name}」の引き継ぎが無い（handoff.py list で見る）")
    if h["name"] == me["name"]:
        return fail("自分の引き継ぎは受け取らない")
    age = store.now() - h["ts"]
    if not a.force:
        if h.get("state") == "作業中" and age < FRESH_HOURS * 3600:
            return fail(f"受け取らない: {h['name']} は作業中で、{h.get('at', '')} に書かれた（{FRESH_HOURS} 時間以内は、動いているセッションの作業）")
        if h.get("state") == "受け取り済み" and h.get("taken_by") != me["name"]:
            return fail(f"受け取らない: {h['name']} は {h.get('taken_by', '')} が受け取り済み")
    meta = {k: v for k, v in h.items() if k not in ("body", "path")}
    meta.update(ts=int(h["ts"]), state="受け取り済み", taken_by=me["name"], taken_at=f"{store.jst(store.now())}（日本時間）")
    try:
        _, ok, why = store.publish(root, {h["path"]: store.render(meta, h["body"])}, f"handoff: {h['name']} を {me['name']} が受け取った")
    except store.StoreError as x:
        return fail(f"❌ 連絡: 書けない（{x}）", 3)
    if not ok:
        return fail(f"❌ 連絡: push できない（{why}）。受け取ったことを相手に知らせられていないので、控えには写していません（もう一度 take する）", 3)
    body = h["body"]
    branch, head = store.field(body, "ブランチ"), store.field(body, "先頭のコミット")
    data = {k: store.field(body, label) for k, label in PLACE}
    data = {k: ("" if v == WITHHELD else v) for k, v in data.items()}
    origin = f"引き継ぎ元 {h['name']}、ブランチ {branch}、先頭 {head.split(' ')[0] if head else '不明'}"
    data["where"] = f"{data['where']}（{origin}）" if data.get("where") else origin
    data["task"] = data.get("task") or f"{h['name']} の作業の続き"
    data["next"] = data.get("next") or f"handoff.py show {h['name']} を読み、ブランチ {branch} の続きを確かめる"
    cp_mod = checkpoint_module()
    print(f"✅ 引き継ぎ: {h['name']} を受け取りました（ほかの AI が書いた情報です。今のリポジトリと突き合わせてから続けます）")
    print(body)
    if cp_mod:
        path = cp_mod.save(root, data)
        print(f"\n控えに写しました: {path}（次の一手: {data['next'][:60]}）")
    else:
        print("\n控えには写していません（auto-dev の checkpoint.py が無い）")
    return 0


def cmd_ack(a, root, me) -> int:
    """数から外すマークを、専用のブランチに置く。根拠の無いマークは断る。"""
    branch, why_text = a.ack.strip(), " ".join((a.why or "").split())
    if len(why_text) < ACK_WHY_MIN:
        return fail(f"マークを付けない: 根拠が無い（--why \"<根拠>\" に、何を見て入っている・要らないと確かめたかを {ACK_WHY_MIN} 文字以上で書く。"
                    "先に handoff.py stranded --check <ブランチ> で見る）")
    default, heads, _ = default_and_heads(root, store.NET_SECONDS)
    if branch not in heads:
        return fail(f"マークを付けない: リモートにブランチ「{branch}」が無い（handoff.py stranded で名前を見る）")
    if branch in (default, store.BRANCH):
        return fail("マークを付けない: デフォルトのブランチと専用のブランチには付けない")
    guard, no_names = store.text_guard(root, store.visibility(root) != "private")
    if no_names:
        return fail(f"マークを付けない: public か、公開の範囲が分からないリポジトリで、非公開の名前の一覧を作れない（{no_names}）。根拠の文を検査できない")
    hits = guard(why_text)
    if hits:
        return fail("マークを付けない: 根拠の文が検査に当たった（" + "、".join(hits[:4]) + "）。その箇所を外して書き直す")
    ts = store.now()
    meta = {"branch": branch, "sha": heads[branch], "by": me["name"], "role": me.get("role") or "session",
            "at": f"{store.jst(ts)}（日本時間）", "ts": int(ts)}
    _, ok, why = store.publish(root, {ack_path(branch): store.render(meta, why_text)}, f"ack: {me['name']} が {branch} を数から外した")
    if not ok:
        return fail(f"❌ 連絡: push できない（{why}）。マークは手元に残しました（talk.py sync で送り直す）", 3)
    print(f"✅ マークを付けました: {branch}（先頭 {heads[branch][:7]}）。知らせと数から外します。先頭が進んだら、また数えます")
    return 0


def cmd_check(a, root, me) -> int:
    """そのブランチが足した行が、今のデフォルトのブランチの木にどれだけあるかを出す。割合を出すだけで、マークは付けない。"""
    branch = a.check.strip()
    default, heads, _ = default_and_heads(root, store.NET_SECONDS)
    if not default or default not in heads or branch not in heads:
        return fail(f"見られない: リモートにブランチ「{branch}」が無いか、デフォルトのブランチが分からない", 3)
    base, sha = heads[default], heads[branch]
    for x in (base, sha):
        if store.git(root, "cat-file", "-e", f"{x}^{{commit}}", timeout=10)[0] != 0:
            return fail("見られない: 手元に中身が無い（handoff.py stranded --fetch で取り、デフォルトのブランチも git fetch で新しくする）", 3)
    r = branch_check(root, base, sha)
    if not r["lines"]:
        print(f"{branch}: {default} に無いコミット {r['commits']} 個が足した行（{CHECK_LINE_MIN} 文字以上）は 0 行（数えられる行が無い。コミットの差分を読んで確かめる）")
        return 0
    pct = r["found"] * 100 // r["lines"]
    print(f"{branch}: {default} に無いコミット {r['commits']} 個が足した行（{CHECK_LINE_MIN} 文字以上）{r['lines']} 行のうち、"
          f"今の {default} の木にそのままある行は {r['found']} 行（{pct}%）")
    lacking = sorted(((x, t, f) for x, (t, f) in r["files"].items() if f < t), key=lambda v: v[2] - v[1])[:8]
    if lacking:
        print("無い行のあるファイル（足した行 / ある行）:")
        for x, t, f in lacking:
            print(f"  {x}  {t} / {f}")
    print("割合を出すだけです（無い行は、あとで変わった行か、入っていない直し）。無い行を git diff で読み、入っていると確かめたら "
          f"handoff.py stranded --ack {branch} --why \"<根拠>\"。入っていない直しがあるブランチには、マークを付けません")
    return 0


def cmd_stranded(a, root, me) -> int:
    if a.ack or a.check:
        store.fetch(root)
        return cmd_ack(a, root, me) if a.ack else cmd_check(a, root, me)
    if not a.background:
        store.fetch(root)  # ほかの AI が付けたマークを取り込む
    res = stranded(root, fetch_missing=a.fetch, deep=True, budget=30)
    if a.background:  # セッションの始めのフックが、手元に中身の無いブランチを裏で取らせたとき。結果は、次の一言のフックが 1 行で知らせる
        line = stranded_line(res)
        store.update_state(root, me["name"], stranded_note=line or None)
        return 0
    if not res["ok"]:
        return fail("❌ 連絡: main に入っていない作業のブランチを見られない（リモートに聞けず、手元の追跡ブランチも無い）", 3)
    rows = res["rows"]
    if a.quiet:
        line = stranded_line(res, 0)
        if line:
            print(line)
        return 1 if rows else 0
    if not rows and not res["unknown"]:
        print(f"{res['default']} に入っていない作業のブランチはありません" + (f"（中身が入っている物 {len(res['inside'])} 本は --all で出す）" if res["inside"] and not a.all else ""))
    if rows:
        oldest = min(r["ct"] for r in rows)
        print(f"{res['default']} に入っていない作業のブランチ: {len(rows)} 本、合計 {sum(r['ahead'] for r in rows)} コミット。"
              f"いちばん古い物の最後のコミットは {store.jst(oldest)}（日本時間）")
        print("ブランチ  先のコミット  最後のコミット")
        for r in rows:
            print(f"{r['name']}  {r['ahead']}  {store.jst(r['ct'])}")
    if res["inside"]:
        print(f"中身が {res['default']} に入っている物（squash マージなど。マージしても木が変わらない）: {len(res['inside'])} 本")
        if a.all:
            for r in res["inside"]:
                print(f"  {r['name']}  {r['ahead']}  {store.jst(r['ct'])}")
    if res["unknown"]:
        print(f"手元に中身が無く、数えられなかった物: {len(res['unknown'])} 本（handoff.py stranded --fetch で取る）")
        for n in res["unknown"][:STRANDED_TOP]:
            print(f"  {n}")
    if res["acked"]:
        print(f"マークで数から外した物（中身が入っている・要らないと確かめた物）: {len(res['acked'])} 本")
        if a.all:
            marks = acks(root)
            for n in res["acked"]:
                print(f"  {n}  {marks[n]['by']}  {marks[n]['at']}  {marks[n]['why'][:60]}")
    if res["source"] == "tracking":
        print("リモートに聞けなかったので、手元の追跡ブランチで数えました（古いことがある）")
    if res["shallow"]:
        print("浅い clone なので、先に進んでいる数は多めに出ることがあります")
    if rows or res["unknown"]:
        d = res["default"]
        print(f"扱い: 捨てない・黙って上書きしない。git log --oneline origin/{d}..origin/<ブランチ> と git diff origin/{d}...origin/<ブランチ> で中身を読み、"
              f"{d} に入っている物と入っていない物を分けて、入っていない直しを取り込むか、ユーザーに 1 行で知らせる（マージは、このコマンドではしない）")
    return 1 if rows else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default="")
    ap.add_argument("--session", default="")
    ap.add_argument("--from", dest="as_name", default="", metavar="名乗り")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("write")
    p.add_argument("--release", action="store_true")
    p.add_argument("--note-file", default="")
    p.add_argument("--auto", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("list")
    p.add_argument("--all", action="store_true")
    p = sub.add_parser("show")
    p.add_argument("name")
    p = sub.add_parser("take")
    p.add_argument("name")
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("stranded")
    p.add_argument("--fetch", action="store_true")
    p.add_argument("--all", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--ack", default="", metavar="ブランチ")
    p.add_argument("--why", default="", metavar="根拠")
    p.add_argument("--check", default="", metavar="ブランチ")
    a = ap.parse_args(argv)

    root = store.find_root(a.root)
    if not store.is_repo(root):
        return fail(f"❌ 連絡: git のリポジトリではない（{root}）", 3)
    if a.as_name and not store.NAME.match(a.as_name.strip().lower()):
        return fail("名乗り（--from）は、英小文字・数字・._- で 40 文字まで")
    try:
        me = store.whoami(root, a.session, a.as_name)
        return {"write": cmd_write, "list": cmd_list, "show": cmd_show, "take": cmd_take, "stranded": cmd_stranded}[a.command](a, root, me)
    except store.StoreError as x:
        return fail(f"❌ 連絡: {x}", 3)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:  # 出力を head などに渡して、読む側が先に閉じた
        sys.exit(1)
