"""place#405: a hit says whether its place has extent."""

import unittest

from gateway.es_helpers import geom_class_of_place
from gateway.places import PlaceDetail
from gateway.search import SearchHit


class GeomClass(unittest.TestCase):

    def test_greatest_extent_wins(self):
        src = {"geometries": [{"geom_class": "point"}, {"geom_class": "area"}]}
        self.assertEqual(geom_class_of_place(src), "area")

    def test_no_geometry_is_null_not_point(self):
        self.assertIsNone(geom_class_of_place({}))

    def test_declared_so_the_response_model_keeps_it(self):
        self.assertIn("geom_class", SearchHit.model_fields)
        self.assertIn("geom_class", PlaceDetail.model_fields)


if __name__ == "__main__":
    unittest.main()
