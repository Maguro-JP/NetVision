#!/usr/bin/env python3
"""不具合や脆弱性: 自分のコードの穴を型で見つける。依存の CVE は vuln-watch、鍵の有無は secret-leak-check。

型の一覧は references/patterns.md。元は Bandit（PyCQA、Apache-2.0）の B 番号と OWASP Top 10 の分類。
ruff があれば flake8-bandit の S の規則も使い（astral-sh/ruff、MIT）、無くてもここの正規表現だけで動く。
正規表現を必ず動かすのは、ruff の無いリポジトリ（配った先）でも同じ穴を見つけるため。

実績のあるツールを先に使う（bandit、semgrep、ruff の S、pip-audit、npm audit）。ツールの無い言語は、ここの正規表現で補う。
ツールのある言語も、ツールが何も出さなかった行と、ツールより重く見た行は、正規表現で見る（ツールの規則の束に無い型を、落とさないため）。
--regex を付けると正規表現も全部動かす（ツールの取りこぼしを見たいとき）。

使い方: vuln_scan.py [root] [--diff <base>] [--json] [--no-ruff] [--regex]
終了コード: 重大があれば 1
抑止: 行末に `code-check: ignore`、ファイルの先頭に `code-check: ignore-file`
"""

import ast
import re
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tools  # noqa: E402
from common import (Finding, code_files, file_ignored, first_json, is_test, line_ignored, near, parse_args, read_text, relpath, report,  # noqa: E402
                    run, scope_to_diff, target_files)

PY = {".py"}
JS = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}
SH = {".sh", ".bash"}
ALL = PY | JS | SH

# (ID, 拡張子, 正規表現, 重さ, 何, 直し方)。重さが callable のときは (lines, i, m) を受けて重さを返す
NONLIT = r"\(\s*(?!\s*[\"'`]|\s*\))"  # 引数が文字列リテラルでも空でもない
SECRET_NEAR = r"\b(password|passwd|pwd|token|secret|otp|nonce|session|api_key|apikey|salt|key)\b"  # code-check: ignore 検出の正規表現であり、鍵ではない
DYN_PY = r"(\bf[\"']|\.format\(|%\s*\(|%\s*[a-zA-Z_]|\+\s*[a-zA-Z_]|[a-zA-Z_\]\)]\s*\+)"
DYN_JS = r"(`[^`]*\$\{|\+\s*[a-zA-Z_]|[a-zA-Z_\]\)]\s*\+)"
CP_JS = r"[\"'](?:node:)?child_process[\"']"  # child_process を読み込む文字列（require、import）
# 英語の update や delete を含む f-string を SQL と取り違えないよう、SQL の形（FROM、INTO、SET、WHERE x =）まで見る
SQL = r"(\bSELECT\s+[\w*,.\s]+\s+FROM\s|\bINSERT\s+INTO\s|\bUPDATE\s+\w+\s+SET\s|\bDELETE\s+FROM\s|\bWHERE\s+[\w.]+\s*(=|LIKE|IN)\b)"


def sev_weak_hash(lines, i, m):
    if re.search(r"usedforsecurity\s*=\s*False", lines[i][m.start():]):
        return "注意"  # 安全のための用途ではないと書いてある。bandit も弱い指摘にする
    return "重大" if near(lines, i, SECRET_NEAR) else "注意"


XML_PARSE = r"\b(ET|CET|cElementTree|ElementTree|etree|minidom|pulldom|expatbuilder|expatreader|sax)\.(parse|fromstring|XML|parseString|iterparse|XMLParser|make_parser|create_parser)\(|\bxml\.(sax|dom\.\w+|etree\.\w+)\.(parse|fromstring|XML|parseString|iterparse|XMLParser|make_parser|create_parser)\("


def sev_xml_parse(lines, i, m):
    # defusedxml を読み込むファイルは、同じ名前でも安全な版を呼んでいる
    return None if any(re.search(r"\bdefusedxml\b", l) for l in lines) else "重大"


def sev_no_timeout(lines, i, m):
    """呼び出しの閉じかっこまで（最大 12 行）に timeout が無ければ注意。"""
    depth, text = 0, ""
    for l in lines[i:i + 12]:
        text += l[m.start():] if not text else "\n" + l
        depth = text.count("(") - text.count(")")
        if depth <= 0:
            break
    return None if re.search(r"\btimeout\s*=\s*(?!None\b)", text) else "注意"


def tool_sev(code, lines, row, sev):
    """bandit と ruff の重さを、正規表現の経路と同じ決め方にそろえる。入っているツールで同じ行の重さが変わらないようにするため。
    鍵の直書き（B105〜B107、S105〜S107）は重大、md5 と sha1（B303、B324、S303、S324）は sev_weak_hash、timeout の無い呼び出し（B113、S113）は注意。"""
    n = code[1:]
    line = lines[row - 1] if 0 < row <= len(lines) else ""
    if n in ("105", "106", "107"):
        return "重大"
    if n == "113":
        return "注意"
    if n == "311":
        return sev_random(lines, row - 1, None) if line else sev
    if n in ("303", "324"):
        return sev_weak_hash(lines, row - 1, re.search(r"\b(md5|sha1)\b", line, re.I) or re.search("", line)) if line else sev
    return sev


