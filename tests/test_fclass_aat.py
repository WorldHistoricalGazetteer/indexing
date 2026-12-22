"""place#286: the feature-class filter must reach sources other than GeoNames."""

import json
import unittest

from gateway.es_helpers import build_places_filter


class FclassTranslation(unittest.TestCase):

    def test_letter_matches_gn_label_or_aat_branch(self):
        body = json.dumps(build_places_filter(["gn:1"], None, None, None, None, fclasses=["P"]))
        self.assertIn('"types.label": ["p"]', body)
        self.assertIn('"types.aat_paths": "*300008347*"', body)

    def test_unknown_letter_still_filters(self):
        body = json.dumps(build_places_filter(["gn:1"], None, None, None, None, fclasses=["Z"]))
        self.assertIn('"types.label": ["z"]', body)
        self.assertNotIn("aat_paths", body)


if __name__ == "__main__":
    unittest.main()
