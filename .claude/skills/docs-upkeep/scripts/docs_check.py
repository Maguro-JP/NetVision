#!/usr/bin/env python3
"""README と docs とスキルの文を、今のリポジトリと突き合わせる。

誤り（exit 1）: 壊れた相対リンク、無いファイルへの言及、スキル一覧の抜けと余り、README か USAGE から辿れない docs、
スクリプトに無いオプション、値の要るオプションの値なし。
注意（exit 0）: 古くなる数（「（N 件）」）、予定の語、2 つの文書にある同じ段落、強調の記号（**）、
リポジトリの根から動かない相対パスのコマンド。

使い方: docs_check.py [root]   root の既定はカレント
"""

import ast
import glob
import os
import re
import sys
from pathlib import Path

DOC_GLOBS = ["README.md", "CONTRIBUTING.md", "docs/*.md", ".claude/skills/*/SKILL.md", ".claude/skills/*/references/*.md"]
LINK = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)\)")
BACKTICK_PATH = re.compile(r"`((?:\.{1,2}/)?[\w.-]+(?:/[\w.-]+)+\.(?:py|sh|md|json|ya?ml|toml|txt|csv|bat))`")
COUNT = re.compile(r"[（(]\s*\d+\s*件\s*[）)]")
PLAN = re.compile(r"する予定|の予定だ|予定。|\bTBD\b|あとで直す|後で直す|仮置き")
EMPH = re.compile(r"\*\*[^*\n]+\*\*")
TABLE_SKILL = re.compile(r"^\|\s*\[?`([a-z0-9][a-z0-9-]*)`")
FENCE = re.compile(r"^\s*(?:>\s*)*(?:(?:[-*+]|\d+[.)])\s+)*(`{3,}|~{3,})(.*)$")
INLINE = re.compile(r"(?<!`)(`{1,2})(?!`)(.+?)(?<!`)\1(?!`)")
SCRIPT = re.compile(r"^(?:.*/)?([\w.-]+\.(?:py|sh))$")
OPTION = re.compile(r"^(--[A-Za-z][\w-]*)(=?)")
REDIRECT = re.compile(r"\d*(?:>>?|<{1,3})(?:&[\d-])?")
LAUNCHER = re.compile(r"^(?:python3?|bash|sh|env|time|timeout|nohup|sudo|exec|-|run:|if|then|do|else|!|\$|-\S*|\d+\w?|\w+=.*)$")
RELATIVE = re.compile(r"^(?:\$ )?(?:(?:python3?|bash|sh)\s+)?(?:\./)?((?:scripts|hooks)/[\w./-]+)")
SKIP_DIRS = {".git", "node_modules", "worktrees", "__pycache__", ".venv", "venv"}
END = ""  # 角かっことリダイレクトの切れ目。値には数えない


def fenced_lines(lines):
    """コードの囲み（``` と ~~~）の中の行の番号（1 始まり）。例として書いたリンクを本物と数えないため。
    字下げと箇条書きの中の囲みも見る。閉じていない囲みは、ファイルの終わりまでを囲みとする。"""
    inside, opener = set(), None
    for n, line in enumerate(lines, 1):
        m = FENCE.match(line)
        if opener is None:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                opener = m.group(1)
            continue
        if m and m.group(1)[0] == opener[0] and len(m.group(1)) >= len(opener) and not m.group(2).strip():
            opener = None
            continue
        inside.add(n)
    return inside


def mentioned_exists(root: Path, doc: Path, pth: str) -> bool:
    """言及先が実在するか。スキルの文は、自分のディレクトリと隣のスキルからの相対で書く。
    スキルの文に出る対象リポジトリ側の場所（docs/reports/pending.md、.claude/hooks/check.sh）は、ここには無いので見ない。"""
    skills_root = root / ".claude" / "skills"
    try:
        in_skill = doc.resolve().relative_to(skills_root.resolve())
        skill_dir = skills_root / in_skill.parts[0]
    except ValueError:
        skill_dir = None
    siblings = {d.name for d in skills_root.iterdir() if d.is_dir()} if skills_root.is_dir() else set()
    if skill_dir is None:
        return (root / pth).exists() or (doc.parent / pth).exists() or (pth.split("/")[0] in siblings and (skills_root / pth).exists())
    if pth.startswith(".claude/skills/"):
        return (root / pth).exists()
    first = pth.split("/")[0]
    if first in ("scripts", "hooks", "references", "templates", "assets") or first in siblings:
        return (skill_dir / pth).exists() or (skills_root / pth).exists() or (doc.parent / pth).exists()
    return True  # 対象リポジトリ側の場所。ここでは確かめられない


