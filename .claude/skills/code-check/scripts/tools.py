#!/usr/bin/env python3
"""code-check が使う、実績のある検査のツールの一覧。あるかを調べ、無ければ入れる。

ユーザーの決まり: Claude だけで済ませず、便利なツールを使う。検査は実績のあるツールを先に入れて使い、
自分の正規表現は無いときの補いにする。自前の検査だけに頼ると、知られた穴の型を取りこぼすため。

使い方: tools.py [--install] [--json] [--only ruff,bandit]
環境変数: CODE_CHECK_NO_TOOLS=1  ツールを全部無い物として扱う（正規表現の補いだけで動かすとき）
  何も付けなければ、あるものと無いものを 1 行ずつ出す
  --install は、無いものと、入っているのに動かないものを、pip（--user）と npm（-g）で入れる。sudo は使わない。入らなかったものは理由を出す
  依存の版を固定している物（一覧の venv）と、動かなくなった pip の物は、その道具だけの環境（venv）に入れる。開発する物の依存とぶつけないため
環境変数: CODE_CHECK_NO_INSTALL=1  --install を無効にする（配った先で勝手に入れたくないとき）
環境変数: CODE_CHECK_TOOLS_HOME  道具だけの環境を置く場所（無ければ ~/.local/share/code-check）
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

# 名前、何を見るか、入れ方、実行ファイル、版を出す引数、ライセンス、使うスクリプト
# venv の付いた物は、その道具だけの環境に入れる（依存の版を固定していて、開発する物の依存とぶつかる）
TOOLS = [
    {"name": "ruff", "cover": "Python の構文と未定義と不具合（E9、F、B）、脆弱性の型（S）", "kind": "pip", "pkg": "ruff", "exe": "ruff",
     "ver": ["--version"], "license": "MIT", "used": "crash_check、vuln_scan、code_nudge"},
    {"name": "bandit", "cover": "Python の脆弱性の型（B 番号）", "kind": "pip", "pkg": "bandit", "exe": "bandit",
     "ver": ["--version"], "license": "Apache-2.0", "used": "vuln_scan"},
    {"name": "semgrep", "cover": "Python と JS/TS の脆弱性の型（規則は registry、無ければ同梱の references/semgrep-rules.yml）", "kind": "pip",
     "pkg": "semgrep", "exe": "semgrep", "ver": ["--version"], "license": "LGPL-2.1", "used": "vuln_scan", "venv": True},
    {"name": "shellcheck", "cover": "シェルの不具合（引用の抜け、未定義、危ない形）", "kind": "pip", "pkg": "shellcheck-py", "exe": "shellcheck",
     "ver": ["--version"], "license": "GPL-3.0（外部のツールとして呼ぶだけ。取り込まない）", "used": "crash_check、code_nudge"},
    {"name": "detect-secrets", "cover": "鍵の漏洩（作業ツリー）", "kind": "pip", "pkg": "detect-secrets", "exe": "detect-secrets",
     "ver": ["--version"], "license": "Apache-2.0", "used": "info_scan"},
    {"name": "gitleaks", "cover": "鍵の漏洩（作業ツリーと履歴）", "kind": "binary", "pkg": "gitleaks/gitleaks（GitHub Releases）", "exe": "gitleaks",
     "ver": ["version"], "license": "MIT", "used": "info_scan"},
    {"name": "pip-audit", "cover": "Python の依存の脆弱性（PyPI の advisory）", "kind": "pip", "pkg": "pip-audit", "exe": "pip-audit",
     "ver": ["--version"], "license": "Apache-2.0", "used": "vuln_scan（依存の行。週 1 回の本番は vuln-watch）"},
    {"name": "npm", "cover": "JS の依存の脆弱性（npm audit）", "kind": "system", "pkg": "Node.js に同梱", "exe": "npm",
     "ver": ["--version"], "license": "Artistic-2.0", "used": "vuln_scan"},
    {"name": "node", "cover": "JS の構文（node --check）", "kind": "system", "pkg": "Node.js", "exe": "node",
     "ver": ["--version"], "license": "MIT", "used": "crash_check、code_nudge"},
    {"name": "eslint", "cover": "JS/TS の不具合（リポジトリに設定があるとき）", "kind": "npm", "pkg": "eslint", "exe": "eslint",
     "ver": ["--version"], "license": "MIT", "used": "crash_check"},
    {"name": "tsc", "cover": "TypeScript の型（tsconfig.json があるとき）", "kind": "npm", "pkg": "typescript", "exe": "tsc",
     "ver": ["--version"], "license": "Apache-2.0", "used": "crash_check"},
    {"name": "pytest", "cover": "Python のテスト", "kind": "pip", "pkg": "pytest", "exe": "pytest",
     "ver": ["--version"], "license": "MIT", "used": "crash_check"},
    {"name": "markdownlint-cli2", "cover": "README と docs の書式", "kind": "npm", "pkg": "markdownlint-cli2", "exe": "markdownlint-cli2",
     "ver": ["--version"], "license": "MIT", "used": "readme-showcase の readme_check"},
    {"name": "markdown-link-check", "cover": "README と docs のリンク切れ（外のリンクも）", "kind": "npm", "pkg": "markdown-link-check",
     "exe": "markdown-link-check", "ver": ["--version"], "license": "ISC", "used": "readme-showcase の readme_check"},
]
INSTALL_CMD = "python3 .claude/skills/code-check/scripts/tools.py --install"
# 版を出す引数で動かして、この形が出たら、入っているのに動かない（依存が欠けた、実行できない）
CRASH = re.compile(r"Traceback \(most recent call last\)|\b(?:ModuleNotFound|Import)Error\b|Cannot find module|bad interpreter|"
                   r"Exec format error|error while loading shared libraries")
PROJECT_ENV = {"pytest"}  # 開発する物と同じ環境で動かす物。その道具だけの環境には入れない
_PROBE = {}  # 実行ファイルの場所 → (終了コード, 出力)。版を出す 1 回を、版の表示と、動くかの判定で使い回す


def tools_home() -> Path:
    """道具だけの環境（venv）と、その呼び出し役を置く場所。"""
    return Path(os.environ.get("CODE_CHECK_TOOLS_HOME") or Path.home() / ".local" / "share" / "code-check")


def _extra_paths():
    paths = [str(Path.home() / ".local" / "bin")]
    try:
        r = subprocess.run(["npm", "prefix", "-g"], capture_output=True, text=True, timeout=20)
        if r.returncode == 0 and r.stdout.strip():
            paths.append(str(Path(r.stdout.strip()) / "bin"))
    except (OSError, subprocess.TimeoutExpired):
        pass
    paths.append(str(tools_home() / "bin"))  # 最後の物が PATH の先頭に来る。入れ直した道具を、動かない共有の物より先に見つける
    return paths


def ensure_path():
    """~/.local/bin と、npm の global の bin と、道具だけの環境の呼び出し役の場所を PATH に足す（入れた物を見つけるため）。"""
    cur = os.environ.get("PATH", "")
    for p in _extra_paths():
        if p not in cur.split(os.pathsep) and Path(p).is_dir():
            cur = p + os.pathsep + cur
    os.environ["PATH"] = cur


ensure_path()


def find(name: str):
    """実行ファイルの場所。一覧に無い名前はそのまま探す。CODE_CHECK_NO_TOOLS=1 なら全部無し（補いの経路を確かめるとき）。"""
    if os.environ.get("CODE_CHECK_NO_TOOLS") == "1":
        return None
    t = next((t for t in TOOLS if t["name"] == name), None)
    return shutil.which(t["exe"] if t else name)


class Broken(str):
    """入っているのに結果を出さなかった道具の 1 件（「名前（理由）」）。無い物の列（missing）に入れて運び、
    tools_line が「動かなかった」に分けて出す。無い物と同じに、補いの検査を動かすため。"""


def why(code: int, text: str) -> str:
    """道具が結果を出さなかった理由を 1 行で（出力の最後の行）。"""
    if code == 124:
        return "時間切れ"
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    last = lines[-1] if lines else f"終了コード {code} で、出力が無い"
    return re.sub(r"[／|`]", "/", last)[:80]


def no_result(name: str, code: int, text: str) -> Broken:
    """検査のスクリプトが、結果を出さなかった道具を missing に足すときの 1 件。"""
    return Broken(f"{name}（{why(code, text)}）")


def _probe(name: str):
    """版を出す引数で 1 回動かした結果 (終了コード, 出力)。入っていなければ None。"""
    t = next((t for t in TOOLS if t["name"] == name), None)
    exe = find(name)
    if not t or not exe:
        return None
    if exe not in _PROBE:
        try:
            r = subprocess.run([exe, *t["ver"]], capture_output=True, text=True, errors="replace", timeout=30)
            _PROBE[exe] = (r.returncode, (r.stdout + r.stderr).strip())
        except subprocess.TimeoutExpired:
            _PROBE[exe] = (124, "")
        except OSError as e:
            _PROBE[exe] = (127, str(e))
    return _PROBE[exe]


def broken(name: str) -> str:
    """入っているのに動かない理由。動く物と、入っていない物は空。

    入っている道具が起動で落ちると（依存の版が変わった、実行できない）、あると数えられ、検査は 0 件で通っていた。
    版を出す引数で動かして、落ちた形で決める。0 でない終了コードだけでは決めない（版の引数を知らない道具がある）。
    時間切れも、動かない物に数えない（遅いだけの物を、入れ直させない）。"""
    p = _probe(name)
    if p is None:
        return ""
    code, text = p
    return why(code, text) if code == 127 or (code not in (0, 124) and CRASH.search(text)) else ""


def version(name: str) -> str:
    p = _probe(name)
    if p is None or broken(name):
        return ""
    code, text = p
    if code == 124:
        return "?"
    t = next(t for t in TOOLS if t["name"] == name)
    line = text.splitlines()
    return (line[0] if line else "").replace(t["exe"], "").strip()[:30]


def present() -> dict:
    """ある物の名前と実行ファイルの対応。"""
    return {t["name"]: shutil.which(t["exe"]) for t in TOOLS if shutil.which(t["exe"])}


def tools_line(used, missing) -> str:
    """検査の出力の先頭に置く 1 行。何で見たか、何が無いか、何が動かなかったかを隠さない。
    missing の中の Broken（入っているのに結果を出さなかった道具）は、無い物と分けて、最後に出す。"""
    gone = [m for m in missing if not isinstance(m, Broken)]
    bad = [m for m in missing if isinstance(m, Broken)]
    u = "、".join(used) if used else "無し"
    m = ("、".join(gone) + f"（入れ方: {INSTALL_CMD}）") if gone else "無し"
    line = f"ツール: 使った {u} ／ 無し {m}"
    if bad:
        line += " ／ 動かなかった " + "、".join(bad) + f"（入れ直し方: {INSTALL_CMD}）"
    return line


def install(names=None) -> list:
    """無い物と、入っているのに動かない物を入れる。(名前, 入った/入らなかった, 理由) の列。"""
    out = []
    scope = [t for t in TOOLS if not names or t["name"] in names]
    bad = {t["name"]: broken(t["name"]) for t in scope}
    want = [t for t in scope if not shutil.which(t["exe"]) or bad[t["name"]]]
    if os.environ.get("CODE_CHECK_NO_INSTALL") == "1":
        return [(t["name"], False, "CODE_CHECK_NO_INSTALL=1") for t in want]

    def done(t, fallback):
        """入れたあとに、見つかり、動くかを見る。見つかるだけでは、入ったことにしない。"""
        _PROBE.clear()
        if not shutil.which(t["exe"]):
            return False, fallback
        now = broken(t["name"])
        return not now, (f"まだ動かない: {now}" if now else "")

    pip = [t for t in want if t["kind"] == "pip"]
    # その道具だけの環境に入れる物: 依存の版を固定している物（一覧の venv）と、共有の場所で動かなくなった物
    own = [t for t in pip if os.name != "nt" and t["name"] not in PROJECT_ENV and (t.get("venv") or bad[t["name"]])]
    shared = [t for t in pip if t not in own]
    for t in own:
        ok, reason = _install_venv(t)
        if ok:
            ensure_path()
            ok, reason = done(t, "呼び出し役が PATH に無い")
        elif not bad[t["name"]]:
            shared.append(t)  # その道具だけの環境を作れない所（venv が無い）では、前と同じ入れ方にする
            continue
        # 動かない物は、共有の場所には入れ直さない（pip が、開発する物の依存の版を、道具に合わせて動かす）
        out.append((t["name"], ok, reason))
    if shared:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--user", "-q", *[t["pkg"] for t in shared]],
                           capture_output=True, text=True, timeout=900)
        for t in shared:
            out.append((t["name"], *done(t, (r.stderr.strip().splitlines() or ["pip が失敗"])[-1][:120])))
    npm = [t for t in want if t["kind"] == "npm"]
    if npm and shutil.which("npm"):
        r = subprocess.run(["npm", "install", "-g", "--silent", *[t["pkg"] for t in npm]], capture_output=True, text=True, timeout=900)
        ensure_path()
        for t in npm:
            out.append((t["name"], *done(t, (r.stderr.strip().splitlines() or ["npm が失敗"])[-1][:120])))
    elif npm:
        out += [(t["name"], False, "npm が無い") for t in npm]
    for t in want:
        if t["kind"] == "binary" and t["name"] == "gitleaks":
            out.append(("gitleaks", _install_gitleaks(), ""))
        elif t["kind"] == "system":
            out.append((t["name"], False, f"{t['pkg']} を入れる（OS のパッケージ）"))
    return out


def _install_venv(t: dict):
    """その道具だけの環境（venv）に入れ、呼び出し役を、置き場の bin に置く。(入ったか, 理由) を返す。

    開発する物と同じ場所（pip --user の site-packages）に入れると、道具の依存の版と、開発する物の依存の版がぶつかる。
    semgrep 1.190.0 は mcp==1.29.0 を求め、mcp の 2 系を入れた環境では、起動で落ちた（2027-01-02 に確かめた）。"""
    home = tools_home()
    env = home / "venvs" / t["name"]
    try:
        r = subprocess.run([sys.executable, "-m", "venv", "--clear", str(env)], capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            return False, "専用の環境を作れない: " + why(r.returncode, r.stdout + r.stderr)
        r = subprocess.run([str(env / "bin" / "python"), "-m", "pip", "install", "-q", "--disable-pip-version-check", t["pkg"]],
                           capture_output=True, text=True, timeout=900)
        exe = env / "bin" / t["exe"]
        if r.returncode != 0 or not exe.is_file():
            return False, why(r.returncode, r.stdout + r.stderr)
        call = home / "bin" / t["exe"]
        call.parent.mkdir(parents=True, exist_ok=True)
        # リンクではなく、環境の中の場所で起こす 1 行にする（環境の bin を PATH に足さずに動くことを、semgrep で確かめた形）
        call.write_text(f"#!/bin/sh\nexec {shlex.quote(str(exe))} \"$@\"\n", encoding="utf-8")
        call.chmod(0o755)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)[:120]
    return True, ""


def _install_gitleaks() -> bool:
    """GitHub Releases の tar.gz を ~/.local/bin に置く。proxy で取れなければ諦める（detect-secrets が代わりになる）。"""
    import tarfile
    import tempfile
    import urllib.request
    ver = "8.24.3"
    url = f"https://github.com/gitleaks/gitleaks/releases/download/v{ver}/gitleaks_{ver}_linux_x64.tar.gz"
    dst = Path.home() / ".local" / "bin"
    dst.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "g.tgz"
            urllib.request.urlretrieve(url, p)  # code-check: ignore https の固定の URL
            with tarfile.open(p) as tf:
                m = next((m for m in tf.getmembers() if m.name == "gitleaks"), None)
                if not m:
                    return False
                tf.extract(m, d, filter="data")
            (Path(d) / "gitleaks").replace(dst / "gitleaks")
            (dst / "gitleaks").chmod(0o755)
        return bool(shutil.which("gitleaks"))
    except Exception:  # noqa: BLE001  取れない理由は何でもよい。無ければ無しと出す
        return False


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only", metavar="NAMES", help="名前をコンマで")
    a = ap.parse_args()
    names = [n.strip() for n in a.only.split(",")] if a.only else None
    results = install(names) if a.install else []
    rows = []
    for t in TOOLS:
        if names and t["name"] not in names:
            continue
        exe = shutil.which(t["exe"])
        how = f"{INSTALL_CMD} --only {t['name']}" if t.get("venv") else {"pip": f"pip install --user {t['pkg']}", "npm": f"npm install -g {t['pkg']}"}.get(t["kind"], t["pkg"])
        rows.append({"name": t["name"], "present": bool(exe), "broken": broken(t["name"]) if exe else "", "version": version(t["name"]) if exe else "",
                     "cover": t["cover"], "install": how, "license": t["license"]})
    if a.json:
        print(json.dumps({"tools": rows, "installed": [{"name": n, "ok": ok, "why": w} for n, ok, w in results]}, ensure_ascii=False, indent=1))
        return 0
    for n, ok, w in results:
        print(f"  {'入れた' if ok else '入らなかった'}  {n}" + (f": {w}" if w else ""))
    for r in rows:
        state = "動かない" if r["broken"] else ("あり" if r["present"] else "無し")
        tail = f"（理由: {r['broken']}。入れ直し方: {INSTALL_CMD}）" if r["broken"] else ("" if r["present"] else f"（入れ方: {r['install']}）")
        print(f"  {state}  {r['name']:<20} {r['version']:<12} {r['cover']}{tail}")
    have = [r["name"] for r in rows if r["present"] and not r["broken"]]
    print(tools_line(have, [r["name"] for r in rows if not r["present"]] + [Broken(f"{r['name']}（{r['broken']}）") for r in rows if r["broken"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
