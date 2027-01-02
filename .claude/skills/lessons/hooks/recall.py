#!/usr/bin/env python3
"""フック: 残した記録（教訓と、フックの差し戻しの記録）を、同じ場面に来たときに先に出す。同じ間違いを 2 度しないため。

教訓（LESSONS.md）は、セッションの始めに新しい数件しか出ない。残りは、同じ場面に来ても出ない。
差し戻しの記録（rejects.jsonl）は、週に 1 回数えるだけで、次の返答の前には出ない。
記録を残しても、同じ場面で読まなければ、同じ間違いを繰り返す（同じフックに、同じ日に何回も差し戻された）。

イベントごとの動き:
  UserPromptSubmit  (1) この WINDOW に 2 回以上差し戻したフックを、回数と、差し戻した理由（記録の why。フックの文の始まり）で出す。
                        理由の無い古い行だけなら、そのフックが守らせる事（スクリプトの先頭の 1 行）で出す。
                        3 本まで。新しい差し戻しがあったときと、前に出してから REPEAT たったときだけ出す（毎回は出さない）
                    (2) ユーザーの一言に、1 つの教訓の「場面」の語が 2 つ以上あれば、その教訓の「次から」を 1 件出す
  PreToolUse        これからの呼び出し（コマンド、書くファイル、立てるエージェント）の場面に当たる教訓の「次から」を 1 件出す
  PostToolUse       (1) 新しい差し戻しがあったあとの最初の呼び出しで、UserPromptSubmit の (1) と同じ行を出す（一言の無い再開でも出すため）
                    (2) 文書（.md）を書いた呼び出しのあとに、読み直しを 1 行で知らせる（読み直しのフック reread_check.py に、
                        この WINDOW に差し戻されているときだけ。1 つのファイルにつき 1 回）
  SessionStart      出した控えを空にする（始まりと圧縮のあとは、前に出した行が文脈に無い）。何も出さない
1 つの教訓は、1 つの文脈（始まりか圧縮から、次の圧縮まで）で 1 回だけ出す。1 つの文脈で MAX_LESSONS 件まで。
当たる教訓が複数あれば、当たった語の多い物、同じなら新しい物から出す。エージェントの中では、エージェントごとに数える。
呼び出しの場面の 1 つの語が連れてくる教訓は、1 つの文脈で PER_WORD 件まで
（よく当たる語（テスト、フック）の教訓で数を使い切ると、あとから来る場面（push、マージ）の教訓が出なくなる）。
止めない（いつも終了コード 0）。出す文は 1 件 MAX_CHARS 文字まで。フックの中でネットワークを使わない。
記録にあっても、リポジトリに無いフック（消したフック、試験が書いた行）は出さない。
場面の表（SCENES）は、呼び出しの形と、教訓の「場面」の語の対応。教訓の側の語を増やせば、当たる教訓が増える。

環境変数: LESSON_RECALL_OFF=1 で止める。LESSON_RECALL_STATE=dir は、出した控えの置き場（既定は ~/.claude/state/lessons）。
          CLAUDE_GATES_STATE は、差し戻しの記録の置き場（.claude/hooks/run.sh と同じ）。
"""

import ast
import collections
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

