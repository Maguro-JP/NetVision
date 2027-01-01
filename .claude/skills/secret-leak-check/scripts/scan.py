#!/usr/bin/env python3
"""機密情報の混入をスキャンする。

  scan.py --tree              作業ツリー全体（追跡していないファイルも。.gitignore で外した物は除く）
  scan.py --diff              未コミットの変更（staged + unstaged + 追跡していないファイル）
  scan.py --diff <base>..<head>  指定範囲の差分
  scan.py --history           全コミットの履歴（公開前・公開後の確認用）

検出があれば終了コード 1。git が失敗して読めなかったとき（無い範囲、リポジトリの外）は終了コード 3 で、「検出なし」とは出さない。誤検知は行末に `secret-leak-check: ignore` を書くか、
.secretignore に glob を並べて抑止する。
"""
import argparse, locale, math, re, subprocess, sys
from pathlib import Path

# ---- ルール ---------------------------------------------------------------
# (名前, 正規表現, 深刻度)  深刻度: high=ほぼ確実に本物 / medium=要確認
RULES = [
    ("Anthropic API key",   r"sk-ant-(?:api|admin)[A-Za-z0-9_\-]{20,}", "high"),
    ("OpenAI API key",      r"sk-(?:proj-)?[A-Za-z0-9]{40,}",           "high"),
    ("GitHub token",        r"gh[pousr]_[A-Za-z0-9]{36,}",              "high"),
    ("GitHub fine-grained", r"github_pat_[A-Za-z0-9_]{50,}",            "high"),
    ("AWS access key",      r"(?<![A-Z0-9])A(?:KIA|SIA)[0-9A-Z]{16}(?![A-Z0-9])", "high"),
    ("Google API key",      r"AIza[0-9A-Za-z_\-]{35}",                  "high"),
    ("Slack token",         r"xox[baprs]-[0-9A-Za-z\-]{10,}",           "high"),
    ("Slack webhook",       r"https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}", "high"),
    ("Stripe secret key",   r"(?<![A-Za-z0-9])[sr]k_live_[A-Za-z0-9]{20,}", "high"),
    ("SendGrid key",        r"SG\.[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}", "high"),
    ("Private key block",   r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----", "high"),
    ("JWT",                 r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}", "medium"),
    ("Basic auth in URL",   r"[a-z][a-z0-9+.\-]*://[^/\s:@]+:[^/\s:@]{3,}@[^\s/]+", "high"),
    ("Postgres/MySQL URL",  r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://[^\s]*:[^\s@]+@[^\s]+", "high"),
    ("npm token",           r"npm_[A-Za-z0-9]{36}",                     "high"),
    ("Hugging Face token",  r"hf_[A-Za-z0-9]{30,}",                     "high"),
]

# 変数名から拾う（値が十分に無作為なときだけ）
ASSIGN = re.compile(
    r"""(?ix)
    \b(?P<key>[A-Za-z0-9_.\-]*(?:secret|token|passwd|password|api[_\-]?key|
       access[_\-]?key|private[_\-]?key|credential|auth)[A-Za-z0-9_.\-]*)
    \s*[:=]\s*
    (?P<q>["']?)(?P<val>[A-Za-z0-9+/=_\-]{16,})(?P=q)
    """)

# ---- 誤検知の抑止 ---------------------------------------------------------
PLACEHOLDER = re.compile(
    r"(?i)(your[_\-]?|my[_\-]?|the[_\-]?)?(api[_\-]?key|secret|token|password|xxx+|"
    r"placeholder|example|sample|dummy|changeme|redacted|<[^>]+>|\$\{[^}]+\}|"
    r"\{\{[^}]+\}\}|foo|bar|test|fake|abc123|000+|111+|aaa+)")

# ドキュメントで形式を説明するときの役割名。値の位置にこれが出たら例示である。
DOC_WORDS = re.compile(
    r"(?i)\b(user(name)?|pass(wd|word)?|host(name)?|localhost|scheme|domain|"
    r"dbname|myuser|mypass|someone|admin:admin)\b")

# URL の認証情報部分だけを取り出す（scheme://ここ@host）
URL_CRED = re.compile(r"^[a-z][a-z0-9+.\-]*://([^/\s@]+)@", re.I)

SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build", "__pycache__",
             ".venv", "venv", ".next", "target", "corpus"}
SKIP_SUFFIX = {".lock", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf",
               ".woff", ".woff2", ".ttf", ".zip", ".gz", ".tar", ".mp4", ".svg"}
SKIP_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
              "Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock"}
