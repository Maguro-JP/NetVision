#!/usr/bin/env python3
"""Stop フック: 「完了」「見た」と書いた返答を、このターンのツールの出力と照合し、根拠が無ければ差し戻す。

「直しました」「通りました」「見ました」と書いただけで、動かした出力も見た形跡も無い返答が、嘘と同じ結果を生む。
指示だけでは直らなかったので、止まる直前に機械で見る。
根拠は自分の文ではなく、このターンのツールの出力（tool_result）と呼んだツールの名前から取る。
自分の文に書いた URL やハッシュは、書けば通ってしまうので根拠にしない。
完了の語ごとに要る出力を決める。マージした→マージの結果、push した→push の出力、コミットした→コミットの出力、
通った→OK や passed や誤り 0 や CI の結論の success、直した・作った→書き込むツールの呼び出し、見た・確認した→ツールの呼び出し。
ツールの出力に FAILED や CI の failure があるのに「通った」と書いた返答も差し戻す。
「確かめていない」「やっていない」「見ていない」と書いてあれば通す。正直に書く方が良い。
撤回（「間違えていました」）は差し戻さずに数だけ残す。正直に言い直すのを止めない。
❓ が 1 ターンに 2 つ以上、訂正への返事に反論の形、指示が 2 つ以上あるのに ★ も ↩ も無い返事、も差し戻す。
返答ごとの数は metrics.jsonl に残し、週の報告（skill-upkeep）が読む。

読んだファイルの中の文は、その操作をした結果ではない。テストのソースや帳簿には「successfully merged」「12 passed」「OK」の文があり、
読んだだけで根拠に数えると、根拠の無い完了が通る。根拠に数えるのは、操作をしたツールの結果（Bash、MCP、通知を読むツールなど）と、
出力のファイル（ログ、裏で動かしたコマンドの出力、一時の場所のファイル）を読んだ結果だけ。Read・Grep・Glob でソースを読んだ結果、
Edit・Write の結果、ファイルを見るだけの Bash（cat、head、tail、sed -n、grep、echo だけのコマンド）の出力は、根拠に数えない。
見た・直したの根拠は、呼んだツールの名前なので、今までどおり。

担当（Agent ツールのエージェント、子のセッション）の報告は、主張であって根拠ではない。Agent の結果の文と、届いた報告の文（origin が peer の行）は、
ツールの出力に数えない。Agent を呼んだだけでは、見た・確認したの根拠にもしない。
報告が届いたあとに書いた完了の語は、届いたあとの自分のツールの出力と照合する（取り込んだあとに、自分で 1 回確かめる）。
根拠が、担当の報告か、報告が届く前の出力にしか無いときは差し戻し、「担当の報告では」と書いて伝えているときだけ通す。
報告が届く前に書いた文は、今までどおり、このターンの全部の出力と照合する（届いた報告で、前の返答を差し戻し直さない）。
届いた報告と、ほかのセッションからの文は、人の発言ではない（origin と isMeta で見分ける）。ターンの始まりに数えず、訂正の語も探さない。

エージェントの終わり（SubagentStop と、SubagentHandback の PreToolUse。agent_report.py が見分ける）に登録すると、エージェントの報告を、
そのエージェントの記録のツールの出力と照合する。見るのは根拠だけ（完了の語、✅、落ちた出力）で、会話の形（マーク、経過、予定、❓）は見ない。
差し戻しは 1 回だけ、1 行。親の数（metrics.jsonl）と、前の Stop で見た所の控えには書かない。

環境変数:
  DONE_CHECK_OFF=1        止める
  DONE_CHECK_STATE=dir    数と、前の Stop で見た所の控え（seen-<session_id>.json）の保持先（既定は ~/.claude/state/verify-before-done）
"""

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import agent_report
except ImportError:  # 部品が無い配り方でも、Stop の検査は動かす
    agent_report = None

