#!/usr/bin/env python3
"""UserPromptSubmit と PostToolUse（ReadNotifications）のフック: 古い決まりのまま残っているルーティンの文に、今の決まりを 1 回の差し込みで知らせる。

ルーティンの文は、作ったときの決まりのまま保存される。CLAUDE.md とスキルを直しても文は変わらず、配った先のセッションは、
起きるたびに古い文のとおりに動く（毎回マージの前に確認を出す、白いマークを使う、エージェントを立てない）。
文を直すのは、そのルーティンが書き込む会話にする（配る側の会話から、配った先のルーティンの文は書き換えない）。
そのために、届いた文に古い決まりの形があれば、当たった項目の今の決まりと、文を直すコマンドを、文が届いた会話に知らせます。
このフックは止めません。知らせるだけでは文が直されなかったので、直さずに終えるターンは、Stop のフック stale_routine_gate.py が 1 回差し戻します。
文を直す中身は scripts/routine_fix.py です（古い決まりの文だけを替え、ユーザーがそのリポジトリ用に書いた行は変えません）。

文の届き方は 2 つある。会話の記録の実物（2026-11-14 から 2026-12-04 の 5 件）では、すべて後の形だった。
  UserPromptSubmit  一言として届く（入力の prompt）
  PostToolUse       通知を読むツール ReadNotifications の結果として届く
                    （入力の tool_response.notifications[] の content。origin は trigger_fire）
通知の形は、記録の中の結果（toolUseResult）に合わせた。形が違っても拾えるように、文の形（見出しで切る）と JSON の文字列の形も受ける。

公式の文書（https://code.claude.com/docs/en/hooks 、2026-12-12 に読みました）で確かめたこと:
  - PreToolUse と PostToolUse は、EndConversation を除く、すべてのツールの呼び出しで動きます。MCP のツールも、ほかのツールと同じ扱いで、名前で当てます
  - matcher は、英数字・_・-・空白・,・| だけなら名前の完全一致です。ReadNotifications と書いた登録は、この名前のツールにだけ当たります
  - PostToolUse の入力は tool_name、tool_input、tool_response、tool_use_id（と duration_ms）です。tool_response はツールが返した結果で、
    形はツールごとに違います。文書の例（Write の filePath と type）は、会話の記録の toolUseResult にある項目と同じ名前でした
  - 遅延読み込みのツール（ツールの検索で読み込む物）で動くかは、文書に書かれていません。入っている版（2.1.345）では、検索で読み込んだ
    WebFetch のあとに PostToolUse のフックの差し込みが届きました（2026-12-12 に見ました）。ReadNotifications は、会話の記録の遅延読み込みの
    一覧に無く、最初から読み込まれているツールでした
確かめられていないこと: ReadNotifications のあとに、このフックが実際の起動で動いたか。会話の記録には、何か出力したフックの跡しか残りません。
配った側の会話に届くルーティンは long-dev ではないので、このフックは黙ったままになります。次の起動で確かめられるように、通知を読むツールの入力を
受けるたびに、入力の形（型とキーの名前だけ。本文は書きません）を 1 行ずつ残します（状態の置き場の trace.jsonl）。Stop のフックも同じファイルに書くので、
Stop の行に届いた文（bodies）があるのに PostToolUse の行が無ければ、このツールでは PostToolUse が動いていないと分かります。

見る文は、long-dev か auto-dev の語がある文だけ。ほかのルーティンには、そのルーティンの決まりがある（vuln-watch は PR とマージの前に聞く）。
一言として届いた文は、ルーティンの文の形（「<owner/repo> の long-dev。」の出だし、番号の付いた「開発:」の手順、予約の起動で届いた文に付く行）が
あるときだけ見る。人が普通に書いた一言には反応しない。ユーザーの今の一言が一番上で、フックが古い決まりだと言い返す相手ではない。
通知の知らせ、差し戻し、要約、エージェントの報告、GitHub の通知、子のセッションへの依頼文も見ない。

項目は RULES の表に持つ。古い形は、配った先のルーティンの文から拾った言い方を足していく。
  マージの確認  PR とマージの前に確認を取る、返事が無ければ PR を作らない、の形
  マーク        白いマーク（❕ ❔）と「4 種類」
  エージェント  long-dev・auto-dev のルーティンの文なのに、エージェントの指示が無い（形ではなく、無いことで当てる）

古い文が届いたら、その文（終わりに足される 1 行を外した、保存されている文と同じ物）を状態の置き場の last-<セッション>.json に残します。
routine_fix.py --last が、それを読んで直した全文を出します（会話に届いた文を、手で写し直さなくてよいようにするためです）。

環境変数:
  STALE_ROUTINE_OFF=1   止める（Stop のフックも止まります）
  LONG_DEV_STATE=dir    状態の置き場（デフォルトは ~/.claude/state/long-dev）
"""

