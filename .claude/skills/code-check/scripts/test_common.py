#!/usr/bin/env python3
"""common.py の、名前のそろえ方を確かめる。

確かめること: バックスラッシュのある名前のファイル（POSIX では名前に使える字）を、違う名前（back/slash.py）にしない。
違う名前にすると、検出の場所が無いファイルを指し、飛ばす場所とテストの見分けも、無いディレクトリの名前で決まる。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


@unittest.skipIf(os.sep != "/", "バックスラッシュが区切りの環境では、名前に使えない")
class Names(unittest.TestCase):
    def test_backslash_in_a_name_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "back\\slash.py").write_text("x = 1\n", encoding="utf-8")
            self.assertEqual(common.relpath(root, "back\\slash.py"), "back\\slash.py")
            self.assertEqual(common.relpath(root, root / "back\\slash.py"), "back\\slash.py")

    def test_backslash_is_not_read_as_a_directory(self):
        # node_modules\x.py という名前のファイルは、node_modules の中のファイルではない
        self.assertFalse(common.is_skipped("node_modules\\x.py"))
        self.assertFalse(common.is_test("tests\\x.py"))
        self.assertTrue(common.is_skipped("node_modules/x.py"))
        self.assertTrue(common.is_test("tests/x.py"))



class FirstJson(unittest.TestCase):
    """道具の出力から結果の JSON を取り出す所。結果を出さなかった回（None）と、検出が無い回（空の JSON）を分ける。"""

    def test_reads_the_result_with_lines_before_and_after(self):
        fj = common.first_json
        # 標準エラーの警告の行が、JSON の後ろに付く（pip-audit）。1 行付くだけで、検出を全部捨てていた
        self.assertEqual(fj('{"dependencies": [{"name": "a"}]}\nWARNING: x {y}\n', "{", "dependencies"), {"dependencies": [{"name": "a"}]})
        self.assertEqual(fj('[main] INFO start\n[{"code": "S602"}]\nwarning: z\n', "["), [{"code": "S602"}])
        self.assertEqual(fj("[]\n", "["), [])
        self.assertEqual(fj('{\n  "results": []\n}\n', "{", "results"), {"results": []})

    def test_no_result_is_none(self):
        fj = common.first_json
        self.assertIsNone(fj("", "{"))
        self.assertIsNone(fj(None, "["))
        # 落ちた出力の中の切れ端（x[0]、{}）を、結果と取り違えない
        crash = 'Traceback (most recent call last):\n  File "a.py", line 1\n    x[0]\nKeyError: {}\n'
        self.assertIsNone(fj(crash, "["))
        self.assertIsNone(fj(crash, "{"))
        self.assertIsNone(fj("error: x\n[0, 1]\n", "["))              # 行の先頭でも、検出の並びでない物
        self.assertIsNone(fj('{"message": "x"}\n', "{", "results"))  # 求めた鍵が無い

    def test_long_output_that_is_not_json_ends_quickly(self):
        import time
        start = time.time()
        for text in ("[" * 50000, "{" * 50000, " " * 50000 + "x", "[x\n" * 50000):
            self.assertIsNone(common.first_json(text, "["))
            self.assertIsNone(common.first_json(text, "{"))
        self.assertLess(time.time() - start, 5)


if __name__ == "__main__":
    unittest.main()