LESSONS = Path(".claude/skills/lessons/LESSONS.md")
MAX_CHARS = 300        # 1 件の長さ
MAX_LESSONS = 16       # 1 つの文脈で出す教訓の数（私の推測）
PER_WORD = 1           # 呼び出しの場面の 1 つの語が、1 つの文脈で連れてくる教訓の数（私の推測）
WINDOW = 6 * 3600      # 差し戻しを数える時間（私の推測）
REPEAT = 30 * 60       # 新しい差し戻しが無いときに、同じ知らせをもう一度出すまでの時間（私の推測）
KEEP = 7 * 86400       # 出した控えを残す時間。これより古い控えは、セッションの始めに捨てる（私の推測）
# 呼び出しの形 → 教訓の「場面」の語。当たった物の語を全部使う
SCENES = (
    (re.compile(r"\bgit\b[^\n;|&]*\bpush\b"), ("push", "配布")),
    (re.compile(r"\bgit\b[^\n;|&]*\bcommit\b"), ("コミット",)),
    (re.compile(r"pulls/\d+/merge|merge_pull_request|\bgit\b[^\n;|&]*\bmerge\b"), ("マージ",)),
    (re.compile(r"repos/[^\s]+/pulls(?:\s|$)|create_pull_request"), ("PR",)),
    (re.compile(r"\bgit\b[^\n;|&]*\b(?:checkout|switch|branch|rebase|worktree)\b"), ("ブランチ", "worktree")),
    (re.compile(r"sync\.py|targets\.py|SYNC"), ("配布",)),
    (re.compile(r"\bsed\s+-i|xargs\s+sed|\bgit\s+mv\b"), ("置換", "名前の変更")),
    (re.compile(r"test_\w+\.py|pytest|run-tests|unittest"), ("テスト", "試験")),
    (re.compile(r"precheck\.py|validate\.sh"), ("検査", "precheck")),
    (re.compile(r"\bpip[0-9.]*\b[^\n;|&]{0,40}\binstall\b"), ("依存", "pip")),
    (re.compile(r"check-runs|actions/runs|workflows/"), ("CI", "Actions")),
    (re.compile(r"/releases\b|\bgit\s+tag\b"), ("Release",)),
    (re.compile(r"create_trigger|update_trigger|send_later"), ("ルーティン", "Routine", "予約")),
    (re.compile(r"create_session"), ("セッション", "エージェント")),
    (re.compile(r"bugs\.py|issues\.py|/issues\b"), ("Issue", "バグ", "帳簿")),
    (re.compile(r"\brm\s+-|git\s+(?:branch\s+-D|reset\s+--hard|clean\b)"), ("削除", "片付け")),
    (re.compile(r"/hooks/[\w-]+\.(?:py|sh)|settings\.json"), ("フック", "ゲート")),
)
TOOLS = {"Agent": ("エージェント", "サブ"), "Task": ("エージェント", "サブ")}
PATHS = (
    (re.compile(r"LESSONS\.md$"), ("lessons", "教訓")),
    (re.compile(r"CLAUDE\.md$"), ("決まり",)),
    (re.compile(r"SKILL\.md$"), ("スキル",)),
    (re.compile(r"docs/reports/"), ("報告",)),
    (re.compile(r"\.md$"), ("文書", "README", "docs")),
    (re.compile(r"(?:^|/)test_\w+\.py$"), ("テスト", "試験")),
    (re.compile(r"/hooks/|settings\.json$"), ("フック", "ゲート")),
)
MD_WRITE = re.compile(r">>?\s*\S*\.md\b|\bsed\s+-i[^\n;|&]*\.md\b|\btee\s+\S*\.md\b")


def state_root() -> Path:
    return Path(os.environ.get("LESSON_RECALL_STATE") or Path.home() / ".claude" / "state" / "lessons")


def gates_root() -> Path:
    return Path(os.environ.get("CLAUDE_GATES_STATE") or Path.home() / ".claude" / "state" / "gates")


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
        pass


def session_file(ev: dict) -> Path:
    """出した控えの置き場。エージェントの中の呼び出しは、エージェントごとに分ける（親に出した教訓は、エージェントの文脈には無い）。"""
    key = "-".join(str(ev.get(k) or "") for k in ("session_id", "agent_id")).strip("-")
    return state_root() / f"recall-{re.sub(r'[^A-Za-z0-9_-]', '', key)[:80] or 'none'}.json"


def emit(event: str, parts: list) -> int:
    parts = [p if len(p) <= MAX_CHARS else p[:MAX_CHARS - 1] + "…" for p in parts if p]
    if parts:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(parts)}}, ensure_ascii=False))
    return 0


# ---- 教訓 ----------------------------------------------------------------
def lessons(path: Path = LESSONS) -> list:
    """[{title, scenes, next, date}]。新しい順（見出しの日付。同じ日付はファイルの並び）。"""
    out, cur = [], None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        if line.startswith("## "):
            cur = {"title": line[3:].strip(), "scenes": [], "next": "", "date": (re.match(r"## (\d{4}-\d{2}(?:-\d{2})?)", line) or [None, ""])[1]}
            out.append(cur)
        elif cur is not None and line.startswith("場面:"):
            cur["scenes"] = [w.strip() for w in re.split(r"[、,]", line[3:]) if w.strip()]
        elif cur is not None and line.startswith("次から:") and not cur["next"]:
            cur["next"] = line[4:].strip()
    out = [x for x in out if x["scenes"] and x["next"]]
    return sorted(out, key=lambda x: x["date"], reverse=True)