IGNORE_MARK = "secret-leak-check: ignore"


def entropy(s: str) -> float:
    if not s:
        return 0.0
    return -sum((n := s.count(c) / len(s)) * math.log2(n) for c in set(s))


def is_placeholder(val: str) -> bool:
    v = val.strip()
    if PLACEHOLDER.fullmatch(v):
        return True
    # URL は認証情報の部分だけで判断する。ホスト名やパスまで含めて
    # エントロピーを測ると、長いだけの例示が実物に見えてしまう。
    m = URL_CRED.match(v)
    if m:
        cred = m.group(1)
        if DOC_WORDS.search(cred) or PLACEHOLDER.fullmatch(cred):
            return True
        return entropy(cred) < 2.5
    if DOC_WORDS.search(v) and entropy(v) < 3.8:
        return True
    return bool(PLACEHOLDER.search(v)) and entropy(v) < 3.5


def load_ignores() -> list:
    p = Path(".secretignore")
    if not p.exists():
        return []
    return [l.strip() for l in p.read_text().splitlines()
            if l.strip() and not l.startswith("#")]


def ignored(path: str, globs: list) -> bool:
    q = Path(path)
    if any(part in SKIP_DIRS for part in q.parts):
        return True
    if q.suffix.lower() in SKIP_SUFFIX or q.name in SKIP_NAMES:
        return True
    if ".example" in q.name or q.name.endswith(".sample"):
        return True
    return any(q.match(g) for g in globs)


def scan_line(line: str):
    """1行を調べて (ルール名, 深刻度, 一致文字列) を返す。

    同じ箇所に複数のルールが当たったら最初の1つだけ報告する。
    1つの秘密が2件に化けると、対応すべき件数が見えなくなるため。
    """
    if IGNORE_MARK in line:
        return
    taken = []

    def overlaps(a, b):
        return any(not (b <= x or a >= y) for x, y in taken)

    for name, pat, sev in RULES:
        for m in re.finditer(pat, line):
            hit = m.group(0)
            if is_placeholder(hit) or overlaps(*m.span()):
                continue
            taken.append(m.span())
            yield name, sev, hit
    for m in ASSIGN.finditer(line):
        val = m.group("val")
        if is_placeholder(val) or entropy(val) < 3.6:
            continue
        if overlaps(*m.span("val")):
            continue          # 上のルールで既に出ている
        taken.append(m.span("val"))
        yield f"高エントロピーな値 ({m.group('key')})", "medium", val


def redact(s: str) -> str:
    return s[:6] + "…" + s[-4:] if len(s) > 14 else s[:3] + "…"


class Unreadable(Exception):
    """git が失敗して、見る物を読めなかった。"""


def git_error(stderr: str, code: int) -> str:
    return (stderr.strip().splitlines() or [f"終了コード {code}"])[0][:200]


def run(cmd, must=False):
    """コマンドの出力。must が真なら、失敗を Unreadable にする（読めなかったことを、空の出力に見せない）。"""
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if must and r.returncode != 0:
        raise Unreadable(f"{' '.join(cmd[:2])}: {git_error(r.stderr, r.returncode)}")
    return r.stdout


def ls_files(*args):
    """git ls-files の一覧。-z で受けるのは、日本語などの名前に git が引用符を付けて出し、その名前では開けなくなるため。"""
    return [f for f in run(["git", "ls-files", "-z", *args]).split("\0") if f]


def untracked():
    """まだ git add していないファイル。次の git add でコミットに入るので、追跡している物と同じに見る。

    .gitignore で外した物はコミットに入らないので除く。
    """
    return ls_files("--others", "--exclude-standard")


