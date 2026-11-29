"""The places ingest pipeline keeps ``toponym_id`` as the RAW ``name@lang``.

THE FAILURE THIS PINS. ``schemas/places_pipeline.json`` (``extract_namespace``,
the places index's ``default_pipeline``) used to rewrite every nested
``toponym_id`` from a CLEANED name: cut at the first ``(`` ``[`` ``{`` ``,``
`` - `` `` / ``, dropped under 2 chars, de-duplicated on the cut id. Measured on
the live index (51.2M places): ~3.1M places carried a shortened id, ~1.4M whole
name entries (label + timespans) were lost to the de-dupe — ``Westerly, RI@en``
vanished when ``Westerly@en`` existed — and ~99.6% of single-character names
(``長@ja``, ``台@yue``, ``Å@nn``) were missing. The toponyms index, built from
the staged files, never had any of this, so the two indexes disagreed on ids.

These tests fail on the legacy pipeline JSON (the static checks and, when an ES
is available, the ``_simulate`` checks).

Run: ``python -m unittest tests.test_places_pipeline_toponym_id``. The
``_simulate`` class needs a THROWAWAY Elasticsearch at ``WHG_TEST_ES_URL``
(e.g. ``http://127.0.0.1:19200``); it only calls ``_ingest/pipeline/_simulate``
(no index, no write) but never point it at a production cluster anyway.
"""
from __future__ import annotations

import json
import os
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from processing import toponym_forms as tf

REPO = Path(__file__).resolve().parents[1]
PIPELINE = REPO / "schemas" / "places_pipeline.json"


def _toponym_script() -> str:
    procs = json.loads(PIPELINE.read_text(encoding="utf-8"))["processors"]
    srcs = [p["script"]["source"] for p in procs
            if "script" in p and "ctx.toponyms" in p["script"]["source"]]
    assert len(srcs) == 1, "expected exactly one toponym script processor"
    return srcs[0]


# Raw ids as writers send them, and what the CURRENT pipeline must store.
FIXTURE = [
    "Westerly, RI@en", "Westerly@en",          # both kept (legacy: collapsed)
    "長@ja", "台@yue", "Å@nn",                  # single characters kept
    "𠀀@zh",                                   # astral: 2 UTF-16 units
    "George, Lake@und",                         # TGN inverted name, id untouched
    "Iran (Islamic Republic of)@en",
    "Westerly@en",                              # exact duplicate -> dropped
    "nolang", "@en", "  @en", "x@",             # malformed -> dropped
    "a@b@fr",                                   # split on the LAST '@'
    "L" * 300 + "@en",                          # long: kept whole, not cut to 200
    "M" * 9000 + "@en",                         # over the keyword-term guard
]
EXPECTED = [
    "Westerly, RI@en", "Westerly@en", "長@ja", "台@yue", "Å@nn", "𠀀@zh",
    "George, Lake@und", "Iran (Islamic Republic of)@en", "a@b@fr", "L" * 300 + "@en",
]


class PipelineSourceIsRaw(unittest.TestCase):
    """Static checks on the JSON: no name cleaning left in the script."""

    def setUp(self):
        self.src = _toponym_script()

    def test_no_name_cutting(self):
        for cut in ("indexOf('(')", "indexOf('[')", "indexOf('{')", "indexOf(',')",
                    "indexOf(' - ')", "indexOf(' / ')", "substring(0, 200)"):
            self.assertNotIn(cut, self.src, f"pipeline still cleans names: {cut}")

    def test_no_minimum_name_length(self):
        self.assertNotIn("< 2", self.src, "single-character names must not be dropped")

    def test_dedupe_is_on_the_raw_id_and_id_is_not_rewritten(self):
        self.assertIn("seen.contains(origId)", self.src)
        self.assertNotIn("t.toponym_id =", self.src, "toponym_id must not be rewritten")

    def test_malformed_entries_still_dropped(self):
        self.assertIn("!origId.contains('@')", self.src)
        self.assertIn("atPos <= 0", self.src)
        self.assertIn("lang.length() == 0", self.src)

    def test_length_guard_matches_python_mirror(self):
        self.assertIn(f"origId.length() > {tf.MAX_TOPONYM_ID_UNITS}", self.src)
        # 3 UTF-8 bytes per UTF-16 unit at most: stays under Lucene's term limit.
        self.assertLess(tf.MAX_TOPONYM_ID_UNITS * 3, 32766)


