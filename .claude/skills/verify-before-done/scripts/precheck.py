#!/usr/bin/env python3
"""PR を作る前・マージの前・main に push する前の確認を 1 本で行い、結果を記録する。

出したあとに間違いが分かると、直すのはユーザーになる。検査を手で選ぶと抜けるので、ここで全部を順に動かし、
HEAD ごとの結果を ~/.claude/state/pr-gate/<repo>.json に残す。pr_gate.py（PreToolUse）がこの記録を見て、
通っていない HEAD の PR の作成と main への push を止める。

動かすもの（あるものだけ）: コミットメッセージの ID・URL・メールの検査、git diff --check、
CI と同じ lint（ci_lint.py。.github/workflows の run にある ruff check・eslint・npm run lint などを同じ引数で流し、分かれ目から増えた指摘で落とす。
ツールが無ければ「飛ばした」と出し、通ったことにしない）、./scripts/validate.sh、
テストのファイル（scripts/run-tests.py があれば、CI と同じ集まり。無ければ .claude/skills/*/scripts/test_*.py）、
.claude/hooks/test.sh（リポジトリ自身のテストの台本。無ければ pytest）、
ja-proofread・content-audit・secret-leak-check・user-terms・ui-design・readme・knowledge の差分（base との分かれ目から。user-terms と ui-design と readme と knowledge は注意で、落とさない）、
code-check の crash・vuln・info の差分（バグやクラッシュ・不具合や脆弱性・情報の扱いや漏洩。重大で落とす）、
no-fake の fake_scan の差分（見せかけの形、握りつぶし、弱めた検査、消したテスト。重大で落とし、注意は数だけ出す）、
バグの帳簿で状態が進んだ節の Issue を閉じる行（auto-dev の issues.py fixes --check。コミットメッセージに `Fixes #N` が無ければ注意で、落とさない）、
npm test（package.json に test があり node_modules があるとき）。

使い方: precheck.py [--base <ref>]   base の既定は origin のデフォルトブランチ。差分の検査は、base との分かれ目（git merge-base）から後だけを見る
環境変数: PR_GATE_STATE=dir  記録の保存先（既定は ~/.claude/state/pr-gate）
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def sh(cmd, timeout=900):
    try:
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout)  # code-check: ignore 固定の文字列（ユーザーの入力は入らない）
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def repo_name() -> str:
    code, url = sh(["git", "remote", "get-url", "origin"])
    name = re.sub(r"\.git$", "", url.rstrip("/").split("/")[-1]) if code == 0 and url else Path.cwd().name
    return name.lower()


def default_base() -> str:
    code, ref = sh(["git", "symbolic-ref", "-q", "refs/remotes/origin/HEAD"])
    if code == 0 and ref:
        return ref.replace("refs/remotes/", "")
    for b in ("origin/main", "origin/master", "origin/develop"):
        if sh(["git", "rev-parse", "-q", "--verify", b])[0] == 0:
            return b
    return "HEAD~1"


def fork_point(base: str) -> str:
    """base との分かれ目（git merge-base）。分かれ目が取れなければ base のまま。
    差分の検査に base の先頭を渡すと、base が進んだ分（他人が直した行）が「足した行」として出て、
    触っていない行の重大で落ちる（配布のブランチが base より古いときに起きた）。分かれ目から後だけを見せる。"""
    code, out = sh(["git", "merge-base", base, "HEAD"])
    return out.strip() if code == 0 and re.fullmatch(r"[0-9a-f]{40,64}", out.strip()) else base


def pass_by_text(name: str, code: int, out: str) -> bool:
    if name == "proofread":
        # 注意（訳語、強調の記号、読点）は直す目安で、出す前に止める理由にはしない。重大（文字の混入、英語の出だし）だけで判定する
        return bool(re.search(r"重大 0 /", out))
    if name == "content-audit":
        return bool(re.search(r"重大 0 / 注意 0", out))
    if name == "secret-leak-check":
        return "検出なし" in out
    if name == "pytest":
        # 5 は「集めたテストが 0 件」。tests/ に Python 以外のテストしか無いリポジトリで出る。落ちたのではない
        return code in (0, 5)
    return code == 0


def missing_parts(out: str) -> str:
    """落ちた段の出力から、この環境に無い部品（Python のモジュール、システムのライブラリ）の名前を拾って、1 行に足す文にする。
    試験が、差分のせいではなく、環境に依存が入っていないために落ちたとき、最後の 1 行（「1 error」）だけでは分からず、
    原因を調べ直すことになった。"""
    names = [m.split(".")[0] for m in re.findall(r"ModuleNotFoundError: No module named '([\w.]+)'", out)]
    names += re.findall(r"ImportError: ([\w.+-]+\.so[\w.]*): cannot open shared object file", out)
    names = list(dict.fromkeys(names))
    return f"（この環境に無い部品: {'、'.join(names[:4])}{' ほか' if len(names) > 4 else ''}）" if names else ""


def steps_for_tests() -> list:
    """テストのファイルを 1 本ずつ動かす段。CI がテストを動かす scripts/run-tests.py があれば、それが並べる集まりと同じにする。
    食い違うと、手元の precheck は通るのに、PR の CI がテストで落ちる（スキルの外に置いたテストを、手元では動かしていなかった）。
    無いリポジトリ（スキルを配った先）では、スキルのテストだけを動かす。そのリポジトリ自身のテストは、test.sh か pytest の段が決める。"""
    runner = Path("scripts/run-tests.py")
    names = None
    if runner.exists() and "--list" in runner.read_text(encoding="utf-8", errors="replace"):
        cmd = [sys.executable, str(runner), "--list"]
        code, out = sh(cmd)
        if code != 0:
            return [("tests", cmd)]  # 並べられないのは、通ったのではない。この段が落ちて、理由を出す
        listed = out.splitlines()
        if listed and all(Path(n).name.startswith("test_") and n.endswith(".py") and Path(n).is_file() for n in listed):
            names = listed
    if names is None:
        names = sorted(glob.glob(".claude/skills/*/scripts/test_*.py"))
    steps = []
    for t in names:
        parts = t.split("/")
        in_skill = len(parts) == 5 and parts[:2] == [".claude", "skills"] and parts[3] == "scripts"
        steps.append((parts[2] + "/" + parts[4] if in_skill else t, [sys.executable, "-I", t]))
    return steps


def main() -> int:
    """検査と試験を、1 つの一時の置き場の中で動かして、終わりに置き場ごと消す。
    試験には、作った一時のディレクトリを消し忘れる物がある（配布の検査を回した日に、/tmp に 2 万個を超えて残っていた）。"""
    scratch = tempfile.mkdtemp(prefix="precheck-")
    os.environ.update(TMPDIR=scratch, TEMP=scratch, TMP=scratch)
    try:
        return run()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def run() -> int:
    base = default_base()
    if len(sys.argv) >= 3 and sys.argv[1] == "--base":
        base = sys.argv[2]
    code, sha = sh(["git", "rev-parse", "HEAD"])
    if code != 0:
        print("git のリポジトリではない"); return 1
    since = fork_point(base)  # 差分の検査には、base の先頭ではなく、分かれ目を渡す
    steps = [("git diff --check", f"git diff --check {since}")]
    ci_lint = Path(__file__).resolve().parent / "ci_lint.py"
    if ci_lint.exists():
        # CI が流している lint を同じ引数で流す。流さないと、手元の precheck は通るのに PR の CI が落ちる（B-026）。
        # 分かれ目から増えた指摘だけで落とすので、main がもともと赤くても進める。lint は速いので前に置く
        steps.append(("lint", [sys.executable, str(ci_lint), "--diff", since]))
    if Path("scripts/validate.sh").exists():
        steps.append(("validate", "./scripts/validate.sh"))
    steps += steps_for_tests()
    has_pytest = sh([sys.executable, "-c", "import pytest"])[0] == 0
    if Path(".claude/hooks/test.sh").exists():
        # repo-bootstrap が置いた、そのリポジトリ自身のテストの台本。何をどう流すか（部品が無ければ飛ばす、など）はここが決める。
        # 素の pytest を全体に当てると、台本が飛ばす試験まで集めて、環境に無い依存で落ちる
        steps.append(("test.sh", "echo '{}' | bash .claude/hooks/test.sh"))
    elif has_pytest and (Path("tests").is_dir() or Path("pytest.ini").exists()):
        steps.append(("pytest", f"{sys.executable} -m pytest -q -x"))
    for name, path in (("proofread", ".claude/skills/ja-proofread/scripts/proofread.py"),
                       ("content-audit", ".claude/skills/content-audit/scripts/audit.py"),
                       ("secret-leak-check", ".claude/skills/secret-leak-check/scripts/scan.py"),
                       ("user-terms", ".claude/skills/user-terms/scripts/terms.py"),
                       ("ui-design", ".claude/skills/ui-design/scripts/ui_check.py"),
                       ("readme", ".claude/skills/readme-showcase/scripts/readme_check.py"),
                       ("knowledge", ".claude/skills/research-to-tech/scripts/knowledge.py")):
        if Path(path).exists():
            steps.append((name, f"{sys.executable} {path} --diff {since}"))
    # code-check の 3 本（バグやクラッシュ・不具合や脆弱性・情報の扱いや漏洩）。重大で NG。テストは上で流すので crash は --no-tests
    for name, path, extra in (("crash", ".claude/skills/code-check/scripts/crash_check.py", " --no-tests"),
                              ("vuln", ".claude/skills/code-check/scripts/vuln_scan.py", ""),
                              ("info", ".claude/skills/code-check/scripts/info_scan.py", "")):
        if Path(path).exists():
            steps.append((name, f"{sys.executable} {path} --diff {since}{extra}"))
    # no-fake の差分の検査（見せかけの形、握りつぶし、弱めた検査、消したテスト）。重大で NG。注意は、最後の行に数だけ出る
    if Path(".claude/skills/no-fake/scripts/fake_scan.py").exists():
        steps.append(("no-fake", f"{sys.executable} .claude/skills/no-fake/scripts/fake_scan.py . --diff {since}"))
    # 変わった試験を疑う（何を確かめる試験かが書いてあるか、確かめる文があるか、本物の HOME や今の時刻に寄っていないか）。注意で、落とさない
    if Path(".claude/skills/no-fake/scripts/tests_doubt.py").exists():
        steps.append(("test-doubt", f"{sys.executable} .claude/skills/no-fake/scripts/tests_doubt.py . --diff {since}"))
    # 帳簿の確認待ちのうち、直しがこの PR（今の HEAD）に入っている件。確認待ちのまま main に入れると、直っている件が直っていないように
    # 見え続ける（担当のブランチのコミットを書いた件は、squash のあと settle でも確かめられない）。NG。main に入り済みの遅れは出さない
    if Path(".claude/skills/bug-first/scripts/bugs.py").exists() and Path("docs/reports/bugs.md").exists():
        steps.append(("ledger", f"{sys.executable} .claude/skills/bug-first/scripts/bugs.py --pending"))
    # 帳簿（docs/reports/bugs.md）で状態が確認待ちか修正済みに進んだ節に Issue の番号があるのに、コミットメッセージに Fixes #N が無いときの知らせ。
    # 注意で、落とさない。PR の本文に書く道もあり、PR を作る前のここからは本文が見えない
    if Path(".claude/skills/auto-dev/scripts/issues.py").exists() and Path("docs/reports/bugs.md").exists():
        steps.append(("fixes", f"{sys.executable} .claude/skills/auto-dev/scripts/issues.py fixes --check --base {since}"))
    if Path("package.json").exists() and Path("node_modules").is_dir():
        try:
            if "test" in json.loads(Path("package.json").read_text(encoding="utf-8")).get("scripts", {}):
                steps.append(("npm test", "npm test --silent"))
        except ValueError:
            pass
    results = []
    # コミットメッセージに、セッションの URL・Routine の ID・noreply 以外のメールが無いこと（public では書かない）
    code, msgs = sh(["git", "log", f"{base}..HEAD", "--format=%B"])
    leak = re.findall(r"claude\.ai/code/session_\w+|\bsession_01\w+|\btrig_01\w+|[\w.+-]+@(?!anthropic\.com\b|users\.noreply\.github\.com\b)[\w-]+\.[a-z]{2,}", msgs) if code == 0 else []
    results.append({"name": "commit messages", "exit": 1 if leak else 0, "ok": not leak, "tail": ("ID や URL やメールが入っている: " + ", ".join(sorted(set(leak))))[:200] if leak else "ID・URL・メール無し"})
    print(f"  {'OK' if not leak else 'NG'}  commit messages: {results[-1]['tail']}")
    for name, cmd in steps:
        code, out = sh(cmd)
        ok = pass_by_text(name, code, out)
        tail = [l for l in out.splitlines() if l.strip()][-1:] or [""]
        note = "" if ok else missing_parts(out)
        line = tail[0][:90] + note if note else tail[0]  # 足す文があるときだけ、元の行を縮めて、1 行に収める
        results.append({"name": name, "exit": code, "ok": ok, "tail": line[:200]})
        print(f"  {'OK' if ok else 'NG'}  {name}: {line[:160]}")
    ok = all(r["ok"] for r in results)
    name = repo_name()
    root = Path(os.environ.get("PR_GATE_STATE") or Path.home() / ".claude" / "state" / "pr-gate")
    root.mkdir(parents=True, exist_ok=True)
    stamp = {"repo": name, "sha": sha, "base": base, "ok": ok, "ts": int(time.time()), "steps": results}
    (root / f"{name}.json").write_text(json.dumps(stamp, ensure_ascii=False, indent=1), encoding="utf-8")
    n = sum(1 for r in results if r["ok"])
    print(f"確認 {name} {sha[:7]} base={base}: {'通った' if ok else '落ちた'} {n}/{len(results)}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
