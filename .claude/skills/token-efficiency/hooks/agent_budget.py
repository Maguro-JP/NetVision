#!/usr/bin/env python3
"""PreToolUse フック: エージェントの予算。エージェントと子のセッションを使い続けて、トークンを使い切るのを止める。

ユーザーの決まり: サブ（AI が作るエージェントと子のセッション）は、指定が無い限り、opus の、標準（medium）以下のエフォートで立て、
できるだけ最低（low）にする。haiku と sonnet は使わない。親より上のサブは立てない。エージェントは予算の中で使う。

測った事実（2026-12-12。1 つのセッションの 14 時間。scripts/agent_cost.py）:
  消費の 81% がエージェントで、74% は、親と同じ一番上のモデルで立てた 9 本だった。その 9 本は、往復が 59〜247 回、
  文脈が 20 万〜60 万トークンまで育ち、終わったあとに起こされて、往復のたびに全部を読み直した。
  sonnet で立てた 11 本は、往復が 9〜53 回、文脈が約 10 万トークンで、合わせて 7% だった。
消費は「往復の数 × 文脈の大きさ」で増える。文で「節約する」と書いても止まらなかったので、数を機械で数えて止める。

止める物（どれも 1 行で差し戻す。値は scripts/agent_cost.py の先頭。変えるのはユーザー）:
  親が立てるとき（Agent、create_session）
    1. この 24 時間に立てた数が MAX_DAY に達している
    2. model か effort が無い（省くと、親と同じモデルで動き、親と同じモデルのサブは、親のエフォートで動く）
    3. 決まりから外れた値（opus でないモデル、high・xhigh・max のエフォート、fork）で、ユーザーの指定が無い。
       指定は、プロンプトの「ユーザーの指定: 「ユーザーの言葉」」の 1 行で示す。その言葉が、会話の記録の、人が打った一言の中に
       あるときだけ通す（AI が書いた文の中にしか無い言葉は、指定にならない）
  親が起こすとき（SendMessage）
    4. 終わったエージェントで、文脈が MAX_CONTEXT を超えている（起こすと、往復のたびに全部を読み直す）
  エージェントの中（入力に agent_id がある呼び出し）
    5. 往復が MAX_ROUNDS に達したら 1 回だけ知らせ、MAX_ROUNDS + GRACE からは、報告のほかの呼び出しを止める
    6. エージェントの中から、エージェントや子のセッションを立てる（Workflow も同じ）
  親が Workflow を呼ぶとき（1 回の呼び出しで、エージェントが何本でも立つ。立つ数は先に分からず、24 時間の数に入らない）
    7. だれも頼んでいないターン（long-dev・auto-dev のサイクルと、ルーティンの回）では、使わせない。見分けは auto-dev の agent_gate.py の scan
       （サイクルの起動から続く作業か、ルーティンの起動から続く作業か）。ユーザーが指示した作業と、その続きは、ここでは止めない
    8. スクリプトの中の model と effort が、無いか、決まりの外（省くと、親と同じモデルと親のエフォートで動く）。
       見るのは、スクリプトに書かれた model: と effort: の文字列の値だけ（変数で渡す書き方と、agent() の 1 回ごとには追わない）。
       名前だけで呼ぶ保存済みのワークフローは、中身を読めないので、7 のときだけ止める
    7 と 8 は、3 と同じ指定の 1 行（スクリプトのコメントに書く。名前で呼ぶときは args に入れる）があれば通す
止めても、指示された作業は止めない。立てられないときは、親が 1 件ずつ実装を続ける。
道具の代わりに動く小さいエージェント（agent_cost.py の EXEMPT_TYPES）は、数えない・止めない。
会話の記録が読めない・相手の記録が見つからないときは、止めない（分からないことで、作業を止めない）。

入力の形は、公式の文書で確かめた（https://code.claude.com/docs/en/hooks 。2026-12-12 に読んだ）:
  フックはエージェントの中でも動き、そのときの入力には agent_id と agent_type が入る。transcript_path は親の記録。
  エージェントの記録は <親の記録の名前>/subagents/agent-<agent_id>.jsonl（2.1.345 の本物の記録で確かめた）。

環境変数: AGENT_BUDGET_OFF=1 で止める。値の上書きは AGENT_BUDGET_MAX_DAY など（agent_cost.py）。
"""

