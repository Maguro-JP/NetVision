#!/usr/bin/env python3
"""リポジトリの CI が流している lint を、手元で同じ引数で流し、base との分かれ目から増えた指摘で落とす（precheck の lint の段）。

precheck が CI の lint を流さないと、手元の precheck は通るのに、PR の CI が落ちる（B-026。あるリポジトリで、CI の最後の段の
ruff check が B904・E501・I001 で落ちたのに、配った precheck は全部の段が通っていた）。code-check の crash_check は ruff を
--isolated と決まった規則で流すので、リポジトリの設定（pyproject.toml の [tool.ruff]）も CI の引数も見ない。

拾うコマンド（.github/workflows/*.yml と *.yaml の run の段から。npx、pnpm exec、yarn、uv run、poetry run、python -m などの前置きも読む）:
  ruff check、ruff format --check（--diff も）、eslint、black --check、isort --check、flake8、prettier --check、
  npm run lint（pnpm、yarn、bun も。名前が lint か eslint で始まるスクリプト）
  workflow に ruff check が無くても、pyproject.toml の [tool.ruff] か ruff.toml があれば ruff check . を流す
書き換えない: ruff には --no-fix と --no-cache を足し、eslint の --fix は --fix-dry-run に替えて --cache を外す。
  flake8 の --output-file は外す。ファイルを書き換えるか書き出すスクリプト（--write、--fix、--output-file）は流さない
判定:
  手元の指摘が 0 なら通る。指摘があれば、base との分かれ目の木（git archive を一時ディレクトリに書き出す。作業ツリーと .git には
  触らない）でも同じコマンドを流し、増えた指摘だけを新しい指摘にする。main がもともと赤くても、どの PR も落ちて進めなくなることはない
  新しい指摘があれば落ちる。ベースからある指摘は注意で、数だけ出す
  CI の lint のツールが手元に無いときと、動かせなかったときは「飛ばした（ツールが無い）」「動かせなかった」と出し、通ったことにしない
  CI で落ちても止まらない段（continue-on-error、|| true）の指摘と、手元では同じに流せない物（${{ }} の式、書き換える形）は注意

使い方: ci_lint.py [--diff <base>] [--root DIR] [--list]
  --diff の既定は、origin のデフォルトブランチとの分かれ目（precheck と同じ）。--list は拾ったコマンドを出すだけ
環境変数: CODE_CHECK_NO_TOOLS=1 でツールを全部無い物として扱う（code-check の tools.py と同じ）
終了コード: 新しい指摘があるか、CI の lint を流せなかったら 1
"""

import argparse
import importlib
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent.parent / "code-check" / "scripts"
tools = None
if (TOOLS_DIR / "tools.py").exists():
    # ツールの探し方（~/.local/bin と npm の global も見る、CODE_CHECK_NO_TOOLS、入れ方の案内）を code-check と同じにする
    sys.path.insert(0, str(TOOLS_DIR))
    tools = importlib.import_module("tools")

PY_TOOLS = ("ruff", "black", "isort", "flake8")
NODE_TOOLS = ("eslint", "prettier")
PMS = ("npm", "pnpm", "yarn", "bun")
# ツールの前に付く前置き。外したあとの - で始まる語（npx --no-install、uv run --frozen）も外す
RUNNERS = (("npx",), ("pnpx",), ("bunx",), ("uvx",), ("pipx", "run"), ("npm", "exec"), ("pnpm", "exec"), ("pnpm", "dlx"), ("yarn", "exec"),
           ("yarn", "dlx"), ("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"), ("hatch", "run"), ("rye", "run"),
           ("python", "-m"), ("python3", "-m"), ("py", "-m"))
LINT_SCRIPT = re.compile(r"^(?:es)?lint(?:[:._-][\w:.-]*)?$")
# 指摘ではなく、ツールが動かなかったときの終了コード。124 は時間切れ、126 と 127 は起動できない
TOOL_ERRORS = {"ruff": {2}, "eslint": {2}, "black": {123}, "prettier": {2}}
NG = ("落ちた", "飛ばした", "動かせなかった")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

RUFF_CHECK_DROP = ("--fix", "--no-fix", "--fix-only", "--no-fix-only", "--unsafe-fixes", "--no-unsafe-fixes", "--diff", "-w", "--watch",
                   "--statistics", "--show-fixes", "--no-show-fixes", "-q", "--quiet", "-s", "--silent", "-e", "--exit-zero",
                   "--exit-non-zero-on-fix", "--add-noqa", "--show-files", "--show-settings", "-n", "--no-cache")