def sev_random(lines, i, m):
    # 鍵の近く以外は、検出は残して情報にする（B311・S311 と同じ重さ。私の推測で、親が決めた）
    return "重大" if near(lines, i, SECRET_NEAR) else "情報"


def sev_dom(lines, i, m):
    rhs = (m.group("rhs") or "").strip().rstrip(";").strip()
    if rhs in ('""', "''", "``"):
        return None  # 空にするだけ
    return "注意" if re.match(r"^[\"'`][^$`]*[\"'`]$", rhs) else "重大"


_MEMO = {}  # 何を → (lines, 結果)。直前のファイルの分だけ持つ。検出のたびにファイル全体を読み直さないため


def _memo(key, lines, make):
    hit = _MEMO.get(key)
    if hit is None or hit[0] is not lines:
        hit = _MEMO[key] = (lines, make(lines))
    return hit[1]


def _py_shell_cmds(lines) -> dict:
    """シェルを通す呼び出し（shell=True を渡す呼び出し、os.system、os.popen）の、コマンドの引数。{行（0 始まり）: [ast の節。無ければ None]}。
    同じ行の記号だけで決めると、組み立てた変数を渡す形と、整形でコマンドが別の行にある形を見逃す。Bandit の B602・B605 と同じく、構文で最初の引数を見る。
    構文として読めないファイルは空（同じ行の記号だけの判定に戻る。構文の誤りそのものは、crash_check と code_nudge が重大で出す）。"""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # 対象のファイルの SyntaxWarning を、検査の出力に混ぜない
            tree = ast.parse("\n".join(lines).lstrip(chr(0xFEFF)))  # 先頭の BOM（Windows で保存したファイル）は、文字列のままだと構文の誤りになる
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {}
    out = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        rows = [k.value.lineno - 1 for k in node.keywords if k.arg == "shell" and not (isinstance(k.value, ast.Constant) and k.value.value in (False, None, 0))]
        if isinstance(f, ast.Attribute) and f.attr in ("system", "popen") and getattr(f.value, "id", "") == "os":
            rows.append(f.end_lineno - 1)
        cmd = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
        for r in rows:
            out.setdefault(r, []).append(cmd)
    return out


def _fixed(node) -> bool:
    """決まった文字列か（リテラルと、リテラル同士の +）。"""
    todo = [node]
    while todo:
        n = todo.pop()
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            todo += [n.left, n.right]
        elif not (isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes))):
            return False
    return True


def sev_shell_py(lines, i, m):
    cmds = _memo("py", lines, _py_shell_cmds).get(i, [])
    if m is not None and m.group(0).startswith("shell") and not re.match(r"shell\s*=\s*True\b", lines[i][m.start():]) and not cmds:
        return None  # shell=use_shell のように変数で渡す形は、呼び出しとして読めたときだけ（引数の既定値や、構文として読めないファイルは見ない）
    if re.search(DYN_PY, lines[i]):
        return "重大"
    return "重大" if any(c is not None and not _fixed(c) for c in cmds) else "注意"


def _js_cp_names(lines) -> set:
    """child_process を読み込む文にある名前（const { exec } = require('child_process') の exec、import * as cp from … の cp）。
    長い行（1 行にまとめた配布物）は見ない。行の全部の名前が入り、見分けにならないため。
    読み込む行だけでなく、複数行に分けた import と取り出し、const { exec } = cp の 2 段の取り出しも拾う。"""
    names = {w for l in lines if len(l) <= 300 and re.search(CP_JS, l) for w in re.findall(r"[A-Za-z_$][\w$]*", l)}
    text = "\n".join(l if len(l) <= 300 else "" for l in lines)
    for m in re.finditer(r"\b(?:import|const|let|var)\b[^;'\"`()]{0,300}?(?:\bfrom\b|=)\s*(?:await\s+)?(?:(?:require|import)\s*\(\s*)?" + CP_JS, text):
        names.update(re.findall(r"[A-Za-z_$][\w$]*", m.group(0)))
    for _ in range(2):  # const { exec } = cp。別名の別名まで
        for m in re.finditer(r"\b(?:const|let|var)\s*\{([^}]{0,300})\}\s*=\s*([\w$]+)\s*;?", text):
            if m.group(2) in names:
                names.update(re.findall(r"[A-Za-z_$][\w$]*", m.group(1)))
    return names - {"this"}


def _js_call_args(lines, i, start) -> str:
    """exec( の ( の後ろから、対応する ) までの引数。複数行に分けた呼び出しを読むため、括弧の釣り合いで最大 10 行を見る。"""
    depth, out = 1, []
    for j in range(i, min(i + 10, len(lines))):
        text = lines[j][start:start + 400] if j == i else lines[j][:400]
        for ch in text:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return "".join(out)
            out.append(ch)
        out.append("\n")
    return "".join(out)


