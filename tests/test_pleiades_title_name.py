"""place#389: a Pleiades record with a title and no Name resources is still ingested."""

import importlib
import unittest


class PleiadesTitleAsNameTests(unittest.TestCase):
    def setUp(self):
        self.make = importlib.import_module("authorities.pleiades-places").create_place_doc

    def test_title_is_the_name_only_when_there_are_none(self):
        doc = self.make({"id": "1", "title": "Emborio", "names": []})
        self.assertEqual([t["toponym_id"] for t in doc["toponyms"]], ["Emborio@und"])
        doc = self.make({"id": "2", "title": "Athenae/Athens", "names": [{"romanized": "Athenae", "language": "la"}]})
        self.assertEqual([t["toponym_id"] for t in doc["toponyms"]], ["Athenae@la"])

    def test_placeholder_titles_are_still_skipped(self):
        for title in ("Untitled", "untitled", "", "  "):
            self.assertIsNone(self.make({"id": "3", "title": title, "names": []}), repr(title))
        self.assertIsNotNone(self.make({"id": "4", "title": "Unnamed Bridge", "names": []}))
