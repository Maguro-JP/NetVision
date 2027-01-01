#!/usr/bin/env python3
"""スキルを知る・探す・使われ方を数えるための道具（skill-master）。

  skills.py map                  仕事の流れとスキル（入っている物だけ）
  skills.py find <語> [<語> ...]  語に当たるスキルを、当たりの多い順に出す（名前、いつ使うか、道具）
  skills.py show <名前>          1 本の要点（description の全文、見出し、道具）。全部を読まずに、使うかを決めるため
  skills.py usage [--days N] [--transcript FILE|auto]
                                 使われ方（フックが知らせた・Skill ツールで呼んだ・Read で読んだ・道具を動かした）
  skills.py seen [--transcript FILE|auto]
                                 スキルの一覧のうち、モデルに見えている範囲（一覧は枠に合わせて切られる）
  skills.py check                地図・場面の表・フックの登録が、今のリポジトリに合っているか（合わなければ終了コード 1）
  skills.py review [--top N]     見直す順（見直した記録の無い物、見直したあとに変わった物、見直した日の古い物）
  skills.py review --mark <名前>=<所見の数> [...]
                                 見直した記録（docs/reports/skill-review.md）に書く

読めなかったことを、0 件に見せない。usage と seen は、読む物が無ければ終了コード 3 で終わる。
フック（hooks/teach.py）が、ここの関数を使う。
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent   # .claude/skills/skill-master
SKILLS = SKILL.parent                            # .claude/skills
ROOT = SKILLS.parent.parent                      # リポジトリの根
FLOW = SKILL / "references" / "flow.tsv"
SCENES = SKILL / "references" / "scenes.tsv"
HOOK = ".claude/skills/skill-master/hooks/teach.py"
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse")
KEEP_TOKENS = 5000     # 文脈をまとめ直したあとに残る、1 本の先頭の大きさ（公式の文書の値。トークン）
KEEP_TOTAL = 25000     # 同じく、呼んだスキル全部の合計（公式の文書の値。トークン）
TOKENS_PER_CHAR = 1.0  # 日本語の文の、1 文字あたりのトークンの数（私の推測。測っていない）
SKILL_MD = re.compile(r"\.claude/skills/([\w-]+)/SKILL\.md")
SKILL_RUN = re.compile(r"\.claude/skills/([\w-]+)/(?:scripts|hooks)/(?!test_)[\w.-]+\.(?:py|sh)\b")   # 道具を動かした形（試験と、ディレクトリを見ただけの形は数えない）


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def installed(skills: Path = SKILLS) -> list:
    """入っているスキルの名前（SKILL.md のあるディレクトリ）。"""
    try:
        return sorted(p.parent.name for p in skills.glob("*/SKILL.md"))
    except OSError:
        return []


def description(name: str, skills: Path = SKILLS) -> str:
    """frontmatter の description。1 行の形と、続きを字下げした形を読む。"""
    text = read(skills / name / "SKILL.md")
    if not text.startswith("---"):
        return ""
    out, on = [], False
    for ln in text.split("\n---", 1)[0].splitlines()[1:]:
        if ln.startswith("description:"):
            v = ln.split(":", 1)[1].strip()
            out, on = ([] if v in (">", "|", ">-", "|-") else [v]), True
        elif on and ln[:1] in (" ", "\t"):
            out.append(ln.strip())
        elif on:
            break
    s = " ".join(x for x in out if x).strip()
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'" else s


def body(name: str, skills: Path = SKILLS) -> str:
    text = read(skills / name / "SKILL.md")
    return text.split("\n---", 1)[1] if text.startswith("---") and "\n---" in text else text


def headings(name: str, skills: Path = SKILLS) -> list:
    return [m.group(1).strip() for m in re.finditer(r"^## +(.+)$", body(name, skills), re.M)]


def tools(name: str, sub: str = "scripts", skills: Path = SKILLS) -> list:
    """スキルの道具（scripts か hooks の下の .py と .sh。試験と、頭が _ の部品は除く）。"""
    try:
        return sorted(p.name for p in (skills / name / sub).iterdir()
                      if p.is_file() and p.suffix in (".py", ".sh") and not p.name.startswith(("test_", "_")))
    except OSError:
        return []


def digest(name: str, skills: Path = SKILLS) -> str:
    """SKILL.md の中身の印。呼んだあとに中身が変わったかを見る。"""
    try:
        return hashlib.sha256((skills / name / "SKILL.md").read_bytes()).hexdigest()[:12]
    except OSError:
        return ""


def tokens(name: str, skills: Path = SKILLS) -> int:
    """SKILL.md の大きさ（トークンの見積もり）。"""
    return int(len(read(skills / name / "SKILL.md")) * TOKENS_PER_CHAR)


def rows(path: Path) -> list:
    """タブ区切りの表。空の行と # で始まる行は読まない。"""
    return [[c.strip() for c in ln.split("\t")] for ln in read(path).splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]


