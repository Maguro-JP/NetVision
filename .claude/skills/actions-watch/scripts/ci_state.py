#!/usr/bin/env python3
"""GitHub Actions の通知を、会話の記録（transcript）から読み取る部品。

ユーザーの決まり: GitHub Actions は必ず通知させ、通知を受け取る。終わっていないのに確認することも、終わっているのに
確認しないことも無くす。そのために、フックが「どの PR の、どの head の Actions が、終わったか・落ちたか」を
会話の記録から機械で読む。通知は webhook の文（kind="check_suite.completed" と "head_sha"、"pr"）として
ユーザーの発言か ReadNotifications の結果に入るので、両方を同じ形で拾う。

使い方: ci_state.py <transcript.jsonl> [--pr Owner/Repo#N]   読み取った通知の一覧と、PR ごとの最後の状態を出す
"""

import json
import os
import re
import shlex
import subprocess
import sys

# 通知の中の目印。kind のあとに head_sha と pr が続く（間に説明の文が挟まる）
# 記録の中では引用符が \" に化け、json.dumps の形で : のあとに空白が入ることもあるので、どちらも受ける
Q = r'\\?"'
# 通知の本文は、その通知の終わり（</event>）と次の通知の kind= をまたがない。head_sha の無い通知（ready_for_review など）が、
# 次の通知の head_sha を自分の物として取り込み、完了の通知を「動いている」と読ませるのを避ける
EVENT = re.compile(r'kind=' + Q + r'(?P<kind>[a-z_]+\.[a-z_]+)' + Q + r'(?P<body>(?:(?!</event>|kind=).){0,2500}?)' + Q + r'head_sha' + Q + r':\s*' + Q + r'(?P<sha>[0-9a-f]{7,40})' + Q
                   + r'(?P<tail>.{0,300}?)' + Q + r'pr' + Q + r':\s*' + Q + r'(?P<pr>[\w.-]+/[\w.-]+#\d+)' + Q, re.S)
CONCLUSION = re.compile(Q + r'conclusion' + Q + r':\s*' + Q + r'(?P<c>[a-z_]+)' + Q)
FAILED = {"failure", "timed_out", "action_required", "startup_failure", "stale", "cancelled"}
DONE_KINDS = {"check_suite.completed", "workflow_run.completed"}
PUSH = re.compile(r"\bgit\s+push\b|\bgh\s+pr\s+create\b")
# PreToolUse のフックに止められた呼び出しの結果。is_error が付かない形でも文に出る
BLOCKED_RESULT = re.compile(r"hook error|PreToolUse[^\n]{0,40}(?:blocked|denied|returned)|blocking hook", re.I)
PUSH_TOOLS = ("push_files", "create_or_update_file", "create_pull_request", "update_pull_request_branch", "merge_pull_request")
# GitHub の MCP が使えないときの経路（gh api）。引用の中は文章なので外してから読む。-f などの値があれば、方法の既定は POST
QUOTED = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
GH_API = re.compile(r"\bgh\s+api\b[^\n;|&]*")
API_PULLS = re.compile(r"repos/([\w.-]+)/([\w.-]+)/pulls(?:/(\d+)(/merge)?)?(?![\w/])")
METHOD = re.compile(r"(?:-X|--method)[\s=]+([A-Za-z]+)")
FIELDS = re.compile(r"(?:^|\s)(?:-f|-F|--field|--raw-field|--input)(?=\s|=|$)")


# 落ちた precheck を知って出すときに、コマンドの末尾に書く注記（# precheck 94/95）
ACK = re.compile(r"#\s*precheck\s+(\d+/\d+)(?!\d)")


# gh api のオプションのうち、次の語を値に取る物（値を、行き先の語と取り違えない）
FIELD_FLAGS = ("-f", "--raw-field", "-F", "--field", "--input")
VALUE_FLAGS = FIELD_FLAGS + ("-X", "--method", "-H", "--header", "-q", "--jq", "-t", "--template", "--hostname", "--cache", "-p", "--preview")
MERGE_PATH = re.compile(r"/pulls/[^/\s]+/merge(?![\w/])")


def _call(raw: str):
    """gh api の 1 回の呼び出し（引用を残した文）を語に分けて (方法, 行き先)。語に分けられないとき（引用が閉じていない）は None。
    方法は -X PUT、-XPUT、--method=PUT、-X "PUT" のどれでも読む。行き先は、オプションでもオプションの値でもない最初の語で、
    引用していても読む（読まないと、gh api -X PUT "repos/…/merge" や -XPUT がマージに見えず、判定なしで通る）。"""
    try:
        words = shlex.split(raw)
    except ValueError:
        return None
    method, endpoint, fields = "", "", False
    it = iter(words[2:])
    for w in it:
        if w in ("-X", "--method"):
            method = next(it, "")
        elif w.startswith("--method="):
            method = w[len("--method="):]
        elif w.startswith("-X") and len(w) > 2:
            method = w[2:].lstrip("=")
        elif w in FIELD_FLAGS:
            fields = True
            next(it, None)
        elif w.startswith(("--raw-field=", "--field=", "--input=")) or (w[:2] in ("-f", "-F") and len(w) > 2):
            fields = True
        elif w in VALUE_FLAGS:
            next(it, None)
        elif not w.startswith("-") and not endpoint:
            endpoint = w
    return method.upper() or ("POST" if fields else "GET"), endpoint