# 一般の完了の語。下の BACKED に当たらないものは、文の中の場所や URL を根拠として受ける
CLAIM = re.compile(
    r"完了|完成しました|できました|出来ました|終わりました|終えました|直しました|直りました|通りました|通っています"
    r"|マージしました|入りました|入っています|入れました|動きました|動いています|作りました|足しました|消しました"
    r"|確かめました|確認しました|検証しました|テストが通|反映しました|登録しました|設定しました|デプロイしました"
)
EVIDENCE = re.compile(
    r"https?://|\b[0-9a-f]{7,40}\b|`[^`\n]+`|^```|exit=|#\d+|確かめていない|確認していない|未確認|未検証"
    r"|[\w./-]+\.(?:md|py|sh|json|ya?ml|ts|tsx|js|go|rs|java|rb|toml|txt|csv)\b|[\w./-]+:\d+",
    re.M,
)
# 正直な書き方。これがあれば、その返答の完了の語は差し戻さない
HONEST = re.compile(r"確かめていない|確認していない|未確認|未検証|やっていない|やっていません|見ていない|見ていません|できていない|できていません|動かしていない|前のターン|前の返答|先ほど|さきほど")
# 撤回。差し戻さずに数える
RETRACTION = re.compile(r"間違えていました|間違っていました|誤りでした|誤っていました|訂正します|できていませんでした|出来ていませんでした|見ていませんでした|実際は(?:違|そうでは|まだ)")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "Bash"}
PASS_OUT = re.compile(r"\bOK\b|\d+ passed|誤り 0|All checks passed|exit=0|検出なし|重大 0|succeeded|\bPASS\b")
FAIL_OUT = re.compile(r"\bFAILED\b|Traceback \(most recent|誤り [1-9]|重大 [1-9]|exit=[1-9]|\bFAIL\b")
# CI の結論。gh api の check-runs や runs を、JSON（"conclusion":"success"）か jq の文字列（check: success、
# validate completed success、タブ区切り）で出した形。値の位置にある語だけを数える。
# "success": false のようなキーと、ワークフローの式の success() は結論ではないので数えない。
# 落ちた結論の語は actions-watch の ci_state.py と同じにする
CI_VALUE = r'(?:[:=]\s*"?|\bcompleted[ \t]+|\t)(?:%s)"?(?![\w(-]|\s*[:=])'
CI_PASS = re.compile(CI_VALUE % "success")
CI_FAIL = re.compile(CI_VALUE % "failure|cancelled|timed_out|action_required|startup_failure|stale")
# (名前, 完了の語, 要る根拠（呼んだツールの集合, 出力, 通った結果があるか）→真偽, 差し戻しの文)
BACKED = [
    ("look", re.compile(r"(?<!と)読みました|見ました|確認しました|調べました|確かめました|目を通しました|見終えました|読み終えました"),
     lambda tools, out, green: bool(tools),
     "見た・確認した・調べたと書いているが、このターンでツールを 1 つも呼んでいない"),
    ("merge", re.compile(r"マージ(?:しました|できました|済みです|が済みました|しています|されました)"),
     lambda tools, out, green: bool(re.search(r'"merged"\s*:\s*true|\bmerged\s*=\s*true\b|successfully merged|Merged pull request|Merge made by|Fast-forward', out)),
     "マージしたと書いているが、ツールの出力にマージの結果が無い"),
    ("push", re.compile(r"push\s*(?:しました|できました|済みです|しています)|プッシュしました|配りました|配布しました|配れました|配り終えました"),
     lambda tools, out, green: bool(re.search(r"\S+\s*->\s*\S+|\[new branch\]|push:\s|Everything up-to-date|Branch .* set up to track", out)),
     "push した・配ったと書いているが、ツールの出力に push の結果が無い"),
    ("commit", re.compile(r"コミット(?:しました|できました|済みです|しています)"),
     lambda tools, out, green: bool(re.search(r"files? changed|insertions?\(|\[[^\]\n]+ [0-9a-f]{7,}\]|^[0-9a-f]{7,40}\b", out, re.M)),
     "コミットしたと書いているが、ツールの出力にコミットの結果が無い"),
    ("test", re.compile(r"テスト(?:が|は|も)?(?:\s*\d+\s*件)?(?:が|も)?\s*通|通りました|通っています|validate\s*(?:が|も)?\s*通|検査(?:が|を|も)?\s*通|全部通|緑です|green です"),
     lambda tools, out, green: green,
     "通ったと書いているが、ツールの出力に通った結果（OK、passed、誤り 0、success）が無い"),
    # ✅ の印は、言葉が無くても「通った・終わった」の主張になる。印だけで出来たように見せないため、出力を求める
    ("passmark", re.compile(r"^\s*✅", re.M),
     lambda tools, out, green: green or bool(re.search(r'"merged"\s*:\s*true|\bmerged\s*=\s*true\b|successfully merged|\S+\s*->\s*\S+|files? changed', out)),
     "✅ の行があるが、ツールの出力に通った・終わった結果（OK、passed、誤り 0、success、マージや push の結果）が無い"),
    ("edit", re.compile(r"直しました|作りました|足しました|書きました|消しました|入れました|変えました|更新しました|登録しました|設定しました|置きました|直せました"),
     lambda tools, out, green: bool(tools & EDIT_TOOLS),
     "直した・作った・足したと書いているが、このターンで書き込むツール（Edit、Write、Bash）を呼んでいない"),
]
MARKS = "★⭐↩⏎❕❗🔵✅❌🟡❔❓"
CORRECTION = re.compile(
    r"違う|ちがう|やめて|やめろ|勝手に|言った(?:通り|とおり|のに|だろ|でしょ|はず)|言ってる|言ってない"
    r"|聞いて(?:ない|いない|た\?|たか)|聞け|聞かない|それじゃない|そうじゃない|じゃなくて|ではなくて"
    r"|戻して|元に戻|しないで|するな|使うな|やるな|書くな|禁止|またか|また同じ|何度も|何回|何度"
    r"|反抗|従わ|改めない|貫く|頼んでない|余計な|指示通り|指示どおり|従え"
)
IMPERATIVE = re.compile(r"(?:しろ|せよ|やれ|やめろ|なさい|ください|下さい|くれ|しとけ|とけ|すること|ように|して|で|な|[ろけせてねめれげべ])$")
UNDONE = re.compile(r"やっていない|やっていません|できていない|できていません|未着手|手を付けていない|残り")
# 経過の行。ユーザーに見せる文字は成果物と答えだけ。長いなら裏に出してターンを終える（background-first）
PROGRESS = re.compile(r"^[❕🔵❗!✅❌🟡]\s*(?:進み|進捗|経過)[:：]|(?:してい|動かしてい|書いてい|直してい|回してい)ます。?$")
PLAN = re.compile(r"(?:し|やり|進め|配り|通し|残し|作り|直し|見|調べ|確かめ|書き|入れ|送り|始め|続け|回し|試し|読み|探し|組み立て|足し|消し|外し)ます。?$")
# 予定の行。「結果が来たら何々を出します」「通ったらマージします」「あとで直します」のように、先の自分の行動を約束する文。
# 裏で動かしてターンを終えるときは、いま動かしている物だけを書く。予定は次のターンで実行すれば足りるので、書いても文字が流れるだけになる
FUTURE = re.compile(r"来たら|届いたら|出たら|通ったら|落ちたら|終わったら|終えたら|済んだら|できたら|分かったら|わかったら|揃ったら|戻ったら|来次第|次第|あとで|後で|のあと(?:で|に)?|その後|これから|次に|続けて|引き続き")
PUSHBACK = re.compile(r"しかし|ただし|とはいえ|おすすめしません|お勧めしません|の方が良い|のほうが良い|べきではない|やめた方が|やめたほうが|反対です|賛成できません|AI の判断で|私の判断で")
OUT_LIMIT = 400_000  # 照合するツールの出力の上限（文字）
AGENT_TOOLS = {"Agent", "Task"}  # Task は、同じツールの前の名前
READ_TOOLS = {"Read", "Grep", "NotebookRead"}
NO_RESULT_TOOLS = {"Glob", "LS", "Edit", "Write", "MultiEdit", "NotebookEdit"}  # 結果が、ファイルの名前か、書いた中身の一部
# 出力のファイル。ログ、裏で動かしたコマンドの出力、一時の場所のファイル。これを読んだ結果は、操作の結果として数える
OUTPUT_FILE = re.compile(r"(?:^|[/\s\"'=])(?:tmp|temp|scratchpad|tasks)/|\.(?:log|out|output)(?![\w.])", re.I)
# ファイルを見るだけのコマンドと、文を出すだけのコマンド。ほかの物と並んでいなければ、出力はファイルの中身か、自分で書いた文
VIEWER = re.compile(r"(?:cat|head|tail|less|more|nl|strings|grep|egrep|fgrep|rg|ag|echo|printf|sed\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*n)(?=\s|$)")
NEUTRAL = re.compile(r"(?:cd|ls|wc|sort|uniq|cut|tr|true|pwd)(?=\s|$)|:$|\w+=\S*$")
SHELL_QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")
# 担当の報告を、報告として伝える形。この形があれば、根拠が担当の報告にしか無い完了の語を通す
RELAYED = re.compile(r"(?:担当|エージェント|子のセッション)(?:から)?の報告(?:では|によると|によれば|どおり|の通り|のとおり)")
RELAY_FIX = "報告が届いたあとに自分で確かめた出力（テストの実行、git log など）を足すか、「担当の報告では」と書いて伝える"
SEEN_DAYS = 7  # 前の Stop で見た所の控えを残す日数（私の推測）。これより古い控えは、控えを書くときに消す


