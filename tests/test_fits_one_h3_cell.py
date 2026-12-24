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

    def test_a_line_is_padded_by_its_buffer(self):
        cell = h3.latlng_to_cell(51.5, -0.1, 7)
        (alat, alon), (blat, blon) = h3.cell_to_boundary(cell)[:2]
        clat, clon = h3.cell_to_latlng(cell)
        # Just inside the middle of an edge: an area stays in, a buffered line does not.
        lat, lon = clat + 0.9 * ((alat + blat) / 2 - clat), clon + 0.9 * ((alon + blon) / 2 - clon)
        box = _around(lat, lon, 0.00001)
        self.assertTrue(fits_one_h3_cell(box, "area"))
        self.assertFalse(fits_one_h3_cell(box, "line"))

    def test_large_or_unknown_bounds_never_fit(self):
        self.assertFalse(fits_one_h3_cell([0, 0, 1, 1], "area"))
        self.assertFalse(fits_one_h3_cell(None, "area"))


if __name__ == "__main__":
    unittest.main()
