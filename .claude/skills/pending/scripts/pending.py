#!/usr/bin/env python3
"""判断待ち（docs/reports/pending.md）を、リポジトリを横断して見る・答える。

  pending.py list <owner/repo>...                答えの無い項目を出す
  pending.py list --count <owner/repo>           答えの無い項目の数だけ出す（patrol が使う）
  pending.py answer <owner/repo> <番号|見出しの一部> <答え>
                                                答えを書き、ブランチ claude/ANSWER-<番号>-<日付> で PR を作ってマージする

答えの無い項目は、「答え:」か「答え（日付）:」に中身が無く、「反映済み」とも書かれていない項目。
読めなかったリポジトリは「読めない（理由）」と出し、件数に数えず、終了コードを 3 にする（0 件や「無い」に見せない）。
--count で 1 つも読めなければ、数を出さない。

自律開発は判断待ちに答えが入るまでその件を脇に置く。答えが pending.md に入れば、次のサイクルが取り込む。
GitHub の画面でファイルを直してもよい。このツールは、会話から答えるためのもの。
"""
import base64, datetime, json, re, subprocess, sys, tempfile
from pathlib import Path

FILE = "docs/reports/pending.md"
ANSWER = re.compile(r"^(?P<lead>\s*-?\s*)答え\s*(?:[（(][^）)]*[）)])?\s*[:：]\s*(?P<text>.*)$")
# 「反映済み」とかぎ括弧で書いた物は、「直したら『反映済み』にする」のような手順の文で、印ではない
DONE = re.compile(r"(?<!「)反映済み")


class Unreadable(Exception):
    """リポジトリを読めなかった。理由を 1 行で持つ。"""


