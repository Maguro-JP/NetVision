#!/usr/bin/env python3
"""SessionStart と UserPromptSubmit のフック: 作業のブランチのスキルとフックが、デフォルトのブランチより古いことを 1 行で知らせる。

新しいフックと決まりは、作業のブランチがデフォルトのブランチを取り込むまで届かない。配ったフックがデフォルトのブランチに入っていても、
前に切った作業のブランチには無いままで、そのセッションは、自分のフックが古いことを知る手段が無かった。

見る物: デフォルトのブランチの側で、共通の祖先からあとに変わった .claude/skills・.claude/hooks・.claude/settings.json のファイルのうち、
今の HEAD と中身が違う物。1 個でもあれば、何個かと、取り込むコマンド（git merge origin/<デフォルト>）を 1 行で出す。無ければ何も出さない。
自分ではマージしない（作業の途中の木を、フックが書き換えない）。

デフォルトのブランチは、origin/HEAD の指す先。origin/HEAD が無いリポジトリでは、origin の main、develop、master の順に探す。
共通の祖先が手元に無いとき（浅い clone）は、違うファイルがあり、デフォルトのブランチの側の最後の変更が新しいときに知らせる。

取りに行く処理（git fetch）は、ユーザーの一言を待たせないように、切り離した別のプロセスで動かして、終わるのを待たない。
結果は、次の一言のターンで見る。取りに行くのは SessionStart と、UserPromptSubmit の 6 時間に 1 回（私の推測）。
取りに行く先は、自分用の参照（refs/skill-sync/default）で、origin/<デフォルト> と FETCH_HEAD は書き換えない
（同じ時に動いているユーザーや担当の git pull と、参照の取り合いをしないため）。失敗は黙って通す。1 回の取りに行く処理は 60 秒で止める（私の推測）。
知らせるのは、SessionStart と、デフォルトのブランチが前に知らせたときから進んだときだけ（同じ文を繰り返さない）。

引数があるときだけ、取りに行く側として動く（標準入力を読まない）。
  stale_branch.py --fetch <リポジトリの根> [<デフォルトのブランチ>]

環境変数:
  SKILL_SYNC_STALE_OFF=1        止める
  SKILL_SYNC_STALE_FETCH=0      取りに行かない（手元の参照だけで見る。ネットワークを使わせたくない所と、検査のため）
  SKILL_SYNC_STALE_HOURS=N      取りに行く間隔（デフォルトは 6 時間）
  SKILL_SYNC_STALE_SETTLE=N     取りに行ってから、結果を見るまで待つ秒数（デフォルトは 20 秒。私の推測）
  SKILL_SYNC_STATE=dir          状態の置き場（デフォルトは ~/.claude/state/skill-sync）
"""

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PATHS = (".claude/skills", ".claude/hooks", ".claude/settings.json")
REF = "refs/skill-sync/default"
CANDIDATES = ("main", "develop", "master")
HOURS = 6
START_GAP = 600  # SessionStart が続けて来たとき（再開、圧縮）に、取りに行き直さない秒数（私の推測）
SETTLE = 20
FETCH_LIMIT = 60
LIMIT = 400  # 差し込む 1 行の上限（文字）


def number(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name) or default))
    except ValueError:
        return default


def git(root: str, *args, timeout: float = 5) -> tuple:
    """(終了コード, 標準出力)。動かせないときと、時間切れは (1, "")。"""
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=timeout,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return r.returncode, r.stdout.strip()


def rev(root: str, ref: str) -> str:
    code, out = git(root, "rev-parse", "--verify", "--quiet", ref + "^{commit}")
    return out if code == 0 else ""


def default_branch(root: str) -> str:
    """デフォルトのブランチの名前。手元の参照だけで決める。分からなければ空。"""
    code, out = git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if code == 0 and out.startswith("origin/") and rev(root, "refs/remotes/" + out):
        return out[len("origin/"):]
    for name in CANDIDATES:
        if rev(root, f"refs/remotes/origin/{name}"):
            return name
    return ""


def state_file(root: str) -> Path:
    base = os.environ.get("SKILL_SYNC_STATE")
    key = hashlib.sha256(os.path.realpath(root).encode("utf-8", "replace")).hexdigest()[:16]
    return (Path(base) if base else Path.home() / ".claude" / "state" / "skill-sync") / f"stale-{key}.json"


