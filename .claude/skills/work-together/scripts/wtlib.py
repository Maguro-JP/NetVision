#!/usr/bin/env python3
"""work-together（複数の AI や人が同時に作業しても、互いの作業を壊さないための決まり）の、フックとコマンドが共に使う部品。

3 つの事を受け持つ。
  1. だれの変更か    作業の木にある変更が、自分（アクター = セッションとエージェントの組）の物か、ほかの人や AI の物かを見分ける
  2. git の操作の読み  コマンドの中の git の操作を取り出し、ほかの人や AI の物を巻き込む・捨てる・上書きする・消す操作かを見る
  3. 作業の宣言        ほかの AI に「今、何を、どのファイルで、いつまで」を見せる。置き場は handoff-talk の専用のブランチ

自分の変更の見分け方:
  - Write / Edit / MultiEdit / NotebookEdit で書いたファイル（フックが控える）
  - Bash のコマンドが動いていた時間の窓（PreToolUse から PostToolUse まで）に変わったファイル（ファイルの更新時刻と、状態の変更時刻で見る）
  - together.py mine <パス> で、自分の物と宣言したファイル
  それ以外の、変更のあるファイルは「自分が変えていない変更」。消えたファイルは、時刻が無いので判定しない。
  同じ作業の木のほかのアクターが書いたと控えてあるファイルは、時間の窓に入っていても、相手の物（控えを、時刻より先に見る）。
限界: 控えの無い相手（人、フックの無いツール）が、こちらのコマンドと同じ時間に変えたファイルは、自分の物に見える。コマンドの中から呼ばれたスクリプトの git は読めない。
      別の機械の人や AI は、リモートに出た物（push、宣言）でしか見えない。

環境変数: WORK_TOGETHER_STATE=dir は控えの置き場（既定は ~/.claude/state/work-together）。
"""

import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

ACTIVE = 15 * 60       # 同じ作業の木のほかのアクターを「今も作業している」と見る秒数（私の推測）
BG_SECONDS = 30 * 60   # 裏で動かしたコマンドが、ファイルを変え続けると見る秒数（私の推測）
SLACK = 1.0            # 時刻の比べに持たせる幅（秒。私の推測）
MAX_WINS = 400         # 控える時間の窓の数
WALK = 300             # 追跡していないディレクトリの中で、時刻を見るファイルの数
CLAIM_HOURS = 4        # 作業の宣言の、既定の長さ（時間。私の推測）
CLAIM_MAX_HOURS = 24   # 作業の宣言の、いちばん長い長さ（時間。私の推測）
SKILLS = Path(__file__).resolve().parents[2]
OPS = {"&&", "||", ";", "|", "&", "|&", "(", ")", ";;"}


# ---- 控え ----------------------------------------------------------------
def state_root() -> Path:
    return Path(os.environ.get("WORK_TOGETHER_STATE") or Path.home() / ".claude" / "state" / "work-together")


def git(cwd, *args, timeout: float = 15):
    """(終了コード, 標準出力)。動かせなければ (1, "")。"""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=env, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return r.returncode, r.stdout


def top_of(cwd) -> str:
    """作業の木の根（絶対パス）。git のリポジトリの中でなければ空。"""
    rc, out = git(cwd, "rev-parse", "--show-toplevel", timeout=10)
    return os.path.realpath(out.strip()) if rc == 0 and out.strip() else ""


def actor_of(ev: dict) -> str:
    key = "-".join(str(ev.get(k) or "") for k in ("session_id", "agent_id")).strip("-")
    return re.sub(r"[^A-Za-z0-9_-]", "", key)[:80] or "none"


def tree_dir(top: str) -> Path:
    return state_root() / hashlib.sha256(top.encode("utf-8", "replace")).hexdigest()[:16]