import json
import os
import re
import sys
import time
from pathlib import Path

NOTIFY = "ReadNotifications"  # 通知を読むツール。予約の起動（ルーティンの文）は、この結果として届く
MAX_LEN = 20000  # これより後ろは見ない。ルーティンの文は数千文字までで、長い貼り付けを全部は読まない

HEADLINE = "このルーティンの文には古い決まりが残っている。今の決まり（CLAUDE.md の「ユーザーの決めたこと」）に従う。"
FIX_CMD = "python3 .claude/skills/long-dev/scripts/routine_fix.py --last"
# 直し方は、ひな形の場所ではなくコマンドで知らせます（ひな形を読んで手で書き直す形では、文が直されませんでした。400 文字に収めるために場所は外しました）
TAIL = "この会話で " + FIX_CMD + " の全文を update_trigger の prompt に渡して直す（ユーザーの行は残す）"

# 今の決まり（CLAUDE.md の「ユーザーの決めたこと」から）。決まりが変わったら、ここと long-dev のひな形を一緒に直す
MERGE_NOW = ("PR とマージは聞かない。precheck が通り、Actions があれば通った通知を見たら、聞かずに PR を作りマージする。"
             "聞くのは方針（.claude/policy）が人の返事を求めるときだけ。「PR 待ち」と書いて止まらない")
MARK_NOW = "会話に出す行は ★ ↩ ❓ ✅ ❌ 🟡 🔵 の 7 種類"
AGENT_NOW = ("サイクルの中では Agent ツールのエージェントを常に動かす"
             "（バグ探し、未修正のバグ 1 件に 1 本の担当、改善、開発。子のセッションは増やさない）")

# 古い決まりの表。1 行が 1 項目で、(項目の名前, 古い形の列, 今の決まり, 当てない文)。
# 古い形は 1 文（。と改行で切った中）に当てる。配った先のルーティンの文に別の言い方が見つかったら、その項目の列に 1 行足す。
# 行の終わりの注釈は、その形が当たる言い方。「当てない文」は、古い形と同じ語が出ても今の決まりを書いている文の形（無ければ None）
RULES = (
    ("マージの確認", (
        r"マージの前に(?:ユーザー|人)(?:の|に)[^。\n]{0,6}確認",                 # PR を作る前とマージの前にユーザーの確認が要る
        r"マージの前に[^。\n]{0,8}確認(?:が要|を(?:取|得|もら|待))",             # マージの前に確認を取る
        r"返事が(?:無|な)(?:ければ|いときは|い場合は)[^。\n]{0,8}PR\s*を作らず",  # 返事が無ければ PR を作らず、pending.md に「PR 待ち」と書く
        r"確認の返事を(?:得|もら|待)",                                          # 確認の返事を得てから main へ早送り（fast-forward）で push する
        r"(?:PR|確認)\s*待ちなら",                                              # 前の作業ブランチが PR 待ち（確認待ち）なら、切り直さずにそこへ積む
    ), MERGE_NOW, r"方針|auto_merge|human_review_required"),                    # 当てない文: 聞くのは、方針で人の返事が要るときだけ
    ("マーク", (
        r"[❕❔]",                                                               # 会話に出す行は ★ ↩ ❕ ❔ の4種類だけ
        r"会話に出す行は[^。\n]{0,30}[4４]\s*種類",
    ), MARK_NOW, None),
)
# エージェントの項目は、古い形ではなく、指示が無いことで当てる（下の AGENT）
AGENT_ITEM = ("エージェント", AGENT_NOW)