def split_commands(text):
    """1 行を、コマンドごとの語の並びに分ける。引用符、<…>、$(…) は 1 語にし、$(…) の中は別のコマンドとしても返す。"""
    commands, words, word, i = [], [], None, 0

    def flush(*extra):
        nonlocal word
        if word is not None:
            words.append(word)
        words.extend(extra)
        word = None

    while i < len(text):
        c, step = text[i], 1
        if c == "\\" and i + 1 < len(text):
            word, step = (word or "") + text[i + 1], 2
        elif c in "\"'":
            end = text.find(c, i + 1)
            end = len(text) if end < 0 else end
            word, step = (word or "") + text[i + 1:end], end - i + 1
        elif c == "<" and re.match(r"<[^<>\s][^<>]*>", text[i:]):
            step = text.index(">", i) - i + 1
            word = (word or "") + text[i:i + step]
        elif c == "(" and (word is None or word.endswith("$")):
            depth, end = 1, i + 1
            while end < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[end], 0)
                end += 1
            commands += split_commands(text[i + 1:end - (depth == 0)])
            word, step = (word or "") + "()", end - i
        elif c == "[" and word is None and not re.match(r"\[\s*-", text[i:]):
            end = text.find("]", i)
            end = len(text) - 1 if end < 0 else end
            word, step = text[i:end + 1], end - i + 1
        elif c == "#" and word is None:
            break
        elif c in "|;&)":
            flush()
            commands.append(words)
            words = []
        elif (word is None or word.isdigit()) and REDIRECT.match(text[i:]) and c in "<>":
            word = None  # 2> の 2 は値ではない
            flush(END)
            step = REDIRECT.match(text[i:]).end()
        elif c in "[]":
            flush(END)
        elif c.isspace():
            flush()
        else:
            word = (word or "") + c
        i += step
    flush()
    return [w for w in [*commands, words] if w]


def doc_commands(lines, fenced):
    """(行の番号, 囲みの中か, コマンドの文) を返す。行末の \\ でつないだ行は 1 行にし、番号は最初の行とする。"""
    n = 1
    while n <= len(lines):
        start, line = n, lines[n - 1]
        if n in fenced:
            line = re.sub(r"^\s*(?:>\s*)*", "", line)
            while line.endswith("\\") and n + 1 in fenced:
                n += 1
                line = line[:-1] + " " + re.sub(r"^\s*(?:>\s*)*", "", lines[n - 1])
            yield start, True, line
        if not FENCE.match(line):  # 囲みの中のひな形の文にも、バッククォートのコマンドがある
            for m in INLINE.finditer(line):
                yield start, False, m.group(2).strip().replace("\\|", "|")  # 表の中の | は \| と書く
        n += 1


class Scripts:
    """リポジトリのスクリプトを、文書に書かれた名前から探し、オプションの定義を読む。"""

    def __init__(self, root: Path):
        self.root, self.by_name, self.cache = root, {}, {}
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                if f.endswith((".py", ".sh")):
                    self.by_name.setdefault(f, []).append(Path(base) / f)

    def find(self, written: str, doc: Path, skill_dir):
        name = written.rsplit("/", 1)[-1]
        if "/" not in written:
            own = [skill_dir / d / name for d in ("scripts", "hooks")] if skill_dir else []
            return [p for p in own if p.is_file()] or self.by_name.get(name, [])
        written = re.sub(r"^(?:\./|[^/]*[$<>][^/]*/)+", "", written)  # ./ と、$DIR/ や <場所>/ を外す
        bases = [self.root, *([skill_dir, skill_dir.parent] if skill_dir else []), doc.parent]
        for base in bases:
            if (base / written).is_file():
                return [base / written]
        # clone した場所から書いたパス（./Ciel/scripts/install.sh、~/Ciel/.claude/skills/…）
        return [p for p in self.by_name.get(name, []) if written.endswith("/" + p.relative_to(self.root).as_posix())]

    def load(self, path: Path):
        """(中身, {オプション: 値が要るか})。定義が 2 つ以上あれば、全部が値を求めるときだけ、要るとする。"""
        if path not in self.cache:
            text, needs = path.read_text(encoding="utf-8", errors="replace"), {}
            try:
                tree = ast.parse(text) if path.suffix == ".py" else None
            except (SyntaxError, ValueError):
                tree = None  # 読めないスクリプトは、無いオプションだけを見る
            for node in ast.walk(tree) if tree else []:
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"):
                    continue
                kw = {k.arg: k.value for k in node.keywords}
                nargs = getattr(kw.get("nargs"), "value", None)
                value = "action" not in kw and None not in kw and nargs not in ("?", "*", 0)
                for a in node.args:
                    if isinstance(a, ast.Constant) and str(a.value).startswith("--"):
                        needs[a.value] = needs.get(a.value, True) and value
            self.cache[path] = (text, needs)
        return self.cache[path]


