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


if __name__ == "__main__":
    unittest.main()