# 直し方の表です（scripts/routine_fix.py が使います）。項目ごとに (古い形, 替える文, 切り方) を、当てる順に並べます。
#   文  1 文がまるごと古い決まり。その文を、今の文に替えます（今の文がすでにあれば、古い文を消します）
#   句  文の中の句だけが古い決まり。句だけを替え、同じ文のほかの所は 1 文字も変えません
# 替える文は、long-dev の SKILL.md のひな形の文と同じにします（テストが突き合わせます）。ひな形に無い言い方の 2 つ
# （「聞かずに」と「方針で人の返事を待っているなら」）は、今の決まりから作った私の推測です。
# 古い形に当たるのに、この表のどれでも直らない文は、直さずに 1 行で出します（文の途中で切れない形を、機械で切りません）
MERGE_DO = "precheck.py が今の HEAD で通り、Actions があれば通った通知を見たら、聞かずに solo-pr-flow でマージする"
MERGE_ASK = "❓ で聞くのは、方針で auto_merge が false か human_review_required が true のとき、他の人が関わっているときだけ"
FIXES = {
    "マージの確認": (
        (r"(?:PR\s*を作る前と)?マージの前に(?:ユーザー|人)(?:の|に)確認(?:が要る|を取る|を得る|をもらう)", MERGE_DO, "文"),
        (r"(?:自律で回っていて)?返事が(?:無|な)(?:ければ|いときは|い場合は)、?\s*PR\s*を作らず(?:に作業ブランチを push し)?、"
         r"\s*[^、。\n]{0,40}に「PR 待ち」と書(?:く|いて(?:開発は続ける|次の作業へ進む))", MERGE_ASK, "文"),
        (r"確認の返事を(?:得て|もらって|待って)から\s*", "聞かずに ", "句"),
        (r"[ \t]?(?:PR|確認)\s*待ちなら", "方針で人の返事を待っているなら", "句"),
    ),
    "マーク": (
        (r"★\s*↩\s*❕\s*❔\s*の\s*[4４]\s*種類", "★ ↩ ❓ ✅ ❌ 🟡 🔵 の7種類", "句"),
        (r"❔", "❓", "句"),  # 白い ❕ は、今のマーク（✅ ❌ 🟡 🔵）のどれになるかが文で変わるので、機械では替えません
    ),
}
# エージェントの指示が無い文に足す 1 行です。long-dev はひな形の出だしと 3 の文、auto-dev は scheduler の定型の文にします
AGENT_LINES = {
    True: ("常に自律して、常にエージェントを稼働させる。子のセッションは増やさない。"
           "サイクルごとに agents.py plan の顔ぶれ（バグ探し、未修正のバグ 1 件に 1 本の担当、改善、開発）を立て、親は取りまとめだけをする。"),
    False: "サイクルごとに agents.py plan の顔ぶれを Agent ツールで立て、子のセッションは増やさない。",
}

COMPILED = tuple((name, tuple(re.compile(p) for p in shapes), re.compile(skip) if skip else None) for name, shapes, _, skip in RULES)
NOW = dict([(name, now) for name, _, now, _ in RULES] + [AGENT_ITEM])

DEV = re.compile(r"long-dev|auto-dev")
# ルーティンの文の出だし。long-dev のひな形の「<owner/repo> の long-dev。」と、番号の付いた手順の「開発: … auto-dev」
HEAD = re.compile(r"の long-dev。|(?:^|\n)[ \t　]*[0-9０-９][ \t]*[.．)）][ \t　]*開発[ \t　]*[:：][^\n]*auto-dev")
# scheduler の定型の「<owner/repo> で auto-dev … を実行する」。人が打つ一言と同じ形なので、予約の起動で届いた文にだけ使う
AUTO_HEAD = re.compile(r"で auto-dev[^。\n]*を(?:実行|起動)")
# 予約の起動で届いた文に付く行（本文の終わりに足される 1 行と、通知の見出し）
FIRED = re.compile(r"This task fired at|Fired by routine|origin: scheduled trigger")
TRAILER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)  # 本文の終わりに足される 1 行。ルーティンの名前が入るので、外してから見る
TRIGGER_ID = re.compile(r"trigger_id:\s*([A-Za-z0-9_]+)")  # 終わりに足される 1 行の中の、ルーティンの ID です
FOOTER = re.compile(r"\n*\d+ notifications? remain queued\.?\s*$")  # 文の形の結果で、最後の本文のあとに付く行です
TRACE_KEEP = 200  # 入力の形の記録を残す行の数です（私の推測。1 日に数回の起動で、数週間ぶん）
HEADER = re.compile(r"(?m)^(--- Notification \d+ of \d+ ·[^\n]*---)[ \t]*$")
# 一言として届いても、ルーティンの文ではない物（差し戻し、通知の知らせ、エージェントの報告、要約、GitHub の通知）
NOT_ROUTINE = re.compile(r"^\s*(?:Stop hook feedback|<task-notification>|Another Claude session sent a message|This session is being continued"
                         r"|<local-command|<command-(?:name|message)>)|<agent-message\b|<event\b[^>]*source=\"?github")