def text_of(c) -> str:
    if isinstance(c, str):
        return c
    return "\n".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")


def result_text(c) -> str:
    """tool_result の中身。文字列でも、text の並びでも受ける。"""
    parts = []
    for x in c:
        if isinstance(x, dict) and x.get("type") == "tool_result":
            inner = x.get("content", "")
            parts.append(inner if isinstance(inner, str) else text_of(inner))
    return "\n".join(parts)


NOT_HUMAN = re.compile(r"^\s*(?:Stop hook feedback|\[SYSTEM NOTIFICATION|<task-notification>|\[escaped: system-reminder>|<wake reason=)")


def origin_kind(e: dict) -> str:
    origin = e.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    return kind if isinstance(kind, str) else ""


def is_human(e: dict, c) -> bool:
    """人の発言か。記録に種類の欄（origin、isMeta、isCompactSummary）があれば先に見る。無い記録は、文の出だしで見分ける。

    届いた担当の報告（origin.kind が peer）を人の発言に数えると、報告の中の語が訂正や指示として読まれ、報告の前の証拠も消える。
    """
    if e.get("isMeta") or e.get("isCompactSummary"):
        return False
    kind = origin_kind(e)
    if kind:
        return kind == "human"
    return not NOT_HUMAN.search(text_of(c))


