#!/usr/bin/env python3
"""Stop フック: 古い決まりの残るルーティンの文が届いたターンを、文を直さないまま終えるときに、1 回差し戻します。

stale_routine.py は、届いた文に今の決まりを知らせるだけで、止めません。知らせるだけでは、配った先のルーティンの文は直されませんでした。
そのセッションは、起きるたびに古い文のとおりに動きます（PR を作らず「PR 待ち」と書くので、直しの入った作業のブランチが main に入りません）。
文を書き換えられるのは、そのルーティンが書き込む会話だけなので、文が届いたターンの終わりに、その会話に直させます。

差し戻すのは、次が全部そろったときです。
  a. このターンに、古い決まりの残るルーティンの文が届いている。届き方は stale_routine.py と同じ 2 つ
     （ターンを始めた一言と、通知を読むツール ReadNotifications の結果）で、文の見方も同じ表（stale_routine.RULES）を使います
  b. このターンに、文を直した update_trigger（prompt を渡して、成功した呼び出し）が無い。
     届いた文にルーティンの ID があれば、同じ ID への呼び出しだけを数えます。渡した prompt に古い決まりが残っていれば、直したと数えません
  c. 返答に「❌ できない」で始まる行が無い（ツールの権限に止められた、などで直せないときの出口です）
差し戻しは 1 回だけです（stop_hook_active なら通します）。文は 1 行で、残っている項目と、直すコマンドを書きます。

一言として届いた文は、予約の起動で付く行（This task fired at …）があるときだけ数えます。人がルーティンの文を貼って話しているターンは止めません。
ターンの始まりは、ツールの結果でも差し戻しでもない、最後の一言（人の一言と、通知が溜まった知らせ）です。
人が途中で別の一言を言ったら、そこからが新しいターンで、前に届いた文では止めません（ユーザーの今の一言が一番上です）。
long-dev・auto-dev ではないルーティン（そのルーティンの決まりがあります）と、親が子に渡した依頼文は見ません（stale_routine.py と同じです）。

会話の記録は終わりから読みます（数十 MB の記録を毎回頭から読まないためです）。記録の形は、Claude Code 2.1.345 の記録で確かめました（2026-12-12）。
  - 通知が溜まった知らせは、type が user で、origin.kind が task-notification。そのあと ReadNotifications の結果（toolUseResult が
    {"notifications": [...]} の行）に、ルーティンの文が入ります
  - 差し戻しの文（Stop hook feedback）は、type が user で isMeta が真です
  - 失敗した update_trigger の結果は is_error が真です（この会話のルーティンではない、など）
公式の文書（https://code.claude.com/docs/en/hooks 、2026-12-12 に読みました）: Stop の入力には stop_hook_active と last_assistant_message があります。
会話の記録は遅れて書かれることがあるので、返答の文は last_assistant_message で見ます。終了コード 2 と標準エラーの文で差し戻します。

環境変数:
  STALE_ROUTINE_OFF=1   止めます（stale_routine.py と同じ）
  LONG_DEV_STATE=dir    状態の置き場（stale_routine.py と同じ）
"""

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stale_routine as sr  # noqa: E402  古い決まりの表と、届いた文の読み方を共に使います

STEP = 1 << 20  # 終わりから読む 1 回ぶん（1 MB。私の推測）。ターンの始まりが見つからなければ、4 倍ずつ広げます
ESCAPE = re.compile(r"(?m)^\s*❌\s*できない")
UNCHANGED = re.compile(r"needs_device_approval|Nothing was changed", re.I)  # 成功の形で返りますが、文は変わっていない結果です


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(x.get("text", "")) for x in content or [] if isinstance(x, dict) and x.get("type") == "text")


def starts_turn(e: dict) -> bool:
    """ターンを始めた一言かを返します。ツールの結果、差し戻し、途中で足される知らせ（isMeta）は違います。"""
    if e.get("type") != "user" or e.get("isMeta") or e.get("isSidechain"):
        return False
    c = (e.get("message") or {}).get("content")
    if not isinstance(c, str) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c or []):
        return False
    return not text_of(c).lstrip().startswith("Stop hook feedback")


