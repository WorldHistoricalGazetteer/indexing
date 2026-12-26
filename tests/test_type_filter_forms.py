"""Type filters take the old and the URI spelling of a type (place#305)."""

from __future__ import annotations

import json
import unittest

from gateway.es_helpers import type_filter_terms
from gateway.reconcile import _aat_types, _native_types


class TypeFilterTerms(unittest.TestCase):
    def test_every_aat_spelling_matches_every_stored_form(self):
        uri = "http://vocab.getty.edu/aat/300008347"
        for value in ("aat:300008347", "300008347", uri):
            identifiers, uris = type_filter_terms([value])
            self.assertLessEqual({value, "aat:300008347", "300008347"}, set(identifiers), value)
            self.assertEqual(uris, [uri], value)

    def test_wikidata_both_ways(self):
        uri = "http://www.wikidata.org/entity/Q515"
        for value in ("Q515", uri):
            identifiers, uris = type_filter_terms([value])
            self.assertIn("Q515", identifiers, value)
            self.assertEqual(uris, [uri], value)

    def test_bare_codes_reach_their_uris(self):
        for value in ("PPL", "P.PPL"):
            self.assertIn("https://www.geonames.org/ontology#P.PPL",
                          type_filter_terms([value])[1], value)
        uris = type_filter_terms(["stream"])[1]
        self.assertIn("https://wiki.openstreetmap.org/wiki/Tag:waterway=stream", uris)
        self.assertIn("https://pleiades.stoa.org/vocabularies/place-types/stream", uris)

    def test_other_uris_match_the_uri_field(self):
        uri = "https://wiki.openstreetmap.org/wiki/Tag:waterway=stream"
        self.assertEqual(type_filter_terms([uri]), ([uri], [uri]))

    def test_reconcile_reads_an_aat_uri_as_aat(self):
        uri = "http://vocab.getty.edu/aat/300008347"
        self.assertEqual(_aat_types([uri]), [300008347])
        self.assertIsNone(_native_types([uri]))


if __name__ == "__main__":
    unittest.main()