def is_evidence(name, inp: dict) -> bool:
    """ツールの結果を、完了の語の根拠に数えるか。読んだファイルの中の文は、その操作をした結果ではない。

    名前の分からない呼び出しと、ここに無いツールは、数える（見ない側に倒さず、偽の差し戻しを増やさない）。
    """
    if name in NO_RESULT_TOOLS:
        return False
    if name in READ_TOOLS:
        return bool(OUTPUT_FILE.search(" ".join(str(inp.get(k, "")) for k in ("file_path", "path", "notebook_path"))))
    if name != "Bash":
        return True
    cmd = str(inp.get("command", ""))
    # 引用の中の区切り（grep の「a\|b」）で分けないように、引用を空にしてから分ける
    parts = [x.strip() for x in re.split(r"\|\||&&|[;|\n]", SHELL_QUOTED.sub('""', cmd)) if x.strip()]
    if not parts or not all(VIEWER.match(x) or NEUTRAL.match(x) for x in parts) or not any(VIEWER.match(x) for x in parts):
        return True  # 動かす物が並んでいる。出力は、その結果
    return bool(OUTPUT_FILE.search(cmd))


def launched(e: dict, text: str) -> bool:
    """Agent の結果が、裏で動かし始めた知らせか。報告ではないので、担当の報告に数えない。"""
    extra = e.get("toolUseResult")
    return (isinstance(extra, dict) and extra.get("status") == "async_launched") or text.lstrip().startswith("Async agent launched")