CHILD = re.compile(r"セッションやルーティンを作らない|親のセッションから分けた")  # 親が子に渡す依頼文（feedback-session の fanout.py）
AGENT = re.compile(r"エージェント|(?<![A-Za-z])Agent(?![A-Za-z])|agents\.py")


def strings(v) -> list:
    """入れ子の値の中の文字列を、出てきた順に集める。"""
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        v = list(v.values())
    return [s for x in v for s in strings(x)] if isinstance(v, list) else []


def fired_bodies(resp) -> list:
    """ReadNotifications の結果から、予約の起動（ルーティンの文）の本文だけを取り出す。
    GitHub の通知の本文は見ない（PR の本文や差分に、古い決まりの語が引かれていることがある）。"""
    if isinstance(resp, str) and resp.lstrip().startswith("{"):
        try:
            resp = json.loads(resp)
        except ValueError:
            pass  # JSON ではない文。下で、文として見出しを探す
    if isinstance(resp, dict) and isinstance(resp.get("notifications"), list):
        return [str(n.get("content") or "") for n in resp["notifications"]
                if isinstance(n, dict) and re.search(r"trigger|schedul", str(n.get("origin") or "trigger"), re.I)]
    text = "\n".join(strings(resp))
    parts = HEADER.split(text)  # [前書き, 見出し 1, 本文 1, 見出し 2, 本文 2, …]
    if len(parts) > 1:
        return [body for head, body in zip(parts[1::2], parts[2::2]) if "scheduled trigger" in head]
    return [text] if FIRED.search(text) else []


def candidates(d: dict):
    """入力から (イベントの名前, [(ルーティンの文の候補, 予約の起動で届いたか)]) を取り出す。"""
    if "tool_name" in d or d.get("hook_event_name") == "PostToolUse":
        if not str(d.get("tool_name") or "").endswith(NOTIFY):
            return "PostToolUse", []
        return "PostToolUse", [(t, True) for t in fired_bodies(d.get("tool_response"))]
    full = str(d.get("prompt") or "")
    prompt = full[:MAX_LEN]  # 形を見るのは先頭だけです。候補には全文を渡します（直すツールに、途中で切れた文を残しません）
    if not prompt.strip() or NOT_ROUTINE.search(prompt) or CHILD.search(prompt):
        return "UserPromptSubmit", []
    if HEADER.search(prompt):
        return "UserPromptSubmit", [(t, True) for t in fired_bodies(full)]
    fired = bool(FIRED.search(full))
    if not (fired or HEAD.search(prompt)):
        return "UserPromptSubmit", []  # 人が普通に書いた一言。ルーティンの文の形が無い
    return "UserPromptSubmit", [(full, fired)]


def stale_items(text: str, fired: bool) -> list:
    """文の中で当たった項目の名前（表の順）。エージェントは、ルーティンの文の出だしがあるのに、指示が無いとき。"""
    parts = [s for s in re.split(r"[。\n]", text) if s.strip()]
    hit = [name for name, shapes, skip in COMPILED
           if any(p.search(s) for s in parts if not (skip and skip.search(s)) for p in shapes)]
    routine = HEAD.search(text) or (fired and AUTO_HEAD.search(text))
    if routine and not AGENT.search(text):
        hit.append(AGENT_ITEM[0])
    return hit


