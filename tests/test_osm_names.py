"""place#389: features without a plain ``name`` still get one."""

import unittest
from collections import namedtuple

from processing.osm_names import dated_names, display_name, unlisted_names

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

class DatedNameTests(unittest.TestCase):
    """`name:<years>` is a former name with its own dates, not a language."""

    def test_forms(self):
        for key, lang, span in (
            ("name:-2007", "und", {"start": {"latest": 2007}, "end": {"in": 2007}}),
            ("name:de:1945-1990", "de", {"start": {"in": 1945}, "end": {"in": 1990}}),
            ("name:1938", "und", {"start": {"latest": 1938}, "end": {"earliest": 1938}}),
            ("old_name:1900-", "und", {"start": {"in": 1900}}),
        ):
            self.assertEqual(dated_names(key, "Alt"), [(lang, "Alt", [span])], key)

    def test_not_dated(self):
        for key in ("name", "name:en", "name:en1", "name:-", "name:1990-1945",
                    "name:etymology:1900", "old_name", "start_date"):
            self.assertEqual(dated_names(key, "x"), [], key)

    def test_each_value_is_a_name(self):
        self.assertEqual([n for _, n, _ in dated_names("name:-1945", "A; B")], ["A", "B"])