def _calls(cmd: str) -> list:
    """コマンドの中の gh api の呼び出しごとに、方法（method）、引用を外して戻した本文（part）、--jq の値（jq）、出力を読めない形か（unreadable）、
    行き先（endpoint）、その呼び出しより前の文（before。引用の中は伏せてある）。引用の中の gh api は文章なので、呼び出しに数えない。"""
    saved = []

    def keep(m):
        saved.append(m.group(0))
        return f"\x00{len(saved) - 1}\x00"

    def back(text: str, quotes: bool = False) -> str:
        return re.sub(r"\x00(\d+)\x00", lambda x: saved[int(x.group(1))] if quotes else saved[int(x.group(1))][1:-1], text)

    hidden = QUOTED.sub(keep, cmd)
    out = []
    for seg in GH_API.finditer(hidden):
        part = seg.group(0)
        call = _call(back(part, quotes=True))
        if call:
            method, endpoint = call
        else:  # 語に分けられない。今までどおり、引用の外の文から方法と行き先を探す
            m = METHOD.search(part)
            method, endpoint = (m.group(1).upper() if m else ("POST" if FIELDS.search(part) else "GET")), part
        j = JQ.search(part)
        out.append({"method": method, "part": back(part), "jq": back(j.group(1)).strip() if j else None, "unreadable": bool(TEMPLATE.search(part)),
                    "endpoint": endpoint, "before": hidden[:seg.start()]})
    return out


# マージの予約（auto-merge）。GitHub が、あとで自分でマージするので、マージと同じに判定する（通った通知を読む前に予約すると、結果を読まないままマージされる）
API_AUTO = re.compile(r"repos/([\w.-]+)/([\w.-]+)/pulls/(\d+)/ccr/auto_merge(?![\w/])")
AUTO_PATH = re.compile(r"/pulls/[^/\s]+/ccr/auto_merge(?![\w/])")
NOT_A_RESERVE = ("GET", "DELETE")  # 予約の様子を読む呼び出しと、予約を取り消す呼び出し


def _merge_of(call: dict):
    """その呼び出しが PR のマージ（PUT …/pulls/<番号>/merge）か、マージの予約（…/pulls/<番号>/ccr/auto_merge への、読み取りでも取り消しでもない呼び出し）なら、
    行き先の一致（1〜3 番目の組が owner、repo、番号）。違えば None。"""
    p = API_PULLS.search(call["endpoint"])
    if call["method"] == "PUT" and p and p.group(3) and p.group(4):
        return p
    a = API_AUTO.search(call["endpoint"])
    return a if a and call["method"] not in NOT_A_RESERVE else None


def gh_api_pr(cmd: str):
    """gh api の PR の作成かマージ（予約を含む）。("create_pull_request" か "merge_pull_request", owner, repo, 番号) か None。"""
    for c in _calls(cmd):
        m = _merge_of(c)
        if m:
            return "merge_pull_request", m.group(1), m.group(2), m.group(3)
        p = API_PULLS.search(c["endpoint"])
        if p and not p.group(3) and c["method"] == "POST":
            return "create_pull_request", p.group(1), p.group(2), ""
    return None


def vague_merge(cmd: str) -> bool:
    """gh api の PUT で、行き先が …/pulls/<何か>/merge なのに、リポジトリか番号を読めない書き方（{owner}/{repo}、変数）か。マージの予約の行き先も同じに見る。
    読めないと、どの PR のマージか分からず、判定なしで通る。マージしたかを見るだけの GET は入れない。"""
    return any(((c["method"] == "PUT" and MERGE_PATH.search(c["endpoint"])) or (c["method"] not in NOT_A_RESERVE and AUTO_PATH.search(c["endpoint"])))
               and not _merge_of(c) for c in _calls(cmd))


def writes_before_merge(cmd: str) -> bool:
    """同じコマンドの中で、マージの呼び出しより前に、push かほかの書き込み（gh api の GET でない呼び出し）があるか。
    あると、フックが判定したあとに PR の先頭が変わり、通知の無い先頭がマージされる。マージのあとの push と、引用の中の語は数えない。"""
    for c in _calls(cmd):
        if _merge_of(c):
            return bool(PUSH.search(c["before"]))
        if c["method"] != "GET":
            return True
    return False


# 手元の端末の形（gh pr merge）。クラウドのセッションでは GraphQL が断られて動かないが、手元では動くので、gh api のマージと同じに判定する
GH_PR_MERGE = re.compile(r"\bgh\s+pr\s+merge\b[^\n;|&]*")
PR_URL = re.compile(r"https?://[^/\s]+/([\w.-]+)/([\w.-]+)/pull/(\d+)(?:[/?#].*)?")
# gh pr merge のオプションのうち、次の語を値に取る物（値を、PR の番号と取り違えない。gh 2.89.0 の gh pr merge --help）
PR_MERGE_VALUE_FLAGS = ("-R", "--repo", "-A", "--author-email", "-b", "--body", "-F", "--body-file", "-t", "--subject", "--match-head-commit")
PR_MERGE_NOT_A_MERGE = ("--help", "--disable-auto")
# ヒアドキュメントの中身は、ファイルに書く文なので読まない（文書に書いた例の gh pr merge <n> を、マージとして止めない）。シェルに渡す物は、動くので読む
HEREDOC = re.compile(r"((?<!<)<<-?[ \t]*(['\"]?)\\?(\w+)\2[^\n]*)\n.*?^[ \t]*\3[ \t]*$", re.S | re.M)
SHELL_FED = re.compile(r"(?:^|[\s;&|(])(?:ba|da|z|k)?sh(?:[ \t]+-\w+)*[ \t]*$")


