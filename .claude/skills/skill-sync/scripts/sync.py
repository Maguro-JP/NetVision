#!/usr/bin/env python3
"""Ciel のスキルと、対象リポジトリの .claude/skills/ を突き合わせる。

  sync.py <対象>                 差分を出すだけ（何も書き換えない）
  sync.py <対象> --apply         差分を反映する
  sync.py <対象> --only a,b       指定したスキルだけ見る
  sync.py <対象> --json          機械が読む形で出す

差分が無ければ何も出さず 0 で終わる。あるときだけ 1 を返す。
黙ることが目的なので、同じものを「同じです」と報告しない。

lessons/LESSONS.md だけは対象側の記録。上書きせず、Ciel にしか無い項目を上に足す。
Ciel の複製で置き換えると、そのリポジトリで起きた失敗の記録が消える（実際に消しかけた）。
足すだけでは、Ciel で直した「次から」が配った先の同じ見出しの項目に届かず、セッションの始めに古い決まりが差し込まれ続けた。
そこで「次から」が Ciel の前に配った古い文（references/retired-lessons.txt）のままの行だけは、Ciel の今の文に替える。
"""
import argparse, hashlib, json, re, shutil, sys
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[4]   # Ciel のルート
SRC = SRC_ROOT / ".claude" / "skills"
SELF = "skill-sync"
LESSONS = "lessons"
LESSONS_FILE = "LESSONS.md"
NEXT = "次から:"
RETIRED_LESSONS = SRC / SELF / "references" / "retired-lessons.txt"


def digest(d: Path, skip=()) -> str:
    """ディレクトリの中身をまとめた要約。パスと内容の両方を見る。"""
    h = hashlib.sha256()
    for f in sorted(p for p in d.rglob("*") if p.is_file()):
        rel = str(f.relative_to(d))
        if rel in skip or "__pycache__" in f.parts or f.suffix == ".pyc":
            continue
        h.update(rel.encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:16]


def split_entries(text: str):
    """頭書きと、'## ' で始まる項目の並びに分ける。"""
    head, blocks, cur = [], [], None
    for line in text.splitlines(keepends=True):
        if line.startswith("## "):
            cur = [line]
            blocks.append(cur)
        elif cur is None:
            head.append(line)
        else:
            cur.append(line)
    return "".join(head), ["".join(b) for b in blocks]


def title_key(block: str) -> str:
    """見出しを比べる形。❔ を ❓ に替えただけの見出しは、同じ教訓として扱う（別の項目として足すと 2 つに並ぶ）。"""
    return block.splitlines()[0].strip().replace("❔", "❓")


def load_retired_lessons() -> frozenset:
    """Ciel が前に配った、教訓の古い「次から」の文。ファイルが無ければ空（何も替えない）。"""
    if not RETIRED_LESSONS.is_file():
        return frozenset()
    lines = RETIRED_LESSONS.read_text(encoding="utf-8").splitlines()
    return frozenset(l.strip() for l in lines if l.strip() and not l.lstrip().startswith("#"))


def renew(block: str, src_block: str, retired) -> str:
    """項目の「次から」が、Ciel が前に配った古い文のままなら、その行だけを Ciel の今の行に替える。
    場面・起きたこと・判定の誤りは対象の記録なので触らない。古い文の表に無い「次から」（対象が書いた物）も触らない。"""
    now = next((l for l in src_block.splitlines() if l.startswith(NEXT)), None)
    if now is None:
        return block
    lines = block.splitlines(keepends=True)
    for i, l in enumerate(lines):
        step = l[len(NEXT):].strip()
        if l.startswith(NEXT) and step in retired and step != now[len(NEXT):].strip():
            lines[i] = now + l[len(l.rstrip("\r\n")):]  # 行末（改行の形）は対象のまま
    return "".join(lines)


