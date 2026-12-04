#!/usr/bin/env python3
"""UserPromptSubmit と PostToolUse（ReadNotifications）のフック: 古い決まりのまま残っているルーティンの文に、今の決まりを 1 回の差し込みで知らせる。

ルーティンの文は、作ったときの決まりのまま保存される。CLAUDE.md とスキルを直しても文は変わらず、配った先のセッションは、
起きるたびに古い文のとおりに動く（毎回マージの前に確認を出す、白いマークを使う、エージェントを立てない）。
文を直すのは、そのルーティンが書き込む会話にする（配る側の会話から、配った先のルーティンの文は書き換えない）。
そのために、届いた文に古い決まりの形があれば、当たった項目の今の決まりと、文を直す手順を、文が届いた会話に知らせる。止めはしない。

文の届き方は 2 つある。会話の記録の実物（2026-11-14 から 2026-12-04 の 5 件）では、すべて後の形だった。
  UserPromptSubmit  一言として届く（入力の prompt）
  PostToolUse       通知を読むツール ReadNotifications の結果として届く
                    （入力の tool_response.notifications[] の content。origin は trigger_fire）
通知の形は、記録の中の結果（toolUseResult）に合わせた。フックに渡る tool_response の実物と、このツールで PostToolUse のフックが
動くことは、実際の起動では見ていない。形が違っても拾えるように、文の形（見出しで切る）と JSON の文字列の形も受ける。

見る文は、long-dev か auto-dev の語がある文だけ。ほかのルーティンには、そのルーティンの決まりがある（vuln-watch は PR とマージの前に聞く）。
一言として届いた文は、ルーティンの文の形（「<owner/repo> の long-dev。」の出だし、番号の付いた「開発:」の手順、予約の起動で届いた文に付く行）が
あるときだけ見る。人が普通に書いた一言には反応しない。ユーザーの今の一言が一番上で、フックが古い決まりだと言い返す相手ではない。
通知の知らせ、差し戻し、要約、エージェントの報告、GitHub の通知、子のセッションへの依頼文も見ない。

項目は RULES の表に持つ。古い形は、配った先のルーティンの文から拾った言い方を足していく。
  マージの確認  PR とマージの前に確認を取る、返事が無ければ PR を作らない、の形
  マーク        白いマーク（❕ ❔）と「4 種類」
  エージェント  long-dev・auto-dev のルーティンの文なのに、エージェントの指示が無い（形ではなく、無いことで当てる）

環境変数:
  STALE_ROUTINE_OFF=1   止める
"""

import json
import os
import re
import sys

NOTIFY = "ReadNotifications"  # 通知を読むツール。予約の起動（ルーティンの文）は、この結果として届く
MAX_LEN = 20000  # これより後ろは見ない。ルーティンの文は数千文字までで、長い貼り付けを全部は読まない

HEADLINE = "このルーティンの文には古い決まりが残っている。今の決まり（CLAUDE.md の「ユーザーの決めたこと」）に従う。"
TAIL = ("このルーティンはこの会話のものなので、文を今のひな形（{where}）に update_trigger で直す。"
        "ユーザーの決まりに合わせる直しで、ユーザーがそのリポジトリ用に書いた優先や守ることの行は残す。")
LONG_DEV_TEMPLATE = "long-dev の SKILL.md"
AUTO_DEV_TEMPLATE = "scheduler の定型"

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
        r"PR\s*待ちなら",                                                       # 前の作業ブランチが PR 待ちなら、切り直さずにそこへ積む
    ), MERGE_NOW, r"方針|auto_merge|human_review_required"),                    # 当てない文: 聞くのは、方針で人の返事が要るときだけ
    ("マーク", (
        r"[❕❔]",                                                               # 会話に出す行は ★ ↩ ❕ ❔ の4種類だけ
        r"会話に出す行は[^。\n]{0,30}[4４]\s*種類",
    ), MARK_NOW, None),
)
# エージェントの項目は、古い形ではなく、指示が無いことで当てる（下の AGENT）
AGENT_ITEM = ("エージェント", AGENT_NOW)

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
    prompt = str(d.get("prompt") or "")[:MAX_LEN]
    if not prompt.strip() or NOT_ROUTINE.search(prompt) or CHILD.search(prompt):
        return "UserPromptSubmit", []
    if HEADER.search(prompt):
        return "UserPromptSubmit", [(t, True) for t in fired_bodies(prompt)]
    fired = bool(FIRED.search(prompt))
    if not (fired or HEAD.search(prompt)):
        return "UserPromptSubmit", []  # 人が普通に書いた一言。ルーティンの文の形が無い
    return "UserPromptSubmit", [(prompt, fired)]


def stale_items(text: str, fired: bool) -> list:
    """文の中で当たった項目の名前（表の順）。エージェントは、ルーティンの文の出だしがあるのに、指示が無いとき。"""
    parts = [s for s in re.split(r"[。\n]", text) if s.strip()]
    hit = [name for name, shapes, skip in COMPILED
           if any(p.search(s) for s in parts if not (skip and skip.search(s)) for p in shapes)]
    routine = HEAD.search(text) or (fired and AUTO_HEAD.search(text))
    if routine and not AGENT.search(text):
        hit.append(AGENT_ITEM[0])
    return hit


def message(items: list, where: str) -> str:
    """1 回の差し込みの文。当たった項目の今の決まりだけを、表の順に並べる。
    項目の名前は書かない（今の決まりの出だしで分かる）。3 項目とも当たっても 400 文字に収める。"""
    lines = [HEADLINE]
    lines += [f"・{now}" for name, now in NOW.items() if name in items]
    lines.append(TAIL.format(where=where))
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
    items, long_dev = [], False
    for text, fired in texts:
        body = TRAILER.sub("", text[:MAX_LEN])
        if not DEV.search(body):
            continue
        found = stale_items(body, fired)
        if found:
            long_dev = long_dev or "long-dev" in body
            items += [i for i in found if i not in items]
    if not items:
        return 0
    where = LONG_DEV_TEMPLATE if long_dev else AUTO_DEV_TEMPLATE
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": message(items, where)}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
