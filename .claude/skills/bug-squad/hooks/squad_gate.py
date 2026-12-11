#!/usr/bin/env python3
"""Stop フック: 担当の無い致命的・重いバグと、Issue の無いバグが帳簿にあるのに、そのまま作業を進めて終えるのを差し戻す。

ユーザーの決まり: 不具合やバグの直しは確実に、そしてスピードで。一事象につき一人の担当を着けて直させる。不具合やバグは Issue に残す。
帳簿に書いただけでは、担当が着かないまま次のターンへ進む。担当の無い件が残っている間は、立てるまで作業を終えさせない。
担当の名前を書いただけでも、直らない。期限（squad.py の LIMIT_HOURS）を過ぎても状態が進まない担当は、止まっている物として、担当の無い物と同じに扱う。
帳簿にだけ書いたバグは、GitHub の画面から見えにくい。Issue の無い件が残っている間は、Issue に残すまで作業を終えさせない。

担当で差し戻すのは、次が全部そろったとき。
  1. 帳簿（docs/reports/bugs.md）に、重さが致命的か重いで、担当の欄が空の未修正・修正中の節か、担当が止まっている節がある（squad.py の missing）
  2. このターンに、作業をした呼び出しがある。リポジトリの中の編集（Edit、Write、MultiEdit、NotebookEdit）、帳簿の書き込み
     （bugs.py の --add と --set）、git の commit・push・merge のどれかで、成功した物だけ数える。読むだけのターン（問いへの答え、
     validate の無害な入力）は止めない。止めると、担当と関係の無い問いにも毎回差し戻しが付き、hooks-smoke.py も帳簿の中身で落ちる
  3. このターンに、その節の番号を入れた Agent（Task）か create_session の呼び出しが無い（成功した呼び出しだけ数える）
  4. 返答に「🔵 担当: <着けない理由>」か、bug-first の「🔵 バグ: <理由>」の行が無い
  5. bug-first の bug_gate.py が、このターンを差し戻さない（同じターンに 2 行出さない。そのときは bug_gate.py の 1 行に任せる）
  6. 親から分けた子のセッションではない（担当とほかの子のプロンプトには「セッションやルーティンを作らない」がある）
Issue で差し戻すのは、上の 2・5・6 に加えて、次が全部そろったとき。担当の差し戻しと同じターンなら、1 行にまとめて出す
（Stop のフックをもう 1 本足すと、同じターンに 2 行が出て、会話の記録をもう 1 回読む時間もかかる）。
  a. 帳簿に、状態が修正済みでも対象外でもなく、Issue の無い節がある（「Issue」の欄も、「知った所」の `Issue #N` も無い。重さは問わない）
  b. このターンに、Issue を作る呼び出し（auto-dev の issues.py file、bugs.py --add）が成功していない
  c. 返答に「❌ できない…」か「❌ Issue: 作れない（<理由>）」で始まる行が無い
  d. そのリポジトリの Issue が切られている（has_issues が false）と、issues.py file が記録していない。origin から owner/repo を取れる
フックの中ではネットワークを使わない。読むのは、帳簿、issues.py の記録のファイル、会話の記録だけ。
stop_hook_active なら通す。帳簿、bug-first、common-sense（会話の記録の読み手）のどれかが無いリポジトリでは何もしない。
auto-dev の issues.py が無いリポジトリでは、Issue は見ない（作るツールが無い）。

環境変数:
  BUG_SQUAD_OFF=1   止める（ユーザーが自分の手で入れます）
  BUG_ISSUE_OFF=1   Issue の差し戻しだけを止める（ユーザーが自分の手で入れます）
"""

import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE.parent.parent / "bug-first" / "hooks"))
sys.path.insert(0, str(HERE.parent.parent / "auto-dev" / "scripts"))

ESCAPE = re.compile(r"^\s*[❕🔵❗!✅❌🟡]\s*(?:担当|バグ)[:：]\s*\S", re.MULTILINE)
LAUNCH = re.compile(r"^(?:Agent|Task)$|create_session$")
CHILD = re.compile(r"セッションやルーティンを作らない|親のセッションから分けた")
GIT_WRITE = re.compile(r"\bgit\b[^\n;|&]*?\s(?:commit|push|merge)\b")
ISSUE_ESCAPE = re.compile(r"^\s*❌\s*(?:できない|Issue[:：]\s*作れない)", re.MULTILINE)
FILE_CMD = re.compile(r"issues\.py\b[^\n;|&]*\sfile\b|bugs\.py\b[^\n;|&]*\s--add\b")


def worked(turn: dict, root: Path, bug_gate) -> bool:
    """このターンに作業をしたか。リポジトリの中の編集、帳簿の書き込み、git の commit・push・merge の、成功した呼び出しで見る。"""
    for c in turn["calls"]:
        if not bug_gate.done(turn, c):
            continue
        if c["name"] in bug_gate.EDIT_TOOLS:
            if bug_gate.inside(root, str(c["input"].get("file_path") or c["input"].get("notebook_path") or "")) is not None:
                return True
        elif c["name"] == "Bash":
            cmd = str(c["input"].get("command", ""))
            if bug_gate.LEDGER_EDIT.search(cmd) or GIT_WRITE.search(cmd):
                return True
    return False


