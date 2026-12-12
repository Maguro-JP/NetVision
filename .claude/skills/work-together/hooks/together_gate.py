#!/usr/bin/env python3
"""フック: 複数の AI や人が、同じリポジトリで同時に作業しても、互いの作業を壊さないようにする。

同じ作業の木で、ほかの AI（エージェント）や人が同時に作業していると、次の操作が、相手の作業を黙って壊す。
  巻き込む  git add -A / git add . / git commit -a が、相手の書きかけの変更を、自分のコミットに入れる
  捨てる    git reset --hard / git checkout -- . / git restore / git clean -f / git stash が、相手の書きかけの変更を消す
  上書き    git push --force が、リモートにある相手のコミットを消す
  消す      git branch -D / git checkout -B / git worktree remove --force が、相手のブランチと作業の木を消す
止めるのは、相手の物が実際にあるときだけ。自分の変更だけなら、どの操作も通す（見分け方は scripts/wtlib.py の先頭）。

イベントごとの動き:
  PreToolUse（Bash）          時間の窓を開け、上の操作を見る。相手の物があれば、終了コード 2 と 1 行（何が・どうすればよいか）
  PreToolUse（Write など）    ほかの AI が作業を宣言しているファイル（together.py claim）と、同じ作業の木のほかのアクターが
                              この少し前に書いたファイルを、1 回だけ知らせる（止めない）
  PostToolUse / PostToolUseFailure  書いたファイルと、時間の窓と、作ったブランチと作業の木を控える
  UserPromptSubmit / SessionStart   ほかの AI の、生きている宣言を 1 行で出す（前に出した物と同じなら出さない）
ユーザーが、その操作をはっきり指示しているとき（直前の人の発言に、その操作の語がある）は、止めずに通す。
フックの不具合では、作業を止めない（終了コード 0）。フックの中でネットワークを使わない。

環境変数: WORK_TOGETHER_OFF=1 で止める。WORK_TOGETHER_STATE=dir は控えの置き場（既定は ~/.claude/state/work-together）。
"""

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import wtlib  # noqa: E402

WRITERS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
MAX_CHARS = 300
# その操作を、ユーザーがはっきり指示したと見る語（操作の種類ごと）
USER_OK = {
    "巻き込む": re.compile(r"(?:全部|すべて|丸ごと|まるごと)[^。\n]{0,12}(?:コミット|add|ステージ)|add\s+(?:-A|--all|\.)|commit\s+-a", re.I),
    "上書き": re.compile(r"force|フォース|強制|上書き", re.I),
    "捨てる": re.compile(r"捨て|破棄|リセット|reset|stash|clean|元に戻", re.I),
    "消す": re.compile(r"消して|消せ|削除|delete|remove|作り直", re.I),
}


def emit(event: str, parts: list) -> int:
    parts = [p if len(p) <= MAX_CHARS else p[:MAX_CHARS - 1] + "…" for p in parts if p]
    if parts:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(parts)}}, ensure_ascii=False))
    return 0


def path_of(ev: dict) -> str:
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    p = str(inp.get("file_path") or inp.get("notebook_path") or "")
    if p and not os.path.isabs(p):
        p = os.path.join(str(ev.get("cwd") or os.getcwd()), p)
    return p


def before_bash(ev: dict, cwd: str) -> int:
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    command = str(inp.get("command") or "")
    me = wtlib.Actor(wtlib.top_of(cwd), wtlib.actor_of(ev))
    me.open_window()
    me.save()
    if "git" not in command:
        return 0
    said = None
    for sub, args, where in wtlib.git_calls(command, cwd):
        t = wtlib.top_of(where)
        if not t:
            continue
        actor = wtlib.Actor(t, wtlib.actor_of(ev))
        kind, why = wtlib.judge(sub, args, where, actor)
        if not kind:
            continue
        ok = USER_OK.get(kind)
        if ok is not None:
            if said is None:
                said = wtlib.last_human(str(ev.get("transcript_path") or ""))
            if ok.search(said):
                continue  # ユーザーが、その操作をはっきり指示している
        me.drop_window()  # 止めたコマンドは動かないので、その時間を、自分が作業していた時間に数えない
        me.save()
        print(f"{why}（work-together）", file=sys.stderr)
        return 2
    return 0