def _without_heredocs(cmd: str) -> str:
    def drop(m):
        line = cmd[:m.start()].rsplit("\n", 1)[-1]
        return m.group(0) if SHELL_FED.search(line) else m.group(1)
    return HEREDOC.sub(drop, cmd)


def gh_pr_merges(cmd: str) -> list:
    """コマンドの中の gh pr merge の呼び出しごとに {"repo", "number", "sha", "before"}。マージでない物（--help、予約を外す --disable-auto）は入れない。

    repo は、-R か PR の URL に書いてあれば owner/repo、無ければ空（呼ぶ側が、今の木の origin で補う）。number は、数字か PR の URL で書いてあればその番号で、
    書いていない形（今のブランチの PR）・ブランチの名前・変数なら空（どの PR か読めない）。sha は --match-head-commit の値。
    before は、その呼び出しより前の文（引用の中は伏せてある）。引用の中の語と、ファイルに書くヒアドキュメントの中身は、文章なので見ない。
    """
    saved = []

    def keep(m):
        saved.append(m.group(0))
        return f"\x00{len(saved) - 1}\x00"

    def back(text: str) -> str:
        return re.sub(r"\x00(\d+)\x00", lambda x: saved[int(x.group(1))], text)

    hidden = QUOTED.sub(keep, _without_heredocs(cmd))
    out = []
    for seg in GH_PR_MERGE.finditer(hidden):
        try:
            words = shlex.split(back(seg.group(0)))[3:]
        except ValueError:  # 引用が閉じていない。語に分けられないので、空白で分ける
            words = seg.group(0).split()[3:]
        repo = sha = ""
        targets, merge = [], True
        it = iter(words)
        for w in it:
            flag, eq, value = w.partition("=")
            if w in PR_MERGE_NOT_A_MERGE:
                merge = False
            elif flag in PR_MERGE_VALUE_FLAGS:
                value = value if eq else next(it, "")
                if flag in ("-R", "--repo"):
                    repo = value
                elif flag == "--match-head-commit":
                    sha = value
            elif w.startswith("-R") and not w.startswith("--"):
                repo = w[2:]
            elif not w.startswith("-"):
                targets.append(w)
        if not merge:
            continue
        first = targets[0] if targets else ""
        url = PR_URL.fullmatch(first)
        number = url.group(3) if url else first if first.isascii() and first.isdigit() else ""
        parts = [p for p in (f"{url.group(1)}/{url.group(2)}" if url and not repo else repo).split("/") if p]
        out.append({"repo": "/".join(parts[-2:]) if len(parts) >= 2 else "", "number": number,
                    "sha": sha if HEX.fullmatch(sha) else "", "before": hidden[:seg.start()]})
    return out


def writes_before_pr_merge(cmd: str) -> bool:
    """同じコマンドの中で、gh pr merge より前に、push かほかの書き込み（gh api の GET でない呼び出し）があるか。gh pr merge が 2 つ以上あるか。
    あると、フックが判定したあとに PR の先頭が変わるか、判定していない PR がマージされる。"""
    merges = gh_pr_merges(cmd)
    if not merges:
        return False
    before = merges[0]["before"]
    return len(merges) > 1 or bool(PUSH.search(before)) or any(c["method"] != "GET" for c in _calls(before))


# Actions の無いリポジトリの根拠は、書いた文ではなく、記録の中のツールの結果（head の commit の check-runs）で見る。
# 文の行は、同じ返答の中でマージの前に書いていなければ記録に無く、フックの差し戻しの文にも同じ語が入るので、それだけでは決められない
CHECK_RUNS = re.compile(r"repos/([\w.-]+)/([\w.-]+)/commits/([0-9a-f]{7,40})/check-runs(?![\w/])")
JQ = re.compile(r"(?:^|\s)(?:--jq|-q)[\s=]+(\S+)")
TEMPLATE = re.compile(r"(?:^|\s)(?:--template|-t|--include|-i)(?=\s|=|$)")
SHA_FIELD = re.compile(r"(?:^|\s)(?:-f|-F|--field|--raw-field)[\s=]+sha=([0-9a-f]{7,40})(?![\w$])")
HEX = re.compile(r"[0-9a-f]{7,40}")
CLEAR = {"success", "skipped"}  # これ以外の結論と、終わっていない check は、Actions が動いている・落ちた形として数える
# check の多い PR では、生の読みの出力が長く、会話の記録には一部だけが残るので読めない。短く読む形は、この 1 つだけを認める。
# 総数と並んだ行の数を比べられる形で、コマンドの全体が一致したときだけ読む（パイプや別の --jq で、落ちた check を隠した出力を根拠にしない）
SHORT_JQ = ".total_count, (.check_runs[] | [.name, .status, .conclusion] | @tsv)"
SHORT_READ = re.compile(r"gh api (['\"]?)repos/[\w.-]+/[\w.-]+/commits/[0-9a-f]{7,40}/check-runs\?per_page=100\1 --jq '" + re.escape(SHORT_JQ) + "'")
MERGED = re.compile(r'"merged"\s*:\s*true\b')