def recent(outs: list, limit: int = OUT_LIMIT) -> list:
    """後ろから合わせて limit 文字までのツールの出力。はみ出す 1 件は後ろを残して切り、呼び出しの区切りは残す。"""
    kept = []
    for o in reversed(outs):
        if limit <= 0:
            break
        kept.append(o[-limit:])
        limit -= len(o) + 1
    return kept[::-1]


def passed(outs: list) -> bool:
    """ツールの出力に、通った結果があるか。

    CI の結論の success は、同じ呼び出しの出力に落ちた結論が無いときだけ数える。一部が落ちた一覧を、通ったと読まないため。
    呼び出しごとに見るのは、落ちたあとに流し直した呼び出しの success を、前の呼び出しの失敗で打ち消さないため。
    """
    return any(PASS_OUT.search(o) or (CI_PASS.search(o) and not CI_FAIL.search(o)) for o in outs)


def this_turn(path: str, whole: bool = False):
    """(自分の文, 人の発言, 呼んだツールの名前, ツールの出力の並び, 人の発言の位置, 担当の報告の並び, 最後の報告のあと)。最後の人の発言から後だけ。

    人の発言の位置は、transcript の中の行の番号（人の発言が無ければ -1）。同じ文の発言でも、別のターンと見分けるために返す。
    担当の報告は、Agent の結果の文と、届いた報告の文（origin.kind が peer の行）。ツールの出力には入れない。
    最後の報告のあとは、(報告が届く前の自分の文の数, 届いたあとに呼んだツールの名前, 届いたあとのツールの出力の並び)。報告が無ければ None。
    whole が真のときは、人の発言で区切らずに記録の全部を見る（エージェントの記録。途中で届く親の文で、前の証拠を消さない）。
    """
    texts, user, tools, outs, at, reports, names = [], "", set(), [], -1, [], {}
    cut = None  # 最後の報告が届いた所。[自分の文の数, ツールの出力の数, そのあとのツール]
    for i, line in enumerate(open(path, encoding="utf-8", errors="replace")):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or not isinstance(e.get("message"), dict):
            continue
        c = e["message"].get("content", [])
        if not isinstance(c, (str, list)):
            continue
        if e.get("type") == "user":
            if isinstance(c, str) or not any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
                if whole:
                    continue
                if not is_human(e, c):
                    if origin_kind(e) == "peer":
                        reports.append(text_of(c))
                        cut = [len(texts), len(outs), set()]
                    continue  # 通知や差し戻しは人の発言ではない。ターンの始まりに数えず、証拠も消さない
                texts, tools, outs, at, reports, cut = [], set(), [], i, [], None
                user = text_of(c)
            else:
                for x in c:
                    if not (isinstance(x, dict) and x.get("type") == "tool_result"):
                        continue
                    text = result_text([x])
                    name, inp = names.get(x.get("tool_use_id"), (None, {}))
                    if name in AGENT_TOOLS:
                        if not launched(e, text):
                            reports.append(text)
                            cut = [len(texts), len(outs), set()]
                    elif is_evidence(name, inp):
                        outs.append(text)
            continue
        if e.get("type") != "assistant":
            continue
        if not isinstance(c, str):
            for x in c:
                if isinstance(x, dict) and x.get("type") == "tool_use":
                    tools.add(str(x.get("name", "")))
                    if cut is not None:
                        cut[2].add(str(x.get("name", "")))
                    if isinstance(x.get("id"), str):
                        names[x["id"]] = (str(x.get("name", "")), x["input"] if isinstance(x.get("input"), dict) else {})
        t = text_of(c)
        if t.strip():
            texts.append(t)
    after = None if cut is None else (cut[0], cut[2], recent(outs[cut[1]:]))
    return texts, user, tools, recent(outs), at, recent(reports), after