# 正規表現のリテラルに続く「.」（/…/.exec( と /…/gm.exec( の前）。割り算の / と取り違えないよう、始まりの / は、式の始まる所にある物だけを見る
JS_REGEX_DOT = re.compile(r"(?:^|[=(,:;\[!&|?{+\-*%<>~^]|\b(?:return|typeof|case|await|yield|void|in|of|else|do)\b)\s*"
                          r"/(?![*/])(?:[^/\\\[]|\\.|\[(?:[^\]\\]|\\.)*\])+/[dgimsuvy]*\s*\??\.\s*$")


def _js_regex_names(lines) -> set:
    """正規表現を入れた変数の名前（const re = /…/、re = new RegExp(…)、re: RegExp = …）。この名前の .exec( は RegExp の物。
    = の直後の / は、式の始まりなので、割り算ではない。"""
    names = set()
    for line in lines:
        for m in re.finditer(r"([\w$]+)\s*(?::\s*RegExp\s*)?=\s*(?:/(?![*/=])|(?:new\s+)?RegExp\s*\()", line):
            names.add(m.group(1))
    return names


NEAR = 2000  # 同じ行の中で「近く」と見る文字数。ふつうの行は全体が入る


def sev_sql(dyn: str):
    """SQL の文の近く（同じ行の前後 NEAR 文字）に、文字列の組み立てがあれば重大。無ければ出さない。
    1 つの型（SQL[^\n]*組み立て|組み立て[^\n]*SQL）で探すと、組み立ての数 × 行の長さの時間がかかり、1 行が数十万文字の配布物で終わらない
    （約 40 万文字の 1 行が 120 秒で終わらなかった）。SQL の文を先に見つけて、その近くだけを見る。"""
    sql, near = re.compile(SQL, re.I), re.compile(dyn, re.I)

    def sev(lines, i, m):
        line = lines[i]
        while m:
            if near.search(line, max(0, m.start() - NEAR), min(len(line), m.end() + NEAR)):
                return "重大"
            m = sql.search(line, m.end())
        return None

    return sev


def sev_shell_js(lines, i, m):
    line = lines[i]
    while JS_REGEX_DOT.search(line, max(0, m.start() - 1000), m.start()):
        # RegExp の exec なので数えない。同じ行の後ろに本物の exec があるかもしれないので、次の呼び出しを見る
        m = m.re.search(line, m.end())
        if not m:
            return None
    before = line[max(0, m.start() - 200):m.start()]  # 呼び出しの前だけ（1 行が何 MB もある配布物で遅くしない）
    args = _js_call_args(lines, i, m.end()).lstrip()  # 引数は次の行以降に続くことがある
    arg = args[:200]
    held = re.search(r"([\w$]+)\s*\??\.\s*$", before)
    if held and held.group(1) in _memo("js_re", lines, _js_regex_names) and held.group(1) not in _memo("js", lines, _js_cp_names):
        return "注意"  # 同じファイルで正規表現を入れた変数の exec は RegExp の物。引数を組み立てていても（re.exec(`a${x}`)）、重大にしない

    def known():
        # RegExp や DB の exec と名前が同じなので、child_process の物と分かるときだけ重大にする
        # （cp.exec の cp や素の exec が、child_process を読み込む文にある。require('child_process').exec と続けて書いている）
        if re.search(r"\.\s*$", before):
            owner = re.search(r"(?:([\w$]+)|(" + CP_JS + r"\s*\)))\s*\.\s*$", before)
            return bool(owner) and (bool(owner.group(2)) or owner.group(1) in _memo("js", lines, _js_cp_names))
        return m.group(1) in _memo("js", lines, _js_cp_names)

    if arg[:1] in ("'", '"'):
        # 引用符で始まる引数は、文字列と変数をつないだ形（'rm -rf ' + p）だけを重大にする。決まった文字列は注意のまま
        return "重大" if re.search(DYN_JS, arg) and known() else "注意"
    if re.search(DYN_JS, line):
        return "重大"
    # 変数や式を渡す形だけを見る。決まった文字列（`...`）、引数なし、宣言（function exec(cmd)、exec(sql: string)）、別の名前（$exec、#exec）は注意のまま
    if not re.match(r"[A-Za-z_$]", arg) or re.match(r"[\w$]+\s*\??\s*:", arg) or re.search(r"(\bfunction\b[\s*]*|[$#])$", before):
        return "注意"
    return "重大" if known() else "注意"


def sev_assert(lines, i, m):
    return "注意" if re.search(r"\b(request|input|argv|args|param|user|data|body|query|form|payload)\b", lines[i]) else None


