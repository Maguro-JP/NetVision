#!/usr/bin/env python3
"""PreToolUse フック（Bash の git push）: これから出すコミットのメッセージに、セッションの URL・ルーティンの ID・メールがあれば止める。

precheck.py の「commit messages」の段は PR の前に動くが、作業のブランチへの push はその前にもある（途中で止まったときのための push）。
担当（エージェント）のコミットに付いたセッションの URL の行が、取り込んだあとの push で、公開のブランチに出た。
出たあとは、ブランチを消すまで GitHub に残るので、出る前に止める。見る形は precheck.py の段と同じ。
見るのは、まだどのリモートにも無いコミットだけ（出てしまった物で、あとの push を止め続けない）。

環境変数:
  CONTENT_AUDIT_OFF=1   止める
"""

import json
import os
import re
import subprocess
import sys

PUSH = re.compile(r"\bgit\b(?:\s+-C\s+(\S+))?[^\n;|&]*?\bpush\b([^\n;|&]*)")
CD = re.compile(r"(?:^|[;&|(]\s*)cd\s+([^\s;&|)]+)")
# precheck.py の「commit messages」の段と同じ形
LEAK = re.compile(r"claude\.ai/code/session_\w+|\bsession_01\w+|\btrig_01\w+|[\w.+-]+@(?!anthropic\.com\b|users\.noreply\.github\.com\b)[\w-]+\.[a-z]{2,}")


def git(tree: str, *args):
    try:
        r = subprocess.run(["git", "-C", tree, *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def refs(rest: str) -> list:
    """push に書いた、出す側の名前（無ければ HEAD）。オプションと、最初の語（リモートの名前）は除く。"""
    words = [w.strip("'\"") for w in rest.split() if not w.startswith("-")]
    out = [w.lstrip("+").split(":", 1)[0] for w in words[1:]]
    return [w for w in out if w] or ["HEAD"]


def leaks(tree: str, ref: str) -> list:
    """そのブランチの、まだどのリモートにも無いコミットのうち、メッセージに書いてはいけない物がある物。(sha, 一致) の列。
    名前が読めない（変数のまま、タグ、無いブランチ）ときは、分からないので空。"""
    out = git(tree, "log", "--format=%h%x00%B%x01", ref, "--not", "--remotes")
    found = []
    for row in (out or "").split("\x01"):
        sha, _, body = row.strip().partition("\x00")
        m = LEAK.search(body)
        if sha and m:
            found.append((sha, m.group(0)))
    return found


def main() -> int:
    if os.environ.get("CONTENT_AUDIT_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(d, dict) or d.get("tool_name") != "Bash":
        return 0
    cmd = str((d.get("tool_input") or {}).get("command", ""))
    cwd = str(d.get("cwd") or os.getcwd())
    bad = []
    for m in PUSH.finditer(cmd):
        if "--delete" in m.group(2) or "--dry-run" in m.group(2):
            continue
        # 置き場は、git -C の先。無ければ、同じコマンドの中の、手前の最後の cd の先。無ければ、今の場所
        cds = [c.group(1) for c in CD.finditer(cmd[:m.start()])]
        tree = (m.group(1) or (cds[-1] if cds else cwd)).strip("'\"")
        if not os.path.isabs(tree):
            tree = os.path.join(cwd, tree)
        for ref in refs(m.group(2)):
            bad += [x for x in leaks(tree, ref) if x not in bad]
    if not bad:
        return 0
    sha, hit = bad[0]
    print(f"push するコミットのメッセージに、セッションの URL・ID・メールが入っている（{len(bad)} 件。{sha}: {hit[:24]}…）。"
          "出す前に、その行を消してコミットを書き直す（取り込んだ担当のコミットは、取り込み直して amend する。content-audit）", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
