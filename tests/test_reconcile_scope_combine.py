"""place#400: `bounds` and `lat/lng/radius` combine with `contained_in`.

Before, `contained_in` silently replaced the other two (and a radial disc
replaced `bounds`). They are now intersected. Pure tests: no Elasticsearch.
"""

import unittest

from gateway.reconcile import ReconcileRequest, _secondary_regions

BOX = {"type": "Polygon",
       "coordinates": [[[-1, 51], [1, 51], [1, 53], [-1, 53], [-1, 51]]]}


class TestSecondaryRegions(unittest.TestCase):
    def test_single_scope_has_no_secondary(self):
        for kw in ({"contained_in": ["un:gbr"]}, {"bounds": BOX},
                   {"lat": 52, "lng": 0, "radius": 10}):
            regions, names, unbuilt = _secondary_regions(
                ReconcileRequest(query="x", **kw))
            self.assertEqual((regions, names, unbuilt), ([], [], []), kw)

    def test_no_scope_has_no_secondary(self):
        self.assertEqual(_secondary_regions(ReconcileRequest(query="x")),
                         ([], [], []))

    def test_contained_in_keeps_radius_and_bounds(self):
        req = ReconcileRequest(query="x", contained_in=["un:gbr"], bounds=BOX,
                               lat=52, lng=0, radius=10)
        regions, names, unbuilt = _secondary_regions(req)
        self.assertEqual(names, ["radius", "bounds"])
        self.assertEqual(len(regions), 2)
        self.assertEqual(unbuilt, [])

    def test_radius_keeps_bounds(self):
        req = ReconcileRequest(query="x", bounds=BOX, lat=52, lng=0, radius=10)
        regions, names, _ = _secondary_regions(req)
        self.assertEqual(names, ["bounds"])
        self.assertEqual(len(regions), 1)

    def test_nameless_circle_ignores_the_bounds_django_echoes(self):
        for q in (None, "", "  "):
            req = ReconcileRequest(query=q, bounds=BOX, lat=52, lng=0, radius=10)
            self.assertEqual(_secondary_regions(req), ([], [], []), repr(q))

    def test_unbuildable_scope_is_reported_not_dropped(self):
        req = ReconcileRequest(query="x", contained_in=["un:gbr"],
                               bounds={"type": "GeometryCollection",
                                       "geometries": []})
        regions, names, unbuilt = _secondary_regions(req)
        self.assertEqual(regions, [])
        self.assertEqual(unbuilt, ["bounds"])

    def test_gateway_allows_a_full_pool_of_candidates(self):
        # The 20-candidate cap that hides correct places is upstream of the
        # gateway: its own `size` accepts the whole 200-candidate window.
        self.assertEqual(ReconcileRequest(query="x", size=200).size, 200)


if __name__ == "__main__":
    unittest.main()