class PythonMirror(unittest.TestCase):

    def test_current_keeps_raw_ids(self):
        self.assertEqual(tf.places_pipeline_ids(FIXTURE), EXPECTED)

    def test_westerly_both_entries_survive(self):
        self.assertEqual(tf.places_pipeline_ids(["Westerly, RI@en", "Westerly@en"]),
                         ["Westerly, RI@en", "Westerly@en"])

    def test_single_character_name_survives(self):
        self.assertEqual(tf.places_pipeline_ids(["長@ja"]), ["長@ja"])

    def test_legacy_mirror_reproduces_the_old_damage(self):
        # What every places generation built before the fix holds.
        self.assertEqual(tf.legacy_places_pipeline_ids(["Westerly, RI@en", "Westerly@en"]),
                         ["Westerly@en"])
        self.assertEqual(tf.legacy_places_pipeline_ids(["長@ja"]), [])
        self.assertEqual(tf.legacy_places_pipeline_ids(["𠀀@zh"]), ["𠀀@zh"])  # Java length 2
        self.assertEqual(tf.legacy_places_pipeline_ids(["George, Lake@und"]), ["George@und"])
        self.assertEqual(tf.legacy_places_pipeline_ids(["L" * 300 + "@en"]), ["L" * 200 + "@en"])

    def test_java_string_semantics(self):
        self.assertEqual(tf.utf16_len("𠀀"), 2)
        self.assertEqual(tf.java_trim("　x　"), "　x　")  # not <= U+0020
        self.assertEqual(tf.java_trim(" \tx\n"), "x")


class QualifiersCutAtReadTime(unittest.TestCase):
    """build_place_qualifiers relied on the legacy cut ('Iran'); it now cuts itself."""

    def test_un_country_short_form_still_collected(self):
        from processing import build_place_qualifiers as bpq
        hits = {"hits": {"hits": [{"_source": {
            "title": "Iran (Islamic Republic of)",
            "toponyms": [{"toponym_id": "Iran (Islamic Republic of)@en"},
                         {"toponym_id": "Iran (République islamique d')@fr"}]}}]}}
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = json.dumps(hits).encode()
        with mock.patch.object(bpq.urllib.request, "urlopen", return_value=resp), \
                mock.patch("sys.stderr"):
            names = bpq._country_names("http://es.invalid", "pw")
        self.assertIn("Iran", names)
        self.assertIn("Iran (Islamic Republic of)", names)


ES_URL = os.environ.get("WHG_TEST_ES_URL", "").rstrip("/")


@unittest.skipUnless(ES_URL, "set WHG_TEST_ES_URL to a THROWAWAY Elasticsearch to run")
class PipelineSimulate(unittest.TestCase):
    """Run the real painless through ``_ingest/pipeline/_simulate``."""

    def _simulate(self, toponyms):
        body = {"pipeline": json.loads(PIPELINE.read_text(encoding="utf-8")),
                "docs": [{"_source": {"place_id": "gn:1", "toponyms": toponyms}}]}
        req = urllib.request.Request(f"{ES_URL}/_ingest/pipeline/_simulate",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            doc = json.load(r)["docs"][0]
        self.assertNotIn("error", doc, json.dumps(doc)[:500])
        return doc["doc"]["_source"]

    def test_painless_matches_python_mirror(self):
        src = self._simulate([{"toponym_id": t} for t in FIXTURE])
        self.assertEqual(src["namespace"], "gn")   # the subject ran at all
        self.assertEqual([t["toponym_id"] for t in src["toponyms"]], EXPECTED)
        self.assertEqual([t["label"] for t in src["toponyms"]],
                         [e.rpartition("@")[0] for e in EXPECTED])

    def test_westerly_keeps_its_timespans(self):
        ts = [{"start": {"in": 1800}, "end": {"in": 1900}}]
        src = self._simulate([{"toponym_id": "Westerly, RI@en", "timespans": ts},
                              {"toponym_id": "Westerly@en"}])
        self.assertEqual([(t["toponym_id"], t.get("timespans")) for t in src["toponyms"]],
                         [("Westerly, RI@en", ts), ("Westerly@en", None)])

    def test_null_entry_does_not_fail_the_document(self):
        # The legacy script NPE'd here, failing the whole write.
        src = self._simulate([None, {"toponym_id": "長@ja"}])
        self.assertEqual([t["toponym_id"] for t in src["toponyms"]], ["長@ja"])


if __name__ == "__main__":
    unittest.main()