def merge_lessons(src_text: str, dst_text: str):
    """対象の記録を全部残し、Ciel にしか無い項目（見出しで比べる）だけを上に足す。
    Ciel と同じ見出しの項目は、「次から」が Ciel の前に配った古い文のままのときだけ、その行を今の文に替える。
    足した数と替えた数の合計を返す。"""
    head, dst_blocks = split_entries(dst_text)
    _, src_blocks = split_entries(src_text)
    by_title = {title_key(b): b for b in src_blocks}
    retired = load_retired_lessons()
    kept = [renew(b, by_title.get(title_key(b), ""), retired) for b in dst_blocks]
    fixed = sum(1 for old, now in zip(dst_blocks, kept) if old != now)
    have = {title_key(b) for b in dst_blocks}
    new = [b for b in src_blocks if title_key(b) not in have]
    if not new and not fixed:
        return dst_text, 0
    if new and not head.endswith("\n\n"):
        head = head.rstrip("\n") + "\n\n"
    tidy = lambda b: b if b.endswith("\n\n") else b.rstrip("\n") + "\n\n"  # noqa: E731
    return head + "".join(tidy(b) for b in new) + "".join(kept), len(new) + fixed


def lessons_changed(s: Path, d: Path) -> bool:
    """lessons は LESSONS.md を除いて比べ、LESSONS.md は足す項目か、替える古い「次から」があるかで見る。"""
    if digest(s, skip=(LESSONS_FILE,)) != digest(d, skip=(LESSONS_FILE,)):
        return True
    df, sf = d / LESSONS_FILE, s / LESSONS_FILE
    if not df.is_file():
        return sf.is_file()
    return merge_lessons(sf.read_text(encoding="utf-8"), df.read_text(encoding="utf-8"))[1] > 0


# ---- フックと settings.json ------------------------------------------------
# スキルだけ配っても、フックの登録（settings.json）が無いと効かないものがある（token-efficiency、gate.sh）。
# repo-bootstrap のひな形を元に、フックのファイルと登録を差分だけ足す。対象にしかない登録は消さない。
TEMPLATE = SRC / "repo-bootstrap" / "templates"


def hook_file_diffs(target_root: Path, only=None):
    """ひな形の .claude/hooks/*.sh と対象を比べる。(入っていない, 古い) の名前の列。
    only があるときは、スキルと同じ名前のフック（lessons.sh と lessons）だけ見る。
    見ないと、--only で配ったスキルのテストが、古いフックのままの対象で落ちる。"""
    add, upd = [], []
    for f in sorted((TEMPLATE / "hooks").glob("*.sh")):
        if only is not None and f.stem not in only:
            continue
        d = target_root / ".claude" / "hooks" / f.name
        if not d.exists():
            add.append(f.name)
        elif d.read_bytes() != f.read_bytes():
            upd.append(f.name)
    return add, upd


# bootstrap.sh が前に書いた、Stop の再入の見分けの 1 行（入力の文字の並びで見るので、空白や改行のある JSON で外れる）。
# bootstrap.sh は既にあるファイルを上書きせず、ひな形には check.sh と test.sh が無いので、配った先に古い行が残る。
# 手で書き換えた行には触らないよう、この 1 行と完全に同じ行だけを替える
OLD_STOP_GUARD = "case \"$input\" in *'\"stop_hook_active\":true'*) exit 0;; esac"
NEW_STOP_GUARD = ("if python3 -c 'import json, sys; sys.exit(0 if json.load(sys.stdin.buffer).get(\"stop_hook_active\") else 1)' "
                  "<<<\"$input\" 2>/dev/null; then exit 0; fi  # no-fake: ignore（読めない入力では、Traceback を出さずに、いつも通り走る）")
STOP_GUARD_FILES = ("check.sh", "test.sh")


def stale_stop_guards(target_root: Path):
    """古い再入の見分けの行が残っている check.sh と test.sh の名前の列。"""
    out = []
    for name in STOP_GUARD_FILES:
        f = target_root / ".claude" / "hooks" / name
        if f.is_file() and OLD_STOP_GUARD in f.read_text(encoding="utf-8").splitlines():
            out.append(name)
    return out


def apply_stop_guards(target_root: Path, names):
    """古い 1 行だけを今の 1 行に替える。ほかの行（そのリポジトリのコマンド）と行末の形は変えない。"""
    for name in names:
        f = target_root / ".claude" / "hooks" / name
        lines = f.read_text(encoding="utf-8").splitlines(keepends=True)
        f.write_text("".join(NEW_STOP_GUARD + l[len(l.rstrip("\r\n")):] if l.rstrip("\r\n") == OLD_STOP_GUARD else l for l in lines), encoding="utf-8")


