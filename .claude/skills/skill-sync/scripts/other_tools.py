#!/usr/bin/env python3
"""Claude Code のほかの AI のツール（Codex、Gemini CLI、Copilot など）でも、リポジトリのスキルを使えるようにする。

スキルは .claude/skills/<名前>/SKILL.md にある。形は、公開されている Agent Skills の決まり（name と description の付いた SKILL.md）と
同じなので、そのツールが探す置き場に見せれば、そのまま使える。公式の文書を 2026-12-12 に読んだ:
  - Codex: 今の場所からリポジトリの根までの .agents/skills を探す。リンクのスキルのフォルダもたどる（https://developers.openai.com/codex/skills ）
  - Gemini CLI: .gemini/skills か .agents/skills（https://geminicli.com/docs/cli/skills ）
  - GitHub Copilot: .github/skills、.claude/skills、.agents/skills（https://docs.github.com/en/copilot/concepts/agents/about-agent-skills ）
  - .agents/skills は、ツールをまたぐ置き場として広く使われている（https://agentskills.io/client-implementation/adding-skills-support ）
  - Claude Code の文書（https://code.claude.com/docs/en/skills ）に .agents/skills は無い。Claude Code の側で、スキルが二重に見えることは無い

やること:
  1. .agents/skills/<名前> を、../../.claude/skills/<名前> へのリンクにする。写しは作らない（写しは、元と食い違う）。
     リンクでない物（そのリポジトリが自分で置いたスキル）には触らない。行き先の無くなったリンクは消す
  2. AGENTS.md に、マークの付いた節を入れる・最新にする。決まりは CLAUDE.md にあること、スキルの置き場、
     フックは Claude Code でしか動かないので出す前の検査を自分で動かすこと、スキルの一覧（名前と、description の頭）を書く。
     スキルを自分で見つけないツールは、この節から SKILL.md を読む。マークの外の行は変えない

限界: リンクを作れない所（Windows で、git の core.symlinks が false）では、リンクは、行き先を書いた小さいファイルになる。
      そのときは 2 の節だけが効く。フック（.claude/settings.json の検査とゲート）は、ほかのツールでは動かない。

使い方:
  other_tools.py [--root DIR]            見るだけ。直す所があれば終了コード 1
  other_tools.py [--root DIR] --apply    リンクと節を作る・最新にする
"""

import argparse
import os
import re
import sys
from pathlib import Path

FILE = "AGENTS.md"
SKILLS = Path(".claude") / "skills"
SHARED = Path(".agents") / "skills"
TARGET = "../../.claude/skills/"
PRECHECK = SKILLS / "verify-before-done" / "scripts" / "precheck.py"
START = "<!-- ciel-skills:start（このマークの間は、スキル skill-sync が書き換えます。ほかの行には触りません） -->"
END = "<!-- ciel-skills:end -->"
BLOCK = re.compile(r"<!-- ciel-skills:start[^\n]*-->\n.*?<!-- ciel-skills:end -->\n?", re.S)
HEAD_MAX = 60


def skills(root: Path) -> list:
    """[(名前, description)]。name と description のある SKILL.md だけ。名前はディレクトリの名前と同じ物だけ（ほかのツールは、違う物を読まない）。"""
    out = []
    base = Path(root) / SKILLS
    for f in sorted(base.glob("*/SKILL.md")) if base.is_dir() else []:
        m = re.match(r"---\n(.*?)\n---\n", f.read_text(encoding="utf-8", errors="replace"), re.S)
        fm = m.group(1) if m else ""
        name = re.search(r"^name:\s*(.+)$", fm, re.M)
        desc = re.search(r"^description:\s*(.+)$", fm, re.M)
        if name and desc and name.group(1).strip() == f.parent.name:
            out.append((f.parent.name, desc.group(1).strip().strip("\"'")))
    return out


def head(description: str) -> str:
    """一覧に出す、description の頭（最初の文。長ければ切る）。表を崩す文字は外す。"""
    first = re.split(r"(?<=。)", description, maxsplit=1)[0].replace("|", "／").strip()
    return first if len(first) <= HEAD_MAX else first[:HEAD_MAX - 1] + "…"