def _gh_api_segments(cmd: str):
    """gh api の呼び出しごとに (方法, 引用を戻した本文, --jq の値か None, 出力を読めない形か)。引用の中の gh api は文章なので見ない。"""
    for c in _calls(cmd):
        yield c["method"], c["part"], c["jq"], c["unreadable"]


def gh_api_reads(cmd: str):
    """gh api の GET のうち、マージの根拠になる読み取り。("check_runs", owner, repo, sha, jq) か ("pull", owner, repo, 番号, jq) の列。"""
    out = []
    for method, part, jq, unreadable in _gh_api_segments(cmd):
        if method != "GET" or unreadable:
            continue
        if c := CHECK_RUNS.search(part):
            out.append(("check_runs", c.group(1), c.group(2), c.group(3), jq))
        elif (p := API_PULLS.search(part)) and p.group(3) and not p.group(4):
            out.append(("pull", p.group(1), p.group(2), p.group(3), jq))
    return out


def merge_sha(cmd: str) -> str:
    """gh api のマージに付けた sha（-f sha=<sha>）。GitHub は head がこの sha と違えばマージを断るので、head の sha として使える。"""
    for c in _calls(cmd):
        if _merge_of(c) and (s := SHA_FIELD.search(c["part"])):
            return s.group(1)
    return ""


def only_merges(cmd: str) -> bool:
    """コマンドの中の書き込みが、gh api のマージ 1 つだけか。push や別の書き込みが並んでいれば、マージが失敗しても中身は変わりうる。"""
    return not PUSH.search(cmd) and sum(method != "GET" for method, *_ in _gh_api_segments(cmd)) == 1


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for x in content or []:
        if isinstance(x, dict):
            if x.get("type") == "text":
                parts.append(str(x.get("text", "")))
            elif x.get("type") == "tool_result":
                inner = x.get("content")
                parts.append(inner if isinstance(inner, str) else text_of(inner))
    return "\n".join(parts)


def failed_result(block: dict) -> bool:
    """tool_result が失敗か。エラーの印か、フックに止められた文なら失敗。"""
    return bool(block.get("is_error")) or bool(BLOCKED_RESULT.search(text_of([block])[:2000]))


def status_of(kind: str, block: str) -> str:
    """通知の 1 件を、通った・落ちた・動いている のどれかにする。"""
    m = CONCLUSION.search(block)
    c = m.group("c") if m else ""
    if c in FAILED:
        return "落ちた"
    if kind in DONE_KINDS:
        return "落ちた" if c in FAILED else "通った"
    if kind.endswith(".completed") and c in FAILED:
        return "落ちた"
    return "動いている"