def sev_yaml_load(lines, i, m):
    # 先読みの正規表現では、引数の中の入れ子（fetch() 等）の ) で止まって後ろの SafeLoader を見失う。
    # 対応する ) まで括弧の釣り合いで引数を読み、その中に安全な Loader があるかで決める
    depth, args = 0, []
    for j in range(i, len(lines)):
        text = lines[j][m.end() - 1:] if j == i else lines[j]
        for ch in text:
            if ch == "(":
                depth += 1
                if depth == 1:
                    continue
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return None if re.search(r"\b(SafeLoader|CSafeLoader|BaseLoader)\b", "".join(args)) else "重大"
            if depth >= 1:
                args.append(ch)
    return "重大"


# 行の中で間を空けて 2 つを探す型は、間を {0,2000} で止める。[^\n]* と書くと、始まりの語の数 × 行の長さの時間がかかり、長い 1 行で終わらない
PATTERNS = [
    ("V01", PY, r"\b(eval|exec)" + NONLIT, "重大", "eval/exec に文字列でない物を渡している（任意のコードの実行。B307/B102）", "ast.literal_eval か、許す値の表に置き換える"),
    ("V01", JS, r"\b(eval" + NONLIT + r"|new\s+Function\s*\()", "重大", "eval/new Function（任意のコードの実行。OWASP A03）", "JSON.parse か、許す値の表に置き換える"),
    ("V02", PY, r"shell\s*=\s*(?!False\b|None\b|0\b)[A-Za-z_(\[]", sev_shell_py, "shell=True か、変数で渡した shell（コマンドの注入。B602）", "引数を配列で渡し shell=False にする。組み立てるなら shlex.quote"),
    ("V02", PY, r"\bos\.(system|popen)\(", sev_shell_py, "os.system/os.popen に組み立てた文字列を渡している（コマンドの注入。B605）", "subprocess.run に配列で渡す"),
    ("V02", JS, r"\b(exec|execSync)\s*\(\s*", sev_shell_js, "child_process.exec に組み立てた文字列を渡している（コマンドの注入。OWASP A03）", "execFile か spawn に配列で渡す"),
    ("V03", PY, r"\b(pickle|cPickle|dill|shelve)\.(load|loads)\(|\bmarshal\.loads?\(", "重大", "pickle/marshal の読み込み（細工したデータでコードが動く。B301/B302）", "json か、署名を検証した上で読む"),
    ("V04", PY, r"\byaml\.load\(", sev_yaml_load, "yaml.load に Loader の指定が無い（任意のオブジェクトの生成。B506）", "yaml.safe_load にする"),
    ("V05", ALL, r"verify\s*=\s*False|_create_unverified_context|CERT_NONE|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*[\"']?0|rejectUnauthorized\s*:\s*false|\bcurl\b[^\n]{0,2000}(\s-k\b|--insecure)|\bwget\b[^\n]{0,2000}--no-check-certificate|check_hostname\s*=\s*False", "重大", "TLS の検証を切っている（中間者に読まれる。B501）", "検証を戻し、自前の CA なら verify に CA の束を渡す"),
    ("V06", ALL, r"(requests\.|fetch\(|axios\.|urlopen\(|httpx\.|http\.client|\bcurl\b|\bwget\b)[^\n]{0,2000}[\"'`]http://(?!(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]|example\.(com|org|net)))", "注意", "http:// で外に送っている（経路で読まれる。OWASP A02）", "https:// にする"),
    ("V07", PY, r"\btempfile\.mktemp\(", "重大", "tempfile.mktemp（作る前に横取りされる。B306）", "tempfile.mkstemp か NamedTemporaryFile にする"),
    ("V08", PY, r"\bhashlib\.(md5|sha1)\(|\bhashlib\.new\(\s*[\"'](md5|sha1)[\"']", sev_weak_hash, "md5/sha1（衝突が作れる。B303/B324）", "パスワードは hashlib.scrypt か bcrypt、それ以外は sha256"),
    ("V08", JS, r"createHash\(\s*[\"'](md5|sha1)[\"']", sev_weak_hash, "md5/sha1（衝突が作れる。OWASP A02）", "パスワードは bcrypt か scrypt、それ以外は sha256"),
    ("V09", PY, r"\brandom\.(random|randint|choice|choices|randrange|getrandbits|uniform)\(", sev_random, "random で鍵やトークンを作っている（予測できる。B311）", "secrets.token_hex か secrets.choice にする"),
    ("V09", JS, r"\bMath\.random\(", sev_random, "Math.random で鍵やトークンを作っている（予測できる。OWASP A02）", "crypto.randomBytes か crypto.getRandomValues にする"),
    ("V10", PY, SQL, sev_sql(DYN_PY), "SQL を文字列で組み立てている（SQL の注入。B608）", "プレースホルダ（?、%s、:name）と引数で渡す"),
    ("V10", JS, SQL, sev_sql(DYN_JS), "SQL を文字列で組み立てている（SQL の注入。OWASP A03）", "プレースホルダと引数で渡す"),
    ("V11", PY, r"\.run\([^)]*debug\s*=\s*True", "重大", "debug=True で動かしている（デバッガから任意のコード。B201）", "debug は環境変数で切り替え、既定は False"),
    ("V11", PY, r"host\s*=\s*[\"']0\.0\.0\.0[\"']", "注意", "0.0.0.0 で全部の口を開いている（B104）", "127.0.0.1 にし、外に出すときだけ明示する"),
    ("V12", ALL, r"allow_origins\s*=\s*\[\s*[\"']\*[\"']|Access-Control-Allow-Origin[\"']?\s*[:,]\s*[\"']\*|origin\s*:\s*[\"']\*[\"']|CORS_ORIGIN_ALLOW_ALL\s*=\s*True", "注意", "CORS がどこからでも（OWASP A05）", "許す origin を列挙する"),
    ("V13", PY, r"autoescape\s*=\s*False|\bmark_safe\(|\bMarkup\(", "注意", "HTML のエスケープを切っている（XSS。B701/B703）", "エスケープを戻し、必要な所だけ検査した値を通す"),
    ("V13", ALL, r"\{\{[^}]*\|\s*safe\s*\}\}", "注意", "テンプレートの | safe（XSS）", "safe を外し、必要なら検査した値だけ通す"),
    ("V14", JS, r"\.(innerHTML|outerHTML)\s*(\+?=)\s*(?P<rhs>[^;\n]*)", sev_dom, "innerHTML に変数を入れている（DOM の XSS。OWASP A03）", "textContent か、DOM を組み立てる。HTML なら DOMPurify を通す"),
    ("V14", JS, r"document\.write\(|insertAdjacentHTML\(|dangerouslySetInnerHTML", "重大", "HTML を文字列で差し込んでいる（DOM の XSS。OWASP A03）", "textContent か、DOM を組み立てる。HTML なら DOMPurify を通す"),
    ("V15", PY, r"\.extractall\((?![^)]*filter\s*=)", "注意", "展開に filter が無い（パスの外へ書く。B202）", "extractall(path, filter=\"data\") にし、展開先を検査する"),
    ("V16", ALL, r"chmod\([^)]*\b0o?777\b|\bchmod\s+(-R\s+)?777\b|os\.umask\(\s*0\s*\)", "重大", "誰でも書ける権限（B103）", "0o755 か 0o644 にし、鍵は 0o600"),
    ("V17", PY, r"^\s*except(\s*:|\s+(Exception|BaseException)\s*:)\s*$", lambda L, i, m: "注意" if i + 1 < len(L) and re.match(r"\s*pass\s*(#.*)?$", L[i + 1]) else None, "except して pass（不具合が黙って消える。B110）", "例外を記録するか、捕まえる型を絞る"),
    ("V17", JS, r"catch\s*(\([^)]*\))?\s*\{\s*\}", "注意", "catch して何もしない（不具合が黙って消える）", "記録するか、呼び元に返す"),
    ("V18", PY, r"^\s*assert\b", sev_assert, "入力の検査を assert でしている（-O で消える。B101）", "if で検査して例外を投げる"),
    ("V19", ALL, r"\bgit\s+(commit|push)\b[^\n]{0,2000}--no-verify", "注意", "git の --no-verify（フックの検査を飛ばす）", "フックを通す。飛ばす理由があるなら 1 行書く"),
    ("V20", ALL, r"(?<![A-Za-z0-9])(password|passwd|pwd|secret|api_key|apikey|token|private_key)\s*[:=]\s*[\"'](?!\s*[\"']|<|\{|\$\{|\$|%|xxx|your[_-]|example|changeme|dummy|test|placeholder|none|null|redacted|\*)[^\"'\n]{6,}[\"']", "重大", "鍵やパスワードをコードに直書きしている（B105/B106）", "環境変数か鍵の保管庫から読む。すでに push していればローテート"),
    ("V21", PY, XML_PARSE, sev_xml_parse, "細工した XML を読む（外部実体や巨大な展開で落ちる、漏れる。B313〜B319）", "defusedxml を使う"),
    ("V22", PY, r"\b(requests|httpx)\.(get|post|put|patch|delete|head|options|request)\(", sev_no_timeout, "timeout の無い HTTP の呼び出し（相手が返さないと止まる。B113）", "timeout を渡す"),
]

