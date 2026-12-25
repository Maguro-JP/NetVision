#!/usr/bin/env python3
"""Stop フック: long-dev と auto-dev のサイクルの中で、動いているエージェントが 1 本も無いまま、
または担当の無い致命的・重いバグを残したまま、ターンを終えるのを差し戻す。

ユーザーの決まり: long-dev は常に自律して、常にエージェントを稼働させる。不具合やバグは一事象につき一人の担当を着けて直させる。
文で書いただけでは、サイクルの途中でエージェントを立てずに親が自分で作業し、そのまま止まる。最後に機械で見る。

見るのは、次が全部そろったとき。
  1. リポジトリの根にマーカー .claude/quiet がある（auto-dev と long-dev がサイクルの始めに置き、全体を止めるときに外す）。
     マーカーは追跡していないファイルで、コンテナが作り直されると消える。無くても、このターンを始めたのが long-dev・auto-dev を起動する一言なら見て、置き直す
  2. このターンを始めたのが、人の一言ではない物（エージェントの終わりの通知、予約の起動、ルーティンの通知）か、
     long-dev・auto-dev を起動する一言（ルーティンのプロンプトを含む）。人がほかの話をしたターンは見ない（ユーザーの一言が先）。
     人がほかの話をしたあとの、通知・wake・差し戻しで起きたターンも見ない（ユーザーが指示した作業の続き。directed で見分ける）
  3. 親のセッションから分けた子ではない
差し戻すのは、次のどちらか。
  a. 裏で動いているエージェント（Agent の run_in_background で立て、終わりの通知がまだ来ていない物）が 0 本
  b. bug-squad の squad.py --check が 1（担当の無い致命的・重いがある）。squad.py が無いリポジトリでは見ない
通る行（返答の中）:
  「🔵 エージェント: 立てない（理由）」。a は理由に サイクルの終わり・上限・予算・停止 のどれか、b は 上限・予算・停止 のどれかがあるとき。
  変わりが無いことは、立てない理由にしない（常にエージェントを稼働させる）。
  理由が上限か予算（token-efficiency の agent_budget.py）だけのときは、そのターンに親が自分で実装した跡（Edit・Write・NotebookEdit の呼び出しか、Bash の git commit・git push）か、
  「❌ できない」で始まる行（止められた層の名前と試した経路）があるときだけ通す。上限は、実装を止める・待つ・放置する理由にならない
  「❌ auto-dev 停止: …」（全体を止めた）
  b は、bug-squad の「🔵 担当: <理由>」と bug-first の「🔵 バグ: <理由>」でも通る（同じ件に、通る行を 2 種類求めない）
bug-squad の squad_gate.py がこのターンを差し戻すときは、何も言わない。担当を立てれば両方が通るので、同じターンに 2 行出さない。

会話の記録の形は、Claude Code 2.1.241 の記録で確かめた（2026-12-02）。
  - 裏のエージェントを立てた結果は、toolUseResult の status が async_launched（文は「Async agent launched」で始まる）
  - 終わりは type が user の通知で、<task-notification> の中に <tool-use-id>（立てた呼び出しの ID）と <status>（completed、failed など）がある
ルーティンの文の届き方は、Claude Code 2.1.358 の記録で確かめた（2026-12-26）。
  - ルーティンの起動は、通知が溜まった知らせ（<task-notification> の queued-remote-notifications）でターンが始まり、
    文は、通知を読むツール（ReadNotifications）の結果として届く。結果の toolUseResult.notifications に 1 件ずつ入り、
    ルーティンの文は origin が trigger_fire、GitHub の通知は github_webhook。文の形の結果では、見出しの行
    （--- Notification 1 of 1 · … · origin: scheduled trigger … ---）のあとに本文がある
  - 一言としては届かないので、結果の中のルーティンの文を、区切りとして読む。読まないと、人がほかの一言を打ったあとのサイクルが、
    ずっと「ユーザーが指示した作業の続き」に見えて、このフックと issue_gate.py と limit_gate.py が外れたままになる

環境変数:
  AGENT_GATE_OFF=1        止める
  AGENT_GATE_MAX_HOURS=N  立ててからこの時間を過ぎた物は、通知が無くても動いているとは見ない（既定 6。私の推測。
                          コンテナが入れ替わると、裏のエージェントは通知を出さずに消える）
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

MARKER = Path(".claude/quiet")
SQUAD = Path(".claude/skills/bug-squad/scripts/squad.py")
SQUAD_GATE = Path(".claude/skills/bug-squad/hooks/squad_gate.py")
AGENT_TOOLS = ("Agent", "Task")
# long-dev・auto-dev を起動する一言。ルーティンのプロンプトは「<owner/repo> の long-dev。」で始まる。
# 間隔や指示を括弧で足した「<owner/repo> の long-dev（毎日 1 回）。」の形も、文の頭にあるときだけ起動と見る
# （動いているルーティン 7 本のうち 5 本がこの形だった。「… の long-dev（毎日）を止めて」のような人の一言には当てない）
CYCLE = re.compile(r"の long-dev。|\A\s*\S{1,80} の long-dev（[^（）\n]{1,300}）。"
                   r"|(?:^|\s)/(?:auto-dev|long-dev)\b|(?:auto-dev|long-dev)\s*(?:[LE]=|PR=|を(?:回|使|起動|続|再開))")
CHILD = re.compile(r"セッションやルーティンを作らない|親のセッションから分けた 1 本")
NOT_HUMAN = re.compile(r"^\s*(?:Stop hook feedback|<task-notification>|<wake\b|<event\b|<system-reminder>|<local-command|<command-(?:name|message)>"
                       r"|\[Request interrupted|This session is being continued|\[SYSTEM NOTIFICATION)")
COMMAND = re.compile(r"<command-name>/?(auto-dev|long-dev)?\b")  # 人が打ったスラッシュコマンド（記録では、人の一言の形にならない）
ESCAPE = re.compile(r"(?m)^\s*[🔵❕]\s*エージェント[:：]\s*立てない[（(]([^）)\n]*)")
STOPPED = re.compile(r"(?m)^\s*❌\s*auto-dev\s*停止[:：]")
ANY_REASON = re.compile(r"(?:サイクル|周)の終わり|停止|止め")  # 周は CLAUDE.md の言い方。文書はサイクルに揃える（glossary.md）
BUG_REASON = re.compile(r"停止|止め")
LIMIT_REASON = re.compile(r"上限|予算")  # この理由だけのときは、親が自分で実装した跡が要る
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
GIT_WRITE = re.compile(r"\bgit\b[^\n;|&]*?\s(?:commit|push)\b")
CANNOT = re.compile(r"(?m)^\s*❌\s*できない")  # 止められて実装できなかったことを書いた行（❌ できない: 層の名前、試した経路）。落ちた検査を知らせる ❌ の行では通さない
BUG_ESCAPE = re.compile(r"(?m)^\s*[❕🔵❗!✅❌🟡]\s*(?:担当|バグ)[:：]\s*\S")  # bug-squad と bug-first の通る行
NOTE = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
NOTIFY = "ReadNotifications"  # 通知を読むツール。ルーティンの文は、この結果として届く
NOTE_HEAD = re.compile(r"(?m)^--- Notification \d+ of \d+ ·([^\n]*)---[ \t]*$")  # 文の形の結果の、1 件ごとの見出し
TRAILER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)  # ルーティンの文の終わりに足される行（起動した時刻とルーティンの ID）
FIRED = re.compile(r"This task fired at|Fired by routine")  # 一言として届いたルーティンの文に付く行
DONE_STATES = ("completed", "failed", "killed", "stopped", "error", "cancelled", "canceled", "timeout")


def blocks(content) -> list:
    return [x for x in content if isinstance(x, dict)] if isinstance(content, list) else []


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(x.get("text", "")) for x in blocks(content) if x.get("type") == "text")


def when(e: dict):
    try:
        return datetime.fromisoformat(str(e.get("timestamp", "")).replace("Z", "+00:00"))
    except ValueError:
        return None


def fired(e: dict, body: str) -> list:
    """通知を読むツールの結果の 1 行から、ルーティンの文（予約の起動）だけを取り出す。GitHub の通知やほかのセッションの連絡は入れない
    （PR の本文やコメントに、起動の形の語が引かれていることがある）。"""
    tr = e.get("toolUseResult")
    if isinstance(tr, dict) and isinstance(tr.get("notifications"), list):
        return [TRAILER.sub("", str(n.get("content") or "")) for n in tr["notifications"]
                if isinstance(n, dict) and re.search(r"trigger|schedul", str(n.get("origin") or ""), re.I)]
    parts = NOTE_HEAD.split(body)  # [前書き, 見出し 1, 本文 1, 見出し 2, 本文 2, …]
    return [TRAILER.sub("", b) for h, b in zip(parts[1::2], parts[2::2]) if "scheduled trigger" in h]


def directed(human: bool, text: str):
    """区切りの 1 件が、ユーザーの指示（True）か、サイクルの起動（False）か、どちらでもない（None）か。
    None は、通知・wake・差し戻しのように、前の区切りの作業の続きを起こすだけの物。前の区切りのままにする。
    上限のフック（limit_gate.py）が、ユーザーが指示した作業を止めないために使う。迷う形は、止めない側（True か None）に倒す。"""
    if human:
        return not CYCLE.search(text)
    head = text[:400]  # 起動する一言は頭にある。通知や外のイベントの本文に出た語では、サイクルと見ない（400 は私の推測）
    if "<task-notification>" in text[:600]:
        return None
    command = COMMAND.search(head)
    if command:  # /auto-dev と /long-dev、それを回す /loop はサイクルの起動。ほかのコマンドは、ユーザーの指示
        return not (command.group(1) or CYCLE.search(head))
    return False if CYCLE.search(head) else None  # 予約の起動に入った、ルーティンのプロンプト


def _clip(body: str) -> str:
    """結果の文の頭と終わり。長い出力を全部は持たない（失敗の理由は、たいてい終わりにある）。"""
    return body if len(body) <= 6000 else body[:3000] + "\n…\n" + body[-3000:]


def scan(path: str) -> dict:
    """記録を 1 回読み、裏のエージェントの立てた・終わった、最後の起点（人の一言か通知か）、起点のあとの返答の文を集める。
    calls と results は、起点のあとのツールの呼び出し（名前、コマンド、書いたファイル）とその結果。同じ見分けでターンを見る issue_gate.py が使う。
    directed は、いまの作業が、ユーザーの指示から続く物（True）か、サイクルの起動から続く物（False）か。どちらの区切りも無ければ None。
    routine は、いまの作業が、ルーティンの起動（予約の起動）から続く物か。long-dev でないルーティンも入る（予算のフックが、だれも頼んでいない
    ターンを見分けるのに使う）。"""
    st = {"launch": {}, "agent_id": {}, "done": set(), "stopped_ids": set(), "start": None, "said": [], "first_human": "", "calls": [], "results": {},
          "directed": None, "routine": False}
    notify = set()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"user"' not in line and '"assistant"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("isSidechain"):
                continue
            c = (e.get("message") or {}).get("content", [])
            if e.get("type") == "assistant":
                t = text_of(c)
                if t.strip():
                    st["said"].append(t)
                for x in blocks(c):
                    if x.get("type") != "tool_use":
                        continue
                    inp = x.get("input") if isinstance(x.get("input"), dict) else {}
                    name = str(x.get("name", ""))
                    # 書いた中身（Write の content）は持たない。1 ターンの呼び出しが多くても軽く済ませる
                    st["calls"].append({"id": x.get("id"), "name": name, "input": {
                        "command": str(inp.get("command") or ""), "file_path": str(inp.get("file_path") or inp.get("notebook_path") or "")}})
                    if name in AGENT_TOOLS and inp.get("run_in_background"):
                        st["launch"][x.get("id")] = {"at": when(e), "ok": None}
                    elif name == "TaskStop":
                        st["stopped_ids"].add(str(inp.get("task_id") or inp.get("shell_id") or ""))
                    elif name.endswith(NOTIFY):
                        notify.add(x.get("id"))
                continue
            if e.get("type") != "user":
                continue
            results = [x for x in blocks(c) if x.get("type") == "tool_result"]
            bodies = []
            for x in results:
                inner = x.get("content")
                body = inner if isinstance(inner, str) else text_of(inner)
                st["results"][x.get("tool_use_id")] = {"error": bool(x.get("is_error")), "text": _clip(body)}
                if x.get("tool_use_id") in notify:
                    bodies += fired(e, body)
                row = st["launch"].get(x.get("tool_use_id"))
                if row is None:
                    continue
                tr = e.get("toolUseResult") if isinstance(e.get("toolUseResult"), dict) else {}
                row["ok"] = not x.get("is_error") and (tr.get("status") == "async_launched" or "Async agent launched" in body)
                m = re.search(r"agentId:\s*([A-Za-z0-9_-]+)", body)
                if tr.get("agentId") or m:
                    st["agent_id"][x.get("tool_use_id")] = str(tr.get("agentId") or m.group(1))
            if bodies:
                # ルーティンの文が届いた。ここが区切り。サイクルの起動が 1 件でもあれば、それをいまの作業と見る。
                # long-dev でないルーティンは、その回の指示として扱う（前のサイクルの続きにも、前の人の一言の続きにもしない）
                cycle = next((b for b in bodies if CYCLE.search(b[:400])), None)
                st["start"] = {"human": False, "text": cycle or bodies[-1]}
                st["said"], st["calls"], st["results"] = [], [], {}
                st["directed"], st["routine"] = cycle is None, True
            if results:
                continue
            t = text_of(c)
            for body in NOTE.findall(t):
                tid = re.search(r"<tool-use-id>\s*([^<\s]+)", body)
                status = re.search(r"<status>\s*([^<\s]+)", body)
                if tid and status and status.group(1).lower() in DONE_STATES:
                    st["done"].add(tid.group(1))
            if e.get("isMeta") or e.get("isCompactSummary") or t.lstrip().startswith("Stop hook feedback"):
                continue  # 差し戻しと要約は、同じターンの続き
            origin = e.get("origin") if isinstance(e.get("origin"), dict) else {}
            human = origin.get("kind") == "human" if origin.get("kind") else not (NOT_HUMAN.match(t) or "<task-notification>" in t[:600])
            st["start"] = {"human": human, "text": t}
            st["said"] = []
            st["calls"], st["results"] = [], {}
            kind = directed(human, t)
            if kind is not None:
                st["directed"] = kind
            if human or FIRED.search(t):
                st["routine"] = not human
            if human and not st["first_human"]:
                st["first_human"] = t
    return st


def running(st: dict, now: datetime, max_hours: float) -> int:
    n = 0
    for tool_id, row in st["launch"].items():
        if row["ok"] is False or tool_id in st["done"] or st["agent_id"].get(tool_id) in st["stopped_ids"]:
            continue
        if row["at"] and (now - row["at"]).total_seconds() > max_hours * 3600:
            continue
        n += 1
    return n


def implemented(st: dict) -> bool:
    """このターンに、親が自分で実装した跡があるか。編集のツールの呼び出しか、Bash の git commit・git push。"""
    return any(c["name"] in EDIT_TOOLS or (c["name"] == "Bash" and GIT_WRITE.search(c["input"]["command"])) for c in st["calls"])


def squad_check(root: Path) -> str:
    """担当の無い致命的・重いがあれば、その 1 行（squad.py --check の出力の最初の行）。無いか、squad.py が無いか、動かなければ空。"""
    f = root / SQUAD
    if not f.is_file():
        return ""
    try:
        r = subprocess.run([sys.executable, str(f), "--check"], cwd=root, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if r.returncode != 1:
        return ""
    first = next((l.strip() for l in (r.stdout + "\n" + r.stderr).splitlines() if l.strip()), "")
    return first[:60] or "担当の無い致命的・重いがある"


def squad_gate_blocks(d: dict, root: Path) -> bool:
    """bug-squad の squad_gate.py が、同じ入力でこのターンを差し戻すか。動かなければ False（こちらが言う）。"""
    f = root / SQUAD_GATE
    if not f.is_file():
        return False
    try:
        r = subprocess.run([sys.executable, str(f)], input=json.dumps(d, ensure_ascii=False), cwd=root, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 2


def remark(root: Path) -> None:
    """サイクルの印を置き直し、.git/info/exclude に足す（足さないと、追跡していないファイルとして残り、コミットに入る）。"""
    try:
        (root / MARKER).parent.mkdir(parents=True, exist_ok=True)
        (root / MARKER).write_text("long-dev\n", encoding="utf-8")
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-path", "info/exclude"], capture_output=True, text=True, timeout=10)
        if r.returncode != 0 or not r.stdout.strip():
            return
        ex = Path(r.stdout.strip())
        ex = ex if ex.is_absolute() else root / ex
        have = ex.read_text(encoding="utf-8", errors="replace") if ex.is_file() else ""
        if str(MARKER) not in have.splitlines():
            ex.parent.mkdir(parents=True, exist_ok=True)
            with ex.open("a", encoding="utf-8") as fh:
                fh.write(("" if not have or have.endswith("\n") else "\n") + str(MARKER) + "\n")
    except (OSError, subprocess.SubprocessError):
        return


def main() -> int:
    if os.environ.get("AGENT_GATE_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(d, dict):
        return 0
    path = d.get("transcript_path")
    root = Path.cwd()
    if d.get("stop_hook_active") or not path or not os.path.isfile(path):
        return 0
    marked = (root / MARKER).is_file()
    try:
        st = scan(path)
    except OSError:
        return 0
    start = st["start"]
    if not start or CHILD.search(st["first_human"]) or CHILD.search(start["text"][:2000]):
        return 0
    if st["directed"]:
        return 0  # 人がほかの話をしたターンと、その続き（通知で起きたターン）。ユーザーの一言が先
    # 印（追跡していないファイル）は、コンテナが作り直されると消える。印が無くても、このターンを始めたのが long-dev・auto-dev を起動する一言
    # （ルーティンの文を含む）なら、サイクルの中として見る。印だけに頼ると、作り直されたあとのサイクルでは、止まらせないフックが外れたままになる
    if not marked and not CYCLE.search(start["text"][:2000]):
        return 0
    last = d.get("last_assistant_message")
    said = "\n".join(st["said"]) + "\n" + (last if isinstance(last, str) else "")
    if STOPPED.search(said):
        return 0
    if not marked:
        remark(root)  # 止めたサイクル（上の ❌ auto-dev 停止）には、置き直さない
    reasons = " ".join(ESCAPE.findall(said))
    try:
        max_hours = max(0.1, float(os.environ.get("AGENT_GATE_MAX_HOURS", "6")))
    except ValueError:
        max_hours = 6.0
    # 上限の理由は、親が自分で実装したターン（か、止められたと書いたターン）でだけ通す
    limit = bool(LIMIT_REASON.search(reasons))
    carried = limit and (implemented(st) or bool(CANNOT.search(said)))
    idle = running(st, datetime.now(timezone.utc), max_hours) == 0 and not (carried or ANY_REASON.search(reasons))
    bug = "" if carried or BUG_REASON.search(reasons) or BUG_ESCAPE.search(said) else squad_check(root)
    if not idle and not bug:
        return 0
    if squad_gate_blocks(d, root):
        return 0  # squad_gate.py の 1 行に任せる。担当を立てれば、こちらの「0 本」も通る
    if limit and not carried:
        print("上限や予算でエージェントを立てないサイクルは、親が自分で実装して終える（このターンに、編集も commit も push も無い）。"
              "止められたなら「❌ できない: 層の名前、試した経路」を 1 行書く（auto-dev）", file=sys.stderr)
        return 2
    fix = ("agents.py plan の顔ぶれを Agent（run_in_background、isolation: worktree）で立てる。"
           "サイクルの終わり・停止なら「🔵 エージェント: 立てない（理由）」を 1 行足す。上限なら、親が自分で実装して同じ行を足す（auto-dev）")
    if idle and bug:
        msg = f"long-dev・auto-dev のサイクルなのに、動いているエージェントが 0 本で、担当の無いバグもある（{bug}）。squad.py --prompts の各件と、{fix}"
    elif idle:
        msg = f"long-dev・auto-dev のサイクルなのに、動いているエージェントが 0 本。{fix}"
    else:
        msg = (f"担当の無い致命的・重いバグがある（{bug}）。squad.py --prompts の各件に Agent を 1 本ずつ立て、--assign で担当を書く。"
               "停止なら「🔵 エージェント: 立てない（理由）」を 1 行足す。上限なら、親が引き取って直して同じ行を足す（auto-dev）")
    print(msg, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