def read(path: str) -> dict:
    """記録を 1 回だけ読み、(通知の列, 行ごとの出来事の列) を返す。

    出来事は、PR を作る・push する呼び出し（その後の Actions は古い）と、人の発言の位置（このターンの判定に使う）。
    止められた呼び出し（結果がエラー、フックの差し戻し）は、PR も push も起きていないので出来事に入れない。
    結果がまだ無い呼び出しは、起きたものとして残す。結果が出たかどうかは、出来事の done に入れる。
    texts は自分の返答の文（ツールの結果と考えた中身は入れない）、reads は gh api で読んだ check-runs と PR の head とその結果。
    """
    events, acts, users, texts, reads = [], [], [], [], []
    failed_ids, result_ids, outputs = set(), set(), {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if "head_sha" in line:
                for m in EVENT.finditer(line):
                    block = line[m.start():m.end() + 400]  # conclusion は pr の前にも後にも来る
                    events.append({"line": i, "kind": m.group("kind"), "sha": m.group("sha"), "pr": m.group("pr"), "status": status_of(m.group("kind"), block)})
            if '"type":"assistant"' in line or '"type": "assistant"' in line or '"tool_use"' in line:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("type") != "assistant":
                    continue
                for x in e.get("message", {}).get("content", []) or []:
                    if isinstance(x, dict) and x.get("type") == "text":
                        texts.append({"line": i, "text": str(x.get("text", ""))})
                    if isinstance(x, dict) and x.get("type") == "tool_use":
                        name = str(x.get("name", ""))
                        inp = x.get("input") or {}
                        cmd = str(inp.get("command", ""))
                        if name == "Bash" and ("check-runs" in cmd or "pulls/" in cmd):
                            for kind, owner, repo, ref, jq in gh_api_reads(cmd):
                                reads.append({"id": x.get("id"), "line": i, "kind": kind, "repo": f"{owner}/{repo}", "ref": ref, "jq": jq, "short": bool(SHORT_READ.fullmatch(cmd.strip()))})
                                outputs[x.get("id")] = None
                        api = gh_api_pr(cmd) if name == "Bash" else None
                        if api:
                            # gh api の作成とマージは、MCP の同じ呼び出しと同じ名前で残す（購読の見落としと、判定中のマージを数える所が同じに働く）
                            acts.append({"id": x.get("id"), "line": i, "tool": f"Bash:{api[0]}", "cmd": cmd[:200], "pr": f"{api[1]}/{api[2]}#{api[3]}", "ack": bool(ACK.search(cmd))})
                            if api[0] == "merge_pull_request" and only_merges(cmd):
                                acts[-1]["only_merge"] = True
                                outputs[x.get("id")] = None
                        elif any(t in name for t in PUSH_TOOLS) or (name == "Bash" and PUSH.search(cmd)):
                            acts.append({"id": x.get("id"), "line": i, "tool": name, "cmd": cmd[:200], "pr": f"{inp.get('owner', '')}/{inp.get('repo', '')}#{inp.get('pullNumber') or inp.get('pull_number') or ''}"})
            elif '"type":"user"' in line or '"type": "user"' in line:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("type") != "user":
                    continue
                c = e.get("message", {}).get("content", [])
                is_result = not isinstance(c, str) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c)
                if is_result:
                    failed_ids.update(x.get("tool_use_id") for x in c if isinstance(x, dict) and x.get("type") == "tool_result" and failed_result(x))
                    result_ids.update(x.get("tool_use_id") for x in c if isinstance(x, dict) and x.get("type") == "tool_result")
                    for x in c:
                        if isinstance(x, dict) and x.get("type") == "tool_result" and x.get("tool_use_id") in outputs:
                            outputs[x.get("tool_use_id")] = text_of([x])
                users.append({"line": i, "result": is_result, "text": text_of(c)[:4000]})
    acts = [dict(a, done=bool(a["id"] and a["id"] in result_ids)) for a in acts if not (a["id"] and a["id"] in failed_ids)]
    for a in acts:
        # 結果は出たのに "merged": true が無いマージ。後ろのパイプ（cut など）が成功すると、エラーの印が付かない
        a["not_merged"] = bool(a.get("only_merge") and a["done"] and not MERGED.search(outputs.get(a["id"]) or ""))
    # 結果の無い読み取り（判定と同じ返答に並べた物）と、失敗した読み取りは根拠にしない
    reads = [dict(r, text=outputs.get(r["id"])) for r in reads if r["id"] and outputs.get(r["id"]) is not None and r["id"] not in failed_ids]
    return {"events": events, "acts": acts, "users": users, "texts": texts, "reads": reads}


def same_pr(pr: str, pr_number: int, repo: str = "") -> bool:
    """記録の中の PR（Owner/Repo#N）が、その番号の、そのリポジトリの PR か。

    リポジトリは名前の全体で比べる。前方一致で比べると、名前の頭が同じ別のリポジトリ（Owner/Repo と Owner/Repo-web）の通知を、
    この PR の物として読み、通っていない PR のマージを通してしまう。大文字と小文字は、GitHub が区別しないので区別しない。
    リポジトリを言わない呼び出しと、リポジトリの分からない記録（owner か repo の無い呼び出し）は、番号だけで比べる。
    """
    name, _, number = pr.rpartition("#")
    return number == str(pr_number) and same_repo(name, repo)


def same_repo(name: str, repo: str) -> bool:
    """記録の中のリポジトリ（Owner/Repo）が、そのリポジトリか。どちらかが分からないときは、同じとして読む。"""
    owner, _, project = name.partition("/")
    if not repo or not owner or not project:
        return True
    return name.lower() == repo.lower()


# ブランチに push するツール。PR の番号を持たないので、番号では、どの PR への push かを決められない
BRANCH_PUSH_TOOLS = ("push_files", "create_or_update_file")


def branch_push(a: dict, repo: str) -> bool:
    """PR の番号の無い、そのリポジトリのブランチへの push か。どの PR か分からない Bash の push と同じに、push として数える。
    数えないと、通った通知のあとに中身を変えても、通知が古いと分からない。"""
    name, _, number = a["pr"].rpartition("#")
    return not number and any(t in a["tool"] for t in BRANCH_PUSH_TOOLS) and same_repo(name, repo)


def pushed_after(state: dict, line: int, pr_number: int, repo: str = "") -> bool:
    """その行より後ろに、その PR への push か作成があるか。どの PR か分からない Bash の push と、番号の無いブランチへの push も数える。
    別のリポジトリの同じ番号の PR への呼び出しは、この PR への push ではないので数えない。"""
    def after(a: dict) -> bool:
        if a["line"] <= line:
            return False
        same = same_pr(a["pr"], pr_number, repo)
        if same and "merge_pull_request" in a["tool"] and not a.get("done"):
            # この PR への、結果がまだ無いマージの呼び出し。マージの前のフックが判定している最中の呼び出し自身が、記録に入っていることがある。
            # まだ何も起きていないので、通知のあとの push に数えない（数えると、通った PR のマージが 1 回止まり、同じ呼び出しの 2 回目で通る）
            return False
        if a.get("not_merged"):
            # マージできていない呼び出しは、何も変えていない。数えると、通った通知があっても、そのあとのマージが全部止まる
            return False
        return same or a["tool"] == "Bash" or branch_push(a, repo)

    return any(after(a) for a in state["acts"])


