#!/usr/bin/env python3
"""ui_check.py と ui_nudge.py を、作った中身で確かめる。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ui_check import check_text, kind_of  # noqa: E402

HOOK = HERE.parent / "hooks" / "ui_nudge.py"


def msgs(path, text):
    return [m for _, _, m in check_text(path, text)]


class Check(unittest.TestCase):
    def test_kind(self):
        self.assertEqual(kind_of("app/index.html", ""), "markup")
        self.assertEqual(kind_of("src/App.tsx", ""), "markup")
        self.assertEqual(kind_of("src/main.ts", ""), "web")
        self.assertEqual(kind_of("app/gui.py", "import tkinter as tk\n"), "gui")
        self.assertIsNone(kind_of("app/engine.py", "import numpy\n"))
        self.assertIsNone(kind_of("tests/index.html", ""))
        self.assertIsNone(kind_of("design/Main.dc.html", ""))
        self.assertIsNone(kind_of("src/App.test.tsx", ""))
        self.assertIsNone(kind_of("docs/index.html", ""))

    def test_markup_rules(self):
        html = """<img src="a.png">
<div onClick={go}>x</div>
<a href="#" onclick="f()">x</a>
<input type="text" placeholder="名前">
<button><svg/></button>
<button>OK</button>
<video autoplay>
<p tabindex="3">
<button aria-label="閉じる"><svg/></button>
<button>保存する</button>
<img src="b.png" alt="図">
<label for="q">検索</label><input id="q">
<label>年 <select id="y"></select></label>
<input id="nolabel">
"""
        got = msgs("app/index.html", html)
        for key in ("alt が無い", "div や span", "a を button", "入力にラベルが無い", "文字の無いボタン", "何が起きるかを言っていない", "自動再生", "正の tabindex"):
            self.assertTrue(any(key in m for m in got), key)
        self.assertEqual(sum("入力にラベルが無い" in m for m in got), 2)  # placeholder だけのものと id="nolabel"。label for と label で包んだものは数えない
        self.assertEqual(len(got), 9)

    def test_web_rules_and_focus(self):
        css = "button:focus { outline: none; }\n"
        self.assertTrue(any("フォーカスの輪郭" in m for m in msgs("src/a.css", css)))
        self.assertEqual(msgs("src/a.css", css + "button:focus-visible { outline: 2px solid; }\n"), [])
        js = "confirm('消しますか');\nalert(err.message);\nlocation.reload();\nconst s = { fontSize: 10 };\n"
        got = msgs("src/a.js", js)
        self.assertTrue(any("止まるダイアログ" in m for m in got))
        self.assertTrue(any("再読み込み" in m for m in got))
        self.assertEqual(msgs("src/a.js", "showPrompt();\n// alert(x)\n"), [])

    def test_error_text_rules(self):
        self.assertTrue(any("エラー文" in m for m in msgs("src/a.ts", 'setError("エラーが発生しました");\n')))
        self.assertTrue(any("例外の原文" in m for m in msgs("src/a.ts", "toast(String(e));\n")))
        self.assertEqual(msgs("src/a.ts", 'setError("保存できませんでした。ディスクの空きを確かめて、もう一度保存してください");\n'), [])

    def test_gui_rules(self):
        py = ("import tkinter as tk\nfrom tkinter import messagebox\nimport subprocess\n"
              "messagebox.askyesno('確認', '本当によいですか')\ntime.sleep(1)\nroot.resizable(False, False)\n"
              "tk.Button(root, text='OK')\nmessagebox.showerror('エラー', str(e))\nsubprocess.run(['x'])\n")
        got = msgs("app/gui.py", py)
        for key in ("確認のダイアログ", "sleep", "大きさを固定", "何が起きるかを言っていない", "例外の原文", "重い処理"):
            self.assertTrue(any(key in m for m in got), key)
        self.assertFalse(any("重い処理" in m for m in msgs("app/gui.py", py + "import threading\n")))
        self.assertEqual(msgs("app/gui.py", "import tkinter as tk\ntk.Button(root, text='保存する', command=save)\n"), [])

    def test_diff_sees_screens_with_japanese_names_or_spaces(self):
        # git は、日本語などの名前に引用符を付けて出す。そのまま読むと、その名前のファイルは無いので、変えた画面が検査から黙って抜ける
        from ui_check import changed_files
        with tempfile.TemporaryDirectory() as d:
            g = lambda *a: subprocess.run(["git", "-C", d, *a], capture_output=True, text=True, check=True)
            g("init", "-q", "-b", "main")
            names = ["画面.html", "a b.html", "画面 2.html"]
            for n in names:
                (Path(d) / n).write_text("<p>x</p>\n", encoding="utf-8")
            g("add", "-A")
            g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
            for n in names:
                (Path(d) / n).write_text('<p>x</p>\n<img src="a.png">\n', encoding="utf-8")  # 追跡していて変えた
            (Path(d) / "新しい画面.html").write_text("<p>x</p>\n", encoding="utf-8")  # まだ追跡していない
            try:  # UTF-8 でない名前が 1 つあっても、そこで落ちずに、ほかの画面を見る
                with open(os.path.join(os.fsencode(d), b"bad\xff.html"), "wb") as f:
                    f.write(b"<p>x</p>\n")
            except (OSError, ValueError):
                pass  # この環境では、その名前のファイルを作れない
            r = subprocess.run([sys.executable, "-I", str(HERE / "ui_check.py"), "--diff", "HEAD"], cwd=d, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            for n in names:
                self.assertIn(f" {n}:2 ", r.stdout)
            self.assertIn("UI 注意 3 件", r.stdout)
            cwd = os.getcwd()
            os.chdir(d)
            try:
                self.assertEqual(sorted(changed_files("HEAD")), sorted(names + ["新しい画面.html"]))
            finally:
                os.chdir(cwd)

    def test_diff_is_the_same_under_color_and_external_diff_settings(self):
        # color.ui=always や diff.external があると、@@ の行が色の記号で始まったり外の diff に替わったりして、
        # 追跡している変えたファイルの足した行を読めず、注意が 0 件になる（B-087）
        with tempfile.TemporaryDirectory() as d:
            g = lambda *a: subprocess.run(["git", "-C", d, *a], capture_output=True, text=True, check=True)
            g("init", "-q", "-b", "main")
            (Path(d) / "a.html").write_text("<p>x</p>\n", encoding="utf-8")
            g("add", "-A")
            g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
            (Path(d) / "a.html").write_text('<p>x</p>\n<img src="a.png">\n', encoding="utf-8")

            def out():
                r = subprocess.run([sys.executable, "-I", str(HERE / "ui_check.py"), "--diff", "HEAD"], cwd=d, capture_output=True, text=True)
                return r.stdout
            self.assertIn("UI 注意 1 件", out())
            g("config", "color.ui", "always")
            g("config", "diff.external", "echo EXT")
            g("config", "diff.noprefix", "true")
            self.assertIn("UI 注意 1 件", out())

    def test_diff_sees_new_screens_that_are_not_tracked_yet(self):
        # git diff は、まだ git add していないファイルを出さない。足した行が無いと読むと、新しく作った画面が検査から黙って抜ける
        with tempfile.TemporaryDirectory() as d:
            g = lambda *a: subprocess.run(["git", "-C", d, *a], capture_output=True, text=True, check=True)
            g("init", "-q", "-b", "main")
            (Path(d) / "old.html").write_text("<p>x</p>\n", encoding="utf-8")
            g("add", "-A")
            g("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "a")
            (Path(d) / "new.html").write_text('<p>x</p>\n<img src="a.png">\n', encoding="utf-8")
            (Path(d) / "新しい画面.html").write_text('<img src="b.png">\n', encoding="utf-8")
            (Path(d) / ".gitignore").write_text("ignored.html\n", encoding="utf-8")
            (Path(d) / "ignored.html").write_text('<img src="c.png">\n', encoding="utf-8")  # .gitignore で外した物はコミットに入らないので見ない

            def diff(base):
                r = subprocess.run([sys.executable, "-I", str(HERE / "ui_check.py"), "--diff", base], cwd=d, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                return r.stdout
            out = diff("HEAD")
            self.assertIn(" new.html:2 ", out)
            self.assertIn(" 新しい画面.html:1 ", out)
            self.assertIn("UI 注意 2 件", out)
            # コミットの範囲（base..head）を聞かれたときは、その範囲に無い手元のファイルを混ぜない
            self.assertIn("UI 注意 0 件", diff("HEAD..HEAD"))

    def test_hook_silent_outside_any_repository(self):
        # 一時の置き場の画面は出す物ではない（B-054）。git の作業の木の中なら、これまで通り知らせる
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "app" / "index.html"
            p.parent.mkdir()
            text = "<button>OK</button>\n<button>保存する</button>\n"
            p.write_text(text, encoding="utf-8")
            env = dict(os.environ)
            env.pop("UI_DESIGN_OFF", None)

            def run():
                return subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(p), "content": text}}),
                                      capture_output=True, text=True, env=env, check=True).stdout.strip()
            self.assertEqual(run(), "")
            subprocess.run(["git", "init", "-q"], cwd=d, check=True)
            self.assertIn("ui-design", run())

    def test_hook(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "app" / "index.html"
            p.parent.mkdir()
            p.write_text("<button>OK</button>\n<button>保存する</button>\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=d, check=True)  # フックは git の作業の木の中のファイルだけ見る（B-054）
            env = dict(os.environ)
            env.pop("UI_DESIGN_OFF", None)

            def run(tool, key, text, path=str(p), extra=None):
                r = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps({"tool_name": tool, "tool_input": {"file_path": path, key: text}}),
                                   capture_output=True, text=True, env=extra or env, check=True)
                if not r.stdout.strip():
                    return ""
                # 素の標準出力は Claude に届かない。additionalContext の形で出ていることを、ここで見る
                d = json.loads(r.stdout)
                self.assertEqual(d["hookSpecificOutput"]["hookEventName"], "PostToolUse")
                return d["hookSpecificOutput"]["additionalContext"]

            self.assertIn("何が起きるかを言っていない", run("Edit", "new_string", "<button>OK</button>"))
            self.assertEqual("", run("Edit", "new_string", "<button>保存する</button>"))
            self.assertEqual("", run("Bash", "command", "cat x"))
            self.assertEqual("", run("Edit", "new_string", "<button>OK</button>", extra=dict(env, UI_DESIGN_OFF="1")))
            self.assertEqual("", run("Write", "content", "<button>OK</button>", path=str(Path(d) / "docs" / "a.html")))


if __name__ == "__main__":
    unittest.main()