import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = re.compile(r"ユーザーの指定[:：]\s*「([^」\n]{6,200})」")
WORKFLOW = "Workflow"  # エージェントをまとめて立てるツール（Claude Code 2.1.358 のツールの定義で確かめた。入力は script、scriptPath、name、args）
MAX_SCRIPT = 600000  # 読むスクリプトの大きさの上限（ツールの定義では、script は 524288 文字まで）
OPT_MODEL = re.compile(r"\bmodel\s*:\s*['\"`]([^'\"`\n]{1,60})['\"`]")
OPT_EFFORT = re.compile(r"\beffort\s*:\s*['\"`]([^'\"`\n]{1,20})['\"`]")
NOT_HUMAN = ("<", "[SYSTEM NOTIFICATION", "[Request interrupted", "This session is being continued")


def load_cost():
    spec = importlib.util.spec_from_file_location("agent_cost", HERE.parent / "scripts" / "agent_cost.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def block(text: str) -> int:
    print(text, file=sys.stderr)
    return 2


def user_said(transcript: str, quote: str) -> bool:
    """引用が、人が打った一言の中にあるか。ツールの結果、エージェントの記録、通知、フックの差し込みの中の文は数えない。"""
    needle = json.dumps(quote, ensure_ascii=False)[1:-1]
    try:
        with open(transcript, encoding="utf-8", errors="replace") as f:
            for line in f:
                if needle not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(o, dict) or o.get("type") != "user" or o.get("isSidechain") or o.get("isMeta") or "toolUseResult" in o:
                    continue
                c = (o.get("message") or {}).get("content") if isinstance(o.get("message"), dict) else None
                texts = [c] if isinstance(c, str) else [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"] if isinstance(c, list) else []
                if any(quote in t and not t.lstrip().startswith(NOT_HUMAN) for t in texts if isinstance(t, str)):
                    return True
    except OSError:
        return False
    return False


def warned_once(agent_id: str) -> bool:
    """このエージェントに、もう知らせたか。まだなら印を置いて False。印を置けない所では、知らせたことにする（同じ文を繰り返さない）。"""
    mark = Path.home() / ".claude" / "state" / "token-efficiency" / f"budget-warned-{''.join(c for c in agent_id if c.isalnum() or c in '-_')[:80]}"
    if mark.exists():
        return True
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        return True
    return False


def inside(cost, transcript: str, agent_id: str, tool: str) -> int:
    if tool == "SubagentHandback":
        return 0
    if tool in ("Agent", "Task", WORKFLOW) or tool.endswith("create_session"):
        return block("❌ 予算: エージェントの中からは、エージェントやセッションを立てない（立てるのは親）。自分で続けるか、残りを報告して終える")
    n = len(cost.rounds(cost.agent_path(transcript, agent_id)))
    cap, grace = cost.limit("MAX_ROUNDS"), cost.limit("GRACE")
    if n < cap:
        return 0
    if n >= cap + grace:
        return block(f"❌ 予算: このエージェントの往復は {n} 回（上限 {cap}、片付け {grace}）。ツールを呼ばずに、済んだこと・確かめた出力・残りを 10 行までで報告して終える")
    if warned_once(agent_id):
        return 0
    return block(f"🟡 予算: このエージェントの往復が {cap} 回に達した。あと {grace} 回で止まる。新しい調べ物を始めず、コミットと push と報告だけにする（同じ呼び出しをもう一度送れば通る）")


def spawn(cost, transcript: str, inp: dict, session: bool) -> int:
    kind = "session" if session else str(inp.get("subagent_type") or "")
    if kind in cost.EXEMPT_TYPES:
        return 0
    past = cost.launches(transcript, time.time() - 24 * 3600)
    day = cost.limit("MAX_DAY")
    if len(past) >= day:
        return block(f"❌ 予算: この 24 時間に立てたエージェントとセッションは {len(past)} 本（上限 {day}）。立てずに、親が 1 件ずつ実装を続ける（上限を変えるのはユーザー。数は agent_cost.py --hours 24）")
    model, effort = str(inp.get("model") or ""), str(inp.get("effort") or "")
    if kind != "fork" and not (model and effort):
        return block("❌ 予算: model か effort が無い（省くと、親と同じモデルと親のエフォートで動く）。feedback-session の references/models.md の表から、両方を選んで渡す")
    if cost.off_standard(model, effort, kind):
        said = SPEC.search(" ".join(str(inp.get(k) or "") for k in ("prompt", "append_system_prompt", "description")))
        if not (said and user_said(transcript, said.group(1).strip())):
            now = "fork（親と同じモデルと親のエフォート）" if kind == "fork" else f"model={model}、effort={effort}"
            return block(f"❌ 予算: サブは、opus の low か medium で立てる（今は {now}。haiku と sonnet は使わない）。ほかの値は、ユーザーがその作業に指定したときだけで、"
                         "プロンプトに「ユーザーの指定: 「ユーザーの言葉」」を 1 行入れる（フックが会話の記録と照合する）")
    return 0


def autonomous(transcript: str) -> bool:
    """いまの作業が、だれも頼んでいないターン（long-dev・auto-dev のサイクルか、ルーティンの起動）から続く物か。
    見分けは auto-dev の agent_gate.py の scan を使う。無い・読めないときは、頼まれた作業と同じに扱う（分からないことで、作業を止めない）。"""
    try:
        sys.path.insert(0, str(HERE.parent.parent / "auto-dev" / "hooks"))
        import agent_gate
        st = agent_gate.scan(transcript)
    except Exception:  # スキルが片方だけ入っているリポジトリと、読めない記録
        return False
    return st.get("directed") is False or bool(st.get("routine"))


def script_of(inp: dict) -> str:
    """Workflow に渡したスクリプトの文。scriptPath が先（ツールの決まり）で、次が script。名前だけの呼び出しと、読めないファイルは空。"""
    path = inp.get("scriptPath")
    if isinstance(path, str) and path:
        try:
            f = Path(path)
            return f.read_text(encoding="utf-8", errors="replace") if f.is_file() and f.stat().st_size <= MAX_SCRIPT else ""
        except OSError:
            return ""
    script = inp.get("script")
    return script if isinstance(script, str) else ""


def workflow(cost, transcript: str, inp: dict) -> int:
    script = script_of(inp)
    try:
        args = json.dumps(inp.get("args"), ensure_ascii=False) if inp.get("args") is not None else ""
    except (TypeError, ValueError):
        args = ""
    said = SPEC.search(script) or SPEC.search(args)
    if said and user_said(transcript, said.group(1).strip()):
        return 0
    spec = ("ユーザーがその作業に指定したときだけ、スクリプトのコメント（名前で呼ぶときは args）に「ユーザーの指定: 「ユーザーの言葉」」を 1 行入れる"
            "（フックが会話の記録と照合する）")
    if autonomous(transcript):
        return block("❌ 予算: 自律のサイクルとルーティンの回では、Workflow を使わない（1 回で何本でもエージェントが立ち、予算に数えられない）。"
                     f"Agent を予算の中で立てるか、親が 1 件ずつ実装を続ける。{spec}")
    if not script.strip():
        return 0  # 名前だけの呼び出しは、中身を読めない。ユーザーが指示した作業では止めない
    models, efforts = OPT_MODEL.findall(script), OPT_EFFORT.findall(script)
    if not (models and efforts) or any(cost.off_standard(m, "low") for m in models) or any(cost.off_standard(cost.SUB_MODEL, e) for e in efforts):
        return block("❌ 予算: Workflow のスクリプトの agent() に、model と effort が無いか、決まりの外の値がある（省くと、親と同じモデルと親のエフォートで動く）。"
                     f"agent() ごとに model: 'opus' と effort: 'low'（か 'medium'）を渡す。ほかの値は、{spec}")
    return 0


def resume(cost, transcript: str, inp: dict) -> int:
    to = str(inp.get("to") or "")
    path = cost.agent_path(transcript, to) if to and "/" not in to and ".." not in to else None
    if not path or not path.is_file() or not cost.finished(path):
        return 0  # 名前で引けない相手（ほかのセッション）と、動いているエージェントは見ない
    ctx = cost.summary(cost.rounds(path))["context"]
    if ctx <= cost.limit("MAX_CONTEXT"):
        return 0
    return block(f"❌ 予算: 終わったエージェントを起こすと、文脈（約 {ctx // 10000} 万トークン）を往復のたびに読み直す。起こさずに、残りだけを書いた短いプロンプトで新しく立てるか、親が引き取る")


def main() -> int:
    if os.environ.get("AGENT_BUDGET_OFF") == "1":
        return 0
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(ev, dict) or ev.get("hook_event_name") != "PreToolUse":
        return 0
    tool = str(ev.get("tool_name") or "")
    agent_id = str(ev.get("agent_id") or "")
    session = tool.endswith("create_session")
    if not agent_id and not session and tool not in ("Agent", "Task", "SendMessage", WORKFLOW):
        return 0  # 親のほかの呼び出しは、何も読まずに通す
    transcript = str(ev.get("transcript_path") or "")
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    if not transcript:
        return 0
    cost = load_cost()
    if agent_id:
        return inside(cost, transcript, agent_id, tool)
    if tool == "SendMessage":
        return resume(cost, transcript, inp)
    if tool == WORKFLOW:
        return workflow(cost, transcript, inp)
    return spawn(cost, transcript, inp, session)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as x:  # フックの不具合で、作業を止めない。何が起きたかは標準エラーに残す
        print(f"agent_budget.py: {type(x).__name__}: {str(x)[:120]}", file=sys.stderr)
        sys.exit(0)