def launched(turn: dict, need: list, call_text, done) -> set:
    """このターンに担当を立てた節の番号。呼び出しの入力（プロンプト、説明）に番号がある物だけ数える。"""
    got = set()
    for c in turn["calls"]:
        if not LAUNCH.search(c["name"]) or not done(turn, c):
            continue
        text = call_text(c)
        got.update(b["id"] for b in need if re.search(rf"(?<![\w-]){re.escape(b['id'])}(?!\d)", text))
    return got


def issue_tool(rows: list, root: Path):
    """Issue を見るときのツール（auto-dev の issues.py）。見ないとき（止めてある、ツールが無い、Issue の無い節が無い、
    GitHub のリポジトリが分からない、Issue が切られている）は None。"""
    if os.environ.get("BUG_ISSUE_OFF") == "1" or not rows:
        return None
    try:
        import issues
    except ImportError:
        return None
    try:
        repo = issues.guess_repo(root)
        return issues if repo and not issues.issues_off(repo) else None
    except (AttributeError, OSError):
        return None  # 古い issues.py（file の無い版）。作るツールが無いので、見ない


def filed(turn: dict, issues, done) -> bool:
    """このターンに、Issue を作る呼び出しが成功したか。作った・既にあった物を帳簿に書いた、の文が結果にある物だけ数える。"""
    ok = re.compile(rf"Issue #\d+ {re.escape(issues.MADE)}|既にある Issue #\d+[^\n]*{re.escape(issues.LINKED)}")
    for c in turn["calls"]:
        if (c["name"] == "Bash" and FILE_CMD.search(str(c["input"].get("command", ""))) and done(turn, c)
                and ok.search(turn["results"][c["id"]]["text"])):
            return True
    return False


def main() -> int:
    if os.environ.get("BUG_SQUAD_OFF") == "1":
        return 0
    try:
        import _bf
        import bug_gate
        import squad
    except ImportError:
        return 0  # bug-first が無いリポジトリでは、帳簿の形が分からない
    if squad.bugs is None:
        return 0
    d = _bf.read_event()
    path = d.get("transcript_path")
    if d.get("stop_hook_active") or not path or not os.path.isfile(path):
        return 0
    root = Path.cwd()  # 起動役（run.sh）がリポジトリの根に移してから動かす
    rows = squad.load(root)
    need = squad.missing(rows)
    issue_of = getattr(squad.bugs, "issue_of", None)
    lack = [b for b in rows if squad.bugs.is_open(b) and not issue_of(b)[0]] if issue_of else []
    issues = issue_tool(lack, root)
    if not need and issues is None:
        return 0
    cs = _bf.cs()
    if cs is None:
        return 0
    try:
        turns = cs.last_turns(path, 1)
    except OSError:
        return 0
    if not turns:
        return 0
    turn = turns[-1]
    if CHILD.search(turn["prompt"]) or not worked(turn, root, bug_gate):
        return 0
    last = d.get("last_assistant_message")
    said = "\n".join(t for _, t in turn["texts"]) + "\n" + (last if isinstance(last, str) else "")
    fatal = _bf.bugs.blocking_fatal(_bf.ledger_bugs(root))
    if fatal and not _bf.off() and bug_gate.other_edits(turn, root, fatal, cs.call_text):
        return 0  # bug_gate.py が差し戻すターン
    rest = []
    if need and not ESCAPE.search(said):
        rest = [b for b in need if b["id"] not in launched(turn, need, cs.call_text, bug_gate.done)]
    if issues is None or ISSUE_ESCAPE.search(said) or filed(turn, issues, bug_gate.done):
        lack = []
    say = []
    if rest:
        more = f" ほか {len(rest) - 1} 件" if len(rest) > 1 else ""
        kind = "致命的な" if rest[0]["重さ"].startswith("致命的") else "重い"
        what = "担当が止まっている" if squad.stalled(rest[0]) else "担当の無い"
        say.append(f"{what}{kind}バグ（{_bf.short(rest[0])}{more}）が帳簿にある。squad.py --prompts の 1 件 1 本を Agent（run_in_background、"
                   "isolation: worktree）で立てて --assign で帳簿に書くか（立て済みなら --assign だけ）、「🔵 担当: <着けない理由>」を 1 行足す（bug-squad）")
    if lack:
        more = f" ほか {len(lack) - 1} 件" if len(lack) > 1 else ""
        say.append(f"Issue の無いバグ（{_bf.short(lack[0])}{more}）が帳簿にある。python3 .claude/skills/auto-dev/scripts/issues.py file --all で Issue に残すか、"
                   "作れないときは「❌ Issue: 作れない（<理由>）」を 1 行足す（bug-first）")
    if not say:
        return 0
    print("。".join(say), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