RUFF_FORMAT_DROP = ("--check", "--diff", "-q", "--quiet", "-s", "--silent", "-n", "--no-cache", "--exit-non-zero-on-format")
RUFF_VALUED = ("--output-format", "-o", "--output-file", "--cache-dir")
ESLINT_DROP = ("--fix", "--fix-dry-run", "--cache", "--color", "--no-color")
ESLINT_VALUED = ("-f", "--format", "-o", "--output-file", "--cache-location", "--cache-file", "--cache-strategy")


@dataclass
class Lint:
    kind: str               # ruff-check / ruff-format / eslint / generic / script
    tool: str               # 手元で探すツール（ruff、eslint、npm …）
    words: list             # CI に書かれたコマンドの語
    args: list              # ツールに渡す引数（script は、パッケージマネージャーのあとの語）
    cwd: str = "."          # リポジトリの根からの相対
    blocking: bool = True   # 落ちたら CI が落ちるか（continue-on-error、|| true、--exit-zero の段は落ちない）
    required: bool = True   # CI が流す物か（設定から足した物は False。ツールが無くても止めない）
    origin: str = ""        # 拾った所
    reason: str = ""        # 手元では CI と同じに流せない理由

    def label(self) -> str:
        where = "" if self.cwd in (".", "") else f"、{self.cwd} で"
        return f"{' '.join(self.words)}（{self.origin}{where}）"


@dataclass
class Result:
    lint: Lint
    state: str                                  # 落ちた / 飛ばした / 動かせなかった / 通った / 注意
    new: list = field(default_factory=list)     # 新しい指摘（出す行）
    codes: list = field(default_factory=list)   # 新しい指摘の規則
    old: int = 0                                # ベースからある指摘の数
    note: str = ""
    missing: str = ""                           # 飛ばしたときの、無いツール（ruff、node_modules）


# ---- workflow を読む ------------------------------------------------------------------------------------------
def read_yaml(text: str, use_yaml: bool = True):
    """workflow を読む。PyYAML があれば使い（実績のある読み手を先に使う）、無ければ小さな読み手で読む。"""
    if use_yaml:
        try:
            import yaml
        except ImportError:
            yaml = None
        if yaml is not None:
            try:
                return yaml.safe_load(text)
            except yaml.YAMLError:
                return mini_yaml(text)  # GitHub でも読めない形。小さな読み手で、読めるところまで読む
    return mini_yaml(text)


KEY = re.compile(r"""^(?P<k>"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'#\[\]{},][^#]*?)\s*:(?:\s+(?P<v>.*))?$""")
BLOCK = re.compile(r"^[|>][-+0-9]*\s*(?:#.*)?$")


def mini_yaml(text: str):
    """workflow が使うブロックの形だけを読む小さな読み手（字下げの mapping と sequence、1 行の値、| と > の塊）。
    PyYAML が無い所でも、run と working-directory と continue-on-error を同じに読むため。flow の [a] や {a: b} は文字のまま残す。"""
    rows = [r.rstrip() for r in text.replace("\t", "    ").splitlines()]
    node, _ = _y_block(rows, 0, 0)
    return node


def _y_skip(rows, i):
    """空行、コメントの行、文書の区切りを飛ばした次の行。"""
    while i < len(rows):
        s = rows[i].strip()
        if s and not s.startswith("#") and s not in ("---", "..."):
            break
        i += 1
    return i


def _y_ind(row) -> int:
    return len(row) - len(row.lstrip(" "))


def _y_item(s) -> bool:
    return s == "-" or s.startswith("- ")


def _y_past(rows, i, ind):
    """ind より深い行を飛ばした次の行。"""
    while True:
        j = _y_skip(rows, i)
        if j >= len(rows) or _y_ind(rows[j]) <= ind:
            return j
        i = j + 1


def _y_scalar(v: str) -> str:
    v = v.strip()
    if v.startswith("#"):
        return ""
    m = re.match(r'"((?:[^"\\]|\\.)*)"', v)
    if m:
        return re.sub(r"\\(.)", lambda x: {"n": "\n", "t": "\t"}.get(x.group(1), x.group(1)), m.group(1))
    m = re.match(r"'((?:[^']|'')*)'", v)
    if m:
        return m.group(1).replace("''", "'")
    m = re.search(r"\s#", v)
    return (v[:m.start()] if m else v).strip()


def _y_block(rows, i, ind):
    """i から、字下げ ind 以上の塊を 1 つ読む。(値, 次の行)"""
    i = _y_skip(rows, i)
    if i >= len(rows) or _y_ind(rows[i]) < ind:
        return None, i
    ind = _y_ind(rows[i])
    return _y_seq(rows, i, ind) if _y_item(rows[i].strip()) else _y_map(rows, i, ind)