RUFF_HIGH = {"S102", "S105", "S106", "S107", "S108", "S301", "S302", "S306", "S307", "S313", "S314", "S315", "S316", "S317", "S318", "S319", "S501", "S502", "S503", "S504", "S506", "S602", "S604", "S605", "S608", "S609", "S701", "S702"}
RUFF_SKIP = {"S101", "S110", "S112", "S404", "S603", "S607", "S104"}  # 正規表現側で狭く見る物と、呼び出しごとに鳴る物
RUFF_FIX = {"S102": "exec を使わない", "S105": "環境変数か保管庫から読む", "S106": "環境変数か保管庫から読む", "S107": "既定値を空にして環境変数から読む",
            "S108": "tempfile を使う", "S301": "json にする", "S302": "json にする", "S307": "ast.literal_eval にする", "S501": "verify を戻す",
            "S506": "yaml.safe_load にする", "S602": "配列で渡し shell=False", "S604": "shell=False", "S605": "subprocess.run に配列で渡す",
            "S608": "プレースホルダと引数で渡す", "S701": "autoescape=True"}


def scan_text(rel: str, text: str, test: bool = False) -> list:
    """1 ファイルの中身を型で見る。テストのファイルは見ない（悪い例を書くため）。"""
    if test or file_ignored(text):
        return []
    ext = Path(rel).suffix.lower()
    if ext not in ALL:
        return []
    lines = text.splitlines()
    out = []
    for i, line in enumerate(lines):
        if line_ignored(line) or re.match(r"\s*(#|//|\*|/\*)", line):
            continue
        for pid, exts, rx, sev, what, fix in PATTERNS:
            if ext not in exts:
                continue
            m = re.search(rx, line, re.I if pid in ("V10", "V05", "V06", "V20") else 0)
            if not m:
                continue
            s = sev(lines, i, m) if callable(sev) else sev
            if s:
                out.append(Finding(s, rel, i + 1, pid, what, fix))
    return out