def stored_text(text: str) -> str:
    """届いた本文から、保存されているルーティンの文を取り出します。終わりに足される 1 行から後ろと、前後の改行 1 つを外します。
    会話の記録の実物（2026-12-12）では、届いた本文は「保存されている文 + 改行 + 終わりの 1 行」でした。"""
    m = TRAILER.search(text)
    body = text[:m.start()] if m else FOOTER.sub("", text)
    body = body[1:] if body.startswith("\n") else body
    return body[:-1] if body.endswith("\n") else body


def found(texts: list) -> dict:
    """候補の文から、古い決まりの残る文を集めます。items は当たった項目（見つけた順）、
    routines は [{"trigger_id", "text", "items"}] です（text は保存されている文と同じ物）。"""
    items, routines = [], []
    for text, fired in texts:
        body = TRAILER.sub("", text[:MAX_LEN])
        if not DEV.search(body):
            continue
        hit = stale_items(body, fired)
        if hit:
            items += [i for i in hit if i not in items]
            tid = TRIGGER_ID.search(text)
            routines.append({"trigger_id": tid.group(1) if tid else "", "text": stored_text(text), "items": hit})
    return {"items": items, "routines": routines}


def state_dir() -> Path:
    base = os.environ.get("LONG_DEV_STATE")
    return Path(base) if base else Path.home() / ".claude" / "state" / "long-dev"


def session_name(d: dict) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("session_id") or ""))[:40] or "session"


def trace(d: dict, event: str, **row) -> None:
    """入力の形を 1 行残します（実際の起動でフックが動いたかを、あとで確かめるための記録です。本文は書きません）。書けなくても止めません。"""
    row = dict({"at": time.strftime("%Y-%m-%dT%H:%M:%S+09:00", time.gmtime(time.time() + 9 * 3600)), "event": event,
                "session": session_name(d)}, **row)
    try:
        root = state_dir()
        root.mkdir(parents=True, exist_ok=True)
        path = root / "trace.jsonl"
        old = path.read_text(encoding="utf-8").splitlines()[-(TRACE_KEEP - 1):] if path.is_file() else []
        path.write_text("\n".join(old + [json.dumps(row, ensure_ascii=False)]) + "\n", encoding="utf-8")
    except OSError:
        pass  # 記録は確かめるための物です。置き場に書けない環境でも、知らせと差し戻しは続けます


def shape(v) -> str:
    """値の形（型と、dict ならキーの名前）を返します。中身は書きません。"""
    return "dict(" + ",".join(sorted(map(str, v))[:8]) + ")" if isinstance(v, dict) else type(v).__name__


def remember(d: dict, routines: list) -> None:
    """古い文を、routine_fix.py --last が読めるように残します。書けなくても止めません（そのときは、文をファイルで渡して直します）。"""
    try:
        root = state_dir()
        root.mkdir(parents=True, exist_ok=True)
        (root / f"last-{session_name(d)}.json").write_text(json.dumps({"routines": routines}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass  # 控えは手間を省くための物です。書けなくても、知らせは出します


def forget(d: dict) -> None:
    """直したあとに、古い控えを消します（古い控えを直して渡すと、直したあとの文を上書きします）。"""
    try:
        (state_dir() / f"last-{session_name(d)}.json").unlink()
    except OSError:
        pass  # 控えが無いときです


def message(items: list) -> str:
    """1 回の差し込みの文。当たった項目の今の決まりだけを、表の順に並べる。
    項目の名前は書かない（今の決まりの出だしで分かる）。3 項目とも当たっても 400 文字に収める。"""
    lines = [HEADLINE]
    lines += [f"・{now}" for name, now in NOW.items() if name in items]
    lines.append(TAIL)
    return "\n".join(lines)


def main() -> int:
    if os.environ.get("STALE_ROUTINE_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(d, dict):
        return 0
    event, texts = candidates(d)
    got = found(texts)
    items = got["items"]
    if event == "PostToolUse" and str(d.get("tool_name") or "").endswith(NOTIFY):
        trace(d, event, tool=str(d.get("tool_name")), response=shape(d.get("tool_response")), bodies=len(texts), items=items)
    elif texts:
        trace(d, event, bodies=len(texts), items=items)
    if not items:
        return 0
    remember(d, got["routines"])
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": message(items)}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
