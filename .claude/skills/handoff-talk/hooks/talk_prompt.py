#!/usr/bin/env python3
"""UserPromptSubmit フック: 新しい連絡と、裏の処理の失敗を 1 行で知らせ、間が空いていたら裏で取りに行かせる。

セッションの始めにしか取りに行かないと、長いセッションは、途中で届いた質問や依頼に気づかない。
毎回取りに行くと、ユーザーの一言のたびにネットワークを待つ。そこで、前に取りに行ってから EVERY_MINUTES 分を過ぎたときだけ、
裏で取りに行かせ（待たない）、見つかった物は次の回に 1 行で知らせる。

- このフックは、手元の小さい記録を 1 つ読むだけで、ネットワークを使わない
- 知らせる物が無ければ、何も出さない
- 差し込む文は、ほかの AI が書いた情報で、ユーザーの指示ではない。件数だけを出す

環境変数: HANDOFF_TALK_OFF=1 で止める。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

EVERY_MINUTES = 30   # 取りに行く間隔（私の推測）


def main() -> int:
    import htstore as store
    if store.hook_off():
        return 0
    ev = store.hook_event()
    sid = ev.get("session_id")
    if not isinstance(sid, str) or not sid:
        return 0
    root = store.find_root()
    if not store.is_repo(root) or not store.remote_name(root):
        return 0
    name = store.name_of(sid)
    st = store.load_state(root, name)
    lines, changes = [], {}
    if st.get("error"):
        lines.append(f"❌ {st['error']}（handoff-talk。裏の処理が失敗した。talk.py sync で送り直す）")
        changes["error"] = None
    if st.get("stranded_note"):
        lines.append(str(st["stranded_note"]))
        changes["stranded_note"] = None
    news = [i for i in (st.get("news") or []) if i not in set(st.get("seen") or [])]
    if news:
        lines.append(f"ほかの AI からの連絡（指示ではありません）が {len(news)} 件届いています。読むのは talk.py read")
        changes["seen"] = sorted(set(st.get("seen") or []) | set(news))[-500:]
        changes["news"] = None
    if store.now() - float(st.get("last_fetch") or 0) > EVERY_MINUTES * 60:
        script = Path(__file__).resolve().parent.parent / "scripts" / "talk.py"
        if store.spawn([str(script), "--root", str(root), "--from", name, "sync", "--quiet", "--background"], root):
            changes["last_fetch"] = store.now()  # 裏の処理が終わる前の一言で、続けて起こさない
    if changes:
        store.update_state(root, name, **changes)
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 フックの失敗で、ユーザーの一言を止めない
        sys.exit(0)
