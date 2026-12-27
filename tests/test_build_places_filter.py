"""Tests for the temporal-filter `undated` handling in
``gateway.es_helpers.build_places_filter``.
"""

from __future__ import annotations

import json
import unittest

from gateway.es_helpers import build_places_filter


def _filters(body: dict) -> list:
    return body["query"]["bool"]["filter"]


class TestUndatedTemporalFilter(unittest.TestCase):
    def test_no_temporal_filter_when_no_years(self):
        body = build_places_filter(["gn:1"], None, None, None, None)
        blob = json.dumps(_filters(body))
        self.assertNotIn("timespans", blob)

    def test_dated_only_is_a_plain_nested_match(self):
        body = build_places_filter(["gn:1"], None, None, 1500, 1600, undated=False)
        # Exactly one clause references timespans, and it is NOT a should-wrapper.
        temporal = [f for f in _filters(body) if "timespans" in json.dumps(f)]
        self.assertEqual(len(temporal), 1)
        # One nested branch per dated path, and no "no timespans" alternative.
        branches = temporal[0]["bool"]["should"]
        self.assertEqual([b["nested"]["path"] for b in branches],
                         ["toponyms", "geometries", "timespans"])

    def test_undated_wraps_range_or_no_timespans(self):
        body = build_places_filter(["gn:1"], None, None, 1500, 1600, undated=True)
        temporal = [f for f in _filters(body) if "timespans" in json.dumps(f)][0]
        self.assertIn("bool", temporal)
        should = temporal["bool"]["should"]
        self.assertEqual(temporal["bool"]["minimum_should_match"], 1)
        self.assertEqual(len(should), 2)
        # One branch is the range match; the other is must_not exists (undated).
        blob = json.dumps(should)
        self.assertIn("must_not", blob)
        self.assertIn("exists", blob)
        self.assertIn("toponyms.timespans.start.in", blob)

    def test_undated_noop_without_temporal_range(self):
        # undated only matters when a date filter is active.
        body = build_places_filter(["gn:1"], None, None, None, None, undated=True)
        self.assertNotIn("timespans", json.dumps(_filters(body)))


class TestFclassesCaseFolding(unittest.TestCase):
    """place#267 — the case of a feature class must not change the result.

    The class is read from the GeoNames URI (``#P.PPL``, or ``#P``), which is a
    keyword with an uppercase letter (place#305).
    """

    def _fclass_uris(self, fclasses):
        body = build_places_filter(["gn:1"], None, None, None, None,
                                   fclasses=fclasses)
        nested = [f for f in _filters(body) if "types.uri" in json.dumps(f)]
        self.assertEqual(len(nested), 1, "expected exactly one fclass clause")
        clauses = nested[0]["bool"]["should"]
        return [c["nested"]["query"]["prefix"]["types.uri"].rsplit("#", 1)[1]
                for c in clauses if "prefix" in c.get("nested", {}).get("query", {})]

    def test_every_geonames_feature_class(self):
        classes = ["A", "H", "L", "P", "R", "S", "T", "U", "V"]
        self.assertEqual(self._fclass_uris(classes), [f"{c}." for c in classes])

    def test_case_is_irrelevant_to_the_emitted_query(self):
        self.assertEqual(self._fclass_uris(["P", "s"]),
                         self._fclass_uris(["p", "S"]))

    def test_unknown_fclass_still_yields_a_constraining_clause(self):
        self.assertEqual(self._fclass_uris(["ZZ"]), ["ZZ."])

    def test_no_fclass_clause_when_unset(self):
        body = build_places_filter(["gn:1"], None, None, None, None)
        self.assertNotIn("types.uri", json.dumps(_filters(body)))


if __name__ == "__main__":
    unittest.main()