def other_head(last: dict, sha: str) -> bool:
    """その通知が、マージする先頭（sha）とは別の先頭の物か。どちらかの先頭が分からなければ False（分からないことで止めない）。
    通った通知のあとに、記録に残らない所（ほかの人、GitHub の画面の Update branch）で先頭が変わると、前の先頭の通知で、新しい先頭がマージされる。"""
    return bool(sha and last.get("sha")) and not _same_sha(last["sha"], sha)


def latest(state: dict, pr_number: int, repo: str = "") -> dict:
    """その PR の最後の通知と、その後に push や作成があったか。無ければ空。"""
    evs = [e for e in state["events"] if same_pr(e["pr"], pr_number, repo)]
    if not evs:
        return {}
    last = evs[-1]
    # push の相手は、通知に書いてあるリポジトリで比べる（呼び出しがリポジトリを言わなくても、通知には必ずある）
    return {**last, "stale": pushed_after(state, last["line"], pr_number, last["pr"].rpartition("#")[0])}


NO_ACTIONS_MARKS = "❔❓?🔵✅❕"


def says_no_actions(state: dict, pr_number: int) -> bool:
    """自分の返答の文に、印のあとに PR の番号と「Actions は無い」を書いた行があるか。
    ツールの結果は数えない。フックの差し戻しの文にも番号とこの語が入り、それを読むと、止めたマージが 2 回目に必ず通る。"""
    pat = re.compile(rf"[{NO_ACTIONS_MARKS}][^\n]*#{int(pr_number)}\b[^\n]*Actions\s*(は|が)\s*(無い|ない)")
    return any(pat.search(t["text"]) for t in state.get("texts", []))


def _same_sha(a: str, b: str) -> bool:
    return bool(a) and bool(b) and min(len(a), len(b)) >= 7 and (a.startswith(b) or b.startswith(a))


# Bash の結果の終わりに、ツールが足す 1 行。これだけを外し、ほかの出力が混ざった結果は読まない（前に echo 0 があっても 0 件と読まない）
CWD_RESET = re.compile(r"\s*Shell cwd was reset to [^\n]*\s*$")


def _output(text: str) -> str:
    return CWD_RESET.sub("", text or "").strip()


def _whole_json(text: str):
    try:
        return json.loads(_output(text))
    except ValueError:
        return None