def ruff_findings(root: Path, files: list, failed=None) -> list:
    """ruff の S（flake8-bandit）。無ければ空。設定は --isolated で無視し、リポジトリ側の除外に左右されない。
    結果を出さなかった回の理由は、failed に足す（呼ぶ側が、使った物に数えず、補いの正規表現を動かす）。"""
    exe = tools.find("ruff")
    py = [f for f in files if f.endswith(".py") and not is_test(f)]
    if not exe or not py:
        return []
    out = []
    for k in range(0, len(py), 200):
        code, text = run([exe, "check", "--select", "S", "--isolated", "--no-cache", "--exit-zero", "--output-format", "json", *py[k:k + 200]], root, timeout=300)
        data = first_json(text, "[")
        if data is None:  # 結果を出さなかった回。検出が無い回（空の JSON）とは分ける
            if failed is not None:
                failed.append(tools.why(code, text))
            continue
        for d in data:
            c = d.get("code") or ""
            if c in RUFF_SKIP or not c.startswith("S"):
                continue
            rel = relpath(root, d.get("filename", ""))
            row = int(d.get("location", {}).get("row", 0))
            src_lines = []
            try:
                src_lines = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
                if line_ignored(src_lines[row - 1]):
                    continue
            except (OSError, IndexError):
                pass
            sev = "重大" if c in RUFF_HIGH else "注意"
            if c in ("S602", "S605") and 0 < row <= len(src_lines):
                sev = sev_shell_py(src_lines, row - 1, None)  # 決まった文字列は、bandit（B602・B605）と正規表現と同じく注意にする
            sev = tool_sev(c, src_lines, row, sev)
            out.append(Finding(sev, rel, row, c, f"{d.get('message', '')[:90]}（ruff {c}）", RUFF_FIX.get(c, "references/patterns.md を見る")))
    return out


def bandit_findings(root: Path, files: list, failed=None) -> list:
    """bandit（PyCQA、Apache-2.0）。HIGH と MEDIUM は重大、LOW は注意。テストのファイルは見ない。
    結果を出さなかった回の理由は、failed に足す。"""
    exe = tools.find("bandit")
    py = [f for f in files if f.endswith(".py") and not is_test(f)]
    if not exe or not py:
        return []
    out = []
    for k in range(0, len(py), 300):
        code, text = run([exe, "-f", "json", "-q", "--exit-zero", *py[k:k + 300]], root, timeout=600)
        doc = first_json(text, "{", "results")
        if doc is None:  # 結果を出さなかった回
            if failed is not None:
                failed.append(tools.why(code, text))
            continue
        data = doc["results"]
        for d in data:
            rel = relpath(root, d.get("filename", ""))
            row = int(d.get("line_number", 0))
            src = (read_text(root / rel) or "").splitlines()
            if row and row <= len(src) and line_ignored(src[row - 1]):
                continue
            sev = "重大" if d.get("issue_severity") in ("HIGH", "MEDIUM") else "注意"
            tid = d.get("test_id", "B")
            sev = tool_sev(tid, src, row, sev)
            out.append(Finding(sev, rel, row, tid, f"{d.get('issue_text', '')[:90]}（bandit {tid}）", RUFF_FIX.get("S" + tid[1:], "references/patterns.md の同じ番号を見る")))
    return out


def minified(text: str) -> bool:
    """まとめられた配布物（minified）か。決め方は、semgrep の --exclude-minified-files の説明と同じにした
    （空白が 7% より少ないか、1 行の平均が 1,000 バイトを超える。semgrep 1.190.0 の --help で、2027-01-02 に確かめた）。
    このオプションは、その版の scan が受け付けなかったので（No such option）、semgrep に渡す前に、ここで分ける。"""
    if not text:
        return False
    lines = text.count("\n") + (0 if text.endswith("\n") else 1)
    blank = sum(text.count(c) for c in " \t\r\n")
    return len(text.encode("utf-8", errors="replace")) / max(lines, 1) > 1000 or blank / len(text) < 0.07