def _y_seq(rows, i, ind):
    out = []
    while True:
        i = _y_skip(rows, i)
        if i >= len(rows) or _y_ind(rows[i]) != ind or not _y_item(rows[i].strip()):
            return out, i
        s = rows[i].strip()
        body = s[1:].lstrip(" ")
        col = ind + len(s) - len(body)
        if not body:
            val, i = _y_block(rows, i + 1, ind + 1)
        elif _y_item(body) or KEY.match(body):
            rows[i] = " " * col + body  # 「- key: v」は、key の列から始まる mapping として読む
            val, i = _y_block(rows, i, col)
        else:
            val, i = _y_value(body, rows, i + 1, ind)
        out.append(val)


def _y_map(rows, i, ind):
    out = {}
    while True:
        i = _y_skip(rows, i)
        if i >= len(rows) or _y_ind(rows[i]) != ind:
            return out, i
        s = rows[i].strip()
        m = KEY.match(s)
        if not m or _y_item(s):
            i = _y_past(rows, i + 1, ind)  # 読めない行は、その下の深い行ごと飛ばす
            continue
        out[_y_scalar(m.group("k"))], i = _y_value(m.group("v") or "", rows, i + 1, ind)


def _y_value(rest, rows, i, ind):
    """「key:」か「-」のあとの値。rest は同じ行の残り、i は次の行、ind は key の字下げ。(値, 次の行)"""
    rest = rest.strip()
    if BLOCK.match(rest):
        return _y_literal(rest[0], rows, i, ind)
    if rest and not rest.startswith("#"):
        if rest[0] in "'\"":
            return _y_scalar(rest), _y_past(rows, i, ind)
        parts, j = [_y_scalar(rest)], i
        while True:  # 平の値の続きの行（key より深い）は、空白 1 つでつなぐ
            k = _y_skip(rows, j)
            if k >= len(rows) or _y_ind(rows[k]) <= ind:
                return " ".join(p for p in parts if p), k
            parts.append(_y_scalar(rows[k]))
            j = k + 1
    j = _y_skip(rows, i)
    if j < len(rows) and (_y_ind(rows[j]) > ind or (_y_ind(rows[j]) == ind and _y_item(rows[j].strip()))):
        return _y_block(rows, j, _y_ind(rows[j]))
    return None, i


def _y_literal(style, rows, i, ind):
    """| と > の塊。字下げは、最初の中身の行で決まる。塊の中の # はコメントではなく中身。"""
    lines, j, col = [], i, None
    while j < len(rows):
        row = rows[j]
        if row.strip():
            n = _y_ind(row)
            if n <= ind or (col is not None and n < col):
                break
            col = n if col is None else col
            lines.append(row[col:])
        else:
            lines.append("")
        j += 1
    while lines and not lines[-1]:
        lines.pop()
    text = "\n".join(lines)
    return (re.sub(r"(?<!\n)\n(?!\n)", " ", text) if style == ">" else text), j


def workflow_steps(data) -> list:
    """読んだ workflow から、run のある段を (run の文, working-directory, continue-on-error) で返す。"""
    out = []
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        return out
    top = _default_wd(data)
    for job in data["jobs"].values():
        if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
            continue
        wd = _default_wd(job) or top
        for step in job["steps"]:
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                coe = str(step.get("continue-on-error", "")).strip().lower() == "true"
                out.append((step["run"], str(step.get("working-directory") or wd or "."), coe))
    return out


def _default_wd(node) -> str:
    d = node.get("defaults")
    r = d.get("run") if isinstance(d, dict) else None
    w = r.get("working-directory") if isinstance(r, dict) else None
    return str(w) if w else ""


