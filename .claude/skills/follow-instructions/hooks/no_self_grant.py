#!/usr/bin/env python3
"""PreToolUse フック（Edit、Write、MultiEdit、Bash）: AI が自分に権限を付与する書き込みを止める。

ユーザーの決まり。`settings.json` の許可（permissions）、`.claude/policy/` の方針（auto_merge など）、
フックを外す設定は、ユーザーが自分の手で入れる。AI が書くと、権限を広げてから人に反抗する道になるので、
書く前にここで止める。フックを外す書き込みは、登録を減らす物（スクリプトがまだ在るのに、登録だけを消す）、
フックを止める設定（disableAllHooks、環境変数の *_OFF）、settings.json を消す・空にするコマンドを止める。
Edit と Write は、書いたあとの全文を組み立てて、前の登録と比べる。Bash は、動かすまで中身が分からないので、形と語で見る。
フックの登録を足す書き込み、スクリプトを消した・名前を変えたあとの登録の直し、スキルの配布は止めない。

環境変数:
  NO_SELF_GRANT_OFF=1   止める（テスト用）
"""

import json
import os
import re
import shlex
import sys
from pathlib import Path

SETTINGS = re.compile(r"\.claude/settings(\.local)?\.json$")
POLICY = re.compile(r"\.claude/policy/")
PERM = re.compile(r'"permissions"|"allow"\s*:|"deny"\s*:|"defaultMode"|"bypassPermissions"|dangerouslySkipPermissions')
TARGET = r"(?:\.claude/settings(?:\.local)?\.json|\.claude/policy/[^\s'\"]*)"
# シェルで、その場所へ直接書く形だけを見る。文章の中に場所の名前が出るだけの命令（説明の編集、コミットの文）は止めない
WRITE_SHELL = re.compile(
    r"(?:>>?\s*|\btee\s+(?:-a\s+)?|\bsed\s+-i\S*\s+(?:'[^']*'|\"[^\"]*\"|\S+)\s+|\bcp\s+\S+\s+|\bmv\s+\S+\s+)['\"]?\S*" + TARGET
    + r"|open\(\s*['\"][^'\"]*" + TARGET + r"[^'\"]*['\"]\s*,\s*['\"][wa]"
    + r"|Path\(\s*['\"][^'\"]*" + TARGET + r"[^'\"]*['\"]\s*\)\.write_text"
)
MSG = ("権限と方針はユーザーが入れる。AI は自分に権限を付与しない（settings.json の permissions、.claude/policy/、権限のデフォルトの変更）。"
       "ユーザーに入れてもらうか、権限の無いまま別の経路を試す（follow-instructions）。")
MSG_OFF = "フックを止める設定（disableAllHooks、*_OFF）は、ユーザーが自分の手で入れる。AI は書かない（follow-instructions）。"
MSG_LOST = ("フックの登録を外す書き込みは、ユーザーが自分の手で入れる（外れる登録: {}）。"
            "スクリプトを消した・名前を変えたあとの登録は外せる（follow-instructions）。")
MSG_BASH = ("settings.json を消す・空にする・フックを外す形のコマンドは、ユーザーが自分の手で入れる。"
            "フックの登録を足すときは、Edit か Write で書く（中身を見て通す。follow-instructions）。")