def fetched_name(root: str) -> str:
    """取りに行く側が、自分用の参照に取ってきたブランチの名前。まだ取っていなければ空。

    フックの状態とは別のファイルに置く（取りに行く側とフックが同じファイルを書くと、後から書いた方が、相手の書いた物を消す）。
    """
    try:
        return state_file(root).with_suffix(".default").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def save(path: Path, data: dict) -> None:
    """状態は目安。書けなくても、知らせは出す。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def fetch(root: str, name: str) -> int:
    """取りに行く側。デフォルトのブランチを、自分用の参照に取る。分からないときは、候補を順に試す。"""
    code, url = git(root, "remote", "get-url", "origin")
    if code != 0 or not url:
        return 0
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    end = time.time() + FETCH_LIMIT
    for n in [name] if name else CANDIDATES:
        left = end - time.time()
        if left <= 1:
            break
        try:
            r = subprocess.run(["git", "-C", root, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", url, f"+refs/heads/{n}:{REF}"],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=left, env=env)
        except (OSError, subprocess.SubprocessError):
            break
        if r.returncode == 0:
            try:
                path = state_file(root).with_suffix(".default")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(n, encoding="utf-8")
            except OSError:
                pass
            break
    return 0


def spawn_fetch(root: str, name: str) -> None:
    """取りに行く側を、切り離して動かす。出力をつながない（つなぐと、フックの終わりが取りに行く処理の終わりまで待たされる）。"""
    try:
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "--fetch", root, name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        pass


def target(root: str, name: str, fetched: str) -> tuple:
    """(比べる相手の参照, その参照が origin/<デフォルト> より新しいか)。取ってきた参照と origin/<デフォルト> の、進んでいる方。"""
    origin = f"refs/remotes/origin/{name}"
    have_origin = bool(rev(root, origin))
    have_ref = fetched == name and bool(rev(root, REF))
    if have_ref and have_origin:
        newer = git(root, "merge-base", "--is-ancestor", REF, origin)[0] != 0
        return (REF, True) if newer else (origin, False)
    if have_ref:
        return REF, True
    return (origin, False) if have_origin else ("", False)


def names(root: str, a: str, b: str) -> set:
    code, out = git(root, "diff", "--name-only", a, b, "--", *PATHS)
    return {l for l in out.splitlines() if l.strip()} if code == 0 else set()


def touched(root: str, ref: str) -> int:
    code, out = git(root, "log", "-1", "--format=%ct", ref, "--", *PATHS)
    return int(out) if code == 0 and out.isdigit() else 0


def stale(root: str, ref: str) -> list:
    """デフォルトのブランチの側で変わっていて、今の HEAD と中身が違う、スキルとフックのファイル。"""
    head, tip = rev(root, "HEAD"), rev(root, ref)
    if not head or not tip or head == tip:
        return []
    differ = names(root, "HEAD", ref)
    if not differ:
        return []
    code, base = git(root, "merge-base", "HEAD", ref)
    if code == 0 and base:
        return sorted(differ & names(root, base, ref)) if base != tip else []
    # 共通の祖先が手元に無い（浅い clone）。どちらが変えたかは分からないので、最後の変更が新しい側を新しいと見る
    return sorted(differ) if touched(root, ref) > touched(root, "HEAD") else []


def line(files: list, name: str, ahead: bool) -> str:
    skills = []
    for f in sorted(files, key=lambda f: (not f.startswith(".claude/skills/"), f)):  # スキルの名前を先に出す
        parts = f.split("/")
        label = parts[2] if len(parts) > 3 and parts[1] == "skills" else "/".join(parts[1:])
        if label not in skills:
            skills.append(label)
    shown = "、".join(skills[:3]) + (f" ほか {len(skills) - 3} 件" if len(skills) > 3 else "")
    cmd = f"git fetch origin {name} && git merge origin/{name}" if ahead else f"git merge origin/{name}"
    text = (f"スキルとフックが古い: このブランチは、デフォルトのブランチ（origin/{name}）で変わったスキルとフックのファイル {len(files)} 個（{shown}）を"
            f"取り込んでいない。新しいフックと決まりが効いていないので、`{cmd}` で取り込む（skill-sync。フックはマージしない）")
    return text[:LIMIT]


def main() -> int:
    if os.environ.get("SKILL_SYNC_STALE_OFF") == "1":
        return 0
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        d = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return 0
    if not isinstance(d, dict):
        return 0
    event = str(d.get("hook_event_name") or "")
    if event not in ("SessionStart", "UserPromptSubmit"):
        return 0
    code, root = git(os.getcwd(), "rev-parse", "--show-toplevel")
    if code != 0 or not root:
        return 0
    path = state_file(root)
    st = load(path)
    now = time.time()
    start = event == "SessionStart"
    last = st.get("fetch") if isinstance(st.get("fetch"), (int, float)) else 0
    local = default_branch(root)
    fetched = fetched_name(root)
    name = local or fetched
    spawned = os.environ.get("SKILL_SYNC_STALE_FETCH") != "0" and (
        now - last >= number("SKILL_SYNC_STALE_HOURS", HOURS) * 3600 or (start and now - last >= START_GAP))
    if spawned:
        spawn_fetch(root, local)
        st.update(fetch=now, pending=True)
    # 取りに行った結果は、あとの一言のターンで見る（今動かし始めた処理は、まだ終わっていない）
    settled = bool(st.get("pending")) and not spawned and now - last >= number("SKILL_SYNC_STALE_SETTLE", SETTLE)
    if not (start or settled) or not name:
        save(path, st)
        return 0
    if settled:
        st["pending"] = False
    ref, ahead = target(root, name, fetched)
    files = stale(root, ref) if ref else []
    tip = rev(root, ref) if files else ""
    if files and (start or st.get("told") != tip):
        st["told"] = tip
        print(line(files, name, ahead))
    save(path, st)
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(fetch(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "") if sys.argv[1] == "--fetch" and len(sys.argv) > 2 else 0)
    sys.exit(main())