def touches(word: str, text: str) -> bool:
    """word が text の中に、語として出ているか。英数字の語は、前後が英数字でない所だけ（pr が precheck に当たらないように）。"""
    return bool(word) and re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text) is not None


def scene_words(tool: str, inp: dict) -> set:
    words = set(TOOLS.get(tool, ()))
    text = tool + " " + (" ".join(str(inp.get(k) or "") for k in ("command", "description")) if tool == "Bash" else "")
    for pat, w in SCENES:
        if pat.search(text):
            words |= set(w)
    path = str(inp.get("file_path") or "")
    for pat, w in PATHS:
        if path and pat.search(path):
            words |= set(w)
    return words


def pick(st: dict, hits, least: int = 1, capped: bool = False):
    """まだ出していない教訓のうち、当たった語の多い物（同じなら新しい物）を 1 件選んで、出した控えに足す。出す文か、空。
    hits(教訓) は、当たった語の集まり。capped なら、PER_WORD 件を連れてきた語は、当たりに数えない。"""
    shown = st.get("shown") if isinstance(st.get("shown"), list) else []
    by = st.get("by") if isinstance(st.get("by"), dict) else {}
    if len(shown) >= MAX_LESSONS:
        return ""
    best = None
    for x in lessons():
        key = hashlib.sha256(x["title"].encode("utf-8")).hexdigest()[:12]  # 出した控えの名前。守る物ではない
        if key in shown:
            continue
        hit = sorted(w for w in hits(x) if not capped or int(by.get(w) or 0) < PER_WORD)
        if len(hit) >= least and (best is None or len(hit) > len(best[2])):
            best = (key, x, hit)
    if best is None:
        return ""
    st["shown"] = shown + [best[0]]
    if capped:
        st["by"] = dict(by, **{w: int(by.get(w) or 0) + 1 for w in best[2]})
    return f"教訓（場面: {'、'.join(best[2][:3])}。前に同じ場面で間違えた）: {best[1]['next']}"


def lesson_for_call(ev: dict, st: dict) -> str:
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    words = {w.lower() for w in scene_words(str(ev.get("tool_name") or ""), inp)}
    return pick(st, lambda x: {w for w in words if any(touches(w, s.lower()) for s in x["scenes"])}, capped=True) if words else ""


def lesson_for_prompt(ev: dict, st: dict) -> str:
    prompt = str(ev.get("prompt") or "").lower()
    # 1 語だけの当たりは、広い語（スキル、PR）で外れやすい。一言からは、2 語以上当たった教訓だけを出す
    return pick(st, lambda x: {s.lower() for s in x["scenes"] if touches(s.lower(), prompt)}, least=2) if prompt.strip() else ""