def _command_exists(cmd: str, target_root: Path) -> bool:
    """登録のコマンドが指すファイルが対象にあるか。python3 や cat の後ろの最初のパスで見る。"""
    for tok in cmd.replace("||", " ").split():
        if tok.startswith(".claude/"):
            return (target_root / tok).exists()
    return False


def core(cmd: str) -> str:
    """登録のコマンドの、起動の仕方を除いた中身（フックのパスと引数）。
    起動役（run.sh）を通す形と、古い相対パスの形（python3 .claude/...）を同じ登録と見るために使う。"""
    m = re.search(r"(\.claude/(?!hooks/run\.sh)\S+.*)$", cmd, re.S)
    if m and not cmd.lstrip().startswith(("awk", "cat", "cd ")):
        return m.group(1).strip()
    return re.sub(r'^cd "\$\{CLAUDE_PROJECT_DIR:-\.\}" && ', "", cmd).strip()


def reanchor(cur: dict, tpl: dict) -> int:
    """対象の登録のうち、ひな形と中身が同じで起動の仕方が古い物を、ひな形の形に置き換える。置き換えた数を返す。
    古い形は、会話の途中で cd するとフックが見つからず、全部のツールが止まる。"""
    want = {core(h.get("command", "")): h.get("command", "") for es in tpl.get("hooks", {}).values() for e in es for h in e.get("hooks", [])}
    n = 0
    for es in cur.get("hooks", {}).values():
        for e in es:
            for h in e.get("hooks", []):
                cmd = h.get("command", "")
                new = want.get(core(cmd))
                if new and new != cmd:
                    h["command"] = new
                    n += 1
    return n


# ひな形から消えた古い登録と、その後継の目印。work-style は、全文を読む形（cat）から、要る節だけを読む形（awk）に替わった。
# 古い方が残ると、セッションの開始のたびに同じ文が 2 回差し込まれる
SUPERSEDED = {"cat .claude/skills/work-style/SKILL.md 2>/dev/null || true": "work-style/SKILL.md"}


def drop_superseded(cur: dict) -> int:
    """後継の登録が対象にあるときだけ、古い登録を外す。外した数を返す。後継が無ければ残す（読む物が無くなる）。"""
    every = [h.get("command", "").strip() for es in cur.get("hooks", {}).values() for e in es for h in e.get("hooks", [])]
    n = 0
    for ev, es in list(cur.get("hooks", {}).items()):
        for e in es:
            keep = []
            for h in e.get("hooks", []):
                cmd = h.get("command", "").strip()
                mark = SUPERSEDED.get(cmd)
                if mark and any(mark in o and o != cmd for o in every):
                    n += 1
                    continue
                keep.append(h)
            e["hooks"] = keep
        cur["hooks"][ev] = [e for e in es if e.get("hooks")]  # 空になった組は残さない
    return n


def _belongs_to(cmd: str, only) -> bool:
    """登録のコマンドが、選んだスキル（スキルの中のフックと、同じ名前の .claude/hooks/<名前>.sh）のものか。"""
    return any(f".claude/skills/{n}/" in cmd or f".claude/hooks/{n}.sh" in cmd for n in only)