def flow(path: Path = FLOW) -> list:
    """仕事の流れ。[(段, [スキル, ...]), ...]"""
    return [(r[0], r[1].split()) for r in rows(path) if len(r) >= 2]


SCENE_KINDS = ("cmd", "git", "file", "tool")


def scenes(path: Path = SCENES) -> list:
    """呼び出しの場面。[(種類, 正規表現, 場面, [スキル, ...]), ...]。読めない行は入れない（check が言う）。"""
    out = []
    for r in rows(path):
        if len(r) < 4 or r[0] not in SCENE_KINDS or not r[3].split():
            continue
        try:
            out.append((r[0], re.compile(r[1]), r[2], r[3].split()))
        except re.error:
            continue
    return out


def map_lines(have=None) -> list:
    """地図。入っているスキルだけを、段ごとに 1 行。地図に無い物は「ほか」に出す（隠さない）。"""
    have = installed() if have is None else list(have)
    seen, lines = set(), []
    for stage, names in flow():
        here = [n for n in names if n in have and n not in seen]
        seen.update(here)
        if here:
            lines.append(f"{stage}→" + "・".join(here))
    rest = [n for n in have if n not in seen]
    if rest:
        lines.append("ほか→" + "・".join(rest))
    return lines


def first_sentence(text: str, limit: int = 120) -> str:
    m = re.match(r"(.+?。)", text)
    s = m.group(1) if m else text
    return s if len(s) <= limit else s[:limit - 1] + "…"


def find(words, have=None) -> list:
    """語に当たるスキルを、当たりの多い順に。名前、description、見出し、段と場面の順に重く数える。"""
    have = installed() if have is None else list(have)
    stage_of = {n: s for s, ns in flow() for n in ns}
    scene_of = {}
    for _, _, scene, ns in scenes():
        for n in ns:
            scene_of.setdefault(n, []).append(scene)
    out = []
    for n in have:
        d, heads = description(n).lower(), " ".join(headings(n)).lower()
        extra = (stage_of.get(n, "") + " " + " ".join(scene_of.get(n, []))).lower()
        score = 0
        for w in words:
            w = w.lower()
            if w:
                score += 4 * (w in n.lower()) + 2 * (w in d) + (w in heads) + (w in extra)
        if score:
            out.append((-score, n))
    return [n for _, n in sorted(out)]


def brief(name: str) -> list:
    """1 本の要点。一覧では切れている description の全文と、手順の見出しと、道具。"""
    size = len(read(SKILLS / name / "SKILL.md"))
    lines = [f"{name}: {description(name)}"]
    if headings(name):
        lines.append("見出し: " + "／".join(headings(name)))
    if tools(name):
        lines.append("道具: " + " ".join(f".claude/skills/{name}/scripts/{t}" for t in tools(name)))
    if tools(name, "hooks"):
        lines.append("フック: " + " ".join(tools(name, "hooks")))
    lines.append(f"呼び方: Skill ツールで {name}（SKILL.md は {size} 文字）")
    return lines


# ---- 控え（フックが書く）と会話の記録 -------------------------------------

