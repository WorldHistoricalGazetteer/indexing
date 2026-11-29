"""place#276: the scope report states the size of the container.

Before this, ``contained_in=ukhc:RTL`` (394 km²) and ``ukhc:YRK`` (15,754 km²)
returned byte-identical scope reports. No live Elasticsearch: resolve_region runs
against a stub client, which also lets us assert that no extra ES request is made.
"""
import asyncio
import unittest

try:
    import h3
    import shapely  # noqa: F401
    _DEPS = True
except ImportError:  # pragma: no cover
    _DEPS = False

if _DEPS:
    from gateway import spatial
    from gateway.reconcile import ReconcileResponse
    from gateway.search import SearchResponse  # noqa: F401  (model imports ScopeInfo)


def _square(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def _cover_for(geom, res=6):
    return list(h3.compact_cells(list(h3.h3shape_to_cells(h3.geo_to_h3shape(geom), res))))


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _ByIdClient:
    def __init__(self, by_id):
        self.by_id = by_id
        self.calls = []

    async def post(self, url, json=None, auth=None, headers=None):
        self.calls.append(json)
        ids = json["query"]["terms"]["place_id"]
        return _Resp({"hits": {"hits": [self.by_id[i] for i in ids if i in self.by_id]}})


def _area_doc(pid, sq, area_km2=None):
    src = {"place_id": pid, "geometries": [
        {"h3_cover": _cover_for(sq), "bounds": [sq["coordinates"][0][0][0], sq["coordinates"][0][0][1],
                                                sq["coordinates"][0][2][0], sq["coordinates"][0][2][1]],
         "geometry_index": 0, "geom_class": "area"}]}
    if area_km2 is not None:
        src["area_km2"] = area_km2
    return {"_source": src}


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestScopeReportsContainerSize(unittest.TestCase):

    def setUp(self):
        self._saved = dict(spatial._region_cache)
        spatial._region_cache.clear()

    def tearDown(self):
        spatial._region_cache.clear()
        spatial._region_cache.update(self._saved)

    def _scope(self, ids, client, **kw):
        region = asyncio.run(spatial.resolve_region(ids, client, None, **kw))
        return region, spatial.build_scope_info(region=region, contained_in=ids)

    def test_two_containers_of_different_size_no_longer_report_identically(self):
        client = _ByIdClient({
            "ukhc:RTL": _area_doc("ukhc:RTL", _square(-0.8, 52.5, -0.5, 52.75), 393.64),
            "ukhc:YRK": _area_doc("ukhc:YRK", _square(-2.5, 53.5, 0.0, 54.5), 15753.69),
        })
        _, small = self._scope(["ukhc:RTL"], client)
        _, large = self._scope(["ukhc:YRK"], client)
        self.assertEqual(small.container_area_km2, 393.64)
        self.assertEqual(large.container_area_km2, 15753.69)
        self.assertEqual(small.container_area_basis, "indexed")
        self.assertNotEqual(small.model_dump(), large.model_dump())
        self.assertEqual(small.container_bbox, [-0.8, 52.5, -0.5, 52.75])

    def test_area_comes_from_the_same_request_not_a_new_read(self):
        client = _ByIdClient({"ukhc:RTL": _area_doc("ukhc:RTL", _square(-0.8, 52.5, -0.5, 52.75), 393.64)})
        self._scope(["ukhc:RTL"], client, link_fallback=False)
        self.assertEqual(len(client.calls), 1)
        self.assertIn("area_km2", client.calls[0]["_source"])

    def test_multiple_indexed_containers_are_summed(self):
        client = _ByIdClient({
            "a:1": _area_doc("a:1", _square(0, 0, 1, 1), 100.0),
            "a:2": _area_doc("a:2", _square(5, 5, 6, 6), 250.5),
        })
        _, scope = self._scope(["a:1", "a:2"], client)
        self.assertEqual(scope.container_area_km2, 350.5)
        self.assertEqual(scope.container_area_basis, "indexed")

    def test_missing_indexed_area_falls_back_to_h3_estimate_not_partial_sum(self):
        sq = _square(0, 0, 1, 1)
        client = _ByIdClient({
            "a:1": _area_doc("a:1", sq, 100.0),
            "b:1": _area_doc("b:1", _square(5, 5, 6, 6)),        # no area_km2
        })
        _, scope = self._scope(["a:1", "b:1"], client)
        self.assertEqual(scope.container_area_basis, "h3-cover")
        # Two ~1° squares near the equator are ~12,300 km² each; the cover
        # touches the boundary, so it is an upper bound and not wildly above it.
        self.assertGreater(scope.container_area_km2, 2 * 12_000)
        self.assertLess(scope.container_area_km2, 2 * 12_300 * 1.25)

    def test_linked_polygon_reports_the_borrowed_boundary_size(self):
        by_id = {
            "gn:1": {"_source": {"place_id": "gn:1", "geometries": [
                {"repr_point": {"lon": 0.5, "lat": 0.5}, "geometry_index": 0, "has_geom": False}]}},
            "wd:Q1": _area_doc("wd:Q1", _square(0, 0, 1, 1)),
        }

        async def _fake_linked(ids):
            return ["wd:Q1"]

        real = spatial._linked_container_ids
        spatial._linked_container_ids = _fake_linked
        try:
            region, scope = self._scope(["gn:1"], _ByIdClient(by_id))
        finally:
            spatial._linked_container_ids = real
        self.assertEqual(scope.mode, "linked-polygon")
        self.assertEqual(scope.container_area_basis, "h3-cover")
        self.assertGreater(scope.container_area_km2, 12_000)

    def test_h3_estimate_counts_a_cell_and_its_ancestor_once(self):
        parent = h3.latlng_to_cell(10.0, 10.0, 5)
        children = set(h3.cell_to_children(parent, 6))
        alone = spatial._cells_area_km2({5: {parent}})
        both = spatial._cells_area_km2({5: {parent}, 6: children})
        self.assertAlmostEqual(alone, both, places=2)
        self.assertAlmostEqual(alone, round(h3.cell_area(parent, unit="km^2"), 2), places=2)

    def test_radial_scope_reports_its_disc(self):
        region = spatial.region_from_circle(51.5, -0.12, 10.0)
        scope = spatial.build_scope_info(region=region, radial=True)
        self.assertEqual(scope.container_area_basis, "h3-disc")
        circle = 3.14159 * 10.0 ** 2
        # The disc covers the whole circle and reaches at most ~1.31 × r.
        self.assertGreater(scope.container_area_km2, circle)
        self.assertLess(scope.container_area_km2, circle * 1.31 ** 2 * 1.2)

    def test_geojson_bounds_report_a_cover_estimate(self):
        region = spatial.region_from_geojson(_square(0, 0, 1, 1))
        scope = spatial.build_scope_info(region=region, bounds=_square(0, 0, 1, 1))
        self.assertEqual(scope.container_area_basis, "h3-cover")
        self.assertGreater(scope.container_area_km2, 12_000)
        self.assertEqual(scope.container_bbox, [0.0, 0.0, 1.0, 1.0])

    def test_unknown_size_is_none_and_unapplied_scope_carries_none(self):
        failed = spatial.build_scope_info(region=None, contained_in=["x:nope"])
        self.assertFalse(failed.applied)
        self.assertIsNone(failed.container_area_km2)
        self.assertIsNone(failed.container_area_basis)
        self.assertIsNone(failed.container_bbox)

    def test_region_without_size_fields_still_builds(self):
        # A region-like object predating the fields (as some callers' fakes are)
        # must not break the response path.
        class _Bare:
            source, area_ids, linked_ids, point_ids, unresolved_ids = "polygon", ("a",), (), (), ()
        scope = spatial.build_scope_info(region=_Bare(), contained_in=["a"])
        self.assertTrue(scope.applied)
        self.assertIsNone(scope.container_area_km2)

    def test_fields_survive_the_response_models(self):
        # Response models drop undeclared fields: the size must be DECLARED on the
        # model both endpoints serialise, or it never reaches the wire.
        scope = spatial.ScopeInfo(requested=True, applied=True, mode="polygon",
                                  container_area_km2=393.64, container_area_basis="indexed",
                                  container_bbox=[-0.8, 52.5, -0.5, 52.75])
        for model in (ReconcileResponse, SearchResponse):
            fields = model.model_fields
            self.assertIn("scope", fields)
            self.assertIs(spatial.ScopeInfo, _unwrap(fields["scope"].annotation))
        dumped = spatial.ScopeInfo.model_validate(scope.model_dump()).model_dump()
        self.assertEqual(dumped["container_area_km2"], 393.64)
        self.assertEqual(dumped["container_bbox"], [-0.8, 52.5, -0.5, 52.75])


def _unwrap(annotation):
    args = getattr(annotation, "__args__", None)
    if args:
        return next(a for a in args if a is not type(None))
    return annotation


if __name__ == "__main__":
    unittest.main()