def turn_rows(path: str) -> list:
    """会話の記録の、このターンの行（ターンを始めた一言から後ろ）を返します。終わりから読み、始まりが見つかるまで広げます。"""
    size = os.path.getsize(path)
    span = STEP
    while True:
        start = max(0, size - span)
        with open(path, "rb") as f:
            f.seek(start)
            lines = f.read().split(b"\n")
        rows = []
        for raw in lines[1:] if start else lines:  # 途中から読んだ最初の行は、欠けているので捨てます
            if b'"user"' not in raw and b'"assistant"' not in raw:
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if isinstance(e, dict) and not e.get("isSidechain"):
                rows.append(e)
        first = max((i for i, e in enumerate(rows) if starts_turn(e)), default=None)
        if first is not None:
            return rows[first:]
        if start == 0:
            return rows
        span *= 4


def scan(rows: list) -> dict:
    """このターンの行から、届いたルーティンの文の候補、update_trigger の呼び出し、最後の返答の文を集めます。"""
    texts, calls, results, last = [], {}, {}, ""
    if rows and starts_turn(rows[0]):
        prompt = text_of((rows[0].get("message") or {}).get("content"))
        # 一言として届いた文は、予約の起動で付く行があるときだけ数えます。人がルーティンの文を貼って話しているターンは止めません
        texts += [(t, fired) for t, fired in sr.candidates({"prompt": prompt})[1] if fired]
    for e in rows:
        c = (e.get("message") or {}).get("content")
        blocks = [x for x in c if isinstance(x, dict)] if isinstance(c, list) else []
        if e.get("type") == "assistant":
            said = text_of(c)
            last = said if said.strip() else last
            for x in blocks:
                if x.get("type") == "tool_use":
                    calls[x.get("id")] = (str(x.get("name") or ""), x.get("input") if isinstance(x.get("input"), dict) else {})
        elif e.get("type") == "user":
            for x in blocks:
                if x.get("type") != "tool_result":
                    continue
                inner = x.get("content")
                body = inner if isinstance(inner, str) else text_of(inner)
                results[x.get("tool_use_id")] = (bool(x.get("is_error")), body)
                name = calls.get(x.get("tool_use_id"), ("", {}))[0]
                if name.endswith(sr.NOTIFY) and not x.get("is_error"):
                    whole = e.get("toolUseResult")  # 記録の行にある、ツールが返した結果そのものです。無ければ、結果の文を見出しで切ります
                    texts += [(t, True) for t in sr.fired_bodies(whole if isinstance(whole, dict) else body)]
    updates = []
    for tid, (name, inp) in calls.items():
        prompt = inp.get("prompt")
        if not (name.endswith("update_trigger") and isinstance(prompt, str) and prompt.strip()):
            continue
        failed, body = results.get(tid, (True, ""))  # 結果がまだ無い呼び出しは、成功と数えません
        if not failed and not UNCHANGED.search(body[:2000]):
            updates.append({"trigger_id": str(inp.get("trigger_id") or ""), "prompt": prompt})
    return {"texts": texts, "updates": updates, "last": last}


def unfixed(routines: list, updates: list) -> tuple:
    """(届いた古い文のうち、このターンに直されていない物, 直そうとした文に古い決まりが残っていたか) を返します。"""
    left, tried = [], False
    for r in routines:
        mine = [u for u in updates if not r["trigger_id"] or not u["trigger_id"] or u["trigger_id"] == r["trigger_id"]]
        if not any(not sr.stale_items(u["prompt"][:sr.MAX_LEN], True) for u in mine):
            left.append(r)
            tried = tried or bool(mine)
    return left, tried


def main() -> int:
    if os.environ.get("STALE_ROUTINE_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(d, dict) or d.get("stop_hook_active"):
        return 0
    path = d.get("transcript_path")
    if not path or not os.path.isfile(str(path)):
        return 0
    try:
        st = scan(turn_rows(str(path)))
    except OSError:
        return 0
    if not st["texts"]:
        return 0
    got = sr.found(st["texts"])
    left, tried = unfixed(got["routines"], st["updates"])
    said = str(d.get("last_assistant_message") or "") or st["last"]
    escaped = bool(ESCAPE.search(said))
    sr.trace(d, "Stop", bodies=len(st["texts"]), items=got["items"], updates=len(st["updates"]), left=len(left), escaped=escaped)
    if got["routines"] and not left:
        sr.forget(d)
    if not left or escaped:
        return 0
    sr.remember(d, left)
    items = [i for r in left for i in r["items"]]
    names = "、".join(n for n in sr.NOW if n in items)
    again = "update_trigger に渡した文にも残っている。" if tried else ""
    print(f"このターンに届いたルーティンの文に、古い決まり（{names}）が残っている。{again}{sr.FIX_CMD} が出す全文を、"
          "update_trigger の prompt に渡して直す（ユーザーの行は変わらない）。直せないときは「❌ できない: 理由」を 1 行書く（long-dev）", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
