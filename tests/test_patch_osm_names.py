import tempfile
import unittest
from pathlib import Path

import orjson

from processing import helpers
from processing.patch_osm_names import apply, newly_accepted


@unittest.skipIf(helpers._LANG_ALLOWLIST is None, "pycountry not installed")
class PatchOsmNamesTests(unittest.TestCase):
    def test_only_what_the_old_filter_refused(self):
        for key in ("en", "ja-Hira", "en1", "simple", "prefix"):
            self.assertIsNone(newly_accepted(key), key)
        self.assertEqual(newly_accepted("ja_kana"), "ja_kana")
        self.assertEqual(newly_accepted("ar1"), "ar")

    def test_apply_appends_once_with_the_primary_timespans(self):
        with tempfile.TemporaryDirectory() as d:
            docs, names = Path(d, "places.jsonl"), Path(d, "names.jsonl")
            span = [{"start": {"in": 1900}}]
            docs.write_bytes(
                orjson.dumps({"place_id": "ohm:n1", "toponyms": [
                    {"toponym_id": "A@und", "timespans": span}]}) + b"\n"
                + orjson.dumps({"place_id": "ohm:n2", "toponyms": [{"toponym_id": "B@und"}]}) + b"\n")
            names.write_bytes(orjson.dumps(
                {"place_id": "ohm:n1", "toponym_ids": ["a@ja_rm", "a@ja_rm"]}) + b"\n")
            apply(str(names), [str(docs)])
            apply(str(names), [str(docs)])  # a rerun adds nothing
            first, second = map(orjson.loads, docs.read_bytes().splitlines())
            self.assertEqual(first["toponyms"][1:], [{"toponym_id": "a@ja_rm", "timespans": span}])
            self.assertEqual(second["toponyms"], [{"toponym_id": "B@und"}])
