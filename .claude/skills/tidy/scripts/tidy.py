#!/usr/bin/env python3
"""使い終えたリモートのブランチを見つけて消す。

  tidy.py <owner/repo>            消せるブランチを出すだけ（何も消さない）
  tidy.py <owner/repo> --apply    消す

消せるのは次のどちらか。どちらでもないブランチは残す。
  - そのブランチの PR がマージ済み（squash でも可。main ブランチに同じコミットが無くても PR の状態で判定する）
  - main ブランチに全部含まれている（PR を作らずに取り込んだもの、空のブランチ）
デフォルトブランチ、開いている PR のブランチ、PR が無くmain ブランチに無いコミットを持つブランチは消さない。
引き継ぎと会話の専用のブランチ（claude/handoff-talk）も消さない。

削除は API（DELETE git/refs）で行う。この環境の `git push --delete` はプロキシで切られることがある。
"""
import json, subprocess, sys, tempfile, urllib.parse


def gh(*args, check=True):
    r = subprocess.run(["gh", "api", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"gh api {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r.stdout


# 消さないブランチ。引き継ぎと会話の専用のブランチ（handoff-talk）は、PR も無く main ともつながらないまま、ずっと使う
KEEP_ALWAYS = {"claude/handoff-talk": "引き継ぎと会話の専用のブランチ（handoff-talk）"}


def judge(branches, default, open_heads, contained, closed_prs):
    """消すブランチと残すブランチを決める。API は呼ばない（closed_prs はブランチ名から閉じた PR の一覧を返す関数）。

    消せるのは、デフォルトブランチに含まれるか、閉じた PR がマージ済みのブランチだけ。
    デフォルトブランチ、開いている PR のブランチ、含まれず PR もマージされていないブランチ（未マージの変更）は、消すと戻せないので残す。
    """
    keep, drop = [], []
    for b in branches:
        if b == default:
            continue
        if b in KEEP_ALWAYS:
            keep.append((b, KEEP_ALWAYS[b]))
            continue
        if b in open_heads:
            keep.append((b, "PR が開いている"))
            continue
        if b in contained:
            drop.append((b, "main ブランチに含まれる"))
            continue
        prs = closed_prs(b)
        if any(p.get("merged_at") for p in prs):
            drop.append((b, f"PR #{[p['number'] for p in prs if p.get('merged_at')][0]} がマージ済み"))
        else:
            keep.append((b, "PR が無く、main ブランチに無いコミットがある" if not prs else "PR は閉じたがマージされていない"))
    return keep, drop


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        return 2
    repo, apply = a[0], "--apply" in a
    owner = repo.split("/")[0]
    default = json.loads(gh(f"repos/{repo}"))["default_branch"]

    branches = []
    page = 1
    while True:
        chunk = json.loads(gh(f"repos/{repo}/branches?per_page=100&page={page}"))
        branches += [b["name"] for b in chunk]
        if len(chunk) < 100:
            break
        page += 1

    open_heads = {p["head"]["ref"] for p in json.loads(gh(f"repos/{repo}/pulls?state=open&per_page=100"))}

    # main ブランチに含まれるかは、コミットだけ取った clone で見る（compare API はブランチ名に / があると通らない）
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", f"https://github.com/{repo}.git", d], check=True)
        merged_local = subprocess.run(["git", "-C", d, "branch", "-r", "--merged", f"origin/{default}", "--format=%(refname:short)"],
                                      capture_output=True, text=True, check=True).stdout.split()
    contained = {b.removeprefix("origin/") for b in merged_local}

    def closed_prs(b):
        q = urllib.parse.quote(f"{owner}:{b}", safe="")
        return json.loads(gh(f"repos/{repo}/pulls?state=closed&head={q}&per_page=5", check=False) or "[]")

    keep, drop = judge(branches, default, open_heads, contained, closed_prs)

    print(f"{repo}（main ブランチ {default}）: ブランチ {len(keep) + len(drop)} 本、消せる {len(drop)}、残す {len(keep)}")
    for b, why in drop:
        print(f"  消す  {b}  — {why}")
    for b, why in keep:
        print(f"  残す  {b}  — {why}")
    if not apply:
        if drop:
            print("消すには --apply を付ける。")
        return 0
    done, failed = 0, []
    for b, _ in drop:
        r = subprocess.run(["gh", "api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{urllib.parse.quote(b, safe='')}"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            done += 1
        else:
            failed.append(b)
            if len(failed) == 1:
                print(f"  消せない: {r.stderr.strip()[:120]}")
    print(f"消した: {done}/{len(drop)}")
    if failed:
        # クラウドのセッションは、プロキシが削除の API も git push --delete も通さない。
        # 手元の端末で1行で消せるように、そのまま貼れる形で出す
        print("この環境からは消せない。手元の端末で次を実行するか、GitHub の画面（Branches）で消す:")
        print(f"  git push origin --delete {' '.join(failed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