def link_plan(root: Path, names: list) -> dict:
    """リンクの、作る物・消す物・触れない物（同じ名前の、リンクでない物がある）。"""
    base = Path(root) / SHARED
    make, blocked = [], []
    for n in names:
        p = base / n
        if p.is_symlink():
            if os.readlink(p) != TARGET + n:
                make.append(n)
        elif p.exists():
            blocked.append(n)
        else:
            make.append(n)
    stale = [p.name for p in sorted(base.iterdir()) if p.is_symlink() and os.readlink(p).startswith(TARGET) and p.name not in names] if base.is_dir() else []
    return {"make": make, "remove": stale, "blocked": blocked}


def link_apply(root: Path, plan: dict) -> None:
    base = Path(root) / SHARED
    if plan["make"]:
        base.mkdir(parents=True, exist_ok=True)
    for n in plan["remove"]:
        (base / n).unlink()
    for n in plan["make"]:
        p = base / n
        if p.is_symlink():
            p.unlink()
        os.symlink(TARGET + n, p, target_is_directory=True)


def section(root: Path, found: list) -> str:
    lines = [START, "## このリポジトリの決まりとスキル（どの AI のツールでも）", "",
             "- 決まりは、根の `CLAUDE.md` にあります。作業の前に読み、Claude Code と同じ決まりで動きます（ユーザーの指示が一番上です）。",
             "- スキル（場面ごとの手順）は `.claude/skills/<名前>/SKILL.md` にあります。同じ物が `.agents/skills/<名前>` にも見えます。",
             "  スキルを自分で見つけるツール（Codex、Gemini CLI、Copilot など）は、そこから読みます。",
             "  見つけないツールは、下の一覧で場面に当たるスキルの `SKILL.md` を読んで、その手順に従います。",
             "- フック（`.claude/settings.json` の検査とゲート）は、Claude Code でしか動きません。"
             + (f"ほかのツールは、PR の前に自分で検査を動かします: `python3 {PRECHECK.as_posix()}`" if (Path(root) / PRECHECK).is_file()
                else "ほかのツールは、コミットや PR の前に、そのリポジトリの検査を自分で動かします。"),
             "", "| スキル | 使う場面 |", "|---|---|"]
    lines += [f"| {n} | {head(d)} |" for n, d in found]
    return "\n".join(lines + [END]) + "\n"


def merged(text: str, block: str) -> str:
    """節を入れた・最新にした文。マークの付いた節の外は、1 文字も変えない。"""
    if BLOCK.search(text):
        return BLOCK.sub(lambda _: block, text, count=1)
    if not text.strip():
        return block
    return text + ("" if text.endswith("\n") else "\n") + "\n" + block


def run(root, apply: bool = False) -> str:
    """すること（apply なら、したこと）の 1 行。何も無ければ空。スキルの無いリポジトリでは何もしない。"""
    root = Path(root)
    found = skills(root)
    if not found:
        return ""
    plan = link_plan(root, [n for n, _ in found])
    path = root / FILE
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    new = merged(old, section(root, found))
    said = []
    if plan["make"] or plan["remove"]:
        said.append(f".agents/skills のリンクを {len(plan['make'])} 本{'作った' if apply else '作る'}"
                    + (f"、{len(plan['remove'])} 本{'消した' if apply else '消す'}" if plan["remove"] else ""))
    if new != old:
        said.append(f"AGENTS.md のスキルの節を{'最新にした' if apply else '最新にする'}")
    if apply:
        link_apply(root, plan)
        if new != old:
            path.write_text(new, encoding="utf-8")
    if plan["blocked"] and said:
        said.append(f"同じ名前の、リンクでない物には触らない（{'、'.join(plan['blocked'][:5])}）")
    return "、".join(said)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=".")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    if not root.is_dir():
        print(f"ディレクトリが無い: {root}", file=sys.stderr)
        return 2
    said = run(root, a.apply)
    print(f"ほかの AI のツール（{root.name}）: " + (said or "同じ（何もしない）"))
    return 0 if a.apply or not said else 1


if __name__ == "__main__":
    sys.exit(main())
