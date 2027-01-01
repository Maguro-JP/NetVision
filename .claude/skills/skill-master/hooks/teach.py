#!/usr/bin/env python3
"""フック: スキルがあること・使えること・いつ使うかを、要る場面で知らせ、呼んだ物を控える（skill-master）。

スキルの一覧（名前と description）は Claude Code が毎回出すが、枠に合わせて切られる。Ciel のスキルは、測ると
description の先頭の約 90 文字しか出ていなかった（「〜と言われたとき」の合図の多くは、切れた先にある）。
スキルの名前を 1 行で知らせるだけでは、何もしないときと同じくらいしか呼ばれない（公開されている実測。
docs/knowledge/tech/ の「スキルが呼ばれない原因」）。SKILL.md を Read で読むと、文脈をまとめ直すたびに中身が消えて、
同じ物を読み直す（Skill ツールで呼んだ物は、まとめ直しのあとも残る）。
そこで、場面に当たったスキルを、まだ呼んでいないときに 1 回だけ知らせ、当たるかを決めてから Skill ツールで呼ぶ、
という順番を書く。何を呼んだかは控えに残し、まとめ直したあとに知らせる。

イベントごとの動き:
  SessionStart      使い方を 1 行。startup・resume・clear では、この RECENT_DAYS 日に入った・変わったスキル、
                    compact では、まとめ直す前に呼んであったスキルを、続けて書く。合わせて START_MAX 文字まで
                    （始まりの差し込みの目安に、空きが少ない）。知らせた控えを空にする
  UserPromptSubmit  ユーザーの一言に当たるスキル（名前がそのまま書かれた物と、場面の表 .claude/hooks/skill-nudge.sh が
                    出した物）のうち、まだ呼んでいない物を 1 行で知らせる。「/名前」で始まる一言は、呼んだ物として控える
                    裏の処理の通知とエージェントの報告（包み）、文脈をまとめ直した続きの文は、一言と読まない
  PreToolUse        これからの呼び出しの場面（references/scenes.tsv）に当たるスキルを、まだ呼んでいなければ、
                    一覧では切れている description の全文と一緒に知らせる。git のコマンドは、シェルの語に分けて読む
  PostToolUse       Skill（呼んだ）と、Read（SKILL.md の全文を読んだ）を控える。ReadNotifications（ルーティンの文）は、
                    文に名前が書かれたスキルを、PreToolUse と同じ形で知らせる
一部だけ読んだ形（範囲を指定した Read、Bash の sed や grep）は、使われ方に数えるだけで、読んだ物にしない
（手順の全部は文脈に入っていないので、知らせを止めない）。
1 本のスキルは、1 つの文脈（始まりか圧縮から、次の圧縮まで）で 1 回だけ知らせる。呼んだあとに SKILL.md が変わった物
（配布、編集）は、もう 1 回知らせる。エージェントの中では何もしない（親が渡したプロンプトで動く）。
止めない（いつも終了コード 0）。フックの中でネットワークを使わない。

環境変数: SKILL_MASTER_OFF=1 で止める。SKILL_MASTER_STATE=dir は控えの置き場（既定は ~/.claude/state/skill-master）。
"""

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

try:   # 道具（scripts/skills.py）を、場所から読む。地図・場面の表・description の読み方を、フックと道具で 1 つにする
    _spec = importlib.util.spec_from_file_location("skills", Path(__file__).resolve().parent.parent / "scripts" / "skills.py")
    sk = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sk)
except Exception:  # 道具が読めないときは、何もしない（止めない）
    sys.exit(0)