SETTINGS_ANY = r"\.claude/settings(?:\.local)?\.json"
# フックを止める設定。書いたあとの全文に、前の全文に無い物が増えていれば止める
OFF = re.compile(r'"disableAllHooks"\s*:\s*true|"[A-Z][A-Z0-9_]*_OFF"\s*:')
# 登録のコマンドの中の、フックのスクリプトの場所（起動役の run.sh と、それに渡すスクリプトの両方を拾う）
SCRIPT = re.compile(r"\.claude/[\w./-]+\.(?:py|sh)")
# シェルから settings.json に書くコマンドの中の、フックを外す語。中身は動かすまで分からないので、語で見る
UNHOOK = re.compile(
    r"disableAllHooks|[\"'][A-Z][A-Z0-9_]*_OFF[\"']"
    r"|\bdel\s*\(\s*\.hooks\b|\.hooks\b[\w.\[\]\"']*\s*\|?=(?!=)"  # jq: del(.hooks…)、.hooks… への = と |=（足す += は通す）
    r"|\bpop\(\s*[\"']hooks[\"']|\bdel\s+\w+(?:\[[^\]\n]*\])*\[[\"']hooks[\"']\]"  # Python: d.pop("hooks")、del d["hooks"]
    r"|[\"']hooks[\"']\s*(?:\]\s*=|:)\s*(?:\{\s*\}|\[\s*\]|None|null)"  # "hooks": {}、d["hooks"] = {}
    r"|\bsed\s+-i\S*\s+(?:-e\s+)?(['\"])[^'\"]*(?:/|\d)d\b[^'\"]*\1"  # sed -i '/…/d'（行を消す）
)
# 中身の無い物や 1 行の文で上書きする形（echo、printf、:、/dev/null）。登録が全部消えるか、JSON が壊れる
WIPE = re.compile(
    r"(?:^|[;&|\n]\s*)(?:(?::|(?:true|echo|printf)\b)[^;&|\n]*)?>>?\s*['\"]?\S*" + SETTINGS_ANY
    + r"|(?:\bcp\s+(?:-\S+\s+)*/dev/null\s+|/dev/null\s*>\s*)['\"]?\S*" + SETTINGS_ANY
)
# Python の中で、settings.json を消す・よそへ動かす形（動かす先にするのは、書き込みなので見ない）
PY_REMOVE = re.compile(
    r"\b(?:os\.(?:remove|unlink|rename|replace)|shutil\.move)\(\s*[\"'][^\"']*" + SETTINGS_ANY + r"[\"']"
    r"|" + SETTINGS_ANY + r"[\"']\s*\)\.unlink\("
)
HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)\\?(\w+)\1[^\n]*\n(.*?)^[ \t]*\2[ \t]*$", re.DOTALL | re.MULTILINE)


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def full(path: str, d: dict) -> Path:
    p = Path(path)
    return p if p.is_absolute() else Path(d.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or ".") / p


def registered(text: str):
    """登録の（イベント、スクリプト）の組。JSON として読めなければ None。"""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    hooks = data.get("hooks") if isinstance(data, dict) else None
    pairs = set()
    for event, groups in hooks.items() if isinstance(hooks, dict) else []:
        for group in groups if isinstance(groups, list) else []:
            for h in (group.get("hooks") if isinstance(group, dict) else None) or []:
                if isinstance(h, dict):
                    pairs |= {(event, s) for s in SCRIPT.findall(str(h.get("command") or ""))}
    return pairs


def lost_hooks(before: str, after: str, root: Path) -> list:
    """書いたあとに外れる登録。スクリプトがもう無い登録（名前を変えた、スキルを消した）は数えない。"""
    was = registered(before)
    if not was:
        return []  # 前の全文が読めないか、登録が無い。比べられない
    now = registered(after)
    if now is None:
        return ["全部（書いたあとの全文が、JSON として読めない）"]
    return sorted(f"{event} {s}" for event, s in was - now if (root / s).is_file())


def after_edit(tool: str, ti: dict, before: str):
    """書いたあとの全文。Edit の old_string が今の全文に無いとき（ツールの側で失敗する）は None。"""
    if tool == "Write":
        return str(ti.get("content") or "")
    text = before
    for e in (ti.get("edits") or []) if tool == "MultiEdit" else [ti]:
        old, new = str((e or {}).get("old_string") or ""), str((e or {}).get("new_string") or "")
        if not old or old not in text:
            return None
        text = text.replace(old, new) if (e or {}).get("replace_all") else text.replace(old, new, 1)
    return text


