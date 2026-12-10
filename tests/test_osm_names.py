"""place#389: features without a plain ``name`` still get one."""

import unittest
from collections import namedtuple

from processing.osm_names import display_name, unlisted_names

Tag = namedtuple("Tag", "k v")


class Tags(list):
    """Behaves as an osmium TagList does for what the helpers use."""

    def __init__(self, **tags):
        super().__init__(Tag(k.replace("__", ":"), v) for k, v in tags.items())

    def __contains__(self, key):
        return any(t.k == key for t in self)

    def __getitem__(self, key):
        return next(t.v for t in self if t.k == key)


class NameRuleTests(unittest.TestCase):
    def test_name_wins_and_adds_nothing(self):
        tags = Tags(name="Ottawa", old_name="Bytown", name__en="Ottawa City")
        self.assertEqual(display_name(tags), "Ottawa")
        self.assertEqual(unlisted_names(tags), [])

    def test_order_of_preference_without_name(self):
        self.assertEqual(display_name(Tags(name__ru="Порог", name__en="Rapids")), "Rapids")
        self.assertEqual(display_name(Tags(name__ru="Порог", int_name="Porog")), "Porog")
        self.assertEqual(display_name(Tags(old_name="Old", name__de="Kap")), "Kap")
        self.assertEqual(display_name(Tags(old_name="Old", alt_name="Alt")), "Alt")
        self.assertIsNone(display_name(Tags(name__etymology="x", natural="peak")))

    def test_other_names_are_kept_when_there_is_no_name(self):
        tags = Tags(name__en="Fort", old_name="Rae;Old Rae", alt_name="Fort")
        self.assertEqual(unlisted_names(tags), [("und", "Rae"), ("und", "Old Rae")])
