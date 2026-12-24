import unittest

from processing import helpers


def _sliver(size: float) -> dict:
    """A thin diagonal strip: large bounding box, small area."""
    w = 0.15
    ring = [[0, 0], [w, 0], [size, size - w], [size, size], [size - w, size], [0, w], [0, 0]]
    return {"type": "Polygon", "coordinates": [ring]}


@unittest.skipUnless(helpers._H3_AVAILABLE, "h3 not installed")
class StartResolutionTest(unittest.TestCase):
    def test_irregular_shape_starts_from_its_own_area(self):
        geom = _sliver(5.0)
        box = helpers._pick_polyfill_resolution(helpers._bbox_area_deg2(geom), 2.5)
        self.assertLess(box, helpers.H3_CENTROID_RESOLUTION)
        self.assertEqual(helpers._start_resolution(geom), helpers.H3_CENTROID_RESOLUTION)

    def test_finest_resolution_that_fits_is_used(self):
        cells = helpers._polyfill_adaptive(_sliver(5.0))
        self.assertEqual(max(helpers._h3.get_resolution(c) for c in cells),
                         helpers.H3_CENTROID_RESOLUTION)


if __name__ == "__main__":
    unittest.main()
