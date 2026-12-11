#!/usr/bin/env python3
"""Stop フック: 指示されたことを記録や放置で終えるターンと、指摘を直さずに終えるターンを差し戻す。

指示されたことが、帳簿・判断待ち・計画に書かれただけで終わり、「次のサイクルで」「上限が戻ってから」と後に回されて、実装されないまま残った。
指摘も、認める文と説明と教訓の記録だけで終わり、直されなかった。決まりを文で書いても長い会話の中で抜けるので、止まる直前に機械で見る。

見るのは、最後の人の発言から後。通知や差し戻しで始まった返答も、前の人の発言の続きとして見る（裏に出した作業の結果を受けて、後に回すのを拾うため）。
次のどれかに当たれば、1 回だけ差し戻す。重なっても文は 1 行。
  a. 人の発言が指示で、今の返答に、後に回す形・記録だけの形（DEFER）がある。引用（「」と ` ` と ``` の中）と、打ち消しの続く形（「待たずに」）は数えない
  b. 人の発言が指示で、実装の語（IMPL）があるのに、実装の跡が無く、返答に「やっていない」「できない」も無い
  c. 人の発言が指摘か訂正（directives.py の CORRECTION か POINTED）なのに、実装の跡が無い。
     止めるだけの訂正（STOP_WORDS だけで、ほかに指摘の語も実装の語も無い一言）は、止めることが答えなので当てない
通すのは、最後の人の発言から後の自分の文に「❌ できない」で始まる行（止められた層の名前と試した経路）があるとき。
落ちた検査や原因を知らせる、ほかの ❌ の行では通さない（どの ❌ の行でも通すと、1 行で、人の発言が来るまでの全部の返答が素通りになる）。
実装の跡は、成功した Edit・Write・NotebookEdit・Agent（担当に出した）の呼び出しと、Bash の git commit・git push・--apply・sed -i。

記録だけの書き込みは、実装の跡に数えない。帳簿に 1 行足しただけ、教訓を書いただけのターンが「実装の跡がある」と数えられ、b と c を通っていた。
記録は、記録のファイル（RECORD_PATH。docs/reports/ の中、LESSONS.md、控えの .claude/checkpoint.md、計画・アイデア・メモの文書）への書き込みと、
記録を書くだけのコマンド（RECORD_CMD。bugs.py の --add と --set、squad.py の --assign、checkpoint.py の save、issues.py の ledger --apply と mark など）。
記録しか無いターンでは、その記録をコミットして push しただけの git commit・git push も数えない。
人の発言が指示で、記録しか無いターンは、実装の語が無くても b として差し戻す。
人の発言が、記録そのものを頼んでいるとき（RECORD_ASKED。帳簿に書いて、記録して、日報、メモして、Issue に残して。書いたファイルの名前を挙げたときも）は、記録が実装なので数える。

a の形は、今の返答（最後の通知や差し戻しから後の文）だけで見る。最後の人の発言から後の全部で見ると、直したあとも、
前の返答の同じ文を、通知で始まる返答のたびに差し戻し続ける。b と c は、直すまで残っている事実なので、通知で始まる返答でも見る。

人の発言の見分けは verify-before-done の done_check.py の this_turn() と同じ（文字列か、tool_result の無い user の行で、NOT_HUMAN に当たらない物）。
加えて、記録に種類の欄（origin、isMeta、isCompactSummary）があれば先に見る。Claude Code 2.1.42 の記録で確かめた（2026-12-05）: 人の発言は origin.kind が human、
通知は task-notification、ほかのセッションからの文は peer で isMeta が真、Stop フックの差し戻しは isMeta が真、要約は isCompactSummary が真。
失敗した呼び出しの結果（tool_result）は is_error が真で、tool_use_id で呼び出しとつながる。

実装の跡があり、どれにも当たらずに終わるターンは、差し戻さない。その指示が directives.py の保存で未実装のままなら、
済みにし忘れを聞くマーク（ask）を残す。directives.py が、次の人の発言のターンに 1 回だけ聞く。聞くのは 1 つの指示に 1 回（asked）。

差し戻した数は、種類（a、b、c）ごとに 1 行ずつ do_gate.jsonl に残す。フックの中ではネットワークを使わない。

引数があるときだけ、CLI として動く（標準入力を読まない）。
  do_gate.py --stats [--days 7]   この N 日に差し戻した数を、種類ごとに 1 行で出す（週 1 回の skill-upkeep が読む）

環境変数:
  DO_GATE_OFF=1                  止める
  FOLLOW_INSTRUCTIONS_STATE=dir  数の置き場（デフォルトは ~/.claude/state/follow-instructions。directives.py と同じ）
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

NOT_HUMAN = re.compile(r"^\s*(?:Stop hook feedback|\[SYSTEM NOTIFICATION|<task-notification>|\[escaped: system-reminder>|<wake reason=|<system-reminder>"
                       r"|<local-command|<command-(?:name|message)>|\[Request interrupted|This session is being continued)")
# 後に回す形と、記録だけの形。「のあとで」「したあとで」は順番の説明、「次の回答」は別の語なので外す
DEFER = re.compile(r"上限が戻ってから|戻る時刻まで待|次のサイクル|次の\s*PR|次の回(?!答)|(?<![のた])(?:あと|後)で|後回し|先送り|見送|保留|書いただけ|記録だけ")
# 形のすぐ後に続く打ち消し（「待たずに」「保留にせず」「後回しにしません」）。後に回していない文を拾わないため。見る幅の 20 文字は私の推測
NEG = re.compile(r"(?:ない|(?<![ま必])ず|ません)(?:で|に|、|,|。|$)")
NEG_SPAN = 20
# 実装の語。「追加しないで」「実装するな」は実装の指示ではない
IMPL = re.compile(r"(?:実装|用意|追加|対応|組み込)(?!しな|するな)|作れ|作って(?!い[るたま])|足せ|足して|直せ|直して|入れろ|入れて|させろ")
POINTED = re.compile(r"おかしい|間違|バグ|壊れ|動かない|直ってない|直っていない|できてない|できていない|抜けて|ずれて")
# 止めるだけの訂正の語。directives.py の CORRECTION のうち、止めることが答えになる物
STOP_WORDS = re.compile(r"やめて|やめろ|するな|しないで|使うな|やるな|書くな|禁止")
NOT_DONE = re.compile(r"やっていない|やっていません|できない|できません")
BLOCKED_LINE = re.compile(r"(?m)^\s*❌\s*できない")  # 決まった形（❌ できない: 層の名前、試した経路）だけ。落ちた検査を知らせる ❌ の行では通さない
TRACE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit", "Agent", "Task")  # MultiEdit と Task は、同じツールの前の名前
# Bash の実装の跡は、git commit・git push（GIT_SEND）、--apply（APPLY）、sed -i（SED_I）の 3 つ
GIT_SEND = re.compile(r"\bgit\b[^\n;|&]*?\s(?:commit|push)\b")
SED_I = re.compile(r"\bsed\s+(?:-\S+\s+)*?-[A-Za-z]*i\b")
APPLY = re.compile(r"(?<!\S)--apply\b")
# 人の発言が、コミットや push そのものを頼んでいる形。このときの git commit と git push は、記録と並んでいても実装の跡
GIT_ASKED = re.compile(r"コミット|commit|push|プッシュ|マージ|\bPR\b", re.I)
# 記録のファイル。今のリポジトリの置き場（帳簿と判断待ちと報告は docs/reports/、教訓は LESSONS.md、控えは .claude/checkpoint.md）と、
# 計画・アイデア・メモの文書の名前（名前の語は私の推測）
RECORD_PATH = re.compile(
    r"(?:^|/)docs/reports/|(?:^|/)LESSONS\.md$|(?:^|/)\.claude/(?:checkpoint\.md$|state/|plans/)"
    r"|(?:^|/)(?:[^/]*[-_.])?(?:plans?|ideas?|todo|backlog|roadmap|memo)(?:[-_.][^/]*)?\.(?:md|txt)$"
    r"|(?:^|/)[^/]*(?:計画|アイデア|メモ|控え|帳簿|判断待ち)[^/]*\.(?:md|txt)$", re.I)
# 記録を書くだけのコマンド。読むだけの形（--list、--open、show）は、もともと実装の跡に数えない
RECORD_CMD = re.compile(
    r"\bbugs\.py\b[^\n;|&]*\s--(?:add|set)\b|\bsquad\.py\b[^\n;|&]*\s--assign\b|\bcheckpoint\.py\s+(?:save|limit)\b"
    r"|\bissues\.py\s+(?:ledger\b[^\n;|&]*\s--apply\b|mark\b)|\bdirectives\.py\b[^\n;|&]*\s--done\b|\bpending\.py\b[^\n;|&]*\s--(?:answer|add|set)\b")
# Bash で記録のファイルに書く形（> と >> と tee の行き先）。sed -i は、コマンドの中のファイルの名前で見る
RECORD_WRITE = re.compile(r"(?:>>?|\btee\s+(?:-a\s+)?)\s*[\"']?([^\s\"';|&]+)")
# 人の発言が、記録そのものを頼んでいる形。「記録だけで終えるな」は、頼んでいない
RECORD_ASKED = re.compile(r"帳簿|判断待ち|教訓|lessons|日報|週報|月報|報告書|レポート|記録|メモ|控え|書き留め|Issue\s*に|要請|計画(?:を|に|書)|アイデア|成果物の表|完成条件", re.I)
RECORD_ONLY_SAID = re.compile(r"(?:記録|帳簿|教訓|メモ|書く|書いた)(?:する|に書く|に書いた)?だけ")
QUOTED = re.compile(r"```.*?(?:```|\Z)|「[^」]*」|`[^`\n]*`", re.S)
FIX = "ツールの権限に止められたなら「❌ できない: 層の名前、試した経路」を 1 行書く（follow-instructions の do_gate.py）"


def text_of(c) -> str:
    if isinstance(c, str):
        return c
    return "\n".join(str(x.get("text", "")) for x in c if isinstance(x, dict) and x.get("type") == "text")


def is_human(e: dict, c) -> bool:
    """人の発言か。通知、差し戻し、ほかのセッションからの文、要約は、前の人の発言の続きとして扱う。"""
    if e.get("isMeta") or e.get("isCompactSummary"):
        return False
    origin = e.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if kind:
        return kind == "human"
    return not NOT_HUMAN.search(text_of(c))


def scan(path: str) -> dict:
    """最後の人の発言から後の、人の発言（user）、自分の文（texts）、今の返答の文（reply）、ツール呼び出し（calls）、失敗した呼び出しの ID（failed）。"""
    st = {"user": "", "texts": [], "reply": [], "calls": [], "failed": set()}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("isSidechain"):
                continue
            msg = e.get("message")
            c = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(c, (str, list)):
                continue
            parts = [x for x in c if isinstance(x, dict)] if isinstance(c, list) else []
            if e.get("type") == "user":
                results = [x for x in parts if x.get("type") == "tool_result"]
                if results:
                    st["failed"].update(str(x.get("tool_use_id")) for x in results if x.get("is_error"))
                elif is_human(e, c):
                    st = {"user": text_of(c), "texts": [], "reply": [], "calls": [], "failed": set()}
                else:
                    st["reply"] = []  # 通知と差し戻しは、返答の区切り。人の発言の区切りにはしない
            elif e.get("type") == "assistant":
                for x in parts:
                    if x.get("type") == "tool_use":
                        inp = x.get("input")
                        st["calls"].append((str(x.get("name", "")), inp if isinstance(inp, dict) else {}, str(x.get("id"))))
                t = text_of(c)
                if t.strip():
                    st["texts"].append(t)
                    st["reply"].append(t)
    return st


def is_record(path: str) -> bool:
    return bool(RECORD_PATH.search(str(path).replace("\\", "/")))


def record_targets(cmd: str) -> list:
    """Bash のコマンドが書く、記録のファイル。"""
    found = [m.group(1) for m in RECORD_WRITE.finditer(cmd) if is_record(m.group(1))]
    if SED_I.search(cmd):
        found += [t for t in (x.strip("\"'") for x in cmd.split()) if is_record(t)]
    return found


def traces(st: dict) -> tuple:
    """最後の人の発言から後の (実装の跡があるか, 記録に書いたファイルの名前の列)。失敗した呼び出しは、起きていない作業なので数えない。

    記録への書き込みは、実装の跡に数えない。記録しか無いターンの git commit と git push は、その記録を送っただけなので、これも数えない
    （人の発言がコミットや push を頼んでいるときは、前のターンの作業を送る物なので数える）。
    記録と、記録ではない書き込みの両方があるターンは、実装の跡がある。
    """
    real, sent, records = False, False, []
    for name, inp, cid in st["calls"]:
        if cid in st["failed"]:
            continue
        if name in ("Agent", "Task"):
            real = True
        elif name in TRACE_TOOLS:
            path = str(inp.get("file_path") or inp.get("notebook_path") or "")
            if is_record(path):
                records.append(path)
            else:
                real = True
        elif name == "Bash":
            cmd = str(inp.get("command", ""))
            written, rest = record_targets(cmd), RECORD_CMD.sub(" ", cmd)
            if written or rest != cmd:
                records.extend(written or ["記録のコマンド"])
            sent = sent or bool(GIT_SEND.search(cmd))
            if APPLY.search(rest) or (SED_I.search(cmd) and not written):
                real = True
    return real or (sent and (not records or bool(GIT_ASKED.search(st["user"])))), records


def record_asked(user: str, records: list) -> bool:
    """人の発言が、記録そのものを頼んでいるか。書いた記録のファイルの名前を挙げた一言も、頼んだ物として扱う。"""
    if RECORD_ONLY_SAID.search(user):
        return False
    names = {os.path.basename(r) for r in records} | {os.path.splitext(os.path.basename(r))[0] for r in records}
    return bool(RECORD_ASKED.search(user)) or any(len(n) >= 4 and n in user for n in names)


def deferred(reply: str) -> str:
    """返答にある、後に回す形・記録だけの形。無ければ空。"""
    for sentence in re.split(r"[。\n]", QUOTED.sub("", reply)):
        for m in DEFER.finditer(sentence):
            if not NEG.search(sentence[m.end():m.end() + NEG_SPAN]):
                return m.group(0)
    return ""


def pointed_out(user: str, correction) -> str:
    """人の発言にある、指摘か訂正の語。無いときと、止めるだけの訂正のときは空。"""
    m = POINTED.search(user) or correction.search(STOP_WORDS.sub(" ", user))
    if not m and IMPL.search(user):
        m = correction.search(user)  # 止める語と実装の語が並ぶ一言（「やめて、こっちを直して」）は、直す所がある
    return m.group(0) if m else ""


def mark_open(directives, session_id, user: str) -> None:
    """実装の跡があって通ったターンの指示が、未実装のままなら、済みにし忘れを聞くマークを残す。Stop の差し戻しは増やさない。"""
    path = directives.state_path(str(session_id or ""))
    if not path.is_file():
        return
    st = directives.load(path)
    head = user[:directives.MAX_LEN]
    for e in reversed(st["entries"]):
        if e["t"] == head and not directives.is_done(e):
            if not e.get("asked"):
                e["asked"] = True
                st["ask"] = e.get("n", 0)
                directives.save(path, st)
            return


def state_dir() -> Path:
    base = os.environ.get("FOLLOW_INSTRUCTIONS_STATE")
    return Path(base) if base else Path.home() / ".claude" / "state" / "follow-instructions"


def stats(days: int) -> int:
    """この days 日に差し戻した数を、種類ごとに 1 行で出す。"""
    since = time.time() - days * 86400
    n = {"a": 0, "b": 0, "c": 0}
    try:
        rows = (state_dir() / "do_gate.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        rows = []
    for line in rows:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("kind") in n and isinstance(r.get("ts"), (int, float)) and r["ts"] >= since:
            n[r["kind"]] += 1
    print(f"do_gate: この {days} 日の差し戻し a {n['a']} / b {n['b']} / c {n['c']}（合計 {sum(n.values())}）")
    return 0


def cli(argv: list) -> int:
    ap = argparse.ArgumentParser(description="do_gate.py が差し戻した数を読む")
    ap.add_argument("--stats", action="store_true", required=True, help="種類（a、b、c）ごとの数を 1 行で出す")
    ap.add_argument("--days", type=int, default=7, help="数える日数（デフォルトは 7）")
    return stats(ap.parse_args(argv).days)


def record(session_id, kind: str, hit: str) -> None:
    root = state_dir()
    try:
        root.mkdir(parents=True, exist_ok=True)
        row = {"ts": int(time.time()), "session": re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))[:40], "kind": kind, "hit": hit}
        with open(root / "do_gate.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 数は目安。書けなくても差し戻しは出す


def main() -> int:
    if os.environ.get("DO_GATE_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(d, dict) or d.get("stop_hook_active"):
        return 0
    path = d.get("transcript_path")
    if not path or not os.path.isfile(path):
        return 0
    try:
        import directives
        st = scan(path)
    except (ImportError, OSError):
        return 0  # directives.py の無いリポジトリでは、指示の見分けが無い
    user = re.sub(r"\s+", " ", st["user"]).strip()
    last = d.get("last_assistant_message")
    last = last if isinstance(last, str) else ""
    # 記録は遅れて書かれるので、最後の返答は入力からも読む。同じ文が両方にあっても、形を探すだけなので困らない
    said = "\n".join(st["texts"] + [last])
    if not user or BLOCKED_LINE.search(said):
        return 0
    instructed = directives.classify(user)[0] or directives.count_directives(user) > 0
    pointed = pointed_out(user, directives.CORRECTION)
    done, records = traces(st)
    only_records = bool(records) and not done
    if only_records and record_asked(user, records):
        done, only_records = True, False  # 記録を頼まれたターンは、記録が実装
    hits = []
    if instructed:
        phrase = deferred("\n".join(st["reply"] + [last]))
        if phrase:
            hits.append(("a", phrase, f"「{phrase}」"))
        word = IMPL.search(user)
        if only_records and not NOT_DONE.search(said):
            hits.append(("b", "記録だけ", f"「{user[:30]}」に、記録への書き込みしか無い"))
        elif word and not done and not NOT_DONE.search(said):
            hits.append(("b", word.group(0), f"「{user[:30]}」に実装の跡が無い"))
    if pointed and not done:
        hits.append(("c", pointed, ""))
    if not hits:
        if instructed and done:
            mark_open(directives, d.get("session_id"), user)
        return 0
    for kind, hit, _ in hits:
        record(d.get("session_id"), kind, hit)
    where = "。".join(w for _, _, w in hits if w)
    parts = []
    if any(k == "c" for k, _, _ in hits):
        parts.append("指摘を直していない（認める・説明する・記録するだけで終えている）。")
    if where:
        parts.append(f"指示されたことを、記録や放置で終えている（{where}）。")
    now = "今直して実装する" if len(parts) == 2 else ("今実装する" if where else "今直す")
    print("".join(parts) + f"{now}。{FIX}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]) if len(sys.argv) > 1 else main())
