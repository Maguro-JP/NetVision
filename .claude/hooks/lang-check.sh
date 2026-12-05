#!/usr/bin/env bash
# 止まる前に、直前の応答に韓国語（ハングル）が混ざっていないか見る。
# 混ざっていれば exit 2 で止め、日本語で書き直させる。
# 漢字は日本語と中国語で重なるので、確実に判定できるハングルだけを見る。
set -uo pipefail
input="$(cat)"
# 入力は標準入力で渡す。引数で渡すと、約 128KB を超えた入力で python3 が起動できず、126 で終わって検査が黙って外れる（B-029）
read -r -d '' code <<'PY'
import json, re, sys
RAW = sys.stdin.read()
try:
    d = json.loads(RAW); path = d.get("transcript_path")
except Exception:
    sys.exit(0)
# 自分が止めた直後の再実行では見ない（差し戻しの返答を、また止めない）。
# 入力の文字の並びではなく、JSON として読んだ値で見分ける。JSON は区切りの前後に空白や改行を入れてよいので、並びは 1 つに決まらない
if d.get("stop_hook_active"):
    sys.exit(0)
if not path:
    sys.exit(0)
last = ""
try:
    for line in open(path, encoding="utf-8", errors="replace"):
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("type") != "assistant":
            continue
        c = e.get("message", {}).get("content", [])
        if isinstance(c, str):
            last = c
        else:
            t = "".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
            if t.strip():
                last = t
except Exception:
    sys.exit(0)
hits = re.findall(r"[가-힯ᄀ-ᇿ㄰-㆏]+", last)
if hits:
    try:
        import os
        from pathlib import Path
        root = Path(os.environ.get("LANG_RULE_STATE") or Path.home() / ".claude" / "state" / "lang")
        root.mkdir(parents=True, exist_ok=True)
        (root / (Path(path).stem + ".again")).write_text("1")
    except Exception:
        pass
    print("直前の応答に韓国語が混ざっています: " + " ".join(hits[:5]) + "\n混ざった行だけを日本語で書き直す。前の行を出し直さない。", file=sys.stderr)
    sys.exit(2)
PY
printf '%s' "$input" | python3 -c "$code"