# ---- run の文を、コマンドに分けて lint を拾う -----------------------------------------------------------------
def commands_of(run: str) -> list:
    """run の文を、コマンドごとの (語の列, 落ちたら段が落ちるか, cd で移った先) に分ける。"""
    out, cd = [], "."
    for line in re.sub(r"\\\r?\n", " ", run).splitlines():  # 行末の \ は次の行に続く
        line = re.sub(r"(?:^|\s)\d*(?:>>?|<)&?\s*\S+", " ", line.strip())  # リダイレクト（2>&1、> out.txt）は外す
        if not line.strip() or line.strip().startswith("#"):
            continue
        try:
            lex = shlex.shlex(line, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            words = [w for w in lex if w not in ("(", ")", "{", "}")]  # (cd web && npm run lint) の括弧は引数ではない
        except ValueError:
            continue  # 閉じていない引用符。シェルでも動かない
        segs, cur = [], []
        for w in words:
            if w and set(w) <= set("&|;"):
                segs.append((cur, w))
                cur = []
            else:
                cur.append(w)
        segs.append((cur, ""))
        for k, (cmd, op) in enumerate(segs):
            if not cmd:
                continue
            if cmd[0] == "cd" and len(cmd) == 2:
                cd = posixpath.normpath(posixpath.join(cd, cmd[1]))
                continue
            nxt = segs[k + 1][0] if k + 1 < len(segs) else []
            # 「|| true」「|| echo」「|| exit 0」が後ろにあれば、落ちても段は落ちない（CI は止まらない）
            swallowed = op == "||" and bool(nxt) and (nxt[0] in ("true", ":", "echo", "printf") or nxt[:2] == ["exit", "0"])
            out.append((cmd, not swallowed, cd))
    return out


def _name(word: str) -> str:
    return re.sub(r"\.(?:exe|cmd|bat)$", "", word.replace("\\", "/").rsplit("/", 1)[-1].lower())


def classify(words: list):
    """CI のコマンドの語から (種類, ツール, 引数) を決める。lint でなければ None。"""
    w = list(words)
    while w and re.match(r"^[A-Za-z_]\w*=", w[0]):  # FOO=1 ruff check .
        w = w[1:]
    if w[:1] == ["time"]:
        w = w[1:]
    if not w:
        return None
    first = _name(w[0])
    if first in PMS:  # npm run lint、yarn lint、pnpm run lint:py
        rest = w[1:]
        explicit = rest[:1] in (["run"], ["run-script"])
        rest = rest[1:] if explicit else rest
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        if not explicit and first != "npm" and rest and _name(rest[0]) in PY_TOOLS + NODE_TOOLS:
            w = rest  # yarn eslint .、pnpm prettier --check .（run の無い形は、ツールを呼ぶ。JSON で読めるので先に見る）
        elif rest and LINT_SCRIPT.match(rest[0]) and (explicit or first != "npm"):
            return ("script", first, w[1:])
    for pre in RUNNERS:
        if len(w) > len(pre) and _name(w[0]) == pre[0] and w[1:len(pre)] == list(pre[1:]):
            w = w[len(pre):]
            while w and w[0].startswith("-"):
                w = w[1:]
            break
    if not w:
        return None
    tool, args = _name(w[0]), w[1:]
    if tool == "ruff" and args[:1] == ["check"]:
        return ("ruff-check", "ruff", args[1:])
    if tool == "ruff" and args[:1] == ["format"] and {"--check", "--diff"} & set(args):
        return ("ruff-format", "ruff", args[1:])
    if tool == "eslint":
        return ("eslint", "eslint", args)
    if tool == "black" and {"--check", "--diff"} & set(args):
        return ("generic", "black", args)
    if tool == "isort" and {"--check", "--check-only", "-c", "--diff"} & set(args):
        return ("generic", "isort", args)
    if tool == "flake8":
        return ("generic", "flake8", args)
    if tool == "prettier" and {"--check", "-c", "--list-different", "-l"} & set(args) and not {"--write", "-w"} & set(args):
        return ("generic", "prettier", args)
    return None


def _script_name(args: list) -> str:
    rest = args[1:] if args[:1] in (["run"], ["run-script"]) else args
    rest = [a for a in rest if not a.startswith("-")]
    return rest[0] if rest else ""


def _package_json(d: Path) -> dict:
    try:
        data = json.loads((d / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _reason(root: Path, lint: Lint) -> str:
    """手元では CI と同じに流せない理由。空なら流せる。"""
    if any(re.search(r"\$|`", w) for w in lint.words) or "$" in lint.cwd:
        return "CI の式や変数（${{ }}、$X）が入っていて、手元では同じ引数にできない"
    if posixpath.isabs(lint.cwd) or lint.cwd.split("/")[0] in ("..", "~"):
        return "リポジトリの外で流す形"
    if lint.kind == "script":
        script = (_package_json(root / lint.cwd).get("scripts") or {}).get(_script_name(lint.args))
        if isinstance(script, str) and re.search(r"--fix\b|--write\b|--output-file\b|(?:^|\s)-w(?:\s|$)", script):
            return "スクリプトがファイルを書き換えるか書き出す形（--fix、--write、--output-file）なので、手元では流さない"
    return ""


def _ruff_config(root: Path) -> str:
    for n in ("ruff.toml", ".ruff.toml"):
        if (root / n).is_file():
            return n
    try:
        text = (root / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    return "pyproject.toml の [tool.ruff]" if re.search(r"^\s*\[tool\.ruff[\].]", text, re.M) else ""


def collect(root: Path, use_yaml: bool = True) -> list:
    """CI の workflow と設定から、手元で流す lint のコマンドを集める。"""
    found, seen = [], {}
    wf = root / ".github" / "workflows"
    for p in sorted(list(wf.glob("*.yml")) + list(wf.glob("*.yaml"))) if wf.is_dir() else []:
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        origin = p.relative_to(root).as_posix()
        for run, wd, coe in workflow_steps(read_yaml(text, use_yaml)):
            for words, ok, sub in commands_of(run):
                c = classify(words)
                if not c:
                    continue
                kind, tool, args = c
                cwd = posixpath.normpath(posixpath.join(wd.strip() or ".", sub))
                quiet = kind == "ruff-check" and bool({"--fix-only", "--exit-zero", "-e"} & set(args))  # CI で指摘があっても落ちない
                lint = Lint(kind, tool, list(words), list(args), cwd, ok and not coe and not quiet, True, origin)
                lint.reason = _reason(root, lint)
                key = (tuple(words), cwd)
                if key in seen:
                    seen[key].blocking = seen[key].blocking or lint.blocking
                    continue
                seen[key] = lint
                found.append(lint)
    cfg = _ruff_config(root)
    if cfg and not any(x.kind == "ruff-check" for x in found):
        # CI に無くても、リポジトリが ruff の規則を決めているなら、その規則で増やした指摘を見る。ツールが無ければ止めない
        found.append(Lint("ruff-check", "ruff", ["ruff", "check", "."], ["."], ".", True, False, cfg))
    return found


# ---- 手元で流す -----------------------------------------------------------------------------------------------
def find(name: str):
    if os.environ.get("CODE_CHECK_NO_TOOLS") == "1":
        return None
    return tools.find(name) if tools else shutil.which(name)


def _install_hint(tool: str) -> str:
    if tool in NODE_TOOLS:
        return "npm ci などで node_modules を入れる"
    if tools and any(t["name"] == tool for t in tools.TOOLS):
        return tools.INSTALL_CMD
    return f"pip install --user {tool}"


def locate(lint: Lint, root: Path, cwd: Path):
    """手元のツールの実行ファイルと、無いときの理由。リポジトリの node_modules と .venv の物を先に使う（CI が入れる版に近い）。"""
    if lint.kind == "script":
        exe = find(lint.tool)
        if not exe:
            return None, lint.tool
        deps = any(_package_json(d).get(k) for d in (cwd, root) for k in ("dependencies", "devDependencies"))
        if deps and not any((d / "node_modules").is_dir() for d in (cwd, root)):
            return None, "node_modules。npm ci などで入れる"
        return exe, ""
    if os.environ.get("CODE_CHECK_NO_TOOLS") != "1":
        if lint.tool in NODE_TOOLS:
            near = [d / "node_modules" / ".bin" / (lint.tool + ext) for d in (cwd, root) for ext in ("", ".cmd")]
        else:
            near = [root / v / sub for v in (".venv", "venv") for sub in (f"bin/{lint.tool}", f"Scripts/{lint.tool}.exe")]
        for p in near:
            if p.is_file():
                return str(p), ""
    exe = find(lint.tool)
    return (exe, "") if exe else (None, f"{lint.tool}。入れ方: {_install_hint(lint.tool)}")


def _drop(args: list, flags=(), valued=()) -> list:
    """書き換える・出力の形を変える・ファイルに書く引数を外す。valued は値を 1 つ取る（--x v と --x=v）。"""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in flags or any(a.startswith(v + "=") for v in valued):
            continue
        elif a in valued:
            skip = True
        else:
            out.append(a)
    return out


def local_argv(lint: Lint, exe: str, json_format: bool = True) -> list:
    a = lint.args
    if lint.kind == "ruff-check":
        return [exe, "check", *_drop(a, RUFF_CHECK_DROP, RUFF_VALUED), "--no-fix", "--no-cache", "--output-format", "json"]
    if lint.kind == "ruff-format":
        return [exe, "format", "--check", *_drop(a, RUFF_FORMAT_DROP, RUFF_VALUED), "--no-cache", *(["--output-format", "json"] if json_format else [])]
    if lint.kind == "eslint":
        return [exe, *_drop(a, ESLINT_DROP, ESLINT_VALUED), *(["--fix-dry-run"] if "--fix" in a else []), "-f", "json"]
    if lint.kind == "generic":
        return [exe, *_drop(a, ("--tee",), ("--output-file",))]  # flake8 の --output-file は作業ツリーにファイルを書く。出力は標準出力で比べる
    return [exe, *a]  # script は CI の引数のまま（書き出す形のスクリプトは _reason で流さない）


def run(argv: list, cwd: Path, timeout: int = 300):
    env = dict(os.environ, NO_COLOR="1", FORCE_COLOR="0")
    try:
        r = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"{timeout} 秒で終わらない"
    except OSError as e:
        return 127, "", str(e)


def _tail(err: str, out: str, code: int) -> str:
    lines = [ANSI.sub("", x).strip() for x in (err + "\n" + out).splitlines() if x.strip()]
    return f"exit {code}: {lines[-1][:120]}" if lines else f"exit {code}"


def _rel(p, run_root: Path, cwd: Path) -> str:
    q = Path(str(p))
    q = q if q.is_absolute() else cwd / q
    try:
        return q.resolve().relative_to(run_root.resolve()).as_posix()
    except (ValueError, OSError):
        return str(p).replace("\\", "/")


def _json(out: str):
    s = out.strip()
    if not s:
        return []
    for t in (s, s[s.find("["):] if "[" in s else ""):
        try:
            data = json.loads(t)
            return data if isinstance(data, list) else None
        except ValueError:
            continue
    return None


def _max_warnings(args: list):
    for k, a in enumerate(args):
        v = a.split("=", 1)[1] if a.startswith("--max-warnings=") else (args[k + 1] if a == "--max-warnings" and k + 1 < len(args) else None)
        if v is not None and re.fullmatch(r"-?\d+", v):
            return None if int(v) < 0 else int(v)
    return None


def parse(lint: Lint, out: str, run_root: Path, cwd: Path):
    """JSON を出すツールの出力を指摘の列にする。[(比べる形, 出す行, パス, 規則)]。読めなければ None。"""
    data = _json(out)
    if data is None:
        return None
    res = []
    if lint.kind == "eslint":
        mw = _max_warnings(lint.args)
        warns = sum(1 for f in data if isinstance(f, dict) for m in f.get("messages") or [] if m.get("severity") == 1)
        for f in data:
            if not isinstance(f, dict):
                continue
            path = _rel(f.get("filePath", ""), run_root, cwd)
            for m in f.get("messages") or []:
                if m.get("severity") != 2 and not m.get("fatal") and not (mw is not None and warns > mw):
                    continue  # 警告は、--max-warnings を超えたときだけ CI を落とす
                rule, msg = m.get("ruleId") or "parse", m.get("message", "")
                res.append(((path, rule, msg, m.get("severity")), f"{path}:{m.get('line') or 0} {rule} {msg}", path, rule))
        return res
    drop = set()
    if lint.kind == "ruff-check" and "--fix" in lint.args and "--exit-non-zero-on-fix" not in lint.args:
        drop = {"safe", "unsafe"} if "--unsafe-fixes" in lint.args else {"safe"}  # CI の --fix が直す物は、CI を落とさない
    for d in data:
        if not isinstance(d, dict) or (d.get("fix") or {}).get("applicability") in drop:
            continue
        path = _rel(d.get("filename", ""), run_root, cwd)
        row = (d.get("location") or {}).get("row") or 0
        rule = "format" if lint.kind == "ruff-format" else (d.get("code") or d.get("name") or "syntax")
        msg = d.get("message", "")
        res.append(((path, rule, msg), f"{path}:{row} {rule} {msg}", path, rule))
    return res


def _format_text(out: str, run_root: Path, cwd: Path) -> list:
    """--output-format の無い古い ruff format の出力（Would reformat: x.py）。"""
    res = []
    for m in re.finditer(r"(?:Would reformat|would reformat):\s*(\S+)|-->\s*(\S+?):\d+:\d+", out):
        path = _rel(m.group(1) or m.group(2), run_root, cwd)
        res.append(((path, "format", ""), f"{path} format ruff format で整形が要る", path, "format"))
    return res


def _generic(lint: Lint, out: str, run_root: Path) -> list:
    """JSON を出さないツール（flake8、black、prettier、npm run lint）。出力の行を、数字と置き場所を消した形で比べる。"""
    roots = sorted({str(run_root), str(run_root.resolve())}, key=len, reverse=True)
    res = []
    for raw in out.splitlines():
        line = ANSI.sub("", raw).strip()
        for r in roots:
            line = line.replace(r + "/", "").replace(r + "\\", "").replace(r, ".")
        if line:
            res.append(((re.sub(r"\d+", "N", line),), line, "", lint.tool))
    return res


def execute(lint: Lint, exe: str, run_root: Path, cwd: Path):
    """ツールを 1 回流す。(指摘の列, 動かせなかった理由)。理由が None なら動いた。"""
    code, out, err = run(local_argv(lint, exe), cwd)
    if lint.kind == "ruff-format" and code == 2 and "--output-format" in err:
        code, out, err = run(local_argv(lint, exe, json_format=False), cwd)  # format に --output-format が無い古い ruff
        if code in (0, 1):
            return _format_text(out + "\n" + err, run_root, cwd), None
    if code in (124, 126, 127) or code in TOOL_ERRORS.get(lint.tool, ()):
        return [], _tail(err, out, code)
    if lint.kind in ("ruff-check", "ruff-format", "eslint"):
        got = parse(lint, out, run_root, cwd)
        return ([], "出力が読めない（" + _tail(err, out, code) + "）") if got is None else (got, None)
    if code == 0:
        return [], None
    # 何も出さずに落ちるツールもある。落ちたことを 1 件と数えないと、CI が落ちるのに通ったことになる
    return _generic(lint, out + "\n" + err, run_root) or [((f"exit {code}",), f"exit {code}（出力なし）", "", lint.tool)], None


def subtract(head: list, base: list) -> list:
    """head の指摘から、base にもある物を数の分だけ除く。行の番号は比べない（上に行を足すと番号がずれるため）。"""
    left = Counter(f[0] for f in base)
    out = []
    for f in head:
        if left[f[0]] > 0:
            left[f[0]] -= 1
        else:
            out.append(f)
    return out


# ---- base との分かれ目 -----------------------------------------------------------------------------------------
def _git(root: Path, *args):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode, r.stdout.strip()


def git_root(cwd: Path) -> Path:
    code, out = _git(cwd, "rev-parse", "--show-toplevel")
    return Path(out).resolve() if code == 0 and out else cwd.resolve()


def fork(root: Path, base) -> str:
    """base との分かれ目。base が無ければ origin のデフォルトブランチ。取れなければ base のまま（precheck の fork_point と同じ決まり）。"""
    if not base:
        code, ref = _git(root, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
        base = ref.replace("refs/remotes/", "") if code == 0 and ref else ""
        for b in ("origin/main", "origin/master"):
            if not base and _git(root, "rev-parse", "-q", "--verify", b)[0] == 0:
                base = b
    if not base or base.startswith("-"):
        return ""  # - で始まる名前は git の引数として読まれる（git archive --output= など）。ref ではない
    code, out = _git(root, "merge-base", base, "HEAD")
    return out if code == 0 and re.fullmatch(r"[0-9a-f]{40,64}", out) else base


def visible_files(root: Path):
    """CI のチェックアウトに入る物（追跡している物と、無視していない新しい物）。無視している所（dist、.venv）の指摘は数えない。"""
    r = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return {p for p in r.stdout.split("\0") if p} if r.returncode == 0 else None


def export(root: Path, rev: str, dest: Path) -> bool:
    """rev の木を dest に書き出す。git archive の tar を読むだけなので、作業ツリーと .git には触らない。"""
    if not rev or rev.startswith("-"):
        return False
    try:
        p = subprocess.Popen(["git", "-C", str(root), "archive", "--format=tar", rev], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    ok = True
    try:
        with tarfile.open(fileobj=p.stdout, mode="r|") as tf:
            for m in tf:
                _extract(tf, m, dest)
    except tarfile.TarError:
        ok = False  # rev が無い（git archive が何も出さない）
    finally:
        p.stdout.close()
    return p.wait() == 0 and ok


def _extract(tf, m, dest: Path) -> None:
    try:
        tf.extract(m, dest, filter="data")
    except TypeError:  # filter の無い古い Python。外を指せるリンクは書き出さない
        if m.isfile() or m.isdir():
            tf.extract(m, dest)
    except (tarfile.TarError, OSError):
        return  # 外を指すリンクなど。lint には要らない


class BaseTree:
    """base との分かれ目の木。手元で指摘が出たときにだけ、1 回、一時ディレクトリに書き出す（リポジトリには置かない）。"""

    def __init__(self, root: Path, rev: str):
        self.root, self.rev, self.dir, self.path, self.tried = root, rev, None, None, False

    def get(self):
        if not self.tried:
            self.tried = True
            self.dir = Path(tempfile.mkdtemp(prefix="ci-lint-"))
            dest = self.dir / "base"
            dest.mkdir()
            if self.rev and export(self.root, self.rev, dest):
                self.path = dest
        return self.path

    def link_modules(self, cwd: str) -> None:
        """node_modules は追跡しないので、分かれ目の木から手元の物を指す（eslint の設定が読む部品のため）。"""
        for rel in sorted({".", cwd}):
            src, dst = self.root / rel / "node_modules", self.path / rel / "node_modules"
            if src.is_dir() and dst.parent.is_dir() and not dst.exists():
                try:
                    dst.symlink_to(src, target_is_directory=True)
                except OSError:
                    continue  # リンクを作れない（Windows の権限）。分かれ目で動かなければ、全部を新しい指摘として数える

    def close(self) -> None:
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)


def evaluate(lint: Lint, root: Path, base: BaseTree, visible) -> Result:
    """1 本のコマンドを手元で流し、指摘があれば分かれ目でも流して、増えた指摘を数える。"""
    if lint.reason:
        return Result(lint, "注意", note=lint.reason)
    cwd = root / lint.cwd
    if not cwd.is_dir():
        return Result(lint, "注意", note=f"{lint.cwd} が無いので流していない")
    exe, why = locate(lint, root, cwd)
    if not exe:
        if lint.required:
            return Result(lint, "飛ばした", note=f"ツールが無い（{why}）", missing=why.split("。")[0])
        return Result(lint, "注意", note=f"ツールが無い（{why}）。CI が流す物ではないので止めない")
    found, err = execute(lint, exe, root, cwd)
    if err is not None:
        return Result(lint, "動かせなかった" if lint.required else "注意", note=err)
    # 手元にあって CI のチェックアウトに無い物（無視している dist や .venv）の指摘は数えない。無い場所の指摘（ruff の E902）は CI でも出るので残す
    found = [f for f in found if visible is None or not f[2] or f[2] in visible or not (root / f[2]).exists()]
    if not found:
        return Result(lint, "通った")
    tree, note, base_found = base.get(), "", []
    if tree is None:
        note = "分かれ目の木を書き出せないので、全部を新しい指摘として数えた"
    elif (tree / lint.cwd).is_dir():
        base.link_modules(lint.cwd)
        got, berr = execute(lint, exe, tree, tree / lint.cwd)
        base_found = got if berr is None else []
        note = "" if berr is None else f"分かれ目では動かなかったので、全部を新しい指摘として数えた（{berr}）"
    new = subtract(found, base_found)
    old = len(found) - len(new)
    if new and not lint.blocking:
        return Result(lint, "注意", [f[1] for f in new], sorted({f[3] for f in new}), old, "CI で落ちても止まらない段（continue-on-error、|| true、--exit-zero）")
    return Result(lint, "落ちた" if new else "通った", [f[1] for f in new], sorted({f[3] for f in new}), old, note)


# ---- 出す ------------------------------------------------------------------------------------------------------
def summary(results: list) -> str:
    c = Counter(r.state for r in results)
    parts = []
    for s in ("落ちた", "飛ばした", "動かせなかった", "通った", "注意"):
        if c[s]:
            tools_missing = sorted({r.missing for r in results if r.state == s}) if s == "飛ばした" else []
            parts.append(f"{s} {c[s]}" + (f"（ツールが無い: {'、'.join(tools_missing)}）" if tools_missing else ""))
    codes = sorted({x for r in results if r.state == "落ちた" for x in r.codes})
    new = sum(len(r.new) for r in results if r.state == "落ちた")
    s = f"{' / '.join(parts)} ／ 新しい指摘 {new}"  # precheck が「lint: 」を付けて出すので、ここには名前を付けない
    if codes:
        s += "（" + "、".join(codes[:8]) + ("ほか" if len(codes) > 8 else "") + "）"
    return s + f" ／ 前からある {sum(r.old for r in results)}"


def report(results: list) -> int:
    print("== lint（CI と同じコマンド） ==")
    for r in results:
        bits = []
        lines = r.lint.kind in ("generic", "script")  # JSON を出さないツールは、出力の行で比べている
        if r.new:
            bits.append(f"新しい出力 {len(r.new)} 行" if lines else f"新しい指摘 {len(r.new)}")
        if r.old:
            bits.append(f"前からある出力 {r.old} 行（ベースでも出る）" if lines else f"前からある {r.old}（ベースでも出る）")
        if r.note:
            bits.append(r.note)
        print(f"  {r.state}  {r.lint.label()}" + (": " + " ／ ".join(bits) if bits else ""))
        for line in r.new[:10]:
            print(f"      {line[:200]}")
        if len(r.new) > 10:
            print(f"      ほか {len(r.new) - 10} 件")
    print(summary(results))
    return 1 if any(r.state in NG for r in results) else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--diff", metavar="BASE", help="base との分かれ目（既定は origin のデフォルトブランチとの分かれ目）")
    ap.add_argument("--root", help="リポジトリの根（既定は git の根）")
    ap.add_argument("--list", action="store_true", help="拾ったコマンドを出すだけ")
    a = ap.parse_args()
    root = Path(a.root).resolve() if a.root else git_root(Path.cwd())
    lints = collect(root)
    if a.list:
        for x in lints:
            print(f"  {x.label()}" + ("" if x.blocking else "（CI で止まらない）") + (f"（{x.reason}）" if x.reason else ""))
        print(f"拾ったコマンド {len(lints)}")
        return 0
    if not lints:
        print("CI の workflow と設定に、手元で流せる lint のコマンドが無い")
        return 0
    base = BaseTree(root, fork(root, a.diff))
    try:
        visible = visible_files(root)
        results = [evaluate(x, root, base, visible) for x in lints]
    finally:
        base.close()
    return report(results)


if __name__ == "__main__":
    sys.exit(main())