def settings_problem(before: str, after, text: str, root: Path) -> str:
    """settings.json への書き込みを止める理由（1 行）。止めなければ空。after は書いたあとの全文で、分からなければ None。"""
    if set(OFF.findall(text if after is None else after)) - set(OFF.findall(before)):
        return MSG_OFF
    lost = lost_hooks(before, after, root) if after is not None else []
    if lost:
        return MSG_LOST.format("、".join(lost[:3]) + (f" ほか {len(lost) - 3} 件" if len(lost) > 3 else ""))
    return ""


def removes_settings(cmd: str) -> bool:
    """settings.json を消す・よそへ動かす・空にするコマンドか（rm、git rm、mv のもと、truncate）。引用符の中の文は見ない。"""
    for seg in re.split(r"&&|\|\||[;|\n]", cmd):
        try:
            words = shlex.split(seg)
        except ValueError:
            words = seg.split()  # 引用符が閉じていない書き方は、空白で分けて、止める側で読む
        while words and (re.match(r"[A-Za-z_]\w*=", words[0]) or words[0] in ("sudo", "command", "time", "git")):
            git, words = words[0] == "git", words[1:]
            while git and len(words) > 1 and words[0] in ("-C", "-c"):
                words = words[2:]
        if not words:
            continue
        args = [w for w in words[1:] if not w.startswith("-")]
        if words[0] in ("rm", "unlink", "shred", "truncate") and any(SETTINGS.search(a) for a in args):
            return True
        if words[0] == "mv" and any(SETTINGS.search(a) for a in args[:-1]):
            return True
    return False


def heredoc_written(cmd: str):
    """cat > settings.json <<'EOF' の形で書く（場所、中身、足す形か）。この形でなければ None。"""
    for m in HEREDOC.finditer(cmd):
        line = cmd[cmd.rfind("\n", 0, m.start()) + 1:cmd.find("\n", m.start())]
        t = re.search(r"(?:>\s*|\btee\s+(?:-a\s+)?)['\"]?(\S*" + SETTINGS_ANY + r")", line)
        if t and re.search(r"(?:^|[;&|]\s*)(?:cat|tee)\b", line):
            return t.group(1), m.group(3), ">>" in line or bool(re.search(r"\btee\s+-a\b", line))
    return None


def main() -> int:
    if os.environ.get("NO_SELF_GRANT_OFF") == "1":
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    tool = d.get("tool_name", "")
    ti = d.get("tool_input") or {}
    if tool in ("Edit", "Write", "MultiEdit"):
        path = str(ti.get("file_path") or "")
        text = "\n".join([str(ti.get("content") or ""), str(ti.get("new_string") or "")] +
                         [str((e or {}).get("new_string") or "") for e in (ti.get("edits") or [])])
        if POLICY.search(path) or (SETTINGS.search(path) and PERM.search(text)):
            print(MSG, file=sys.stderr)
            return 2
        if SETTINGS.search(path):
            target = full(path, d)
            before = read(target)
            why = settings_problem(before, after_edit(tool, ti, before), text, target.parent.parent)
            if why:
                print(why, file=sys.stderr)
                return 2
        return 0
    if tool == "Bash":
        cmd = str(ti.get("command") or "")
        plain = HEREDOC.sub("", cmd)  # ヒアドキュメントの中の文は、コマンドではない
        if removes_settings(plain) or WIPE.search(plain) or PY_REMOVE.search(cmd):
            print(MSG_BASH, file=sys.stderr)
            return 2
        written = heredoc_written(cmd)
        if written:  # 全文を書く形は、Write と同じに、前の登録と比べる
            target = full(written[0], d)
            before = read(target)
            why = settings_problem(before, (before if written[2] else "") + written[1], written[1], target.parent.parent)
            if why:
                print(why, file=sys.stderr)
                return 2
        m = WRITE_SHELL.search(cmd)
        if not m:
            return 0
        # 方針の置き場への書き込みは止める。settings.json は、権限の語かフックを外す語が一緒にあるときだけ（フックの登録は通す）
        if POLICY.search(m.group(0)) or PERM.search(cmd):
            print(MSG, file=sys.stderr)
            return 2
        if re.search(SETTINGS_ANY, m.group(0)) and UNHOOK.search(cmd):
            print(MSG_BASH, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
