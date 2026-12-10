"""place#389: a Pleiades record with a title and no Name resources is still ingested."""

import importlib
import unittest


class PleiadesTitleAsNameTests(unittest.TestCase):
    def setUp(self):
        self.make = importlib.import_module("authorities.pleiades-places").create_place_doc

    def _ids(self, record):
        return [t["toponym_id"] for t in self.make(record)["toponyms"]]

    def test_title_is_a_name_alongside_the_recorded_ones(self):
        self.assertEqual(self._ids({"id": "1", "title": "Miglionico", "names": []}), ["Miglionico@und"])
        self.assertEqual(
            self._ids({"id": "2", "title": "Emborio",
                       "names": [{"attested": "Εμπουρειός", "romanized": "Empourios", "language": "el"}]}),
            ["Εμπουρειός@el", "Empourios@el-Latn", "Emborio@und"])

    def test_a_spelling_already_held_is_not_repeated(self):
        self.assertEqual(
            self._ids({"id": "3", "title": "Athenae/Athens",
                       "names": [{"attested": "Athenae", "romanized": "Athenae", "language": "la"}]}),
            ["Athenae@la", "Athenae/Athens@und", "Athens@und"])

    def test_placeholder_titles_are_still_skipped(self):
        for title in ("Untitled", "untitled", "", "  "):
            self.assertIsNone(self.make({"id": "3", "title": title, "names": []}), repr(title))
        self.assertIsNotNone(self.make({"id": "4", "title": "Unnamed Bridge", "names": []}))