def claim_note(ev: dict, top: str, me, path: str) -> str:
    """そのファイルを、ほかの AI が宣言しているか、同じ作業の木のほかのアクターがこの少し前に書いたかを、1 回だけ知らせる。"""
    told = me.st.get("told") if isinstance(me.st.get("told"), list) else []
    real = os.path.realpath(path)
    rel = os.path.relpath(real, top)
    if rel.startswith("..") or real in told:
        return ""
    said = ""
    st = wtlib.store()
    if st is not None:
        try:
            mine = st.whoami(top, str(ev.get("session_id") or "")).get("name")
        except Exception:  # noqa: BLE001 名乗りが決まらなくても、知らせは出す
            mine = ""
        for c in wtlib.claims(top, st):
            if c["live"] and c.get("from") != mine and c["paths"] and wtlib.covers(c["paths"], rel):
                until = time.strftime("%H:%M", time.localtime(c["until"]))
                said = (f"このファイルは、ほかの AI（{c.get('from')}）が作業を宣言している（{str(c.get('what'))[:60]}。{until} まで）。"
                        "同じ所を同時に変えない。連絡する（handoff-talk の talk.py）か、別の作業を先にする")
                break
    if not said:
        try:
            recent = time.time() - os.lstat(path).st_mtime <= wtlib.ACTIVE
        except OSError:
            recent = False
        if recent and real not in me.mine() and not me.in_window(os.lstat(path).st_mtime):
            for other in me.others():
                if real in wtlib.Actor(top, other).mine():
                    said = "このファイルは、同じ作業の木のほかの AI（エージェント）が、この少し前に書いている。上書きする前に、今の中身を読む"
                    break
    if said:
        me.st["told"] = (told + [real])[-200:]
    return said


def others_line(top: str, me, session: str) -> str:
    """ほかの AI の、生きている宣言と、同じ作業の木で動いているほかのアクターの数。前に出した物と同じなら空。"""
    parts = []
    st = wtlib.store()
    if st is not None:
        try:
            mine = st.whoami(top, session).get("name")
        except Exception:  # noqa: BLE001
            mine = ""
        live = [c for c in wtlib.claims(top, st) if c["live"] and c.get("from") != mine]
        for c in live[:3]:
            until = time.strftime("%H:%M", time.localtime(c["until"]))
            where = "、".join(c["paths"][:2]) or "場所の指定なし"
            parts.append(f"{c.get('from')}「{str(c.get('what'))[:40]}」（{where}。{until} まで）")
    n = len(me.others())
    text = ""
    if parts:
        text = "ほかの AI の作業の宣言: " + "、".join(parts) + "。同じ所を同時に変えない"
    if n:
        text += ("。" if text else "") + f"同じ作業の木で、ほかのアクターが {n} 個動いている。git add -A・reset --hard・stash を使わず、自分のファイルを名指しする"
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12] if text else ""
    if key == me.st.get("shown"):
        return ""
    me.st["shown"] = key
    return text


def main() -> int:
    if os.environ.get("WORK_TOGETHER_OFF") == "1":
        return 0
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(ev, dict):
        return 0
    name, tool = ev.get("hook_event_name"), str(ev.get("tool_name") or "")
    cwd = str(ev.get("cwd") or os.getcwd())
    if name == "PreToolUse" and tool == "Bash":
        return before_bash(ev, cwd)
    top = wtlib.top_of(os.path.dirname(path_of(ev)) if tool in WRITERS and path_of(ev) else cwd)
    me = wtlib.Actor(top, wtlib.actor_of(ev))
    if name == "PreToolUse" and tool in WRITERS:
        said = claim_note(ev, top, me, path_of(ev)) if top else ""
        me.save()
        return emit("PreToolUse", [said])
    if name in ("PostToolUse", "PostToolUseFailure"):
        if tool in WRITERS and path_of(ev):
            me.add_mine([path_of(ev)])
        elif tool == "Bash":
            inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
            me.close_window(bool(inp.get("run_in_background")))
            wtlib.note_created(str(inp.get("command") or ""), cwd, me)
            if name == "PostToolUse":
                me.add_mine(wtlib.declared_mine(str(inp.get("command") or ""), cwd))  # together.py mine <パス>
        me.save()
        return 0
    if name in ("UserPromptSubmit", "SessionStart") and top:
        said = others_line(top, me, str(ev.get("session_id") or ""))
        me.save()
        return emit(name, [said])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as x:  # フックの不具合で、作業を止めない
        print(f"together_gate.py: {type(x).__name__}: {str(x)[:120]}", file=sys.stderr)
        sys.exit(0)