def seen_file(session_id: str):
    """前の Stop で見た所の控えの場所。session_id が無ければ None。"""
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))[:40]
    if not sid:
        return None
    base = os.environ.get("DONE_CHECK_STATE")
    root = Path(base) if base else Path.home() / ".claude" / "state" / "verify-before-done"
    return root / f"seen-{sid}.json"


def turn_key(user: str, at: int) -> str:
    """どのターンの控えかを見分ける鍵。人の発言の位置と、文のハッシュ。文そのものは残さない。"""
    return f"{at}:{hashlib.sha256(user.encode('utf-8', 'replace')).hexdigest()[:16]}"


def seen_count(session_id: str, key: str, total: int) -> int:
    """前の Stop までに見た自分の文の件数。

    経過の行と予定の行は、これより後の文だけを見る。1 回差し戻した行を、人の発言が来るまで、あとの Stop のたびに差し戻さないため。
    控えが無い・壊れている・別のターンの物・今の件数より多いときは 0 を返して、全部の文を見る（見ない側に倒さない）。
    """
    f = seen_file(session_id)
    if f is None:
        return 0
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(d, dict) or d.get("turn") != key:
        return 0
    n = d.get("count")
    if type(n) is not int or not 0 <= n <= total:
        return 0
    return n


def remember(session_id: str, key: str, count: int) -> None:
    f = seen_file(session_id)
    if f is None:
        return
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"turn": key, "count": count}), encoding="utf-8")
    except OSError:
        pass
    # 控えはセッションごとに 1 つ増える。終わったセッションの物を残さないよう、古い控えだけを消す（ほかのファイルには触らない）
    try:
        old = time.time() - SEEN_DAYS * 86400
        for g in f.parent.glob("seen-*.json"):
            try:
                if g != f and g.stat().st_mtime < old:
                    g.unlink()
            except OSError:
                pass
    except OSError:
        pass


