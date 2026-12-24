import unittest

import h3

from processing.helpers import fits_one_h3_cell


def _around(lat, lon, half=0.0005):
    return [lon - half, lat - half, lon + half, lat + half]


class FitsOneH3Cell(unittest.TestCase):
    def test_small_area_at_a_cell_centre_fits(self):
        lat, lon = h3.cell_to_latlng(h3.latlng_to_cell(51.5, -0.1, 7))
        self.assertTrue(fits_one_h3_cell(_around(lat, lon), "area"))

    def test_small_area_straddling_an_edge_does_not(self):
        vlat, vlon = h3.cell_to_boundary(h3.latlng_to_cell(51.5, -0.1, 7))[0]
        self.assertFalse(fits_one_h3_cell(_around(vlat, vlon), "area"))

    def test_a_small_line_keeps_the_centroid_cell(self):
        vlat, vlon = h3.cell_to_boundary(h3.latlng_to_cell(51.5, -0.1, 7))[0]
        self.assertTrue(fits_one_h3_cell(_around(vlat, vlon), "line"))

    def test_a_small_multipoint_straddling_an_edge_is_computed(self):
        vlat, vlon = h3.cell_to_boundary(h3.latlng_to_cell(51.5, -0.1, 7))[0]
        self.assertFalse(fits_one_h3_cell(_around(vlat, vlon), "point"))

    def test_a_bare_point_fits(self):
        self.assertTrue(fits_one_h3_cell([-0.1, 51.5, -0.1, 51.5], "point"))

    def test_large_or_unknown_bounds_never_fit(self):
        self.assertFalse(fits_one_h3_cell([0, 0, 1, 1], "area"))
        self.assertFalse(fits_one_h3_cell(None, "area"))


if __name__ == "__main__":
    unittest.main()