def load_json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def save_json(path: Path, data: dict) -> None:
    """別の処理が読んでいる途中の、書きかけを見せない（一時のファイルに書いてから、名前を替える）。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


class Actor:
    """1 つのアクターの控え。時間の窓と、自分の物の一覧は、作業の木をまたいで 1 つ（1 つのコマンドが、別の clone を触ることがある）。
    top は、今見ている作業の木の根（無ければ空）。同じ作業の木で動いているアクターは、木ごとの印（<名前>.seen）で見る。"""

    def __init__(self, top: str, name: str):
        self.top, self.name = top, name
        self.dir = state_root() / "actors"
        self.file = self.dir / f"{name}.json"
        self.mine_file = self.dir / f"{name}.mine"
        self.st = load_json(self.file)

    def save(self) -> None:
        self.st["ts"] = time.time()
        self.st["wins"] = (self.st.get("wins") or [])[-MAX_WINS:]
        save_json(self.file, self.st)
        if self.top:
            try:
                seen = tree_dir(self.top) / f"{self.name}.seen"
                seen.parent.mkdir(parents=True, exist_ok=True)
                seen.write_text(str(int(time.time())), encoding="utf-8")
            except OSError:
                pass

    def add_mine(self, paths) -> None:
        """自分の物として控える。足すだけ（1 行に 1 つの絶対パス）なので、ほかのアクターの控えと重ならない。"""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.mine_file, "a", encoding="utf-8") as f:
                for p in paths:
                    if p and "\n" not in p:
                        f.write(os.path.realpath(p) + "\n")
        except OSError:
            pass

    def mine(self) -> set:
        try:
            return {ln for ln in self.mine_file.read_text(encoding="utf-8", errors="replace").splitlines() if ln}
        except OSError:
            return set()

    def open_window(self) -> None:
        self.close_window()  # 前のコマンドの終わりを受け取れなかったときは、今までを、そのコマンドの時間として閉じる
        self.st["open"] = time.time()

    def close_window(self, background: bool = False) -> None:
        t0 = float(self.st.get("open") or 0)
        if t0:
            self.st.setdefault("wins", []).append([t0, time.time() + (BG_SECONDS if background else 0)])
        self.st["open"] = 0

    def in_window(self, mtime: float) -> bool:
        """その時刻が、自分のコマンドが動いていた時間か。今から動くコマンドの分は、まだ何も書いていないので数えない。"""
        return any(a - SLACK <= mtime <= b + SLACK for a, b in (self.st.get("wins") or []))

    def in_exact_window(self, t: float) -> bool:
        """その時刻が、ちょうど自分のコマンドが動いていた時間の中か（前後の余裕を取らない）。
        道具が書き換えられない時刻（ctime）を見るときに使う。余裕を取ると、コマンドの直前に相手が変えた物まで、自分の物になる。"""
        return any(a <= t <= b for a, b in (self.st.get("wins") or []))

    def drop_window(self) -> None:
        """開いた時間の窓を、数えずに捨てる（フックが止めたコマンドは、動いていない）。"""
        self.st["open"] = 0

    def others_mine(self) -> set:
        """同じ作業の木のほかのアクターが、自分の物として控えているファイル。"""
        out = set()
        if not self.top:
            return out
        try:
            names = [f.stem for f in tree_dir(self.top).glob("*.seen") if f.stem != self.name][:50]
        except OSError:
            return out
        for n in names:
            out |= Actor(self.top, n).mine()
        return out

    def others(self) -> list:
        """同じ作業の木で、この ACTIVE 秒に動いた、ほかのアクターの名前。"""
        out, now = [], time.time()
        if not self.top:
            return out
        try:
            files = list(tree_dir(self.top).glob("*.seen"))
        except OSError:
            return out
        for f in files:
            try:
                if f.stem != self.name and now - f.stat().st_mtime <= ACTIVE:
                    out.append(f.stem)
            except OSError:
                continue
        return sorted(out)


# ---- だれの変更か ----------------------------------------------------------
def changes(top: str) -> list:
    """[(絶対パス, 追跡しているか)]。作業の木にある変更（消えたファイルを除く）。追跡していないディレクトリは、そのままの 1 件。"""
    rc, out = git(top, "status", "--porcelain=v1", "-z", timeout=20)
    if rc != 0:
        return []
    rows, parts, i = [], out.split("\0"), 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        xy, rel = entry[:2], entry[3:]
        if xy[0] in "RC":
            i += 1  # 名前を変えた物は、次の 1 件が元の名前
        path = os.path.join(top, rel)
        if os.path.lexists(path):
            rows.append((path, xy != "??"))
    return rows


def is_mine(actor: Actor, mine: set, path: str, theirs: set = frozenset()) -> bool:
    """その変更が、自分の物か。ディレクトリ（追跡していない物）は、中のファイルを WALK 個まで見て、全部が自分の物のときだけ。
    theirs は、ほかのアクターが控えているファイル。自分の控えに無く、相手の控えにある物は、時刻を見ずに相手の物とする。"""
    if os.path.isdir(path) and not os.path.islink(path):
        seen = 0
        for base, _dirs, files in os.walk(path):
            for name in files:
                seen += 1
                if seen > WALK:
                    return False  # 多すぎて見切れない物は、自分の物と言い切らない
                if not is_mine(actor, mine, os.path.join(base, name), theirs):
                    return False
        return True
    real = os.path.realpath(path)
    if real in mine:
        return True
    if real in theirs:
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return True  # 見ている間に消えた物は、判定しない
    # 名前の変更と、更新時刻を古いまま置く操作（cp -p、展開）は、更新時刻には出ず、状態の変更時刻（ctime）に出る
    return actor.in_window(st.st_mtime) or actor.in_exact_window(st.st_ctime)


def foreign(actor: Actor, tracked_only: bool = False, untracked_only: bool = False, under=None) -> list:
    """自分が変えていない変更の、根からのパスの列。under は、対象を絞るパス（根からの相対か絶対。None は全部）。"""
    mine, theirs = actor.mine(), actor.others_mine()
    scope = None
    if under is not None:
        scope = [os.path.realpath(p if os.path.isabs(p) else os.path.join(actor.top, p)) for p in under]
    out = []
    for path, tracked in changes(actor.top):
        if (tracked_only and not tracked) or (untracked_only and tracked):
            continue
        real = os.path.realpath(path)
        if scope is not None and not any(real == s or real.startswith(s.rstrip(os.sep) + os.sep) or s.startswith(real.rstrip(os.sep) + os.sep) for s in scope):
            continue
        if not is_mine(actor, mine, path, theirs):
            out.append(os.path.relpath(path, actor.top))
    return sorted(out)


# ---- git の操作の読み ------------------------------------------------------
def git_calls(command: str, cwd: str) -> list:
    """[(サブコマンド, 引数の列, 動く場所)]。コマンドの中の git の呼び出し。読めない形（閉じていない引用）は、空の列。
    cd と git -C を追って、動く場所を決める。スクリプトの中の git は読めない。"""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return []
    calls, here, cur = [], cwd, []

    def flush():
        nonlocal here, cur
        words = cur
        cur = []
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]  # 先頭の VAR=値
        if not words:
            return
        if words[0] == "cd" and len(words) > 1:
            here = words[1] if os.path.isabs(words[1]) else os.path.join(here, words[1])
            return
        if os.path.basename(words[0]) != "git":
            return
        where, i = here, 1
        while i < len(words):
            w = words[i]
            if w == "-C" and i + 1 < len(words):
                where = words[i + 1] if os.path.isabs(words[i + 1]) else os.path.join(where, words[i + 1])
                i += 2
            elif w in ("-c", "--git-dir", "--work-tree", "--namespace", "--exec-path") and i + 1 < len(words):
                i += 2
            elif w.startswith("-"):
                i += 1
            else:
                break
        if i < len(words):
            calls.append((words[i], words[i + 1:], where))

    for t in tokens:
        if t in OPS or (t and set(t) <= set("&|;()<>")):
            flush()
        else:
            cur.append(t)
    flush()
    return calls


def default_ref(top: str) -> str:
    """デフォルトのブランチの、手元にある参照（origin/main など）。無ければ空。"""
    rc, out = git(top, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD", timeout=10)
    if rc == 0 and out.strip():
        return out.strip()
    for ref in ("origin/main", "origin/master", "main", "master"):
        if git(top, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", timeout=10)[0] == 0:
            return ref
    return ""


def positionals(args: list) -> list:
    out, rest = [], False
    for a in args:
        if rest or not a.startswith("-"):
            out.append(a)
        elif a == "--":
            rest = True
    return out


def short_flags(args: list) -> set:
    """-fd のようにまとめた短い旗を、1 文字ずつに開く（-- より前だけ）。"""
    out = set()
    for a in args:
        if a == "--":
            break
        if re.match(r"^-[A-Za-z]+$", a):
            out |= set(a[1:])
    return out


def some(paths: list) -> str:
    return "、".join(paths[:3]) + (f" ほか {len(paths) - 3} 件" if len(paths) > 3 else "")


def judge(sub: str, args: list, where: str, actor: Actor):
    """(種類, 止める理由の 1 行)。止めないなら ("", "")。種類は 巻き込む・捨てる・上書き・消す。"""
    flags, pos = short_flags(args), positionals(args)
    longs = {a.split("=", 1)[0] for a in args if a.startswith("--")}
    top = actor.top
    if sub == "add":
        sweep = bool({"A", "u"} & flags or {"--all", "--update"} & longs or any(p in (".", ":/") for p in pos))
        hit = foreign(actor) if sweep else (foreign(actor, under=[os.path.join(where, p) for p in pos]) if pos else [])
        if hit:
            return "巻き込む", (f"自分が変えていない変更が {len(hit)} 件ある（{some(hit)}）。ほかの人や AI の作業を、自分のコミットに巻き込まない。"
                            "自分が変えたファイルだけを git add <パス> で足す（自分の物なら、中身を読んでから together.py mine <パス>）")
    elif sub == "commit":
        hit = []
        if "a" in flags or "--all" in longs:
            hit = foreign(actor, tracked_only=True)
        elif pos:
            named = [p for p in pos if os.path.lexists(os.path.join(where, p))]
            hit = foreign(actor, under=[os.path.join(where, p) for p in named]) if named else []
        if hit:
            return "巻き込む", (f"自分が変えていない変更が {len(hit)} 件ある（{some(hit)}）。git commit -a や、人のファイルを名指ししたコミットで巻き込まない。"
                            "自分が変えたファイルだけを git add <パス> で足してから、git commit する")
    elif sub in ("reset", "checkout", "switch", "restore", "clean", "stash"):
        hit = []
        if sub == "reset" and "--hard" in longs:
            hit = foreign(actor, tracked_only=True)
        elif sub == "checkout":
            if "f" in flags or "--force" in longs:
                hit = foreign(actor, tracked_only=True)
            elif "--" in args or any(p == "." for p in pos):
                after = args[args.index("--") + 1:] if "--" in args else pos
                hit = foreign(actor, tracked_only=True, under=[os.path.join(where, p) for p in after]) if after else []
        elif sub == "switch" and ("f" in flags or {"--force", "--discard-changes"} & longs):
            hit = foreign(actor, tracked_only=True)
        elif sub == "restore" and pos and ("--staged" not in longs or "--worktree" in longs) and not ({"S"} & flags and "W" not in flags):
            hit = foreign(actor, tracked_only=True, under=[os.path.join(where, p) for p in pos])
        elif sub == "clean" and ("f" in flags or "--force" in longs) and not ("n" in flags or "--dry-run" in longs):
            hit = foreign(actor, untracked_only=True, under=[os.path.join(where, p) for p in pos] if pos else None)
        elif sub == "stash" and (not pos or pos[0] in ("push", "save")):
            both = bool({"u", "a"} & flags or {"--include-untracked", "--all"} & longs)
            hit = foreign(actor) if both else foreign(actor, tracked_only=True)
        if hit:
            return "捨てる", (f"この操作は、自分が変えていない変更 {len(hit)} 件（{some(hit)}）を消すか、どかす。ほかの人や AI の作業を捨てない。"
                           "自分の分だけを、パスを名指しして戻す（git restore <自分のファイル>）")
    if sub in ("checkout", "switch"):
        name = ""
        for flag in ("-B", "-C", "--force-create"):
            if flag in args and args.index(flag) + 1 < len(args):
                name = args[args.index(flag) + 1]
        if name and name not in (actor.st.get("branches") or []):
            start = [p for p in pos if p != name]
            target = start[0] if start else "HEAD"
            if (git(top, "rev-parse", "-q", "--verify", f"refs/heads/{name}", timeout=10)[0] == 0
                    and git(top, "merge-base", "--is-ancestor", f"refs/heads/{name}", target, timeout=10)[0] != 0):
                return "消す", (f"ブランチ {name} は、この AI が作った物ではなく、作り直すと、{target} に入っていないコミットが外れる。"
                              "人のブランチを作り直さない。別の名前で切る（git switch -c <新しい名前>）")
    if sub == "branch" and ("D" in flags or ({"d"} & flags or "--delete" in longs) and "--force" in longs):
        base = default_ref(top)
        for name in pos:
            if name in (actor.st.get("branches") or []):
                continue
            if git(top, "rev-parse", "-q", "--verify", f"refs/heads/{name}", timeout=10)[0] != 0:
                continue
            if not base or git(top, "merge-base", "--is-ancestor", f"refs/heads/{name}", base, timeout=10)[0] != 0:
                return "消す", (f"ブランチ {name} は、この AI が作った物ではなく、{base or 'デフォルトのブランチ'} に入っていないコミットがある。"
                              "人のブランチを消さない（要らないと分かっている物は、持ち主か、ユーザーが消す）")
    if sub == "worktree" and pos[:1] == ["remove"] and ("f" in flags or "--force" in longs):
        for p in pos[1:]:
            path = os.path.realpath(p if os.path.isabs(p) else os.path.join(where, p))
            if path not in (actor.st.get("worktrees") or []) and git(path, "status", "--porcelain", timeout=15)[1].strip():
                return "消す", (f"作業の木 {p} は、この AI が作った物ではなく、コミットしていない変更がある。人の作業の木を消さない")
    if sub == "push":
        return judge_push(args, flags, longs, pos, top, actor)
    return "", ""


def judge_push(args, flags, longs, pos, top, actor):
    remote = pos[0] if pos else "origin"
    specs = pos[1:]
    force = bool("f" in flags or {"--force", "--force-with-lease", "--force-if-includes", "--mirror"} & longs or any(s.startswith("+") for s in specs))
    delete = bool("d" in flags or "--delete" in longs)
    rc, cur = git(top, "symbolic-ref", "-q", "--short", "HEAD", timeout=10)
    cur = cur.strip() if rc == 0 else ""
    if not specs:
        specs = [cur] if cur else []
    base = default_ref(top)
    for spec in specs:
        spec = spec.lstrip("+")
        src, _, dst = spec.partition(":")
        gone = delete or (":" in spec and not src)
        dst = (dst or src).replace("refs/heads/", "", 1)
        if dst in ("HEAD", "@"):
            dst = cur
        ref = f"refs/remotes/{remote}/{dst}"
        known = git(top, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", timeout=10)[0] == 0
        if gone:
            if dst in (actor.st.get("branches") or []) or not known:
                continue
            if not base or git(top, "merge-base", "--is-ancestor", ref, base, timeout=10)[0] != 0:
                return "消す", (f"リモートのブランチ {dst} は、この AI が作った物ではなく、{base or 'デフォルトのブランチ'} に入っていないコミットがある。"
                              "人のブランチを消さない")
            continue
        if not force:
            continue
        if not known:
            return "上書き", (f"force push の前に、リモートの {dst} を取っていない（消える物があるかが分からない）。"
                            f"git fetch {remote} {dst} で取ってから、取り込む（merge）か、新しいブランチで出す")
        rc, out = git(top, "rev-list", "--count", f"{src or 'HEAD'}..{ref}", timeout=15)
        lost = int(out.strip() or 0) if rc == 0 and out.strip().isdigit() else 1
        if lost:
            return "上書き", (f"force push は、リモートの {dst} のコミット {lost} 件を消す（ほかの人や AI の作業かもしれない）。"
                            f"消さずに、git fetch {remote} {dst} して取り込む（merge）か、新しいブランチで出す")
    return "", ""


def note_created(command: str, cwd: str, actor: Actor) -> None:
    """自分が作ったブランチと作業の木を控える（消すときに、人の物と見分けるため）。"""
    for sub, args, where in git_calls(command, cwd):
        pos = positionals(args)
        made = []
        if sub in ("checkout", "switch"):
            for flag in ("-b", "-B", "-c", "-C", "--create", "--force-create"):
                if flag in args and args.index(flag) + 1 < len(args):
                    made.append(args[args.index(flag) + 1])
        elif sub == "branch" and pos and not ({"d", "D", "m", "M", "l"} & short_flags(args)) and not any(a.startswith("--") for a in args):
            made.append(pos[0])
        elif sub == "worktree" and pos[:1] == ["add"]:
            if "-b" in args and args.index("-b") + 1 < len(args):
                made.append(args[args.index("-b") + 1])
            rest = [p for p in pos[1:] if p not in made]
            if rest:
                path = os.path.realpath(rest[0] if os.path.isabs(rest[0]) else os.path.join(where, rest[0]))
                actor.st["worktrees"] = sorted(set(actor.st.get("worktrees") or []) | {path})
        if made:
            actor.st["branches"] = sorted(set(actor.st.get("branches") or []) | set(made))


def declared_mine(command: str, cwd: str) -> list:
    """コマンドの中の「together.py mine <パス> …」のパス（絶対パス）。フックが、自分の物として控える。"""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return []

    def is_op(t: str) -> bool:
        return t in OPS or (bool(t) and set(t) <= set("&|;()<>"))

    out, here, i = [], cwd, 0
    while i < len(tokens):
        t = tokens[i]
        if t == "cd" and i + 1 < len(tokens) and (i == 0 or is_op(tokens[i - 1])):
            here = tokens[i + 1] if os.path.isabs(tokens[i + 1]) else os.path.join(here, tokens[i + 1])
        if os.path.basename(t) == "together.py":
            j = i + 1
            while j + 1 < len(tokens) and tokens[j].startswith("--") and not is_op(tokens[j + 1]):
                j += 2  # --root DIR などの、前に置く指定
            if j < len(tokens) and tokens[j] == "mine":
                j += 1
                while j < len(tokens) and not is_op(tokens[j]):
                    if not tokens[j].startswith("-"):
                        out.append(tokens[j] if os.path.isabs(tokens[j]) else os.path.join(here, tokens[j]))
                    j += 1
            i = j
            continue
        i += 1
    return out


# ---- 人の発言 --------------------------------------------------------------
NOT_HUMAN = re.compile(r"^\s*(?:Stop hook feedback|\[SYSTEM NOTIFICATION|<task-notification>|\[escaped: system-reminder>|<system-reminder>|<wake reason=|\[Request interrupted)")


def last_human(transcript: str, limit: int = 600_000) -> str:
    """会話の記録の、いちばん新しい、人が打った発言。読めなければ空。"""
    try:
        with open(transcript, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - limit))
            data = f.read().decode("utf-8", "replace")
    except (OSError, TypeError):
        return ""
    for line in reversed(data.splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain"):
            continue
        c = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
        if isinstance(c, str):
            text = c
        elif isinstance(c, list):
            if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
                continue
            text = "\n".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
        else:
            continue
        if text.strip() and not NOT_HUMAN.match(text):
            return text
    return ""


# ---- 作業の宣言 ------------------------------------------------------------
def store():
    """handoff-talk の置き場の部品。入っていなければ None（宣言は使えないが、ほかの働きは動く）。"""
    path = str(SKILLS / "handoff-talk" / "scripts")
    if path not in sys.path:
        sys.path.insert(0, path)
    try:
        import htstore
        return htstore
    except Exception:  # noqa: BLE001 入っていない・壊れているときは、宣言を使わない
        return None


def norm(path: str) -> str:
    """先頭の ./ だけを外す（.claude の先頭の点は、名前の一部なので残す）。"""
    return re.sub(r"^(?:\./)+", "", path.strip())


def stem_of(pattern: str) -> str:
    """パスの模様の、記号（* ? [）より前の部分。重なりを、前の部分どうしで見る。"""
    pattern = norm(pattern)
    m = re.search(r"[*?\[]", pattern)
    return pattern[:m.start()] if m else pattern


def overlap(a: list, b: list) -> bool:
    for x in a:
        for y in b:
            sx, sy = stem_of(x).rstrip("/"), stem_of(y).rstrip("/")
            if sx == sy or not sx or not sy or sx.startswith(sy + "/") or sy.startswith(sx + "/"):
                return True
    return False


def covers(patterns: list, rel: str) -> bool:
    rel = norm(rel)
    for p in patterns:
        s = stem_of(p).rstrip("/")
        if fnmatch.fnmatch(rel, norm(p)) or (s and (rel == s or rel.startswith(s + "/"))):
            return True
    return False


def claims(root, st=None, at: str = "") -> list:
    """作業の宣言の全部を、古い順で。1 件は、ヘッダの項目に paths（list）と live（今も生きているか）を足した dict。"""
    st = st or store()
    if st is None:
        return []
    ps = [p for p in st.paths(root, "claims/", at) if p.endswith(".md")]
    out, now = [], time.time()
    for p, text in st.read_many(root, ps, at).items():
        meta, body = st.parse(text)
        if not meta:
            continue
        try:
            meta["ts"], meta["until"] = float(meta.get("ts") or 0), float(meta.get("until") or 0)
        except ValueError:
            continue
        meta["paths"] = [x.strip() for x in str(meta.get("paths") or "").split(",") if x.strip()]
        meta["live"] = meta.get("state", "作業中") == "作業中" and meta["until"] > now
        meta["path"], meta["body"] = p, body
        out.append(meta)
    return sorted(out, key=lambda c: (c["ts"], str(c.get("id"))))