def state_root() -> Path:
    return Path(os.environ.get("SKILL_MASTER_STATE") or Path.home() / ".claude" / "state" / "skill-master")


def log_rows(since: float = 0.0) -> list:
    out = []
    for ln in read(state_root() / "log.jsonl").splitlines():
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict) and float(d.get("t") or 0) >= since:
            out.append(d)
    return out


def newest_transcript():
    """このリポジトリの、いちばん新しい会話の記録。無ければ None。"""
    d = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(ROOT))
    try:
        files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return None
    return files[-1] if files else None


def transcript_counts(path: Path) -> dict:
    """会話の記録から数える。{名前: {"skill": n, "read": n, "run": n}} と、ツールの呼び出しの数、まとめ直しの数。"""
    per, calls, compacts = {}, 0, 0

    def add(name, key):
        per.setdefault(name, {"skill": 0, "read": 0, "run": 0})[key] += 1

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            if d.get("type") == "system" and d.get("subtype") == "compact_boundary":
                compacts += 1
            content = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
            if d.get("type") != "assistant" or not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                calls += 1
                tool, inp = b.get("name"), b.get("input") if isinstance(b.get("input"), dict) else {}
                if tool == "Skill":
                    add(str(inp.get("skill") or "").lstrip("/"), "skill")   # プラグインの「x:名前」は、別のスキル
                elif tool == "Read":
                    m = SKILL_MD.search(str(inp.get("file_path") or ""))
                    if m:
                        add(m.group(1), "read")
                elif tool == "Bash":
                    cmd = str(inp.get("command") or "")
                    for n in set(SKILL_MD.findall(cmd)):
                        add(n, "read")
                    for n in set(SKILL_RUN.findall(cmd)):
                        add(n, "run")
    return {"per": per, "calls": calls, "compacts": compacts}


def listing(path: Path) -> dict:
    """会話の記録の、いちばん新しいスキルの一覧。{名前: 出ている description}。無ければ空。"""
    last = ""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"skill_listing"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            a = d.get("attachment") if isinstance(d, dict) else None
            if isinstance(a, dict) and a.get("type") == "skill_listing" and isinstance(a.get("content"), str):
                last = a["content"]
    out = {}
    for ln in last.splitlines():
        m = re.match(r"^- ([\w:./-]+): (.*)$", ln)
        if m:
            out[m.group(1)] = m.group(2)
    return out


# ---- コマンド ----------------------------------------------------------------

def cmd_map(_a) -> int:
    lines = map_lines()
    if not lines:
        print("スキルが 1 本も入っていない（.claude/skills/*/SKILL.md）", file=sys.stderr)
        return 3
    print(f"仕事の流れとスキル（{len(installed())} 本。要点は skills.py show <名前>、手順を使うなら Skill ツールで呼ぶ）")
    for ln in lines:
        print("  " + ln)
    return 0


def cmd_find(a) -> int:
    hits = find(a.words)
    if not hits:
        print("当たるスキルは無い。語を変えるか、skills.py map で全部を見る。足りないスキルは skill-request で要請する")
        return 0
    for n in hits[:a.top]:
        t = tools(n)
        print(f"{n}: {first_sentence(description(n))}" + (f"（道具: {' '.join(t[:4])}{' ほか' if len(t) > 4 else ''}）" if t else ""))
    if len(hits) > a.top:
        print(f"ほか {len(hits) - a.top} 本（--top で増やす）")
    return 0


def cmd_show(a) -> int:
    if a.name not in installed():
        print(f"{a.name} というスキルは入っていない。skills.py find <語> で探す", file=sys.stderr)
        return 1
    print("\n".join(brief(a.name)))
    return 0