def semgrep_findings(root: Path, files: list, unseen=None, failed=None) -> list:
    """semgrep（LGPL-2.1）。registry の p/security-audit と p/secrets を試し、取れなければ同梱の規則で動かす。
    まとめられた配布物は渡さない（1 行が数十万文字のファイルに、1 本で 40 秒から 150 秒以上かかった）。
    渡さなかった物と、semgrep が見なかった物（失敗した回の全部、出力の paths.scanned に無い物）は、unseen に足す。呼ぶ側が正規表現で見る。
    どの規則でも結果を出さなかったら、理由を failed に足す（呼ぶ側が、使った物に数えない）。"""
    exe = tools.find("semgrep")
    targets = [f for f in files if Path(f).suffix.lower() in PY | JS and not is_test(f)]
    if not exe or not targets:
        return []
    unseen = [] if unseen is None else unseen
    dense = {f for f in targets if minified(read_text(root / f) or "")}
    unseen.extend(sorted(dense))
    targets = [f for f in targets if f not in dense]
    if not targets:
        return []
    local = Path(__file__).resolve().parent.parent / "references" / "semgrep-rules.yml"
    base = [exe, "scan", "--json", "--quiet", "--metrics=off", "--timeout", "60", "--disable-version-check", "--no-git-ignore"]
    out, data, used_cfg = [], None, ""
    for cfg in (["--config", "p/security-audit", "--config", "p/secrets"], ["--config", str(local)]):
        code, text = run(base + cfg + targets, root, timeout=900)
        data = first_json(text, "{")
        if data is not None and data.get("results") is not None and not any("could not" in str(e).lower() or "network" in str(e).lower() for e in data.get("errors", [])):
            used_cfg = "registry" if "p/security-audit" in cfg else "同梱の規則"
            break
    if data is None:
        unseen.extend(targets)
        if failed is not None:
            failed.append(tools.why(code, text))
        return []
    scanned = (data.get("paths") or {}).get("scanned")
    if isinstance(scanned, list):  # 大きすぎる・読めないなどで、semgrep が飛ばしたファイル
        seen = {relpath(root, x) for x in scanned}
        unseen.extend(f for f in targets if f not in seen)
    for r in data.get("results", []):
        rel = relpath(root, r.get("path", ""))
        row = int(r.get("start", {}).get("line", 0))
        src = (read_text(root / rel) or "").splitlines()
        if row and row <= len(src) and line_ignored(src[row - 1]):
            continue
        ex = r.get("extra", {})
        lv = (ex.get("severity") or "").upper()
        if lv == "INFO":
            continue
        rid = (r.get("check_id") or "semgrep").split(".")[-1][:40]
        out.append(Finding("重大" if lv == "ERROR" else "注意", rel, row, rid, f"{(ex.get('message') or '')[:90]}（semgrep {used_cfg}）", (ex.get("metadata") or {}).get("fix", "") or "規則の説明を見て直す"))
    return out


def dependency_findings(root: Path, missing=None) -> list:
    """依存の脆弱性。pip-audit と npm audit があれば使う。週 1 回の本番は vuln-watch なので、ここは注意（high と critical は重大）。
    結果を出さなかった道具（届かない、落ちた）は、0 件として通さずに、missing に足す。"""
    out = []

    def note(entry):
        if missing is not None and entry not in missing:
            missing.append(entry)

    pa = tools.find("pip-audit")
    reqs = [p for p in ("requirements.txt", "requirements-dev.txt") if (root / p).is_file()]
    if pa and reqs:
        for rq in reqs:
            code, text = run([pa, "-r", rq, "-f", "json", "--progress-spinner", "off", "--no-deps"], root, timeout=600)
            doc = first_json(text, "{", "dependencies")
            if doc is None:
                note(tools.no_result("pip-audit", code, text))
                continue
            for d in doc["dependencies"]:
                for v in d.get("vulns", []):
                    fix = "、".join(v.get("fix_versions") or []) or "直す版が無い"
                    out.append(Finding("注意", rq, 0, "D01", f"依存 {d.get('name')} {d.get('version')}: {v.get('id')}（pip-audit）", f"{fix} に上げる（vuln-watch の bump.py）"))
    if tools.find("npm") and (root / "package-lock.json").is_file():
        code, text = run(["npm", "audit", "--json", "--audit-level=moderate"], root, timeout=600)
        doc = first_json(text, "{")
        if doc is None or "vulnerabilities" not in doc:  # 届かない回は、message と error だけの JSON が返る
            err = (doc or {}).get("error")
            err = err if isinstance(err, dict) else {}
            said = (doc or {}).get("message") or err.get("summary") or err.get("code") or ("結果の無い JSON" if doc is not None else text)
            note(tools.no_result("npm audit", code, str(said)))
        vulns = (doc or {}).get("vulnerabilities", {})
        for name, v in vulns.items():
            sev = (v.get("severity") or "").lower()
            if sev in ("low", "info"):
                continue
            out.append(Finding("重大" if sev in ("high", "critical") else "注意", "package-lock.json", 0, "D02", f"依存 {name} {v.get('range', '')}: {sev}（npm audit）", "npm audit fix か版を上げる（vuln-watch）"))
    return out


