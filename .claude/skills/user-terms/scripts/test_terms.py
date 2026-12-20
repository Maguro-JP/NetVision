#!/usr/bin/env python3
"""terms.py、terms_check.py、terms_learn.py を、作った文章と transcript と一時リポジトリで確かめる。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from terms import check_table, find, load_table  # noqa: E402

CHECK = HERE.parent / "hooks" / "terms_check.py"
LEARN = HERE.parent / "hooks" / "terms_learn.py"
TERMS = HERE / "terms.py"


def user(t):
    return {"type": "user", "message": {"content": t}}


def assistant(t):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}


def result(t):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "content": t}]}}


class Table(unittest.TestCase):
    def test_table_loads_without_conflict(self):
        rows = load_table()
        self.assertGreater(len(rows), 50)
        self.assertEqual(check_table(), 0)

    def test_variants_found_with_user_word(self):
        hits = {(v, u) for _, v, u in find("プルリクをマージして、リポのフォルダを片付けます。Routine は 9:00 JST です。e.g. これ。")}
        # 「片付け」はユーザーが使う語なので、直す言い方に入れない
        self.assertEqual(hits, {("プルリク", "PR"), ("リポ", "リポジトリ"), ("フォルダ", "ディレクトリ"),
                                ("Routine", "ルーティン"), ("JST", "日本時間"), ("e.g.", "例えば")})

    def test_user_words_and_boundaries_pass(self):
        self.assertEqual(find("PR をマージし、リポジトリのディレクトリを整理整頓しました。後片付けも済みです。ユーザーの指示です。"), [])
        self.assertEqual(find("secret-leak-check と content-audit と update_pull_request を呼びます。"), [])

    def test_function_name_spawn_is_not_a_variant_but_spawn_suru_is(self):
        # 配列で渡す関数の名前（spawn）は文章の語ではない。「spawn する」という言い方だけを拾う
        self.assertEqual(find("配列で渡す（shell=False、execFile、spawn）。"), [])
        self.assertEqual([u for _, _, u in find("セッションを spawn する。")], ["セッションをたてる"])

    def test_module_and_command_names_are_not_variants(self):
        # モジュールの名前（secrets）、コマンドの名前（npm audit、pip-audit）は文章の語ではない
        self.assertEqual(find("| V09 | random | 予測できる | secrets、crypto.randomBytes | B311 |"), [])
        self.assertEqual(find("依存の脆弱性（pip-audit、npm audit）。"), [])
        self.assertEqual(find("Actions の secrets はマスクされる。"), [])
        # 文の中の言い換えは拾える
        self.assertEqual([u for _, _, u in find("secrets をリポジトリに入れない。")], ["機密情報"])
        self.assertEqual([u for _, _, u in find("コードの audit を行う。")], ["精査"])

    def test_github_feature_name_secrets_and_ignore_marker(self):
        # GitHub の機能の名前としての secrets は名前として除く
        self.assertEqual(find("Actions のログでは secrets はマスクされる。リポジトリの secrets に入れる。"), [])
        # 製品名の行は、無視の印を付けた行だけ見ない。普通の文の token は拾える
        self.assertEqual(find("| GitHub token | `ghp_` | high | <!-- user-terms: ignore -->"), [])
        self.assertEqual([u for _, _, u in find("token を使って呼ぶ。")], ["トークン"])
        # バッククォートの中は見ない
        self.assertEqual(find("`settings.json` の `hooks` と `secrets` と `token`。"), [])

    def test_code_quotes_urls_paths_are_skipped(self):
        text = "`repo` と「プルリク」と https://example.com/repo と docs/USAGE.md と <owner>/<repo> は見ない。\n```\nRoutine\n```\n"
        self.assertEqual(find(text), [])
        self.assertEqual(find("---\ndescription: プルリク\n---\n本文"), [])
        self.assertEqual(find("プルリク <!-- user-terms: ignore -->"), [])

    def test_line_numbers_and_only(self):
        hits = find("1 行目\nプルリク\nRoutine\n", only={3})
        self.assertEqual([(n, u) for n, _, u in hits], [(3, "ルーティン")])


class Hooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.t = self.dir / "t.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, rows, active=False, off=False):
        self.t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        env = dict(os.environ, USER_TERMS_STATE=str(self.dir))
        env.pop("USER_TERMS_OFF", None)
        if off:
            env["USER_TERMS_OFF"] = "1"
        r = subprocess.run([sys.executable, str(CHECK)], input=json.dumps({"transcript_path": str(self.t), "session_id": "s", "stop_hook_active": active}),
                           capture_output=True, text=True, env=env)
        return r.returncode, r.stderr

    def test_reply_with_variant_is_blocked(self):
        code, err = self.run_check([user("直して"), assistant("★ 済み: プルリクを出し、Routine を消しました。")])
        self.assertEqual(code, 2)
        self.assertIn("「プルリク」→「PR」", err)
        self.assertIn("「Routine」→「ルーティン」", err)
        rows = [json.loads(l) for l in (self.dir / "metrics.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[-1]["words"], ["プルリク", "Routine"])

    def test_clean_reply_passes(self):
        self.assertEqual(self.run_check([user("直して"), assistant("★ 済み: PR を出し、ルーティンを消しました。")])[0], 0)

    def test_only_this_turn_is_checked(self):
        rows = [user("x"), assistant("プルリク"), user("直して"), assistant("★ 済み: PR を出しました。")]
        self.assertEqual(self.run_check(rows)[0], 0)
        rows = [user("直して"), assistant("呼びます"), result("プルリク"), assistant("★ 済み: PR を出しました。")]
        self.assertEqual(self.run_check(rows)[0], 0)

    def test_notice_or_peer_report_does_not_split_the_turn(self):
        # 通知や届いた報告は人の一言ではない。その前の自分の文も、このターンとして検査する
        for n, notice in enumerate((user("<task-notification>終わりました</task-notification>"),
                                    dict(user("担当の報告です"), origin={"kind": "peer"}),
                                    dict(user("通知"), isMeta=True))):
            # 文は回ごとに変える（1 回差し戻した文は、もう一度差し戻さないので）
            code, err = self.run_check([user("直して"), assistant(f"★ 済み: プルリクを {n + 1} 本出しました。"), notice, assistant("★ 続けます。")])
            self.assertEqual(code, 2, notice)
            self.assertIn("「プルリク」→「PR」", err)

    def test_a_text_that_was_reported_once_is_not_reported_again(self):
        # 差し戻した文は、同じターンのあとの Stop で、もう一度差し戻さない（通知に起こされるたびに、同じ 1 行で止まり続けた）
        rows = [user("直して"), assistant("★ 済み: プルリクを出しました。")]
        self.assertEqual(self.run_check(rows)[0], 2)
        rows += [assistant("★ 済み: PR を出しました。"), user("<task-notification>終わりました</task-notification>"), assistant("★ 続けます。")]
        self.assertEqual(self.run_check(rows)[0], 0)
        code, err = self.run_check(rows + [assistant("🔵 Routine を見ました。")])
        self.assertEqual(code, 2)  # 新しい文の違う言い方は、差し戻す
        self.assertIn("Routine", err)
        self.assertNotIn("プルリク", err)

    def test_retry_and_off_pass(self):
        rows = [user("直して"), assistant("プルリク")]
        self.assertEqual(self.run_check(rows, active=True)[0], 0)
        self.assertEqual(self.run_check(rows, off=True)[0], 0)

    def run_learn(self, args=(), prompt=None):
        env = dict(os.environ, USER_TERMS_STATE=str(self.dir))
        inp = json.dumps({"prompt": prompt}) if prompt is not None else ""
        r = subprocess.run([sys.executable, str(LEARN), *args], input=inp, capture_output=True, text=True, env=env)
        return r.returncode, r.stdout

    def test_learn_counts_user_words_and_skips_notices(self):
        self.assertEqual(self.run_learn(prompt="スキルの更新と統合をやれ"), (0, ""))
        self.assertEqual(self.run_learn(prompt='<wake reason="external-event">スキル</wake>'), (0, ""))
        self.assertEqual(self.run_learn(prompt="Stop hook feedback: スキル"), (0, ""))
        st = json.loads((self.dir / "terms.json").read_text(encoding="utf-8"))
        self.assertEqual(st["n"], 1)
        self.assertEqual(st["words"]["スキル"], 1)

    def test_learn_skips_system_notices_in_transcript(self):
        rows = [
            user("This session's worker process was restarted. If your previous turn was already complete, stop."),
            user("The user hasn't heard from you in a while. Please reply."),
            user("Another Claude session sent a message:\n<agent-message from=\"x\">reply soon</agent-message>"),
            user("[Subagent hand-back] The text below is the final report of a subagent. Reply soon."),
            user("[Request interrupted by user for tool use]"),
            user("<system-reminder>reminder only</system-reminder>\nバグを直して"),
            user("バグの直しを見て"),
        ]
        self.t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        self.run_learn(["--scan", str(self.t)])
        st = json.loads((self.dir / "terms.json").read_text(encoding="utf-8"))
        self.assertEqual(st["n"], 2)
        self.assertEqual(st["words"].get("バグ"), 2)
        for w in ("worker", "restarted", "previous", "hand-back", "reply", "interrupted"):
            self.assertNotIn(w, st["words"])

    def test_scan_skips_subagent_prompts(self):
        # 子のエージェントの記録（isSidechain）の user の行は、親の AI が書いた指示で、人の発言ではない
        side = dict(user("担当の報告を書いて"), isSidechain=True)
        self.t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [side, user("バグを直して")]) + "\n", encoding="utf-8")
        self.run_learn(["--scan", str(self.t)])
        st = json.loads((self.dir / "terms.json").read_text(encoding="utf-8"))
        self.assertEqual(st["n"], 1)
        self.assertNotIn("担当", st["words"])

    def test_candidates_drop_counts_from_older_filter(self):
        # 通知を数えていた前の版が残した数は、今の版の候補に出さない
        (self.dir / "terms.json").write_text(json.dumps({"n": 11, "words": {"worker": 11, "restarted": 11}}), encoding="utf-8")
        code, out = self.run_learn(["--candidates", "5"])
        self.assertEqual(code, 0)
        self.assertNotIn("worker", out)

    def test_candidates_exclude_table_words(self):
        for _ in range(2):
            self.run_learn(prompt="プルリクとリポジトリとウィジェットを見て")
        code, out = self.run_learn(["--candidates", "5"])
        self.assertEqual(code, 0)
        self.assertIn("ウィジェット 2", out)
        self.assertNotIn("リポジトリ", out)
        self.assertNotIn("プルリク", out)

    def test_scan_reads_transcript(self):
        self.t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [user("ルーティンを整理整頓して"), result("プルリク"), assistant("x")]) + "\n", encoding="utf-8")
        code, out = self.run_learn(["--scan", str(self.t)])
        self.assertEqual(code, 0)
        st = json.loads((self.dir / "terms.json").read_text(encoding="utf-8"))
        self.assertEqual(st["words"].get("ルーティン"), 1)
        self.assertNotIn("プルリク", st["words"])

    def test_diff_reports_added_lines_only(self):
        repo = self.dir / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True)
        g("init", "-q", "-b", "main")
        (repo / "a.md").write_text("古い行に Routine があっても見ない\n", encoding="utf-8")
        g("add", "."), g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
        (repo / "a.md").write_text("古い行に Routine があっても見ない\nプルリクを足した行\n", encoding="utf-8")
        (repo / "b.py").write_text("# プルリク\n", encoding="utf-8")
        r = subprocess.run([sys.executable, str(TERMS), "--diff", "HEAD"], cwd=str(repo), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("a.md:2 「プルリク」→「PR」", r.stdout)
        self.assertNotIn("Routine", r.stdout)
        self.assertNotIn("b.py", r.stdout)
        self.assertIn("用語 注意 1 件", r.stdout)

    def test_diff_sees_documents_with_japanese_names_or_spaces(self):
        # git は、日本語などの名前に引用符を付けて出す。そのまま読むか、空白で区切ると、その名前のファイルは無いので、文書が検査から黙って抜ける
        repo = self.dir / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True)
        g("init", "-q", "-b", "main")
        (repo / "a.md").write_text("x\n", encoding="utf-8")
        g("add", "."), g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
        names = ["メモ.md", "a b.md", "メモ 2.txt"]
        for n in names:
            (repo / n).write_text("プルリクを足した行\n", encoding="utf-8")
        try:  # UTF-8 でない名前が 1 つあっても、そこで落ちずに、ほかの文書を見る
            with open(os.path.join(os.fsencode(str(repo)), b"bad\xff.md"), "wb") as f:
                f.write(b"x\n")
        except (OSError, ValueError):
            pass  # この環境では、その名前のファイルを作れない
        g("add", ".")
        r = subprocess.run([sys.executable, str(TERMS), "--diff", "HEAD"], cwd=str(repo), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for n in names:
            self.assertIn(f" {n}:1 「プルリク」→「PR」", r.stdout)
        self.assertIn("用語 注意 3 件", r.stdout)

    def test_diff_ignores_git_color_and_external_diff_settings(self):
        # 差分の行に色の記号が付くと「@@」の行を読めず、追跡している変えた文書が黙って検査から抜ける。diff.external でも差分の形が変わる
        for conf in ("color.ui=always", "color.diff=always", "diff.external=true"):
            with self.subTest(conf=conf):
                repo = self.dir / ("repo-" + conf.replace(".", "-").replace("=", "-"))
                repo.mkdir()
                g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True)
                g("init", "-q", "-b", "main")
                (repo / "a.md").write_text("x\n", encoding="utf-8")
                g("add", "."), g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
                g("config", *conf.split("=", 1))
                (repo / "a.md").write_text("x\nプルリクを足した行\n", encoding="utf-8")
                r = subprocess.run([sys.executable, str(TERMS), "--diff", "HEAD"], cwd=str(repo), capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("a.md:2 「プルリク」→「PR」", r.stdout)
                self.assertIn("用語 注意 1 件", r.stdout)


if __name__ == "__main__":
    unittest.main()