def cmd_usage(a) -> int:
    since = time.time() - a.days * 86400
    logs = log_rows(since)
    path = newest_transcript() if a.transcript == "auto" else (Path(a.transcript) if a.transcript else None)
    if path is not None and not path.is_file():
        print(f"❌ 使われ方: 会話の記録が読めない（{path}）", file=sys.stderr)
        return 3
    counts = transcript_counts(path) if path else None
    if not logs and counts is None:
        print(f"❌ 使われ方: 控えが無い（{state_root() / 'log.jsonl'}）。フックがまだ動いていないか、別のコンテナ。"
              "会話の記録から数えるなら --transcript auto", file=sys.stderr)
        return 3
    have = installed()
    told, got = {}, {}
    for d in logs:
        n = str(d.get("skill") or "")
        if d.get("ev") == "told":
            told[n] = told.get(n, 0) + 1
        elif d.get("ev") == "loaded":
            got.setdefault(n, {"Skill": 0, "Read": 0})[str(d.get("via") or "Read")] = got.get(n, {}).get(str(d.get("via") or "Read"), 0) + 1
    per = counts["per"] if counts else {}
    src = f"控え（この {a.days:g} 日）" + (f" と会話の記録（ツールの呼び出し {counts['calls']} 回、まとめ直し {counts['compacts']} 回）" if counts else "")
    print(f"スキルの使われ方: {src}")
    print("スキル | 知らせた | 呼んだ（Skill） | 読んだ（Read） | 道具")
    print("---|---|---|---|---")
    used = set()
    for n in have:
        k = told.get(n, 0)
        s = max(got.get(n, {}).get("Skill", 0), per.get(n, {}).get("skill", 0))
        r = max(got.get(n, {}).get("Read", 0), per.get(n, {}).get("read", 0))
        run = per.get(n, {}).get("run", 0)
        if k or s or r or run:
            used.add(n)
            print(f"{n} | {k} | {s} | {r} | {run if counts else '-'}")
    ignored = [n for n in have if told.get(n) and not got.get(n) and not per.get(n, {}).get("skill") and not per.get(n, {}).get("read")]
    if ignored:
        print("知らせたのに、呼ばれも読まれもしなかった: " + "、".join(ignored))
    def n_of(n: str, key: str) -> int:
        return max(got.get(n, {}).get("Skill" if key == "skill" else "Read", 0), per.get(n, {}).get(key, 0))

    read_only = [n for n in have if n_of(n, "read") and not n_of(n, "skill")]
    if read_only:
        print("読んだ（Read）だけで、呼んだ（Skill）が無い: " + "、".join(read_only))
    tool_only = [n for n in have if per.get(n, {}).get("run") and not n_of(n, "read") and not n_of(n, "skill")]
    if tool_only:
        print("道具は動かしているのに、呼ばれも読まれもしなかった: " + "、".join(tool_only))
    unused = [n for n in have if n not in used]
    print(f"1 回も出てこない: {len(unused)} 本" + ("（" + "、".join(unused) + "）" if unused else ""))
    return 0


def cmd_seen(a) -> int:
    path = newest_transcript() if a.transcript in (None, "auto") else Path(a.transcript)
    if path is None or not path.is_file():
        print(f"❌ 一覧: 会話の記録が読めない（{path}）", file=sys.stderr)
        return 3
    shown = listing(path)
    if not shown:
        print(f"❌ 一覧: 会話の記録に、スキルの一覧が無い（{path}）", file=sys.stderr)
        return 3
    have = [n for n in installed() if n in shown]
    full = {n: description(n) for n in have}
    vis = {n: shown[n].rstrip().rstrip("…") for n in have}
    cut = [n for n in have if shown[n].rstrip().endswith("…")]
    total, seen = sum(len(v) for v in full.values()), sum(len(v) for v in vis.values())
    print(f"一覧に出ているスキル {len(shown)} 本（このリポジトリの物 {len(have)} 本、ほか {len(shown) - len(have)} 本）")
    if total:
        print(f"このリポジトリの description は、全文 {total} 文字のうち {seen} 文字（{round(100 * seen / total)}%）が見えている。途中で切れている物 {len(cut)} 本")
    print("スキル | 見えている | 全文")
    print("---|---|---")
    for n in sorted(have, key=lambda n: len(vis[n]) / max(1, len(full[n]))):
        print(f"{n} | {len(vis[n])} | {len(full[n])}")
    return 0