NUDGE = sk.SKILLS.parent / "hooks" / "skill-nudge.sh"   # ユーザーの一言の、場面の表
MAX_CHARS = 700        # 1 回の知らせの長さ（description の全文が入る長さ）
MAX_NAMES = 3          # 1 回に知らせるスキルの数（私の推測）
START_MAX = 110        # セッションの始めに出す長さ（始まりの差し込みの目安 5,000 文字に、空きが少ない。measure_hooks.py で測って決めた）
RECENT_DAYS = 7        # 入った・変わったスキルを知らせる日数（私の推測。配布は週に 1 回）
KEEP = 7 * 86400       # 控えを残す時間（私の推測）
LOG_MAX = 512 * 1024   # 使われ方の控えの大きさ。超えたら、古い半分を捨てる（私の推測）
CMD_MAX = 20000        # Bash のコマンドを読む長さ（フックは呼び出しのたびに動くので、長い入力で遅くしない。私の推測）
WRITE = ("Edit", "Write", "MultiEdit", "NotebookEdit")
READ_CMD = re.compile(r"\b(?:cat|head|tail|less|more|nl|bat|awk|grep|rg|sed)\b(?![^\n;|&]*\s-i\b)[^\n;|&>]*?\.claude/skills/([\w-]+)/SKILL\.md")
HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1[^\n]*\n")   # ヒアドキュメントの始まりの行
GIT_ARG = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env")   # 値を 1 つ取る git の引数
PRINTS = ("echo", "printf")   # 引数を出すだけのコマンド（引数の中の git を、呼び出しと読まない）
LEAD = ("{", "}", "!", "then", "do", "else", "elif", "if", "while", "until", "time", "nohup", "exec", "command", "sudo", "env")   # プログラムの前に置く語
RUNNER = re.compile(r"(?:\S*/)?(?:python[\d.]*|bash|sh|zsh|node)")   # スクリプトを動かす起動役（場面は、動かされるスクリプトの側から読む）
FIRED = re.compile(r"This task fired at|Fired by routine|origin: scheduled trigger")
# ユーザーの一言でない物。裏の処理の通知と、エージェントの報告は、包みごと読まない（中の状態の語やスキルの名前を、一言と読まない）。
# 包みの外に書かれた一言は読む。文脈をまとめ直した続きの文は、機械が書いた要約なので、全部を読まない
WRAP = re.compile(r"<(task-notification|agent-message)\b[^<>]{0,200}>")
SUMMARY = "This session is being continued from a previous conversation"


def spoken(text: str) -> str:
    """包みの外の文。前から 1 回たどる（長い文で固まらない）。閉じていない包みは、終わりまでを包みの中として読まない。"""
    if text.lstrip().startswith(SUMMARY):
        return ""
    out, i = [], 0
    while True:
        m = WRAP.search(text, i)
        if not m:
            out.append(text[i:])
            break
        out.append(text[i:m.start()])
        end = "</" + m.group(1) + ">"
        j = text.find(end, m.end())
        if j < 0:
            break
        i = j + len(end)
    return " ".join(out)
INTRO = "スキル: 場面に当たる物は、作業の前に Skill ツールで呼ぶ（Read で読むと、まとめ直しで消える。使い方は skill-master）"


# ---- 控え --------------------------------------------------------------------

