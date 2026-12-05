#!/usr/bin/env python3
"""作業の控え（次の一手）と、上限の状態を残す。中断された作業を、調べ直さずに続けるためのもの。

ユーザーの決まり: 実行中のタスクが中断されたときの対策を用意する。自律で無駄にトークンを使わない。
作業は、週の上限、ワーカーの再起動、文脈の圧縮、ユーザーの割り込みで、途中で止まる。止まった所が会話の中にしか無いと、
続きを始める側（同じセッション、親、次のサイクル）は、どこまで済んだかを調べ直すか、最初からやり直す。どちらもトークンの無駄になる。
区切りごとに「何をしているか・済んだこと・次の一手・場所」を 1 つのファイルに書いておけば、続きは 5 行を読むだけで始められる。

使い方:
  checkpoint.py save --task "<何をしているか>" --next "<次の一手>" [--done "<済んだこと>"] [--where "<ブランチ、コミット、ファイル>"]
  checkpoint.py show [--json]      控えを出す（無ければ何も出さず、終了コード 1）
  checkpoint.py clear              終わったら消す
  checkpoint.py limit <allowed|allowed_warning|rejected> [--reset <戻る時刻。epoch 秒>]
                                   get_session の rate_limit_info（status と resetsAt）を覚える
  checkpoint.py limit --show       覚えている上限の状態を 1 行で出す
                                   allowed 以外の記録は、書いてから 60 分だけ信じる（TRUST_MINUTES）。過ぎたら allowed と出すので、get_session で読み直す
  どれも --root DIR でリポジトリの根を指せる（デフォルトは git の根）

控えは <根>/.claude/checkpoint.md に置き、.git/info/exclude に足す（コミットしない。作業の木と一緒に残る）。
コンテナが入れ替わると消えるので、区切りごとのコミットと push は別に要る（控えの「場所」に、push 済みのコミットを書く）。
上限の状態は ~/.claude/state/auto-dev/limit.json（環境変数 AUTO_DEV_STATE で置き場を変えられる）。フック limit_gate.py が読む。
外には何も送らない。
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

NAME = ".claude/checkpoint.md"
FIELDS = (("task", "何をしているか"), ("done", "済んだこと"), ("next", "次の一手"), ("where", "場所"))
STATUSES = ("allowed", "allowed_warning", "rejected")
# allowed 以外の記録を、書いてからこの分数だけ信じる（過ぎたら get_session で読み直す。値は私の推測）。
# 上限の状態は、知らせに書いてある戻る時刻より前に戻ることがある（週の上限の rejected が、2 時間ほどで allowed_warning に戻った）。
# 戻る時刻まで信じると、戻ったあとも、フックが立てる呼び出しを最大 7 日止め続ける。戻る時刻は、表示と「過ぎたら allowed」にだけ使う
TRUST_MINUTES = 60
JST = timezone(timedelta(hours=9))


def jst(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, JST).strftime("%Y-%m-%d %H:%M")


def git(root: Path, *args) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def find_root(given: str = "") -> Path:
    if given:
        return Path(given).resolve()
    top = git(Path.cwd(), "rev-parse", "--show-toplevel")
    return Path(top) if top else Path.cwd()


def state_dir() -> Path:
    return Path(os.environ.get("AUTO_DEV_STATE") or Path.home() / ".claude" / "state" / "auto-dev")


def exclude(root: Path) -> None:
    """控えをコミットに入れないように、.git/info/exclude に 1 行足す（worktree でも効く場所を git に聞く）。git の外では何もしない。"""
    rel = git(root, "rev-parse", "--git-path", "info/exclude")
    if not rel:
        return
    path = Path(rel) if Path(rel).is_absolute() else root / rel
    try:
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        if NAME not in lines:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(lines + [NAME]) + "\n", encoding="utf-8")
    except OSError:
        print(f"checkpoint.py: {path} に書けない。控えをコミットに入れないこと", file=sys.stderr)


def load(root: Path) -> dict:
    """控えの中身。無ければ空の dict。"""
    path = root / NAME
    if not path.is_file():
        return {}
    out = {}
    labels = {label: key for key, label in FIELDS}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("- ") and ": " in line:
            label, value = line[2:].split(": ", 1)
            if label in labels:
                out[labels[label]] = value.strip()
            elif label == "書いた時刻":
                out["at"] = value.strip()
    return out


def lines_of(data: dict) -> list:
    out = [f"- {label}: {data[key]}" for key, label in FIELDS if data.get(key)]
    if data.get("at"):
        out.append(f"- 書いた時刻: {data['at']}")
    return out


def save(root: Path, data: dict) -> Path:
    path = root / NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {k: " ".join(str(v).split()) for k, v in data.items() if v}  # 1 項目 1 行にする
    data["at"] = f"{jst(time.time())}（日本時間）"
    path.write_text("# 作業の控え（checkpoint.py が書く。コミットしない。終わったら clear）\n\n" + "\n".join(lines_of(data)) + "\n", encoding="utf-8")
    exclude(root)
    return path


def limit_path() -> Path:
    return state_dir() / "limit.json"


def record_limit(status: str, reset: float = 0.0, now: float = 0.0) -> dict:
    data = {"status": status, "reset": float(reset or 0), "at": float(now or time.time())}
    path = limit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def limit_state(now: float = 0.0) -> dict:
    """いま効いている上限の状態。{"status", "reset", "note", "until"}。記録が無い・読めない・戻る時刻を過ぎた・記録が古い、は allowed。
    until は、allowed 以外の記録を信じる終わりの時刻（epoch 秒。書いた時刻に TRUST_MINUTES を足した物）。"""
    now = now or time.time()
    try:
        data = json.loads(limit_path().read_text(encoding="utf-8"))
        status, reset, at = str(data.get("status")), float(data.get("reset") or 0), float(data.get("at") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return {"status": "allowed", "reset": 0.0, "note": "記録なし"}
    if status not in STATUSES:
        return {"status": "allowed", "reset": 0.0, "note": "記録なし"}
    if status != "allowed":
        if reset and now >= reset:
            return {"status": "allowed", "reset": reset, "note": "戻る時刻を過ぎた"}
        if now - at >= TRUST_MINUTES * 60:
            return {"status": "allowed", "reset": reset, "note": f"{status} の記録が {TRUST_MINUTES} 分より古い。get_session で読み直す"}
        return {"status": status, "reset": reset, "note": "", "until": at + TRUST_MINUTES * 60}
    return {"status": status, "reset": reset, "note": ""}


def limit_line(st: dict) -> str:
    when = f"戻るのは {jst(st['reset'])}（日本時間）" if st.get("reset") else "戻る時刻は分からない"
    if st["status"] == "allowed":
        return "上限: allowed" + (f"（{st['note']}）" if st.get("note") else "")
    until = f"。この記録を信じるのは {jst(st['until'])[-5:]} まで" if st.get("until") else ""
    return f"上限: {st['status']}（{when}{until}）"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("save", "show", "clear", "limit"))
    ap.add_argument("status", nargs="?", default="")
    for key, _ in FIELDS:
        ap.add_argument(f"--{key}", default="")
    ap.add_argument("--reset", default="")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--root", default="")
    a = ap.parse_args(argv)

    if a.command == "limit":
        if a.show or not a.status:
            st = limit_state()
            print(json.dumps(st, ensure_ascii=False) if a.json else limit_line(st))
            return 0
        if a.status not in STATUSES:
            ap.error(f"状態は {'、'.join(STATUSES)} のどれか")
        try:
            reset = float(a.reset) if a.reset else 0.0
        except ValueError:
            ap.error("--reset は epoch 秒（get_session の rate_limit_info.resetsAt）")
        record_limit(a.status, reset)
        print(limit_line(limit_state()))
        return 0

    root = find_root(a.root)
    if a.command == "save":
        if not a.task or not a.next:
            ap.error("save には --task と --next が要る（次の一手が無い控えは、続きを始められない）")
        path = save(root, {key: getattr(a, key) for key, _ in FIELDS})
        print(f"控えを書きました: {path}")
        return 0
    if a.command == "clear":
        path = root / NAME
        if path.is_file():
            path.unlink()
            print(f"控えを消しました: {path}")
        return 0
    data = load(root)
    if not data:
        return 1
    print(json.dumps(data, ensure_ascii=False) if a.json else "\n".join(lines_of(data)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
