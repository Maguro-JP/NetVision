#!/usr/bin/env python3
"""試験（テスト）を疑うための検査。試験の側が間違っている形を、機械で拾う。

このファイルの名前を test_ で始めない（試験を集める道具が、このファイルを試験として動かし、中の関数を試験と数える）。

試験が通っても、試験が間違っていれば、何も確かめていない。試験が落ちても、間違っているのが試験の側のことがある。
落ちた試験に合わせてコードを変える前に、通った試験を根拠にする前に、試験そのものを見る。
人が読んで決めること（その試験が、今の設計を確かめているか）は機械では決められないので、
機械で分かる形だけを拾って、読む所を絞る。

拾う形（どれも注意。読んで決める）:
  設計    先頭の文書（docstring）に、何を確かめる試験か（「確かめること」「〜を見る」）が無い
  中身    test_ で始まる関数に、確かめる文（assert、self.assert〜、raises、確かめる名前の関数の呼び出し）が無い
  HOME    試験が動かすスクリプトが HOME（~/.config、~/.claude）を読むのに、試験が置き場を差し替えていない。
          スクリプトが環境変数で置き場を替えられるなら、その変数を、条件なしで渡しているかを見る。
          本物の置き場の中身で、結果が変わる（名前の一覧のある環境でだけ落ちる試験があった）。
          試験が直に起こすシェルのスクリプト（subprocess の並びの中の .sh）も見る。本物の置き場に書く試験は、
          本物の記録を汚す（起動役を動かす試験が、差し戻しの記録に、試験の行を足し続けた）
  時刻    試験に日付の定数があり、動かすスクリプトが今の時刻を読むのに、試験が時刻を渡していない。
          日がたつと落ちる（日付を決め打ちした試験が、その日を過ぎて落ちた）
  飛ばし  飛ばしている試験（skip）の数。飛ばした試験は、落ちても見えない（情報）

使い方:
  tests_doubt.py [ROOT]                  リポジトリの試験の全部（git が追っている test_*.py と *_test.py）
  tests_doubt.py [ROOT] --diff [BASE]    BASE（既定は origin/main か HEAD）から変わった試験だけ
  tests_doubt.py [ROOT] --json
終了コードは 0（注意で止めない）。--strict を付けると、注意が 1 件でもあれば 1。

理由があって残す所は、試験の中に「test-doubt: ignore <種類>（理由）」と書く（その種類を、そのファイルで拾わない）。

配った先のリポジトリでは、.claude/skills/ の中の試験を見ない（スキルの元のリポジトリの写しで、直すのは元の側）。

限界: Python の試験だけを見る。形から拾うので、当たっても間違いとは限らず、当たらなくても正しいとは限らない。
"""

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ASSERT_NAMES = ("assert", "fail", "check", "expect", "verify", "ensure", "raises")
HOME_READ = re.compile(r"Path\.home\(\)|expanduser\(|environ(?:\.get)?\(?\[?[\"']HOME[\"']|[\"']~/|\$HOME\b|\$\{HOME\b")
HOME_SET = re.compile(r"[\"']HOME[\"']|HOME=")
ENV_NAME = re.compile(r"(?:environ(?:\.get)?\s*[\[(]\s*[\"']|\$\{)([A-Z][A-Z0-9_]+)(?:[\"']|:-)")
IMPORT = re.compile(r"^\s*(?:import|from)\s+([A-Za-z_][\w]*)", re.M)
IGNORE = re.compile(r"test-doubt: ?ignore ?([^\s（(]+)")
NOW_READ = re.compile(r"datetime\.now\(|date\.today\(|time\.time\(|utcnow\(")
NOW_GIVEN = re.compile(r"now\s*=|now\(|today|NOW|freeze|utime|timedelta|--date|--now|ts\s*=")
DATE = re.compile(r"(?<!\d)20\d\d-\d\d-\d\d(?!\d)")
SCRIPT = re.compile(r"[\"']([\w./-]*?([\w-]+\.py))[\"']")
# 試験が直に起こすシェルのスクリプト（subprocess の並びの中の .sh）。名前が文字列で出るだけの物は、動かしていないので見ない
LAUNCH_SH = re.compile(r"(?:run|Popen|check_output|check_call|call)\(\s*\[[^\]\n]*?[\"']([\w./-]*?([\w-]+\.sh))[\"']")
SKIP = re.compile(r"skipTest\(|unittest\.skip|pytest\.mark\.skip|@skip")
PURPOSE = re.compile(r"確かめ|を見る")


def git(root: Path, *args) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def is_skill_source(root: Path) -> bool:
    """スキルの元のリポジトリか（根の CLAUDE.md が「# Ciel」で始まる）。"""
    try:
        return (root / "CLAUDE.md").read_text(encoding="utf-8", errors="replace").startswith("# Ciel")
    except OSError:
        return False


def test_files(root: Path, base) -> list:
    if base is None:
        names = git(root, "ls-files").splitlines()
    else:
        ref = base or ("origin/main" if git(root, "rev-parse", "-q", "--verify", "origin/main") else "HEAD")
        names = set(git(root, "diff", "--name-only", "--diff-filter=ACMR", ref).splitlines())
        names |= set(git(root, "ls-files", "--others", "--exclude-standard").splitlines())
    copies = not is_skill_source(root)  # 配った先では、スキルの写しの試験を見ない
    return sorted(n for n in names if is_test(n) and (root / n).is_file() and not (copies and n.startswith(".claude/skills/")))


def has_assertion(node, helpers: set) -> bool:
    for n in ast.walk(node):
        if isinstance(n, (ast.Assert, ast.Raise)):
            return True
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name.lower().startswith(ASSERT_NAMES) or name in helpers:
                return True
    return False