REVIEW_ITEMS = ".claude/skills/skill-upkeep/references/review.md"   # 見直しの項目
REVIEW_ROW = re.compile(r"^\|\s*([a-z0-9][a-z0-9-]*)\s*\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*(\d+)\s*\|\s*([0-9a-f]*)\s*\|")
REVIEW_HEAD = ("# スキルの見直しの記録\n\n"
               "全スキルを順番に見直した日と、所見の数と、見直したときの中身の控え（ハッシュの先頭）です。`skills.py review` が読み、`skills.py review --mark <名前>=<所見の数>` が書きます（skill-upkeep の 3）。\n\n"
               "| スキル | 見直した日 | 所見 | 中身 |\n|---|---|---|---|\n")
REVIEW_EVERY = 35   # これより前から見直していないスキルを、check が注意で出す日数（月に 1 回より少し長く。私の推測）
JST = 9 * 3600


def reviews_path() -> Path:
    return ROOT / "docs" / "reports" / "skill-review.md"


def day_of(stamp: float) -> str:
    """日本時間の日付。"""
    return time.strftime("%Y-%m-%d", time.gmtime(stamp + JST))


def reviewed(path: Path = None) -> dict:
    """見直しの記録。{スキル: (見直した日, 所見の数, 見直したときの中身の控え)}。"""
    out = {}
    for line in read(path or reviews_path()).splitlines():
        m = REVIEW_ROW.match(line)
        if m:
            out[m.group(1)] = (m.group(2), int(m.group(3)), m.group(4))
    return out


def tree_digest(name: str, skills: Path = SKILLS) -> str:
    """スキルの中身の控え（SKILL.md と、サブディレクトリの中のファイルのハッシュの先頭）。見直したあとに変わったかを見るため。

    日付や git の履歴で比べると、squash マージの日やコンテナの時計で答えが変わるので、中身で比べる。
    試験（test_ で始まる物）とキャッシュは入れない。ディレクトリの直下の、SKILL.md のほかのファイル（足していく記録）も入れない。
    """
    base = skills / name
    files = [base / "SKILL.md"] + sorted(p for p in base.glob("*/**/*")
                                         if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith("test_"))
    h = hashlib.sha256()
    for p in files:
        try:
            data = p.read_bytes()
        except OSError:
            continue
        h.update(p.relative_to(base).as_posix().encode() + b"\0" + data + b"\0")
    return h.hexdigest()[:12]


def due(have, seen: dict, now: dict) -> list:
    """見直す順の (名前, 理由)。見直した記録の無い物、見直したあとに中身の変わった物、見直した日の古い物の順。now は {名前: 今の中身の控え}。"""
    rows = []
    for n in have:
        day, _count, was = seen.get(n, ("", 0, ""))
        if not day:
            rows.append((0, "", n, "見直した記録が無い"))
        elif was and now.get(n) and was != now[n]:
            rows.append((1, day, n, f"{day} に見直したあとに、中身が変わった"))
        else:
            rows.append((2, day, n, f"{day} に見直した"))
    return [(n, why) for _, _, n, why in sorted(rows)]


def mark(pairs, day: str, path: Path = None) -> None:
    """見直した記録を書く。pairs は (名前, 所見の数)。前からある行は残し、同じ名前の行は、今の中身の控えと一緒に書き換える。"""
    path = path or reviews_path()
    seen = reviewed(path)
    for n, count in pairs:
        seen[n] = (day, count, tree_digest(n))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(REVIEW_HEAD + "".join(f"| {n} | {d} | {c} | {g} |\n" for n, (d, c, g) in sorted(seen.items())), encoding="utf-8")