C_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}


def added_path(line):
    """差分の「+++ b/名前」の行から、ファイルの名前を返す。その行でなければ None。

    git は、日本語・引用符・バックスラッシュ・改行のある名前を "b/\\350\\250\\255.txt" の形（C の書き方、
    バイトは 8 進）で出し、空白のある名前の後ろにはタブを付ける。そのまま読むと、名前の行を見落として
    直前のファイルの名前で報告することになるので、元の名前に戻す。
    """
    if line.endswith("\t"):
        line = line[:-1]
    if line.startswith("+++ b/"):
        return line[6:]
    if line.startswith('+++ "b/') and line.endswith('"'):
        raw = re.sub(rb"\\([0-7]{3}|.)",
                     lambda m: bytes([int(m.group(1), 8)]) if len(m.group(1)) == 3
                     else C_ESCAPES.get(m.group(1), m.group(1)),
                     line[7:-1].encode("utf-8", "replace"))
        return raw.decode("utf-8", "replace")
    return None


# 差分の形は git の設定で変わる。色の記号、外の diff、名前の前の字（diff.noprefix、diff.mnemonicPrefix）を、
# 設定に関わらず同じ形にそろえる。そろえないと、設定のある人の手元でだけ、足した行や名前の行を読めなくなる
DIFF_FORMAT = ["--unified=0", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]


def iter_added(globs, rev, command, *args):
    """git diff か git show の差分から、足した行を (名前, 行の番号, 中身) で返す。検査から外すファイルの行は返さない。

    名前の行（+++ b/名前）は、ファイルごとの見出し（diff --git）から最初の @@ までにだけ出る。@@ のあとの
    「+」で始まる行は、「+++」で始まっていても足した行の中身。場所で見分けないと、「++」で始まる中身を名前の行
    として飛ばし、中身に書かれた名前で、続く行を別のファイルの物として読んでしまう。
    行は改行（LF）だけで分ける。中身にある CR などで分けると、行の途中から後ろを見出しに見せられる。
    """
    r = subprocess.run(["git", command, *DIFF_FORMAT, *args], capture_output=True)
    if r.returncode != 0:  # 無い範囲やリポジトリの外では、git は何も出さずに失敗する。空の差分として読むと「検出なし」になる
        raise Unreadable(f"git {command}: {git_error(r.stderr.decode(errors='replace'), r.returncode)}")
    out = r.stdout
    path, ln, in_hunk, binary = "?", 0, False, False
    for line in out.decode(locale.getpreferredencoding(False), "replace").split("\n"):
        if line.startswith("diff --"):
            in_hunk = False
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            ln, in_hunk = (int(m.group(1)) if m else 0), True
        elif not in_hunk:
            p = added_path(line)
            path = path if p is None else p
            binary = binary or line.startswith("Binary files ")
        elif line.startswith("+"):
            if not ignored(path, globs):
                yield path, ln, line[1:]
            ln += 1
    if binary:
        yield from iter_binary(globs, rev, command, *args)


def iter_binary(globs, rev, command, *args):
    """差分が中身を出さなかったファイルを、その版の中身で、--tree と同じ読み方で返す。

    git は、NUL を含むファイルと、.gitattributes で binary にしたファイルの差分を「Binary files … differ」の
    1 行にする。差分の行だけを読むと、その中の鍵が --diff と --history で見つからない。足された行だけは
    取り出せないので、足された・変わったファイルの全部の行を見る。消したファイルは見ない。
    rev が None なら作業ツリーのファイル、あれば「rev:名前」の版を読む。
    """
    names = run(["git", command, "--numstat", "-z", "--no-renames", "--diff-filter=d", *args], must=True).split("\0")
    top = run(["git", "rev-parse", "--show-cdup"]).strip() if rev is None else ""
    for path in (n[4:] for n in names if n.startswith("-\t-\t")):
        if ignored(path, globs):
            continue
        if rev is not None:
            blob = subprocess.run(["git", "cat-file", "blob", f"{rev}:{path}"], capture_output=True)
            if blob.returncode != 0:
                raise Unreadable(f"git cat-file: {rev[:12]}:{path} を読めない")
            data = blob.stdout
        else:
            try:
                data = Path(top, path).read_bytes()
            except OSError:
                continue
        for i, line in enumerate(data.decode(locale.getpreferredencoding(False), "replace").splitlines(), 1):
            yield path, i, line