# ---- 差し戻しの記録 --------------------------------------------------------
def rejects() -> dict:
    """{フックのファイル名: [(差し戻した時刻, 理由)]}。この WINDOW の分だけ。理由（why）の無い行は、空の文字。"""
    out = {}
    now = time.time()
    try:
        lines = (gates_root() / "rejects.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines[-2000:]:
        try:
            d = json.loads(line)
            t = float(d.get("t") or 0)
        except (ValueError, TypeError, AttributeError):
            continue
        if now - t <= WINDOW and isinstance(d.get("hook"), str):
            out.setdefault(d["hook"], []).append((t, d["why"].strip() if isinstance(d.get("why"), str) else ""))
    return out


def reasons(rows: list) -> str:
    """差し戻した理由を、多い順に 2 つ。「経過の行がある 2 回、予定の行がある 1 回」。理由の無い行だけなら空。"""
    c = collections.Counter(why[:24] for _, why in rows if why)
    return "、".join(f"{why} {k} 回" for why, k in c.most_common(2))


def hook_file(hook: str):
    """記録の名前のフックの、リポジトリの中のファイル。無ければ None（消したフックと、試験が書いた行）。"""
    name = Path(hook).name
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        return None
    for pat in (f"skills/*/hooks/{name}", f"skills/*/scripts/{name}", f"hooks/{name}"):
        got = sorted(p for p in Path(".claude").glob(pat) if p.is_file())
        if got:
            return got[0]
    return None


def purpose(f: Path) -> str:
    """そのフックが守らせる事（スクリプトの先頭の文書の 1 行目）。読めなければ空。"""
    try:
        text = f.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if f.suffix == ".py":
        try:
            doc = (ast.get_docstring(ast.parse(text)) or "").strip()
        except (SyntaxError, ValueError):
            doc = ""
        first = doc.splitlines()[0] if doc else ""
    else:
        first = next((ln.lstrip("# ").strip() for ln in text.splitlines()[:6] if ln.startswith("#") and not ln.startswith("#!")), "")
    return re.sub(r"^[\w・/ ]*フック[^:：]*[:：]\s*", "", first)[:40]


def reject_line(st: dict, periodic: bool) -> str:
    """繰り返している差し戻しの 1 行。新しい差し戻しがあったときと、（periodic なら）前に出してから REPEAT たったときだけ。"""
    rows = [(h, got, hook_file(h)) for h, got in rejects().items() if len(got) >= 2]
    rows = sorted((r for r in rows if r[2] is not None), key=lambda r: (-len(r[1]), r[0]))[:3]
    if not rows:
        return ""
    now = time.time()
    newest = max(t for _, got, _ in rows for t, _ in got)
    rej = st.get("rej") if isinstance(st.get("rej"), dict) else {}
    fresh = newest > float(rej.get("seen") or 0)
    if not fresh and not (periodic and now - float(rej.get("at") or 0) >= REPEAT):
        return ""
    st["rej"] = {"seen": newest, "at": now}
    parts = []
    for h, got, f in rows:
        said = reasons(got) or purpose(f)
        parts.append(f"{Path(h).name} {len(got)} 回" + (f"（{said}）" if said else ""))
    return f"同じ差し戻しを繰り返している（この {WINDOW // 3600} 時間）: " + "、".join(parts) + "。返答を終える前に、1 つずつ確かめる"


def reread_line(ev: dict, st: dict) -> str:
    tool = str(ev.get("tool_name") or "")
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    path = str(inp.get("file_path") or "")
    if tool in ("Write", "Edit", "MultiEdit"):
        wrote = path if path.endswith(".md") else ""
    else:
        m = MD_WRITE.search(str(inp.get("command") or "")) if tool == "Bash" else None
        wrote = m.group(0) if m else ""
    told = st.get("md") if isinstance(st.get("md"), list) else []
    if not wrote or wrote in told:
        return ""
    n = len(rejects().get("reread_check.py") or [])
    if not n:
        return ""
    st["md"] = (told + [wrote])[-50:]
    return f"文書（.md）を書いた。止まる前に、その文を読む（読み直しのフックに、この {WINDOW // 3600} 時間で {n} 回差し戻されている）"


def forget(ev: dict) -> int:
    """始まりと圧縮のあとは、前に出した行が文脈に無いので、出した控えを空にする。再開（resume）は、文脈が残るので、そのまま。"""
    if ev.get("source") != "resume":
        save(session_file(ev), {})
    try:
        for f in state_root().glob("recall-*.json"):
            if time.time() - f.stat().st_mtime > KEEP:
                f.unlink()
    except OSError:
        pass
    return 0


def main() -> int:
    if os.environ.get("LESSON_RECALL_OFF") == "1":
        return 0
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(ev, dict):
        return 0
    name = ev.get("hook_event_name")
    if name == "SessionStart":
        return forget(ev)
    if name not in ("UserPromptSubmit", "PreToolUse", "PostToolUse"):
        return 0
    sf = session_file(ev)
    st = load(sf)
    before = json.dumps(st, sort_keys=True)
    if name == "UserPromptSubmit":
        parts = [reject_line(st, periodic=True), lesson_for_prompt(ev, st)]
    elif name == "PreToolUse":
        parts = [lesson_for_call(ev, st)]
    else:
        parts = [reject_line(st, periodic=False), reread_line(ev, st)]
    if json.dumps(st, sort_keys=True) != before:
        save(sf, st)
    return emit(name, parts)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as x:  # フックの不具合で、作業を止めない
        print(f"recall.py: {type(x).__name__}: {str(x)[:120]}", file=sys.stderr)
        sys.exit(0)