def runs_clear(text: str, jq) -> bool:
    """check-runs の出力が、動いている・落ちた check の無い形か。--jq の形は .total_count の 0 だけを読む。読めない形は False。"""
    obj = _whole_json(text)
    if jq is None:
        if not isinstance(obj, dict) or not isinstance(obj.get("check_runs"), list):
            return False
        rs = obj["check_runs"]
        # total_count が一覧より多いときは、次のページに見ていない check がある
        return obj.get("total_count") == len(rs) and all(isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") in CLEAR for r in rs)
    return jq.strip("'\"") == ".total_count" and obj == 0 and not isinstance(obj, bool)


def short_clear(text: str) -> bool:
    """短い読み（SHORT_READ）の出力が、全部の check が並び、動いている・落ちた check の無い形か。
    総数と行の数が合わない（100 本を超える、出力が切れている）ときは、見ていない check があるので False。"""
    total, *rows = _output(text).split("\n")
    cells = [r.split("\t") for r in rows]
    return total == str(len(rows)) and all(len(c) == 3 and c[1] == "completed" and c[2] in CLEAR for c in cells)


def pull_head(read: dict) -> str:
    """gh api repos/<o>/<r>/pulls/<n> の出力から、その PR の head の sha。--jq は .head.sha だけを読む。"""
    text = _output(read.get("text") or "")
    if read["jq"] is None:
        obj = _whole_json(text)
        head = obj.get("head") if isinstance(obj, dict) and str(obj.get("number")) == read["ref"] else None
        sha = head.get("sha") if isinstance(head, dict) else ""
        return sha if isinstance(sha, str) and HEX.fullmatch(sha) else ""
    return text if read["jq"].strip("'\"") == ".head.sha" and HEX.fullmatch(text) else ""


def read_head(state: dict, pr_number: int, repo: str) -> str:
    """記録の中で最後に読んだ、その PR の head の sha（gh api repos/<o>/<r>/pulls/<n>）。読んでいなければ空。"""
    key = repo.lower()
    heads = [pull_head(r) for r in state.get("reads", []) if r["kind"] == "pull" and r["repo"].lower() == key and r["ref"] == str(pr_number)]
    return next((h for h in reversed(heads) if h), "")


def checks_clear(state: dict, pr_number: int, repo: str, sha: str = "") -> bool:
    """その PR の head の check-runs を記録の中で読み、動いている・落ちた check が無かったか（Actions の無いリポジトリの根拠）。

    head は、マージの呼び出しに付けた sha（GitHub が head と違えば断る）か、記録の中で読んだ PR の head。
    PR の head から取ったときは、読んだあとに push していれば古い。読んだあとにその PR の通知が来ていれば、通知で決める。
    """
    key = repo.lower()
    since = None
    if not sha:
        heads = [(r, pull_head(r)) for r in state.get("reads", []) if r["kind"] == "pull" and r["repo"].lower() == key and r["ref"] == str(pr_number)]
        heads = [(r, h) for r, h in heads if h]
        if not heads:
            return False
        since, sha = heads[-1][0]["line"], heads[-1][1]
    runs = [r for r in state.get("reads", []) if r["kind"] == "check_runs" and r["repo"].lower() == key and _same_sha(r["ref"], sha)]
    if not runs:
        return False
    last = runs[-1]
    if any(e["line"] > last["line"] and e["pr"].lower() == f"{key}#{pr_number}" for e in state["events"]):
        return False
    if since is not None and pushed_after(state, min(since, last["line"]), pr_number, repo):
        return False
    return short_clear(last["text"]) if last.get("short") else runs_clear(last["text"], last["jq"])


NOT_HUMAN = re.compile(r"^\s*(?:Stop hook feedback|\[SYSTEM NOTIFICATION|<task-notification>|<system-reminder>|<wake reason=)")


def human_turn(state: dict) -> dict:
    """最後の人の発言から後の範囲。ツールの結果、通知、Stop フックの差し戻しは、人の発言ではないので始まりに数えない。
    PR を作ったあとに通知が挟まっても、作成と購読を同じ範囲で見るために使う（current_turn だと作成が範囲の外になる）。"""
    starts = [u for u in state["users"] if not u["result"] and not NOT_HUMAN.search(u["text"])]
    if not starts:
        return {"line": -1, "text": ""}
    return starts[-1]


ORIGIN = re.compile(r"github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")


def _git(tree: str, *args) -> str:
    try:
        r = subprocess.run(["git", "-C", tree, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def origin_of(tree: str) -> str:
    """作業の木の origin の owner/repo（小文字）。読めなければ空。"""
    m = ORIGIN.search(_git(tree, "remote", "get-url", "origin"))
    return f"{m.group(1)}/{m.group(2)}".lower() if m else ""


def _config_origin(tree: str) -> str:
    """clone の .git/config に書いてある origin の owner/repo（小文字）。並んだ clone を 1 つずつ git に聞くと遅いので、ファイルを読む。"""
    try:
        with open(os.path.join(tree, ".git", "config"), encoding="utf-8", errors="replace") as fh:
            m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', fh.read())
    except OSError:
        return ""
    mm = ORIGIN.search(m.group(1)) if m else None
    return f"{mm.group(1)}/{mm.group(2)}".lower() if mm else ""


def tree_for(repo: str, cwd: str) -> str:
    """そのリポジトリの作業の木（一番上のディレクトリ）。今の木の origin が同じならその木、違えば、今の木と並んだ clone。無ければ空。"""
    want = repo.lower()
    if not want or not cwd or not os.path.isdir(cwd):
        return ""
    top = _git(cwd, "rev-parse", "--show-toplevel") or os.path.abspath(cwd)
    if origin_of(cwd) == want:
        return top
    parent = os.path.dirname(top)
    try:
        names = sorted(os.listdir(parent))
    except OSError:
        return ""
    for n in names:
        p = os.path.join(parent, n)
        if _config_origin(p) == want:
            return p
    return ""


def branch_sha(tree: str, branch: str) -> str:
    """作業の木の中の、そのブランチの先頭。無ければ空。"""
    return _git(tree, "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}")


def policy_for(repo: str, cwd: str):
    """そのリポジトリの方針 (ファイル, 中身の dict) か None。作業の木は tree_for で探す。
    壊れた JSON は ValueError で返し、呼ぶ側が今までどおりにする（フックの不具合で作業を止めない）。"""
    t = tree_for(repo, cwd)
    if not t:
        return None
    d = os.path.join(t, ".claude", "policy")
    found = []
    for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if name.endswith(".json"):
            f = os.path.join(d, name)
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)  # 壊れていれば ValueError
            if isinstance(data, dict):
                found.append((f, data))
    # 方針はユーザーごとに 1 つ置かれる（workspace-policy）。だれの方針かはフックから分からないので、
    # 人の返事を求める物が 1 つでもあれば、それを返す（名前の順で最初の 1 つだけを読むと、聞くはずの PR が通る）
    for f, data in found:
        if needs_human(data):
            return f, data
    return found[0] if found else None


def needs_human(policy: dict) -> bool:
    return policy.get("auto_merge") is False or policy.get("human_review_required") is True


MERGE_WORD = re.compile(r"マージ|merge", re.I)
# マージそのものを断る形。聞かずにと言っていても、こちらを先に読む
NO_MERGE = re.compile(r"マージ(?:は|を|も|だけは)?\s*(?:しない|するな|しません|待|やめ|止め|中止|だめ|ダメ|駄目|まだ)|\b(?:don'?t|do not|never)\s+merge\b", re.I)
# 断りと、聞かずにの語は、pr_gate.py の REFUSE・WAIVE と同じ読み方にする（2 つのフックで、人の返事の読み方を変えない）
REFUSE = re.compile(r"違う|ちがう|やめ|だめ|ダメ|駄目|待て|待って|まだ|しないで|するな|中止|止め|直して|直せ|戻せ|\b(?:don'?t|do not|not yet|wait|hold)\b", re.I)
WAIVE = re.compile(r"確認なし|確認は(?:要|い)らない|聞かずに|聞かないで|そのまま(?:作って|マージ|出して)|毎回聞くな|聞くな")
ASK_MARKS = "❓❔"


def human_said_merge(state: dict, pr_number: int) -> bool:
    """最後の人の発言が、その PR のマージを認めているか。通知・差し戻し・ツールの結果は人の発言に数えない。

    認める形は 3 つ。(1) 発言に、その PR の番号（#12、PR 12、pull/12、12 番）とマージの語がある。日付の中の数字は番号に数えない
    (2) 直前の自分の ❓（マージの語とその番号を書いた行）への返事である。番号を書き直させると、返事をもらうたびに聞き直すことになる
    (3) 聞かずにと言っている。断りの語があれば、認めない。"""
    starts = [u for u in state["users"] if not u["result"] and not NOT_HUMAN.search(u["text"])]
    if not starts:
        return False
    last = starts[-1]
    text = last["text"]
    if NO_MERGE.search(text):
        return False
    if WAIVE.search(text):
        return True
    if REFUSE.search(text):
        return False
    n = pr_number
    if MERGE_WORD.search(text) and re.search(rf"(?:#\s*|PR\s*#?\s*|pulls?/){n}(?!\d)|(?<![\d./-]){n}\s*番", text, re.I):
        return True
    prev = starts[-2]["line"] if len(starts) >= 2 else -1
    for t in state["texts"]:
        if prev < t["line"] < last["line"]:
            for row in t["text"].splitlines():
                s = row.strip()
                if s and s[0] in ASK_MARKS and MERGE_WORD.search(s) and re.search(rf"#{n}(?!\d)", s):
                    return True
    return False


HEAD_FIELD = re.compile(r"(?:^|\s)(?:-f|-F|--field|--raw-field)[\s=]+[\"']?head=[\"']?(?:[\w.-]+:)?([\w./-]+)")


def created_head(cmd: str) -> str:
    """gh api の PR の作成に書いた、出すブランチ（-f head=<ブランチ>）。無ければ空。"""
    m = HEAD_FIELD.search(cmd)
    return m.group(1) if m else ""


def stamp_for(repo: str, sha: str):
    """precheck が、その先頭（sha）で通った記録があるか。(真偽, 理由)。
    記録は verify-before-done の precheck.py が ~/.claude/state/pr-gate/<リポジトリの名前>.json に書く（pr_gate.py が読む物と同じ）。
    先頭が同じなら、記録の古さは見ない（中身が変わっていないので、検査の結果も変わらない）。"""
    root = os.environ.get("PR_GATE_STATE") or os.path.join(os.path.expanduser("~"), ".claude", "state", "pr-gate")
    try:
        with open(os.path.join(root, repo.rpartition("/")[2].lower() + ".json"), encoding="utf-8") as fh:
            st = json.load(fh)
    except OSError:
        return False, "記録が無い"
    except ValueError:
        return False, "記録が読めない"
    if not isinstance(st, dict) or not _same_sha(str(st.get("sha") or ""), sha):
        got = str(st.get("sha") or "")[:7] if isinstance(st, dict) else ""
        return False, f"記録の先頭（{got or '無し'}）が、出す先頭（{sha[:7]}）と違う"
    if not st.get("ok"):
        return False, "落ちた検査がある"
    return True, ""


def stamp_count(repo: str) -> str:
    """precheck の記録の「通った数/全部の数」（94/95 の形）。記録が無い・読めない・段が無いときは空。"""
    root = os.environ.get("PR_GATE_STATE") or os.path.join(os.path.expanduser("~"), ".claude", "state", "pr-gate")
    try:
        with open(os.path.join(root, repo.rpartition("/")[2].lower() + ".json"), encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return ""
    steps = st.get("steps") if isinstance(st, dict) else None
    if not isinstance(steps, list) or not steps:
        return ""
    return f"{sum(1 for s in steps if isinstance(s, dict) and s.get('ok'))}/{len(steps)}"


def acknowledged(cmd: str, count: str) -> bool:
    """コマンドに、落ちた precheck の数を書いた注記（# precheck 94/95）があるか。数は、記録と同じでなければ通さない。
    ツールを呼ぶ前に書いた返答の行は、会話の記録に、印の無い要約で残り、フックからは読めない。そこで、落ちた結果を知って出すことは、
    コマンドの文（記録にそのまま残る）に書かせる。返答の最後の「❌ precheck:」の行は、Stop フック（ci_gate.py）が求める。"""
    m = ACK.search(cmd)
    return bool(count) and bool(m) and m.group(1) == count


def current_turn(state: dict) -> dict:
    """最後の発言（ツールの結果ではない物。通知と差し戻しを含む）から後の範囲。通知を受けたターンに結果を書いたかを見るために使う。"""
    starts = [u for u in state["users"] if not u["result"]]
    if not starts:
        return {"line": -1, "text": ""}
    return starts[-1]


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    st = read(sys.argv[1])
    for e in st["events"]:
        print(f"  行 {e['line']}  {e['pr']}  {e['sha'][:7]}  {e['kind']}  {e['status']}")
    if "--pr" in sys.argv:
        pr = sys.argv[sys.argv.index("--pr") + 1]
        n = int(pr.rsplit("#", 1)[-1])
        print(latest(st, n, pr.rsplit("#", 1)[0]) or "通知なし")
    print(f"通知 {len(st['events'])} 件 / push と作成 {len(st['acts'])} 回")
    return 0


if __name__ == "__main__":
    sys.exit(main())