def load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def save(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass  # 控えに書けない環境でも、知らせは出す（次の回に、同じ知らせがもう 1 回出るだけ）


def session_file(ev: dict) -> Path:
    key = re.sub(r"[^A-Za-z0-9_-]", "", str(ev.get("session_id") or ""))[:80] or "none"
    return sk.state_root() / f"s-{key}.json"


def log(hook: dict, **row) -> None:
    """使われ方の控えに 1 行足す（skills.py usage が数える）。hook はフックの入力、row は控えに書く欄。"""
    try:
        f = sk.state_root() / "log.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        row = dict(row, t=round(time.time()), s=re.sub(r"[^A-Za-z0-9]", "", str(hook.get("session_id") or ""))[-8:])
        with open(f, "a", encoding="utf-8") as h:
            h.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 使われ方の控えは、数えるための物。書けなくても、作業を止めない


def sweep() -> None:
    """古い控えを捨て、使われ方の控えが大きくなったら、古い半分を捨てる。"""
    root = sk.state_root()
    try:
        for f in root.glob("s-*.json"):
            if time.time() - f.stat().st_mtime > KEEP:
                f.unlink()
        f = root / "log.jsonl"
        if f.is_file() and f.stat().st_size > LOG_MAX:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            f.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
    except OSError:
        pass  # 片付けは、次のセッションの始めにもう 1 回動く


def mark(st: dict, name: str, via: str, ev: dict, whole: bool = True) -> None:
    """呼んだ・読んだを控える。Skill ツールで呼んだ物を、Read で上書きしない（残り方が違う）。
    一部だけ読んだ形（whole=False）は、使われ方に数えるだけで、読んだ物にしない（手順の全部は、文脈に入っていない）。"""
    log(ev, ev="loaded", skill=name, via=via)
    if not whole:
        return
    cur = st.setdefault("loaded", {}).get(name)
    if via == "Read" and isinstance(cur, dict) and cur.get("via") == "Skill" and cur.get("h") == sk.digest(name):
        return
    st["loaded"][name] = {"t": round(time.time()), "via": via, "h": sk.digest(name)}
    st.get("told", {}).pop(name, None)   # 呼んだら、知らせた控えを外す（残すと、呼んだあとに中身が変わっても、もう 1 回知らせない）


def pick(st: dict, names) -> list:
    """まだ知らせていなくて、呼んでいない（か、呼んだあとに中身が変わった）スキル。(名前, 変わったか) を MAX_NAMES 本まで。"""
    out, seen = [], set()
    for n in names:
        if n in seen or n in st.get("told", {}):
            continue
        seen.add(n)
        rec = st.get("loaded", {}).get(n)
        if isinstance(rec, dict):
            if rec.get("h") == sk.digest(n):
                continue
            out.append((n, True))
        else:
            out.append((n, False))
    return out[:MAX_NAMES]


def tell(st: dict, fresh: list, scene: str, ev: dict) -> None:
    for n, _ in fresh:
        st.setdefault("told", {})[n] = round(time.time())
        log(ev, ev="told", skill=n, scene=scene)


# ---- 当たるスキル ------------------------------------------------------------

def named(text: str, have: list) -> list:
    """文に、名前がそのまま書かれているスキル。出てきた順。"""
    hits = []
    for n in have:
        m = re.search(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", text)
        if m:
            hits.append((m.start(), n))
    return [n for _, n in sorted(hits)]


def from_table(prompt: str, have: list) -> list:
    """場面の表（skill-nudge.sh）が、この一言に出したスキル。表は 1 つだけにして、ここに写しを作らない。"""
    if not NUDGE.is_file():
        return []
    try:
        r = subprocess.run(["bash", str(NUDGE)], input=json.dumps({"prompt": prompt}), capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    return named(r.stdout or "", have)


def shell_words(cmd: str) -> list:
    """コマンドを、シェルの語に分ける（引用符の中の語と、コミットメッセージの中の語を、コマンドと読まないため）。"""
    cmd = cmd.replace("\\\n", " ").replace("\n", " ; ")   # 行の続きをつなぎ、行の終わりを、コマンドの区切りにする
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        return list(lex)
    except ValueError:   # 閉じていない引用符。語に分けられないときは、空白で分ける（知らせる側に倒す）
        return cmd.split()


def runs(words: list) -> list:
    """コマンドの中の、動かす物 1 つずつ（プログラムと引数を、空白 1 つでつないだ文）。プログラムの前に置く語、環境変数の代入、
    リダイレクトの先、スクリプトを動かす起動役（python3、bash）は除く。場面の正規表現は、この文の先頭から当てる
    （読むだけのコマンドの引数に出たスクリプトの名前を、動かす物と読まない。grep の引数の名前で、配布の場面を知らせた例がある）。"""
    cmds, cur, target = [], [], False
    for w in words:
        if target:                                    # リダイレクトの先（ファイルの名前）
            target = False
        elif w and not re.search(r"[^();<>|&]", w):
            if re.fullmatch(r"[<>&]*[<>][<>&]*", w):   # リダイレクトは、コマンドを区切らない
                target = True
            else:
                cmds.append(cur)
                cur = []
        else:
            cur.append(w)
    out = []
    for c in cmds + [cur]:
        i = 0
        while i < len(c) and (c[i] in LEAD or re.fullmatch(r"\w+=.*", c[i])):
            i += 1
        if i < len(c) and c[i] == "timeout":           # timeout 60 <コマンド>
            i += 1
            while i < len(c) and (c[i].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?", c[i])):
                i += 1
        if i < len(c) and RUNNER.fullmatch(c[i]):
            j = i + 1
            while j < len(c) and re.fullmatch(r"-[A-Za-z]+", c[j]) and not re.search(r"[cm]", c[j]):   # -c と -m は、スクリプトを動かす形ではない
                j += 1
            if j < len(c) and not c[j].startswith("-"):
                i = j
        if i < len(c) and c[i] not in PRINTS:
            out.append(" ".join(c[i:]))
    return out


def git_subs(words: list) -> list:
    """コマンドの中の、git の呼び出しのサブコマンドの名前（語に分けたあとの並びから読む）。"""
    out, first, i = [], "", 0
    while i < len(words):
        w = words[i]
        if w and not re.search(r"[^();<>|&]", w):   # コマンドの区切り
            first = ""
        elif not first and not re.fullmatch(r"\w+=.*", w):
            first = w
        if (w == "git" or w.endswith("/git")) and first not in PRINTS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in GIT_ARG else 1
            if i < len(words) and re.fullmatch(r"[a-z][a-z-]*", words[i]):
                out.append(words[i])
        i += 1
    return out


def shell_cmd(tool: str, inp: dict) -> str:
    """これから動かす Bash のコマンド。ヒアドキュメントの中身（文書やスクリプト）は除く。長いコマンドは、頭の CMD_MAX 文字だけを読む。"""
    if tool != "Bash":
        return ""
    cmd = str(inp.get("command") or "")[:CMD_MAX]
    out, pos = [], 0
    for m in HEREDOC.finditer(cmd):
        if m.start() < pos:   # 中身の中の <<
            continue
        end = re.compile(r"^[ \t]*" + re.escape(m.group(2)) + r"[ \t]*$", re.M).search(cmd, m.end())
        if end is None:       # 終わりの行が無い形（切れた、ヒアドキュメントではない）は、そのまま読む（知らせる側に倒す）
            break
        out.append(cmd[pos:m.end()])
        pos = end.end()
    out.append(cmd[pos:])
    return "".join(out)


def scene_hits(tool: str, inp: dict) -> list:
    """これからの呼び出しに当たる場面。[(場面, [スキル, ...]), ...]"""
    cmd = shell_cmd(tool, inp)
    path = str(inp.get("file_path") or inp.get("notebook_path") or "") if tool in WRITE else ""
    words = shell_words(cmd) if cmd else []
    subs, ran = git_subs(words), runs(words)
    out = []
    for kind, pat, scene, names in sk.scenes():
        if kind == "git":
            hit = any(pat.fullmatch(s) for s in subs)
        elif kind == "cmd":
            hit = any(pat.match(r) for r in ran)
        else:
            text = {"file": path, "tool": tool}[kind]
            hit = bool(text and pat.search(text))
        if hit:
            out.append((scene, names))
    return out


def strings(v) -> list:
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        v = list(v.values())
    return [s for x in v for s in strings(x)] if isinstance(v, list) else []


def fired_bodies(resp) -> list:
    """ReadNotifications の結果から、予約の起動（ルーティンの文）の本文だけを取り出す。
    形は long-dev の stale_routine.py と同じ読み方（結果は {"notifications": [{"origin", "content", ...}]}）。"""
    if isinstance(resp, str) and resp.lstrip().startswith("{"):
        try:
            resp = json.loads(resp)
        except ValueError:
            pass  # JSON でない結果は、下で、文としてそのまま読む
    if isinstance(resp, dict) and isinstance(resp.get("notifications"), list):
        return [str(n.get("content") or "") for n in resp["notifications"]
                if isinstance(n, dict) and re.search(r"trigger|schedul", str(n.get("origin") or "trigger"), re.I)]
    text = "\n".join(strings(resp))
    return [text] if FIRED.search(text) else []


# ---- 知らせの文 --------------------------------------------------------------

def clip(s: str, limit: int = MAX_CHARS) -> str:
    return s if len(s) <= limit else s[:limit - 1] + "…"


def detail(scene: str, fresh: list) -> str:
    """場面の知らせ。1 本目は、一覧では切れている description の全文を出す。"""
    (first, stale), rest = fresh[0], [n for n, _ in fresh[1:]]
    head = (f"{first} は、呼んだあとに中身が変わった。" if stale else f"{first} を、このセッションでまだ呼んでいない。")
    more = f"ほかに {'、'.join(rest)}。" if rest else ""
    tail = "当たるかを決め、この手順で進めるなら、Skill ツールで呼ぶ（Read で読まない。skill-master）"
    return clip(f"スキル（場面: {scene}）: {head}description の全文: {sk.description(first)}／{more}{tail}")


def short(fresh: list) -> str:
    """ユーザーの一言の知らせ。一言の横の差し込みには空きが少ないので、名前だけにする。"""
    names = "、".join(n + ("（中身が変わった）" if stale else "") for n, stale in fresh)
    return clip(f"スキル: この一言に当たる {names} を、まだ呼んでいない。当たるかを決め、手順を使う物は、作業の前に Skill ツールで呼ぶ"
                f"（要点だけなら skill-master の skills.py show <名前>）", 300)


def fit(head: str, names: list, tail: str, room: int) -> str:
    """名前を、入るだけ並べる。入らない分は「ほか N 本」にする。入らなければ空。"""
    for k in range(min(len(names), MAX_NAMES), -1, -1):
        rest = len(names) - k
        s = head + "・".join(names[:k]) + (f"{' ほか ' if k else ''}{rest} 本" if rest else "") + tail
        if len(s) <= room and (k or rest):
            return s
    return ""


def changed(have: list) -> tuple:
    """この RECENT_DAYS 日に、入ったスキルと変わったスキル（git の記録から。配布のコミットも入る）。"""
    try:
        r = subprocess.run(["git", "-C", str(sk.ROOT), "log", f"--since={RECENT_DAYS} days ago", "--diff-filter=AM", "--name-status",
                            "--format=", "--", ":(glob).claude/skills/*/SKILL.md"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return [], []
    new, mod = [], []
    for ln in (r.stdout or "").splitlines():
        m = re.match(r"^([AM])\s+\.claude/skills/([\w-]+)/SKILL\.md$", ln.strip())
        if m and m.group(2) in have:
            (new if m.group(1) == "A" else mod).append(m.group(2))
    new = sorted(set(new))
    return new, sorted(set(mod) - set(new))


def carry(st: dict) -> tuple:
    """まとめ直しのあとに残る物を見積もる。Skill ツールで呼んだ物は、新しい順に、合計の枠まで残る。Read で読んだ物は消える。
    (残る物, 消えた物)。控えは、残る物だけにする。"""
    loaded = st.get("loaded") if isinstance(st.get("loaded"), dict) else {}
    kept, lost, room = {}, [], sk.KEEP_TOTAL
    for n, rec in sorted(loaded.items(), key=lambda kv: -float((kv[1] or {}).get("t") or 0) if isinstance(kv[1], dict) else 0):
        size = min(sk.tokens(n), sk.KEEP_TOKENS)
        if isinstance(rec, dict) and rec.get("via") == "Skill" and size <= room:
            room -= size
            kept[n] = rec
        else:
            lost.append(n)
    st["loaded"] = kept
    return list(kept), lost


# ---- イベント ----------------------------------------------------------------

def on_start(ev: dict) -> str:
    src = str(ev.get("source") or "startup")
    sf = session_file(ev)
    st = load(sf) if src in ("compact", "resume") else {}
    have = sk.installed()
    room = START_MAX - len(INTRO) - 1
    extra = ""
    if src == "compact":
        kept, lost = carry(st)
        extra = fit("呼んであった物: ", kept, "（続けて使うなら呼び直す）", room) or fit("読んだだけで消えた物: ", lost, "", room)
    else:
        new, mod = changed(have)
        extra = fit("入った物: ", new, "", room) or fit("変わった物: ", mod, "", room)
    st["told"] = {}
    save(sf, st)
    sweep()
    return INTRO + ("\n" + extra if extra else "")


def on_prompt(ev: dict, st: dict) -> str:
    text = spoken(str(ev.get("prompt") or ""))
    if not text.strip():   # 通知や報告だけの回（状態の語 pending や、報告に並んだスキルの名前で、場面に当たらないスキルを知らせた例がある）
        return ""
    have = sk.installed()
    m = re.match(r"\s*/([\w:-]+)", text)
    if m and m.group(1) in have:   # 「/名前」は、Claude Code が本文を入れる（プラグインの「x:名前」は、別のスキル）
        mark(st, m.group(1), "Skill", ev)
        return ""
    fresh = pick(st, named(text, have) + from_table(text, have))
    if not fresh:
        return ""
    tell(st, fresh, "一言", ev)
    return short(fresh)


def on_pre(ev: dict, st: dict) -> str:
    tool = str(ev.get("tool_name") or "")
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    have = sk.installed()
    for n in dict.fromkeys(READ_CMD.findall(shell_cmd(tool, inp))):
        if n in have:
            mark(st, n, "Read", ev, whole=False)
    for scene, names in scene_hits(tool, inp):
        fresh = pick(st, [n for n in names if n in have])
        if fresh:
            tell(st, fresh, scene, ev)
            return detail(scene, fresh)
    return ""


def on_post(ev: dict, st: dict) -> str:
    tool = str(ev.get("tool_name") or "")
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    have = sk.installed()
    if tool == "Skill":
        n = str(inp.get("skill") or "").lstrip("/")
        if n in have:
            mark(st, n, "Skill", ev)
    elif tool == "Read":
        m = sk.SKILL_MD.search(str(inp.get("file_path") or ""))
        if m and m.group(1) in have:
            mark(st, m.group(1), "Read", ev, whole=inp.get("offset") is None and inp.get("limit") is None)
    elif tool == "ReadNotifications":
        fresh = pick(st, named("\n".join(fired_bodies(ev.get("tool_response"))), have))
        if fresh:
            tell(st, fresh, "ルーティン", ev)
            return detail("ルーティンの文", fresh)
    return ""


def main() -> int:
    if os.environ.get("SKILL_MASTER_OFF") == "1":
        return 0
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(ev, dict) or ev.get("agent_id"):
        return 0
    name = ev.get("hook_event_name")
    if name == "SessionStart":
        print(on_start(ev))
        return 0
    fn = {"UserPromptSubmit": on_prompt, "PreToolUse": on_pre, "PostToolUse": on_post}.get(name)
    if fn is None:
        return 0
    sf = session_file(ev)
    st = load(sf)
    before = json.dumps(st, sort_keys=True)
    text = fn(ev, st)
    if json.dumps(st, sort_keys=True) != before:
        save(sf, st)
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as x:  # フックの不具合で、作業を止めない
        print(f"teach.py: {type(x).__name__}: {str(x)[:120]}", file=sys.stderr)
        sys.exit(0)
