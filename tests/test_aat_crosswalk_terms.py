"""place#402: a crosswalk id must be the concept its stored term names.

The hand-typed tables put lakes on "bays" and islands on "lakes"; nothing
compared the id with the label. Terms are compared with the file
``typesystem/data/aat_terms.json``, taken from the live ``types`` index.
"""

import json
import unittest
from pathlib import Path

from typesystem import aat_mapper

DATA = Path(__file__).resolve().parent.parent / "typesystem" / "data"
TERMS = json.loads((DATA / "aat_terms.json").read_text(encoding="utf-8"))


class CrosswalkTermsMatch(unittest.TestCase):

    def check(self, where, aat_id, term):
        self.assertEqual(TERMS.get(str(aat_id)), term, f"{where}: {aat_id}")

    def test_data_files(self):
        checked = 0
        for name, namespace in (("geonames", "geonames"), ("osm", "osm"),
                                ("ohm", "ohm"), ("wikidata", "wikidata"),
                                ("pleiades", "pleiades")):
            data = json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
            for key, entry in aat_mapper.iter_values(data, namespace):
                found = entry.get("aat_mapping")
                if found:
                    self.check(f"{name} {key}", found["aat_id"], found["aat_term"])
                    checked += 1
        self.assertGreater(checked, 1000)

    def test_static_tables(self):
        for name in ("GEONAMES_STATIC_MAPPINGS", "OSM_OHM_STATIC_MAPPINGS",
                     "PLEIADES_STATIC_MAPPINGS"):
            for key, (aat_id, term) in getattr(aat_mapper, name).items():
                self.check(f"{name} {key}", aat_id, term)


if __name__ == "__main__":
    unittest.main()
