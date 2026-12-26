"""Typeahead must not offer names that no place carries (place#372)."""

from __future__ import annotations

import unittest

from gateway.es_helpers import build_suggest_query


class SuggestQuery(unittest.TestCase):
    def test_unattested_names_are_filtered_and_a_name_match_is_still_required(self):
        bool_query = build_suggest_query("Zz", size=5)["query"]["bool"]
        self.assertIn({"exists": {"field": "attestations"}}, bool_query["filter"])
        # With a filter present, `should` alone would become optional.
        self.assertEqual(bool_query["minimum_should_match"], 1)


if __name__ == "__main__":
    unittest.main()