def empty_tests(tree) -> list:
    """確かめる文の無い、test_ の関数の名前。同じファイルの、確かめる文のある関数を呼んでいれば、確かめていると数える。"""
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    helpers = {f.name for f in funcs if not f.name.startswith("test") and has_assertion(f, set())}
    return [f.name for f in funcs if f.name.startswith("test_") and not has_assertion(f, helpers)]


def scripts_under_test(root: Path, rel: str, text: str) -> list:
    """試験の文に名前の出るスクリプトのうち、近くにある物（同じ場所、../hooks、../scripts、リポジトリの根から）。"""
    here = (root / rel).parent
    found = []
    for full, name in SCRIPT.findall(text) + LAUNCH_SH.findall(text):
        if name == Path(rel).name or name.startswith("test_"):
            continue
        for cand in (here / full, here / name, here.parent / "hooks" / name, here.parent / "scripts" / name, root / full):
            if cand.is_file() and cand not in found:
                found.append(cand)
                break
    return found


def helper_texts(root: Path, rel: str, text: str) -> list:
    here = (root / rel).parent
    out = []
    for name in set(IMPORT.findall(text)):
        f = here / f"{name}.py"
        if f.is_file() and f.name != Path(rel).name:
            try:
                out.append(f.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return out


def only_conditional(tree, names: set) -> bool:
    """名前が、条件（if）の中でだけ出てくるか（条件が外れた試験は、本物の置き場で動く）。"""
    parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    hits = []
    for n in ast.walk(tree):
        if not ((isinstance(n, ast.Constant) and n.value in names) or (isinstance(n, ast.keyword) and n.arg in names)):
            continue
        p, cond = n, False
        while p in parents:
            p = parents[p]
            if isinstance(p, (ast.If, ast.IfExp)):
                cond = True
                break
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                break
        hits.append(cond)
    return bool(hits) and all(hits)


def home_gap(name: str, src: str, around: str, tree) -> str:
    """スクリプトが HOME を読む所ごとに、試験が置き場を替えているかを見る。足りなければ 1 行、足りていれば空。"""
    lines = src.splitlines()
    for i, line in enumerate(lines):
        if not HOME_READ.search(line):
            continue
        names = set(ENV_NAME.findall("\n".join(lines[max(0, i - 2):i + 1]))) - {"HOME"}
        if not names:
            return f"動かす {name} が HOME を読むのに、試験が HOME を差し替えていない（本物の置き場で結果が変わる）"
        used = {n for n in names if n in around}
        if not used:
            return f"動かす {name} が HOME を読むのに、試験が置き場（{'、'.join(sorted(names))}）を渡していない（本物の置き場で結果が変わる）"
        if only_conditional(tree, used):
            return f"動かす {name} の置き場（{'、'.join(sorted(used))}）を、条件つきでしか渡していない（条件が外れた試験は、本物の置き場で動く）"
    return ""


def check_file(root: Path, rel: str) -> list:
    """[(種類, 重さ, 文)]"""
    try:
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(text)
    except (OSError, SyntaxError, ValueError) as x:
        return [("読めない", "注意", f"試験を読めない（{type(x).__name__}）")]
    out = []
    if not PURPOSE.search(ast.get_docstring(tree) or ""):
        out.append(("設計", "注意", "先頭の文書に、何を確かめる試験かが無い（「確かめること」を書く）"))
    empty = empty_tests(tree)
    if empty:
        out.append(("中身", "注意", f"確かめる文の無い試験が {len(empty)} 個（{'、'.join(empty[:3])}{' ほか' if len(empty) > 3 else ''}）"))
    under = scripts_under_test(root, rel, text)
    sources = {}
    for p in under:
        try:
            sources[p.name] = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    around = text + "".join(helper_texts(root, rel, text))  # 試験が読み込む、同じ場所の補助のファイルも見る
    if not HOME_SET.search(around):
        for name, src in sources.items():
            said = home_gap(name, src, around, tree)
            if said:
                out.append(("HOME", "注意", said))
    reads_now = [n for n, s in sources.items() if NOW_READ.search(s)]
    if reads_now and DATE.search(text) and not NOW_GIVEN.search(text):
        out.append(("時刻", "注意", f"日付の定数があり、動かす {'、'.join(reads_now[:3])} が今の時刻を読むのに、試験が時刻を渡していない（日がたつと落ちる）"))
    skips = len(SKIP.findall(text))
    if skips:
        out.append(("飛ばし", "情報", f"飛ばしている試験が {skips} か所（飛ばした試験は、落ちても見えない）"))
    skip = set(IGNORE.findall(text))
    return [r for r in out if r[0] not in skip]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="試験（テスト）を疑うための検査")
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--diff", nargs="?", const="", default=None, metavar="BASE")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    files = test_files(root, a.diff)
    rows = [(f, kind, level, said) for f in files for kind, level, said in check_file(root, f)]
    warn = sum(1 for r in rows if r[2] == "注意")
    info = sum(1 for r in rows if r[2] == "情報")
    if a.json:
        print(json.dumps({"files": len(files), "warn": warn, "info": info,
                          "rows": [{"file": f, "kind": k, "level": lv, "text": s} for f, k, lv, s in rows]}, ensure_ascii=False))
    else:
        for f, kind, level, said in rows:
            print(f"  -- [{level}] {f}: {kind}: {said}")
        scope = "変わった試験" if a.diff is not None else "試験"
        print(f"試験の確認: 重大 0 / 注意 {warn} / 情報 {info}（{scope} {len(files)} 本。当たった所は、読んで、試験とコードのどちらが間違いかを決める）")
    return 1 if a.strict and warn else 0


if __name__ == "__main__":
    sys.exit(main())