MANIFESTS = {"requirements.txt", "requirements-dev.txt", "package.json", "package-lock.json"}


def scan(root: Path, files: list, use_ruff: bool = True, force_regex: bool = False, diff_mode: bool = False):
    """ツールを先に使い、ツールの無い言語だけ正規表現で補う。
    差分の検査（diff_mode）では、依存は manifest を変えたときだけ見て、注意に留める（前からある依存の穴で PR を止めない。週 1 回の vuln-watch が持つ）。"""
    used, missing = [], []
    findings = []
    have = {"bandit": bool(tools.find("bandit")), "semgrep": bool(tools.find("semgrep")), "ruff": use_ruff and bool(tools.find("ruff"))}
    py = [f for f in code_files(files, PY)]
    js = [f for f in code_files(files, JS)]

    def ran(name, failed):
        """結果を出さなかった道具は、使った物に数えない。無い物と同じに扱い、下で、補いの正規表現を動かす。"""
        have[name] = not failed
        if failed:
            missing.append(tools.Broken(f"{name}（{failed[0]}）"))
        else:
            used.append(name)

    if py:
        if have["bandit"]:
            failed = []
            findings += bandit_findings(root, files, failed)
            ran("bandit", failed)
        else:
            missing.append("bandit")
        if have["ruff"]:
            failed = []
            findings += ruff_findings(root, files, failed)
            ran("ruff", failed)
        elif use_ruff:
            missing.append("ruff")
    unseen = []  # semgrep に渡さなかったファイルと、semgrep が見なかったファイル。下で、正規表現で見る
    if py or js:
        if have["semgrep"]:
            failed = []
            findings += semgrep_findings(root, files, unseen, failed)
            ran("semgrep", failed)
        else:
            missing.append("semgrep")
    covered = {".py": have["bandit"] or have["ruff"]} | {e: have["semgrep"] for e in JS}
    regex_exts = {e for e in ALL if force_regex or not covered.get(e, False)}  # .sh は常に（ツールの穴の型は shellcheck が見ない）
    extra = {f for f in unseen if Path(f).suffix.lower() in JS - regex_exts}  # Python は、bandit か ruff か、上の regex_exts が見る
    # ツールが見た言語も、正規表現で見る。出すのは、ツールが何も出さなかった行と、ツールより重く見た行だけ（同じ所を 2 回出さない）。
    # ツールの規則の束に無い型（JS の SQL の組み立て、Python の平文の URL など）が、ツールを入れると見つからなくなっていた
    rank = {"重大": 3, "注意": 2, "情報": 1}
    told = {}
    for f in findings:
        told[(f.path, f.line)] = max(told.get((f.path, f.line), 0), rank.get(f.sev, 0))
    more = heavier = 0
    for rel in code_files(files, ALL):
        whole = Path(rel).suffix.lower() in regex_exts or rel in extra
        text = read_text(root / rel)
        if text is None:
            continue
        found = scan_text(rel, text, is_test(rel))
        if not whole:
            found = [f for f in found if rank.get(f.sev, 0) > told.get((f.path, f.line), 0)]
            heavier += sum((f.path, f.line) in told for f in found)
            more += sum((f.path, f.line) not in told for f in found)
        findings += found
    names = sorted(e.lstrip(".") for e in regex_exts) + ([f"semgrep が見なかった {len(extra)} 本"] if extra else []) \
        + ([f"ツールが出さなかった行 {more} 件"] if more else []) + ([f"ツールより重く見た行 {heavier} 件"] if heavier else [])
    used.append("正規表現（" + "、".join(names) + "）")
    deps = dependency_findings(root, missing) if not diff_mode or any(Path(f).name in MANIFESTS for f in files) else []
    if diff_mode:
        for f in deps:
            f.sev = "注意"
    if deps:
        used.append("pip-audit/npm audit")
    findings += deps
    return findings, used, missing


def main() -> int:
    a = parse_args(__doc__, [(["--no-ruff"], {"action": "store_true", "help": "ruff を使わない"}),
                             (["--regex"], {"action": "store_true", "help": "ツールがあっても正規表現を全部動かす"})])
    files = target_files(a.root, a.diff)
    findings, used, missing = scan(a.root, files, not a.no_ruff, a.regex, bool(a.diff))
    if a.diff:
        findings = scope_to_diff(findings, a.root, a.diff)
    return report("不具合や脆弱性", findings, a.json, with_info=False,
                  extra={"files": len(files), "tools": tools.tools_line(used, missing)})


if __name__ == "__main__":
    sys.exit(main())