def iter_files(files, globs):
    for f in files:
        if ignored(f, globs):
            continue
        try:
            for i, line in enumerate(Path(f).read_text(errors="replace").splitlines(), 1):
                yield f, i, line
        except (OSError, IsADirectoryError):
            continue


def iter_tree(globs):
    files = ls_files()
    if files:
        files += untracked()
    else:
        files = [str(p) for p in Path(".").rglob("*") if p.is_file()]
    yield from iter_files(files, globs)


def iter_diff(globs, rng=None):
    # 範囲が「..」を含まないときは、作業ツリーとの比較。git diff は追跡していないファイルを出さないので、足して見る。
    # コミットの範囲（base..head）を聞かれたときは、その範囲に無い手元のファイルを混ぜない
    run(["git", "rev-parse", "--git-dir"], must=True)  # リポジトリの外では差分を読めない。空の出力を「検出なし」に見せない
    if not rng and subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], capture_output=True).returncode != 0:
        # コミットがまだ無いリポジトリでは、HEAD との差分が取れない。空の木と比べて、git add した物を全部見る
        rng = run(["git", "hash-object", "-t", "tree", "/dev/null"], must=True).strip()
    if not rng or ".." not in rng:
        yield from iter_files(untracked(), globs)
        head = None
    else:
        head = rng.split("..")[-1].lstrip(".") or "HEAD"
    yield from iter_added(globs, head, "diff", rng or "HEAD")


def iter_history(globs):
    for sha in run(["git", "rev-list", "--all"], must=True).split():
        for path, _, line in iter_added(globs, sha, "show", "--format=", sha):
            yield f"{sha[:8]}:{path}", 0, line


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--tree", action="store_true")
    g.add_argument("--diff", nargs="?", const="", metavar="RANGE")
    g.add_argument("--history", action="store_true")
    a = ap.parse_args()

    globs = load_ignores()
    if a.history:
        src, label = iter_history(globs), "履歴（全コミット）"
    elif a.diff is not None:
        src, label = iter_diff(globs, a.diff or None), f"差分 {a.diff or 'HEAD'}"
    else:
        src, label = iter_tree(globs), "作業ツリー"

    seen, findings, unread = set(), [], ""
    try:
        for path, ln, line in src:
            for name, sev, hit in scan_line(line):
                k = (path, name, hit)
                if k in seen:
                    continue
                seen.add(k)
                findings.append((sev, path, ln, name, hit))
    except Unreadable as e:
        unread = str(e)

    print(f"== secret-leak-check: {label} ==")
    if unread:  # 読めなかったことを、0 件に見せない。ここまでに見つけた物は、下に出す
        print(f"  ❌ 読めない: git が失敗したので、全部は見ていない（{unread}）。範囲の名前（ブランチ、コミット）と、リポジトリの中で動かしているかを確かめる")
    if not findings:
        if unread:
            return 3
        print("  検出なし")
        return 0

    findings.sort(key=lambda f: (f[0] != "high", f[1]))
    label_of = {"high": "重大", "medium": "注意"}
    for sev, path, ln, name, hit in findings:
        mark = "!!" if sev == "high" else " ?"
        loc = f"{path}:{ln}" if ln else path
        print(f"  {mark} [{label_of.get(sev, sev)}] {name}\n       {loc}\n       {redact(hit)}")
    high = sum(1 for f in findings if f[0] == "high")
    print(f"\n  重大 {high} / 注意 {len(findings)-high}")
    print("  本物なら まず鍵をローテート、次に履歴から除去。順序を逆にしない。")
    return 3 if unread else 1


if __name__ == "__main__":
    sys.exit(main())
