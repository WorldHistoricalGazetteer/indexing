"""A Cliopatria ``ToYear`` of 0 closes the polity instead of being dropped (place#369)."""

from __future__ import annotations

import importlib
import unittest

clio = importlib.import_module("authorities.cliopatria-places")


class YearZero(unittest.TestCase):
    def test_to_year_zero_ends_in_1_bce_and_keeps_the_old_id_and_astronomical_dates(self):
        doc = clio.process_cliopatria_feature({
            "properties": {"Name": "Roman Empire", "FromYear": -14, "ToYear": 0},
            "geometry": {"type": "Polygon",
                         "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
        })
        self.assertEqual(doc["place_id"], "clio:roman_empire_-14")
        self.assertEqual(doc["toponyms"][0]["timespans"],
                         [{"start": {"in": -13}, "end": {"in": 0}}])


if __name__ == "__main__":
    unittest.main()