def check() -> tuple:
    """(誤り, 注意)。地図と場面の表とフックの登録を、今のリポジトリと突き合わせる。"""
    errors, notes = [], []
    have = installed()
    on_map = {n for _, ns in flow() for n in ns}
    off = [n for n in have if n not in on_map]
    if off:
        notes.append("地図（references/flow.tsv）に無いスキル: " + "、".join(off))
    for r in rows(SCENES):
        if len(r) < 4 or r[0] not in SCENE_KINDS or not r[3].split():
            errors.append("場面の表（references/scenes.tsv）の行が読めない: " + " ".join(r)[:80])
            continue
        try:
            re.compile(r[1])
        except re.error as x:
            errors.append(f"場面の表の正規表現が読めない（{r[2]}）: {x}")
    try:
        reg = json.loads(read(ROOT / ".claude" / "settings.json") or "{}").get("hooks", {})
    except ValueError:
        reg = {}
    for ev in EVENTS:
        cmds = [h.get("command", "") for g in reg.get(ev, []) if isinstance(g, dict) for h in g.get("hooks", []) if isinstance(h, dict)]
        if not any(HOOK in c for c in cmds):
            errors.append(f"フックの登録が無い（.claude/settings.json の {ev} に {HOOK}）。登録が無いと、知らせが出ない")
    long = [n for n in have if tokens(n) > KEEP_TOKENS]
    if long:
        notes.append(f"文脈をまとめ直したあとに、先頭（約 {KEEP_TOKENS} トークン）だけが残るスキル: " + "、".join(long))
    if reviews_path().is_file():  # 見直しの記録は、スキルを手入れするリポジトリ（Ciel）にだけある。配った先では見ない
        seen, limit = reviewed(), day_of(time.time() - REVIEW_EVERY * 86400)
        stale = [n for n in have if seen.get(n, ("", 0))[0] < limit]
        if stale:
            notes.append(f"{REVIEW_EVERY} 日より前から見直していないスキル（skills.py review で順に見直す）: " + "、".join(stale))
    return errors, notes


def cmd_check(_a) -> int:
    errors, notes = check()
    for e in errors:
        print("❌ " + e)
    for n in notes:
        print("🟡 " + n)
    print(f"skill-master の検査: 誤り {len(errors)}、注意 {len(notes)}（スキル {len(installed())} 本）")
    return 1 if errors else 0


def cmd_review(a) -> int:
    have = installed()
    if a.mark:
        pairs = []
        for item in a.mark:
            name, _, count = item.partition("=")
            if name not in have or not (count or "0").isdigit():
                print(f"❌ 見直しの記録: 読めない（{item}）。入っているスキルの名前と数で、<名前>=<所見の数> と書く")
                return 2
            pairs.append((name, int(count or 0)))
        mark(pairs, a.day or day_of(time.time()))
        print(f"見直しの記録: {len(pairs)} 本を書いた（{os.path.relpath(reviews_path(), ROOT)}）")
        return 0
    rows = due(have, reviewed(), {n: tree_digest(n) for n in have})
    for n, why in rows[:a.top]:
        print(f"{n}\t{why}")
    none = sum(1 for _, why in rows if why == "見直した記録が無い")
    moved = sum(1 for _, why in rows if why.endswith("中身が変わった"))
    print(f"見直す: {min(a.top, len(rows))} 本（全 {len(have)} 本。記録の無い物 {none}、見直したあとに変わった物 {moved}）。項目は {REVIEW_ITEMS}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="スキルを知る・探す・使われ方を数える（skill-master）")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("map").set_defaults(fn=cmd_map)
    f = sub.add_parser("find")
    f.add_argument("words", nargs="+")
    f.add_argument("--top", type=int, default=5)
    f.set_defaults(fn=cmd_find)
    s = sub.add_parser("show")
    s.add_argument("name")
    s.set_defaults(fn=cmd_show)
    u = sub.add_parser("usage")
    u.add_argument("--days", type=float, default=7)
    u.add_argument("--transcript")
    u.set_defaults(fn=cmd_usage)
    e = sub.add_parser("seen")
    e.add_argument("--transcript")
    e.set_defaults(fn=cmd_seen)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    r = sub.add_parser("review")
    r.add_argument("--top", type=int, default=12)
    r.add_argument("--mark", nargs="+", metavar="名前=所見の数")
    r.add_argument("--day")
    r.set_defaults(fn=cmd_review)
    a = p.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
