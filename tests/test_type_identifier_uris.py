"""``types.identifier`` is the URI; the source code is recovered from it (place#305)."""

from __future__ import annotations

import unittest

from processing.aat_data_lookup import lookup_key_for_type_entry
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

    def test_vocabulary_lookup_still_sees_the_code(self):
        wd = add_type_schemes({"types": [ENTRIES[2]]}, {}, {})["types"][0]
        self.assertEqual(lookup_key_for_type_entry("wd", wd), "Q515")


if __name__ == "__main__":
    unittest.main()