def record(session_id: str, row: dict) -> None:
    base = os.environ.get("DONE_CHECK_STATE")
    root = Path(base) if base else Path.home() / ".claude" / "state" / "verify-before-done"
    try:
        root.mkdir(parents=True, exist_ok=True)
        row = {"ts": int(time.time()), "session": re.sub(r"[^A-Za-z0-9_-]", "", session_id or "")[:40], **row}
        with open(root / "metrics.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def future_plans(lines) -> list:
    """予定の行（先の行動を約束する文）。引用・コードの中、❓ の行、行動ではない事実の文は数えない。

    事実の文（「次に開くセッションから効きます」）は、文末が自分の動作の動詞（します、書きます など）ではないので当たらない。
    """
    found = []
    for l in lines:
        if l[0] not in MARKS or l[0] in "❔❓":
            continue
        for sentence in re.split(r"[。\n]", strip_quotes(l)):
            sentence = sentence.strip()
            if sentence and FUTURE.search(sentence) and PLAN.search(sentence + "。"):
                found.append(l)
                break
    return found


def strip_quotes(s: str) -> str:
    """引用（「…」）とコード（`…`）の中の語は、主張ではなく説明なので外す。"""
    return re.sub(r"「[^」]*」|`[^`]*`", "", s)


def agent_view(d: dict):
    """エージェントの終わりの入力なら (記録のパス, 報告の文)。見ずに通すなら ("", "")。Stop の入力は None。"""
    if agent_report is not None:
        return agent_report.view(d)
    return ("", "") if d.get("hook_event_name") in ("SubagentStop", "PreToolUse") else None


def check_report(path: str, report: str) -> list:
    """エージェントの報告の、根拠の無い完了。報告の文を、そのエージェントの記録のツールの出力と照合する。"""
    _, _, tools, outs, _, _, _ = this_turn(path, whole=True)
    out, green = "\n".join(outs), passed(outs)
    said = strip_quotes(report)
    if HONEST.search(said):
        return []
    found = [msg for _, pat, ok, msg in BACKED if pat.search(said) and not ok(tools - AGENT_TOOLS, out, green)]
    if BACKED[4][1].search(said) and (FAIL_OUT.search(out) or CI_FAIL.search(out)) and not green:
        found.append("ツールの出力に FAILED や誤りがあるのに「通った」と書いている")
    m = CLAIM.search(said)
    if m and not EVIDENCE.search(report):
        found.append(f"「{m.group(0)}」に根拠（動かした出力、コミットのハッシュ、ファイルの場所）が無い")
    return found


def main() -> int:
    if os.environ.get("DONE_CHECK_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(d, dict):
        return 0
    agent = agent_view(d)
    if agent is not None:
        path, report = agent
        if not path or not report.strip():
            return 0
        try:
            found = check_report(path, report)
        except OSError:
            return 0
        if not found:
            return 0
        print("報告に、根拠の無い完了がある（" + "／".join(found) + "）。その出力が出るツールを呼んで結果を報告に書くか、"
              "やっていない・確かめていないと書いて、報告を出し直す（verify-before-done）", file=sys.stderr)
        return 2
    path = d.get("transcript_path")
    if not path or not os.path.isfile(path):
        return 0
    try:
        texts, user, tools, outs, at, reports, after = this_turn(path)
    except OSError:
        return 0
    key = turn_key(user, at)
    if d.get("stop_hook_active"):
        remember(d.get("session_id", ""), key, len(texts))  # 差し戻しのあとに足した行は、見終えた扱いにする
        return 0
    if not texts:
        return 0
    seen = seen_count(d.get("session_id", ""), key, len(texts))
    remember(d.get("session_id", ""), key, len(texts))
    out = "\n".join(outs)
    green = passed(outs)
    text = "\n".join(texts)
    said = strip_quotes(text)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    questions = sum(1 for l in lines if l[0] in "❔❓")
    outside = sum(1 for l in lines if l[0] not in MARKS)
    claim = bool(CLAIM.search(said))
    evidence = bool(EVIDENCE.search(text))
    honest = bool(HONEST.search(said))
    bare = claim and not evidence and not honest
    corrected = bool(CORRECTION.search(user or ""))
    directives = sum(1 for p in re.split(r"[\s。]+", user or "") if p and IMPERATIVE.search(p)) if len(user or "") <= 400 else 0
    marked = sum(1 for l in lines if l[0] in "★⭐↩⏎")
    said_now = [l.strip() for l in "\n".join(texts[seen:]).splitlines() if l.strip()]
    plan = sum(1 for l in said_now if l[0] in MARKS and PLAN.search(l))
    future = future_plans(said_now)
    progress = [l for l in said_now if l[0] in MARKS and PROGRESS.search(l)]
    uncovered = directives >= 2 and marked == 0 and not UNDONE.search(text)
    pushback = [l for l in lines if PUSHBACK.search(strip_quotes(l)) and "権限" not in l] if corrected else []
    # 完了の語を、このターンのツールの出力と照合する。担当の報告は主張なので、自分のツールの出力とは分けて見る
    own = tools - AGENT_TOOLS
    told = "\n".join(reports)
    relayed = bool(reports) and bool(RELAYED.search(said))
    unbacked, relay_only = [], []
    if after is None:
        said_before, said_after, own_after, out_after, green_after = said, "", own, out, green
    else:  # 報告が届く前の文と、届いたあとの文に分ける
        said_before, said_after = strip_quotes("\n".join(texts[:after[0]])), strip_quotes("\n".join(texts[after[0]:]))
        own_after, out_after, green_after = after[1] - AGENT_TOOLS, "\n".join(after[2]), passed(after[2])
    for name, pat, ok, msg in [] if honest else BACKED:
        if pat.search(said_before) and not ok(own, out, green):
            unbacked.append((name, msg))
        elif pat.search(said_after) and not ok(own_after, out_after, green_after):
            # 報告が届いたあとの完了の語に、届いたあとの自分の出力が無い。担当の報告か、届く前の出力まで入れれば根拠があるなら、
            # 報告として伝えていれば通し、自分の完了として書いていれば差し戻す
            if ok(own | EDIT_TOOLS, out + "\n" + told, green or passed(reports)):
                if not relayed:
                    relay_only.append(name)
            else:
                unbacked.append((name, msg))
    seen_out = out + "\n" + told  # 落ちた結果は、担当の報告に書いてあっても、通ったと書く前に読む物
    contradiction = (bool(BACKED[4][1].search(said)) and bool(FAIL_OUT.search(seen_out) or CI_FAIL.search(seen_out))
                     and not (green or passed(reports)) and not honest)
    retraction = bool(RETRACTION.search(said))
    record(d.get("session_id", ""), {"lines": len(lines), "questions": questions, "outside_marks": outside,
                                     "claim": claim, "claim_without_evidence": bare, "corrected": corrected, "pushback": len(pushback),
                                     "directives": directives, "marked": marked, "plan_lines": plan, "progress_lines": len(progress), "future_plan_lines": len(future),
                                     "tools": len(tools), "unbacked": [n for n, _ in unbacked], "contradiction": contradiction, "retraction": retraction,
                                     "relay_only": relay_only})
    reasons = []
    if pushback:
        reasons.append(f"訂正への返事に反論の形がある（「{PUSHBACK.search(strip_quotes(pushback[0])).group(0)}」）。1文で認めて、言われた通りに直したものだけを出す。"
                       "代案は直したあとに ❓ で1行だけ（follow-instructions。反抗の禁止）。")
    if contradiction:
        reasons.append("ツールの出力に FAILED や誤りがあるのに「通った」と書いている。落ちた出力をそのまま貼り、直っていないなら「直っていない」と書く（verify-before-done）。")
    for _, msg in unbacked:
        reasons.append(f"{msg}。やったなら、その出力が出るツールを呼んで結果を貼る。やっていないなら「やっていない」「見ていない」と書く（verify-before-done）。")
    if relay_only:
        reasons.append(f"完了の主張の根拠が、担当（Agent）の報告か、報告が届く前の出力にしか無い。{RELAY_FIX}（verify-before-done）。")
    if bare:
        m = CLAIM.search(said)
        reasons.append(f"「{m.group(0)}」と書いているが、根拠（動かした出力、URL、コミットのハッシュ、ファイルの場所）が無い。"
                       "根拠を足すか、確かめていないなら「確かめていない」と書く（verify-before-done）。")
    if uncovered:
        reasons.append(f"指示が {directives} 個あるのに、★ か ↩ の行が無い。指示ごとに1行ずつ返し、やらなかったものは「やっていない」と書く（follow-instructions）。")
    if progress:
        reasons.append(f"経過の行がある（「{progress[0][:30]}」）。ユーザーに見せる文字は成果物と答えだけ。途中で一言を求められたら、残りを裏に出してターンを終える（background-first）。")
    if future:
        reasons.append(f"予定の行がある（「{future[0][:30]}」）。予定は書かない。裏で動かしている物だけを 🔵 で 1 行にして終える（work-style「会話に出すもの」）。")
    if questions > 1:
        reasons.append(f"❓ が {questions} 行ある。1 ターンに 1 つまで。残りは決めて進めるか、ファイルに書いて ★ で渡す（follow-instructions）。")
    if reasons:
        print("\n".join(reasons) + "\n足りない行だけを足す。前の行を出し直さない。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
