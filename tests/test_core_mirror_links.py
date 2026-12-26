"""Links naming a core mirror of an authority (processing/whg_id_map.py, place#342)."""

from __future__ import annotations

import unittest

from processing.whg_id_map import from_core_mirror, translate_core_pair


class CoreMirror(unittest.TestCase):
    def test_only_the_mirrors_are_translated(self):
        self.assertEqual(from_core_mirror("whg:16:7016735"), "tgn:7016735")
        self.assertEqual(from_core_mirror("whg:17:678430"), "pl:678430")
        for same in ("whg:20:5", "whg:160:5", "whg:1473:3", "wd:Q90", "whg:16:"):
            self.assertEqual(from_core_mirror(same), same)

    def test_pair_is_reordered_only_when_an_end_moved(self):
        self.assertEqual(translate_core_pair("whg:1473:3", "whg:16:7016735"),
                         ("tgn:7016735", "whg:1473:3"))
        self.assertEqual(translate_core_pair("wd:Q2", "wd:Q1"), ("wd:Q2", "wd:Q1"))


if __name__ == "__main__":
    unittest.main()