def gh(*args, check=True):
    r = subprocess.run(["gh", "api", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"gh api {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r.stdout


def read_api(path):
    """gh api の GET。(JSON, "") か、読めなければ (None, 理由)。"""
    try:
        r = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    except OSError as e:
        return None, f"gh を動かせない: {e}"
    if r.returncode != 0:
        lines = [x.strip() for x in r.stderr.splitlines() if x.strip()]
        code = re.search(r"HTTP \d{3}", r.stderr)
        why = lines[0][:120] if lines else f"終了コード {r.returncode}"
        return None, why if not code or code.group(0) in why else f"{code.group(0)}: {why}"
    try:
        return json.loads(r.stdout), ""
    except ValueError:
        return None, "gh api の出力が JSON ではない"


def fetch(repo):
    """pending.md の中身。ファイルが無ければ None。読めなければ Unreadable。"""
    data, why = read_api(f"repos/{repo}/contents/{FILE}")
    if data is None:
        if "HTTP 404" not in why:
            raise Unreadable(why)
        # 見えないリポジトリも 404 になる。リポジトリ自体が読めるときだけ、ファイルが無いと言える
        info, why = read_api(f"repos/{repo}")
        if info is None:
            raise Unreadable(why)
        return None
    if not isinstance(data, dict) or data.get("encoding") != "base64":
        raise Unreadable("gh api の答えに、ファイルの中身が無い")
    return base64.b64decode(data["content"]).decode("utf-8")


def sections(text):
    """'## ' ごとに分ける。(番号, 見出し, 行の並び, 答えの行番号, 答えの文) の並び。"""
    out, cur = [], None
    for i, line in enumerate(text.splitlines()):
        if line.startswith("## "):
            cur = {"title": line[3:].strip(), "lines": [], "start": i, "ans_i": None, "ans": ""}
            out.append(cur)
            continue
        if cur is None:
            continue
        cur["lines"].append(line)
        m = ANSWER.match(line)
        if m and not cur["ans"]:  # 空の「答え:」の下に、中身のある行が足されていれば、そちらを読む
            cur["ans_i"] = i
            cur["ans"] = m.group("text").strip()
    for n, s in enumerate(out, 1):
        m = re.match(r"^(\d+)\.\s*(.*)$", s["title"])
        s["num"] = int(m.group(1)) if m else n
        s["name"] = m.group(2) if m else s["title"]
    return out


def open_items(text):
    """答えの無い項目。skill-upkeep の observe.py も、これを呼んで数える。"""
    return [s for s in sections(text) if not s["ans"] and not any(DONE.search(x) for x in [s["title"], *s["lines"]])]


def answered_items(text):
    """答えがあって、まだ「反映済み」でない項目。feedback-session の fanout.py が、これを呼んで作業にする。"""
    return [s for s in sections(text) if s["ans"] and not any(DONE.search(x) for x in [s["title"], *s["lines"]])]


def pick(lines, *keys):
    for l in lines:
        if any(k in l for k in keys):
            return l.strip().lstrip("- ").strip()
    return ""


def cmd_list(repos, count_only=False):
    """終了コードを返す。読めないリポジトリが 1 つでもあれば 3。"""
    total = unread = 0
    for repo in repos:
        try:
            text = fetch(repo)
        except Unreadable as e:
            unread += 1
            print(f"{repo}: 読めない（{e}）", file=sys.stderr if count_only else sys.stdout)
            continue
        if text is None:
            if not count_only:
                print(f"{repo}: pending.md が無い")
            continue
        items = open_items(text)
        total += len(items)
        if count_only:
            continue
        if not items:
            print(f"{repo}: 答え待ちなし")
            continue
        print(f"{repo}: 答え待ち {len(items)} 件")
        for s in items:
            print(f"  {s['num']}. {s['name']}")
            q = pick(s["lines"], "何を決めてほしいか", "決めてほしいこと")
            rec = pick(s["lines"], "推す案")
            if q:
                print(f"     {q}")
            if rec:
                print(f"     {rec}")
    if count_only and unread < len(repos):
        print(total)
    return 3 if unread else 0


def with_answer(text, s, answer, today):
    """項目 s に答えを書いた全文。「答え:」の行が無ければ、項目の最後の行の次に足す。"""
    lines = text.splitlines()
    stamp = f"（{today}、ユーザーの返答）"
    if s["ans_i"] is None:
        at = s["start"] + len(s["lines"])
        while not lines[at].strip():
            at -= 1
        lines.insert(at + 1, f"- 答え: {answer}{stamp}")
    elif s["ans"]:
        lines[s["ans_i"]] += f" / {answer}{stamp}"
    else:
        lines[s["ans_i"]] = f"{ANSWER.match(lines[s['ans_i']]).group('lead')}答え: {answer}{stamp}"
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def cmd_answer(repo, which, answer):
    try:
        text = fetch(repo)
    except Unreadable as e:
        print(f"{repo}: 読めない（{e}）", file=sys.stderr)
        return 3
    if text is None:
        raise SystemExit(f"{repo}: {FILE} が無い")
    secs = sections(text)
    hit = [s for s in secs if (which.isdigit() and s["num"] == int(which)) or (not which.isdigit() and which in s["title"])]
    if len(hit) != 1:
        raise SystemExit(f"{repo}: 項目が1つに決まらない: {[s['title'] for s in hit] or '該当なし'}")
    s = hit[0]
    # 日付はユーザーの時間（JST）。コンテナの時計は UTC で、0〜9 時に前日の日付になる
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()
    new = with_answer(text, s, answer, today)

    default = json.loads(gh(f"repos/{repo}"))["default_branch"]
    branch = f"claude/ANSWER-{s['num']}-{today.replace('-', '')}"
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["git", "clone", "-q", "--depth", "1", "-b", default, f"https://github.com/{repo}.git", d], check=True)
        (Path(d) / FILE).write_text(new, encoding="utf-8")
        msg = f"ANSWER {s['num']}: {s['name'][:40]}"
        subprocess.run(["git", "-C", d, "checkout", "-q", "-b", branch], check=True)
        subprocess.run(["git", "-C", d, "commit", "-q", "-am", msg], check=True)
        subprocess.run(["git", "-C", d, "push", "-q", "-u", "origin", branch], check=True)
    pr = json.loads(gh(f"repos/{repo}/pulls", "-X", "POST", "-f", f"title={msg}", "-f", f"head={branch}", "-f", f"base={default}",
                       "-f", "body=docs/reports/pending.md の答えだけ。次のサイクルで取り込まれる。"))
    gh(f"repos/{repo}/pulls/{pr['number']}/merge", "-X", "PUT", "-f", "merge_method=squash")
    print(f"{repo}: 判断待ち {s['num']} に答えを書いた。PR #{pr['number']} をマージした（{default}）")
    print("次のサイクルで取り込まれる。すぐ知らせるなら、紐づけ先のセッションに一回きりの Routine で「判断待ちに答えが入った」と送る（SKILL.md）")
    return 0


def main():
    a = sys.argv[1:]
    if not a or a[0] not in ("list", "answer"):
        print(__doc__)
        return 2
    if a[0] == "list":
        count = "--count" in a
        repos = [x for x in a[1:] if x != "--count"]
        if not repos:
            raise SystemExit("リポジトリを指定する: owner/repo ...")
        return cmd_list(repos, count)
    if len(a) < 4:
        raise SystemExit("answer <owner/repo> <番号|見出しの一部> <答え>")
    return cmd_answer(a[1], a[2], " ".join(a[3:]))


if __name__ == "__main__":
    sys.exit(main())