def settings_missing(target_root: Path, only=None):
    """ひな形にあって対象の settings.json に無いフックの登録。対象にファイルがあるものだけ。
    起動の仕方だけが古い登録は、足さずに置き換える（cur["_reanchored"] に数を入れる）。
    only があるときは、選んだスキルのフックの登録だけ足し、ほかのスキルの登録は置き換えも外しもしない。"""
    try:
        tpl = json.loads((TEMPLATE / "settings.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, []
    dst = target_root / ".claude" / "settings.json"
    try:
        cur = json.loads(dst.read_text(encoding="utf-8")) if dst.exists() else {}
    except json.JSONDecodeError:
        return None, []
    fixed = 0 if only is not None else reanchor(cur, tpl) + drop_superseded(cur)
    have = {h.get("command", "") for es in cur.get("hooks", {}).values() for e in es for h in e.get("hooks", [])}
    missing = []
    # ひな形にあるイベントの全部を見る。名前を決め打ちにしていたときは、あとから足したイベント
    # （PreToolUse の確認のゲート、PostToolUseFailure の知らせ）の登録が、配った先に届かなかった
    for ev, entries in tpl.get("hooks", {}).items():
        for e in entries:
            for h in e.get("hooks", []):
                cmd = h.get("command", "")
                if cmd not in have and _command_exists(cmd, target_root) and (only is None or _belongs_to(cmd, only)):
                    missing.append((ev, e.get("matcher"), h))
    if fixed:
        cur["_reanchored"] = fixed
    return cur, missing


def apply_hooks(target_root: Path, add, upd, cur, missing):
    hooks_dir = target_root / ".claude" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    for name in add + upd:
        shutil.copy2(TEMPLATE / "hooks" / name, hooks_dir / name)
        (hooks_dir / name).chmod(0o755)
    fixed = cur.pop("_reanchored", 0)
    if fixed and not missing:
        (target_root / ".claude" / "settings.json").write_text(
            json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if missing:
        cur.setdefault("hooks", {})
        for ev, matcher, h in missing:
            entries = cur["hooks"].setdefault(ev, [])
            slot = next((e for e in entries if e.get("matcher") == matcher), None)
            if slot is None:
                slot = {"hooks": []}
                if matcher:
                    slot = {"matcher": matcher, "hooks": []}
                entries.append(slot)
            slot["hooks"].append(h)
        drop_superseded(cur)  # 後継を今足したので、古い登録を外せる（settings_missing の時点では後継が無く、残っていた）
        (target_root / ".claude" / "settings.json").write_text(
            json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def agents_md_step(target_root: Path, apply: bool, names) -> str:
    """AGENTS.md の、引き継ぎと連絡の入口の節（handoff-talk の agents_md.py）。同じリポジトリで作業するほかの AI のツールは、
    スキルも CLAUDE.md も読まないので、そのツールが最初に読む AGENTS.md に入口を配る。マークの付いた節だけを触り、ほかの行は変えない。
    戻り値は、すること・したこと（update、add、create）。何も無ければ空。handoff-talk を配らない実行（--only）では何もしない。"""
    script = SRC / "handoff-talk" / "scripts" / "agents_md.py"
    if "handoff-talk" not in names or not script.is_file():  # names は、--only で絞ったあとの、この実行で配るスキル
        return ""
    import importlib.util
    spec = importlib.util.spec_from_file_location("handoff_talk_agents_md", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    what = mod.apply(target_root) if apply else mod.plan(target_root)[0]
    return what if what in ("update", "add", "create") else ""


def other_tools_step(target_root: Path, apply: bool) -> str:
    """ほかの AI のツール（Codex、Gemini CLI、Copilot など）向けの、スキルの置き場（.agents/skills のリンク）と AGENTS.md のスキルの節
    （other_tools.py）。コピーのあとに動かす（リンクの行き先がそろってから）。戻り値は、すること・したことの 1 行。無ければ空。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("skill_sync_other_tools", Path(__file__).resolve().parent / "other_tools.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.run(target_root, apply)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    target_root = Path(a.target).resolve()
    if not target_root.is_dir():
        print(f"対象がありません: {target_root}", file=sys.stderr)
        return 2
    dst = target_root / ".claude" / "skills"

    names = [d.name for d in sorted(SRC.iterdir()) if d.is_dir()]
    if a.only:
        want = {x.strip() for x in a.only.split(",")}
        unknown = want - set(names)
        if unknown:
            print(f"そんなスキルはありません: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        names = [n for n in names if n in want]

    add, upd, same = [], [], []
    for n in names:
        s, d = SRC / n, dst / n
        if not d.is_dir():
            add.append(n)
        elif (lessons_changed(s, d) if n == LESSONS else digest(s) != digest(d)):
            upd.append(n)
        else:
            same.append(n)

    if a.apply:
        dst.mkdir(parents=True, exist_ok=True)
        for n in add + upd:
            keep = None
            if n == LESSONS and (dst / n / LESSONS_FILE).is_file():
                keep = (dst / n / LESSONS_FILE).read_text(encoding="utf-8")
            if (dst / n).exists():
                shutil.rmtree(dst / n)
            # 手元の一時ファイル（__pycache__）を配らない。.gitignore の無いリポジトリでは main に入ってしまう
            shutil.copytree(SRC / n, dst / n, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
            if keep is not None:
                merged, _ = merge_lessons((SRC / n / LESSONS_FILE).read_text(encoding="utf-8"), keep)
                (dst / n / LESSONS_FILE).write_text(merged, encoding="utf-8")
            for f in (dst / n).rglob("*"):
                if f.suffix in (".py", ".sh"):
                    f.chmod(0o755)

    # フックのファイルと登録。スキルを入れたあとに見る（登録はファイルがあるものだけ足すため）
    only = set(names) if a.only else None
    h_add, h_upd = hook_file_diffs(target_root, only)
    cur, missing = settings_missing(target_root, only)
    fixed = (cur or {}).get("_reanchored", 0)
    guards = [] if a.only else stale_stop_guards(target_root)
    if a.apply and guards:
        apply_stop_guards(target_root, guards)
    if a.apply and (h_add or h_upd or missing or fixed):
        # コピーしたあとに登録を見直す。コピーで初めてファイルがそろうものがある
        apply_hooks(target_root, h_add, h_upd, cur if cur is not None else {}, [])
        cur, missing = settings_missing(target_root, only)
        if missing or (cur or {}).get("_reanchored"):
            apply_hooks(target_root, [], [], cur, missing)

    agents = agents_md_step(target_root, a.apply, names)
    others = other_tools_step(target_root, a.apply) if not a.only else ""  # 絞った実行（--only）は、選んだ物だけに触る

    if a.json:
        print(json.dumps({"target": str(target_root), "add": add,
                          "update": upd, "same": same,
                          "hooks_add": h_add, "hooks_update": h_upd, "hooks_stop_guard": guards,
                          "settings_add": [f"{ev} {h.get('command','')}" for ev, _, h in missing],
                          "agents_md": agents, "other_tools": others,
                          "applied": a.apply}, ensure_ascii=False, indent=2))
        return 0 if not (add or upd or h_add or h_upd or guards or missing or fixed or agents or others) else (0 if a.apply else 1)

    if not add and not upd and not h_add and not h_upd and not guards and not missing and not fixed and not agents and not others:
        return 0          # 差分なし。何も言わない

    # 向きが読めるように書く。Ciel が元で、対象リポジトリに入れる
    print(f"Ciel → {target_root.name} の .claude/skills/" + ("" if a.apply else "（見るだけ）"))
    for n in add:
        print(f"  {'入れた' if a.apply else '入っていない'}  {n}")
    for n in upd:
        print(f"  {'更新した' if a.apply else 'Ciel より古い'}  {n}")
    for n in h_add:
        print(f"  {'入れた' if a.apply else '入っていない'}  hooks/{n}")
    for n in h_upd:
        print(f"  {'更新した' if a.apply else 'Ciel より古い'}  hooks/{n}")
    for n in guards:
        print(f"  {'直した' if a.apply else '古い'}  hooks/{n} の再入の見分けの 1 行（空白や改行のある JSON で外れる）")
    for ev, _, h in missing:
        print(f"  {'登録した' if a.apply else '登録がない'}  {ev}: {h.get('command', '')}")
    if fixed:
        print(f"  {'直した' if a.apply else '起動の仕方が古い'}  フックの登録 {fixed} 件（cd しても見つかるように、起動役 run.sh を通す形にする）")
    if agents:
        word = {"update": "節を最新にした", "add": "節を足した", "create": "作った"} if a.apply else {"update": "節が古い", "add": "節が無い", "create": "無い"}
        print(f"  {word[agents]}  AGENTS.md（ほかの AI のツール向けの、引き継ぎと連絡の入口。マークの付いた節だけ）")
    if others:
        print(f"  ほかの AI のツール向け: {others}")
    if not a.apply:
        print("--apply で Ciel から入れる。")
    elif SELF in add + upd:
        print(f"{SELF} 自身も Ciel の新しいものに替えた。この実行は古い方で動いた。次の実行から新しい方。")
    return 0 if a.apply else 1


if __name__ == "__main__":
    sys.exit(main())
