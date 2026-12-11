#!/usr/bin/env python3
"""handoff-talk のテストが共に使う部品。一時のディレクトリに、bare のリポジトリ（hub）と clone を作る。

本物のリモートには何も送らない。手元の記録（HANDOFF_TALK_STATE）とホームも一時のディレクトリに向ける
（テストが、本物の ~/.claude/state と、content-audit の名前の一覧を読み書きしないため）。
"""

import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
HOOKS = SCRIPTS.parent / "hooks"
BRANCH = "claude/handoff-talk"


def g(repo, *args, env=None, check=True) -> str:
    e = dict(os.environ)
    e.update(env or {})
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=e)
    if check and r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr}")
    return r.stdout.strip()


def make_hub(root: Path, name: str = "hub") -> Path:
    hub = root / f"{name}.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(hub)], check=True)
    return hub


def make_clone(root: Path, hub: Path, name: str, depth: int = 0) -> Path:
    repo = root / name
    cmd = ["git", "clone", "-q"] + ([f"--depth={depth}", f"file://{hub}"] if depth else [str(hub)]) + [str(repo)]
    subprocess.run(cmd, check=True, capture_output=True)
    g(repo, "config", "user.name", "t")
    g(repo, "config", "user.email", "t@example.invalid")
    return repo


def seed(repo: Path, text: str = "x\n") -> None:
    """main に最初のコミットを作って push する。"""
    (repo / "f.txt").write_text(text, encoding="utf-8")
    g(repo, "add", "f.txt")
    g(repo, "commit", "-q", "-m", "init")
    g(repo, "push", "-q", "origin", "HEAD:main")


FAKE_GH = """#!/usr/bin/env python3
# 偽の gh。「gh api repos/<owner>/<repo> --jq .private」にだけ答える。本物の GitHub には聞かない。
# 答えは、環境変数 HT_FAKE_GH のファイルの「<リポジトリの名前> true|false」の行から取る。行の無い名前は false（公開）。
# HT_FAKE_GH が fail なら、読めなかったことにする（終了コード 1）。
import os, sys
spec = os.environ.get("HT_FAKE_GH", "")
if spec == "fail" or len(sys.argv) < 3 or sys.argv[1] != "api" or not sys.argv[2].startswith("repos/"):
    sys.exit(1)
table = {}
if spec and os.path.isfile(spec):
    for line in open(spec, encoding="utf-8"):
        parts = line.split()
        if len(parts) == 2:
            table[parts[0]] = parts[1]
print(table.get(sys.argv[2].rsplit("/", 1)[-1], "false"))
"""


def env_for(root: Path, **extra) -> dict:
    """テストの環境変数。手元の記録とホームを一時のディレクトリに向け、gh を偽の物にする
    （隣の clone の公開の範囲を聞く処理が、本物の GitHub に聞かないため。デフォルトでは、隣の clone は全部、公開と答える）。"""
    e = {k: v for k, v in os.environ.items() if not k.startswith(("HANDOFF_TALK_", "CLAUDE_CODE_SESSION", "CONTENT_AUDIT", "HT_FAKE_", "CLAUDE_ADDITIONAL_"))}
    bin_dir = root / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    if not gh.exists():
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(0o755)
    e.update({"HANDOFF_TALK_STATE": str(root / "state"), "HANDOFF_TALK_VISIBILITY": "public", "HOME": str(root / "home"),
              "CLAUDE_GATES_STATE": str(root / "gates"), "FOLLOW_INSTRUCTIONS_STATE": str(root / "directives"),
              "PYTHONIOENCODING": "utf-8", "PATH": str(bin_dir) + os.pathsep + e.get("PATH", "")})
    (root / "home").mkdir(exist_ok=True)
    e.update({k: str(v) for k, v in extra.items()})
    return e


def run(script: str, repo: Path, session: str, *args, env: dict, stdin: str = ""):
    """talk.py か handoff.py を動かす。(終了コード, 標準出力, 標準エラー)。session が空なら、名乗りを渡さずに動かす。"""
    cmd = [sys.executable, str(SCRIPTS / script), "--root", str(repo)] + (["--session", session] if session else []) + list(args)
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, input=stdin, timeout=120)
    return r.returncode, r.stdout, r.stderr


def hook(name: str, repo: Path, event: dict, env: dict):
    """フックを、本物に近い入力（JSON を標準入力で渡す）で動かす。作業ディレクトリは、リポジトリの根。"""
    import json
    r = subprocess.run([sys.executable, str(HOOKS / name)], input=json.dumps(event, ensure_ascii=False), capture_output=True,
                       text=True, env=env, cwd=str(repo), timeout=60)
    return r.returncode, r.stdout, r.stderr


def hub_files(hub: Path) -> list:
    r = subprocess.run(["git", "-C", str(hub), "ls-tree", "-r", "--name-only", BRANCH], capture_output=True, text=True)
    return r.stdout.split() if r.returncode == 0 else []


def hub_text(hub: Path, path: str) -> str:
    return g(hub, "show", f"{BRANCH}:{path}")


def snapshot(repo: Path) -> tuple:
    """作業の木・HEAD・index が変わっていないかを比べるための写し。"""
    return (g(repo, "rev-parse", "HEAD"), g(repo, "symbolic-ref", "HEAD"), g(repo, "status", "--porcelain"),
            g(repo, "branch", "--list"), g(repo, "ls-files", "-s"), sorted(p.name for p in repo.iterdir()),
            (repo / ".git" / "FETCH_HEAD").exists())


@contextmanager
def environ(env: dict):
    """このプロセスの環境変数を、テストの物に入れ替える（モジュールを直に呼ぶテストが、本物の置き場を読み書きしないため）。"""
    old = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(old)