def check_command(words, doc, skill_dir, scripts):
    """1 つのコマンドの、無いオプションと、値の無いオプション。スクリプトを動かす形だけを見る（ruff check x.py などは見ない）。"""
    at = next((i for i, w in enumerate(words) if not LAUNCHER.match(w)), None)
    m = SCRIPT.match(words[at]) if at is not None else None
    found = [scripts.load(p) for p in scripts.find(words[at], doc, skill_dir)] if m else []
    if not found:
        return
    args = words[at + 1:]
    for i, w in enumerate(args):
        if w == "--":
            return  # この先は、ほかの道具に渡す引数
        o = OPTION.match(w)
        if not o or o.group(1) == "--help" or re.search(r"[<>…*]", w.split("=")[0]):
            continue
        opt = o.group(1)
        if not any(re.search(re.escape(opt) + r"(?![\w-])", text) for text, _ in found):
            yield f"無いオプション: {m.group(1)} {opt}"
        elif not o.group(2) and all(needs.get(opt, False) for _, needs in found):
            following = args[i + 1] if i + 1 < len(args) else END
            if following == END or following.startswith("--"):
                yield f"値の無いオプション: {m.group(1)} {opt}"


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    errors, notes = [], []
    docs = []
    for g in DOC_GLOBS:
        docs += [Path(p) for p in sorted(glob.glob(str(root / g)))]
    skills = sorted(d.name for d in (root / ".claude" / "skills").iterdir() if d.is_dir()) if (root / ".claude" / "skills").is_dir() else []
    paragraphs = {}
    scripts = Scripts(root)
    for doc in docs:
        rel = doc.relative_to(root)
        text = doc.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        fenced = fenced_lines(lines)
        for n, line in enumerate(lines, 1):
            in_fence = n in fenced  # 囲みの中は、リンクと言及を見ない
            for target in [] if in_fence else LINK.findall(re.sub(r"`[^`]*`", "", line)):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                t = target.split("#")[0].split("?")[0]
                if not t or any(c in t for c in "<>*$"):
                    continue
                if not (doc.parent / t).exists() and not (root / t).exists():
                    errors.append(f"{rel}:{n} 壊れたリンク: {target}")
            for pth in BACKTICK_PATH.findall(line) if rel.name != "SOURCES.md" and not in_fence else []:  # 出典の表は相手のリポジトリの場所を書く
                if pth.startswith("~") or any(c in pth for c in "<>*$") or re.search(r"YYYY|NNN", pth):
                    continue  # ひな形（YYYY など）と置き換えの印は見ない
                if not mentioned_exists(root, doc, pth):
                    errors.append(f"{rel}:{n} 無いファイルへの言及: {pth}")
            if COUNT.search(line) and "reports/" not in str(rel):
                notes.append(f"{rel}:{n} 古くなる数: {COUNT.search(line).group(0)}（数は本文に書かない）")
            bare = re.sub(r"「[^」]*」|`[^`]*`", "", line)  # 引用とコードの中は見ない
            if PLAN.search(bare):
                notes.append(f"{rel}:{n} 予定の語: {PLAN.search(bare).group(0)}（成果物の表に書くか、消す）")
            if EMPH.search(line) and rel.name in ("README.md", "USAGE.md", "CONTRIBUTING.md"):
                notes.append(f"{rel}:{n} 強調の記号: {EMPH.search(line).group(0)[:40]}")
        parts = rel.parts
        skill_dir = root.joinpath(*parts[:3]) if parts[:2] == (".claude", "skills") else None
        for n, in_fence, command in doc_commands(lines, fenced) if rel.name != "SOURCES.md" else []:
            for words in split_commands(command):
                errors += [f"{rel}:{n} {e}" for e in check_command(words, doc, skill_dir, scripts)]
            m = RELATIVE.match(command) if in_fence and skill_dir else None
            if m and not (root / m.group(1)).exists() and (skill_dir / m.group(1)).exists():
                notes.append(f"{rel}:{n} 根から動かないパス: {m.group(1)}（{skill_dir.relative_to(root)}/ から書く）")
        for para in re.split(r"\n\s*\n", text):
            p = re.sub(r"\s+", " ", para).strip()
            if len(p) >= 80 and not p.startswith(("|", "```", "#", "-", "<")):
                if p in paragraphs and paragraphs[p] != rel:
                    notes.append(f"{rel} と {paragraphs[p]} に同じ段落: {p[:40]}…")
                paragraphs.setdefault(p, rel)
    # スキル一覧の抜けと余り
    for name in ("README.md", "docs/USAGE.md"):
        f = root / name
        if not f.exists() or not skills:
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        listed = {m.group(1) for line in text.splitlines() for m in [TABLE_SKILL.match(line)] if m}
        if not listed:
            continue
        for s in skills:
            if s not in listed:
                errors.append(f"{name} の一覧に無いスキル: {s}")
        for s in sorted(listed - set(skills)):
            errors.append(f"{name} の一覧にあるが無いスキル: {s}")
    # 辿れない docs
    entry = ""
    for name in ("README.md", "docs/USAGE.md"):
        if (root / name).exists():
            entry += (root / name).read_text(encoding="utf-8", errors="replace")
    for d in sorted((root / "docs").glob("*.md")) if (root / "docs").is_dir() else []:
        if d.name == "USAGE.md":
            continue
        if f"docs/{d.name}" not in entry and d.name not in entry:
            errors.append(f"docs/{d.name} は README からも USAGE からも辿れない")
    print(f"== docs-upkeep: {root.name} ==")
    for e in errors:
        print(f"  !! [誤り] {e}")
    for n in notes:
        print(f"  ? [注意] {n}")
    print(f"  誤り {len(errors)} / 注意 {len(notes)}（文書 {len(docs)}、スキル {len(skills)}）")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
