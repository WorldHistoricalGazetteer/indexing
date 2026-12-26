"""``types.identifier`` is the URI; the source code is recovered from it (place#305)."""

from __future__ import annotations

import unittest

from processing.aat_data_lookup import lookup_key_for_type_entry, vocab_for_type_entry
from processing.type_schemes import add_type_schemes, native_identifier

ENTRIES = [
    {"identifier": "PPL", "label": "P", "sourceLabel": "P.PPL"},
    {"identifier": "stream", "label": "osm", "sourceLabel": "waterway=stream"},
    {"identifier": "Q515", "label": "wikidata", "sourceLabel": "Q515"},
    {"identifier": "settlement", "label": "pleiades", "sourceLabel": "settlement"},
    {"identifier": "300008791", "label": "tgn", "sourceLabel": "getty-tgn:300008791"},
    {"identifier": "aat:300008347", "label": "inhabited places", "sourceLabel": "Wieś"},
    {"identifier": "named-place", "label": "gb1900", "sourceLabel": "map-label"},
]


class Identifiers(unittest.TestCase):
    def test_switch_is_reversible_and_idempotent(self):
        once = add_type_schemes({"types": ENTRIES}, {}, {})
        self.assertEqual(add_type_schemes(once, {}, {})["types"], once["types"])
        for before, after in zip(ENTRIES, once["types"]):
            if before["label"] != "gb1900":
                self.assertTrue(after["identifier"].startswith("http"), after)
                self.assertEqual(after["identifier"], after["uri"])
            self.assertEqual(native_identifier(after), before["identifier"])

    def test_label_is_readable_and_never_the_source(self):
        out = add_type_schemes({"types": ENTRIES}, {"gn": {"P.PPL": "populated place"}}, {})
        self.assertEqual([t["label"] for t in out["types"]], [
            "populated place", "stream", "Q515", "settlement", "300008791",
            "inhabited places", "named-place"])
        self.assertNotIn("identifier", out["types"][-1])
        self.assertEqual(out["types"][-1]["sourceLabel"], "map-label")

    def test_entries_already_holding_the_uri_are_restated(self):
        stored = {"identifier": "https://wiki.openstreetmap.org/wiki/Tag:historic=yes",
                  "uri": "https://wiki.openstreetmap.org/wiki/Tag:historic=yes",
                  "scheme": "https://wiki.openstreetmap.org/wiki/Map_features",
                  "label": "osm", "sourceLabel": "historic=yes"}
        out = add_type_schemes({"types": [stored]}, {}, {})["types"][0]
        self.assertEqual(out["label"], "historic=yes")
        self.assertEqual(native_identifier(out), "yes")
        self.assertEqual(lookup_key_for_type_entry("osm", out), "historic=yes")

    def test_bare_class_bare_aat_and_empty_identifier(self):
        out = add_type_schemes({"types": [
            {"identifier": "S", "label": "S", "sourceLabel": "S"},
            {"identifier": "300000835", "label": "palaces", "sourceLabel": "x"},
            {"identifier": "", "label": "", "sourceLabel": ""},
        ]}, {}, {})["types"]
        self.assertEqual(out[0]["identifier"], "https://www.geonames.org/ontology#S")
        self.assertEqual(out[0]["label"], "spot, building, farm")
        self.assertEqual(out[1]["identifier"], "http://vocab.getty.edu/aat/300000835")
        self.assertEqual(out[1]["label"], "palaces")
        self.assertNotIn("identifier", out[2])

    def test_vocabulary_lookup_still_sees_the_code(self):
        wd = add_type_schemes({"types": [ENTRIES[2]]}, {}, {})["types"][0]
        self.assertEqual(lookup_key_for_type_entry("wd", wd), "Q515")
        self.assertEqual(vocab_for_type_entry(wd["label"], "wd"), "wd")


if __name__ == "__main__":
    unittest.main()
