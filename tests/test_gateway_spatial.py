"""Unit tests for the gateway spatial-containment engine (gateway/spatial.py).

Mirrors the style of tests/test_ccode_enrichment.py: pure-function tests with
synthetic square/point fixtures, skipped when h3 or shapely are unavailable.
No live Elasticsearch — resolve_region is exercised against a stub client.
"""

import asyncio
import math
import unittest
from unittest import mock

try:
    import h3  # noqa: F401
    import shapely  # noqa: F401
    _DEPS = True
except Exception:  # pragma: no cover
    _DEPS = False

if _DEPS:
    from gateway import spatial


def _square(x0, y0, x1, y1):
    return {
        "type": "Polygon",
        "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]],
    }


def _hit(geoms=None, rp=None, cover=None):
    """Build a fake ES hit ``{"_source": {...}}``."""
    src = {"geometries": []}
    for g in (geoms or []):
        src["geometries"].append({"geom": g})
    if rp is not None:
        src["repr_point"] = {"lon": rp[0], "lat": rp[1]}
    if cover is not None:
        if not src["geometries"]:
            src["geometries"].append({})
        src["geometries"][0]["h3_cover"] = cover
    return {"_source": src}


def _cover_for(geom_geojson, res=6):
    """Compute an h3_cover (compacted) for a polygon, as ingestion would."""
    shape_obj = h3.geo_to_h3shape(geom_geojson)
    cells = h3.h3shape_to_cells(shape_obj, res)
    return list(h3.compact_cells(list(cells)))


def _viewport(w, e, s=-45, n=65, step=60):
    """A box as the Atlas sends its viewport: a point at least every ``step``°."""
    count = math.ceil((e - w) / step)
    xs = [w + i * (e - w) / count for i in range(count + 1)]
    ring = [[x, s] for x in xs] + [[x, n] for x in reversed(xs)] + [[w, s]]
    return {"type": "Polygon", "coordinates": [ring]}


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestWideRegion(unittest.TestCase):
    """place#385: a wide viewport matched nothing."""

    SPRINGFIELD = (-89.65, 39.8)
    LONDON = (-0.1, 51.5)
    TOKYO = (139.7, 35.7)

    def _inside(self, region, lonlat):
        return spatial._point_in_region_h3(lonlat, region)

    def _check(self, w, e, inside, outside):
        region = spatial.region_from_geojson(_viewport(w, e))
        cells = sum(len(c) for c in region.cover_by_res.values())
        self.assertGreater(cells, 100)
        self.assertLessEqual(cells, spatial.H3_POLYFILL_MAX_CELLS)
        for point in inside:
            self.assertTrue(self._inside(region, point), point)
        for point in outside:
            self.assertFalse(self._inside(region, point), point)
        self.assertEqual(spatial._bbox_list(region.bbox_geojson), [w, -45, e, 65])
        return region

    def test_a_region_smaller_than_a_cell_stays_small(self):
        region = spatial.region_from_geojson(_square(2.3500, 48.8500, 2.3550, 48.8550))
        self.assertEqual(region.resolutions, (spatial.H3_CENTROID_RESOLUTION,))
        self.assertLess(region.area_km2, 20)
        self.assertFalse(self._inside(region, (2.13, 48.80)))   # Versailles

    def test_a_failing_overlap_fill_still_covers_the_region(self):
        with mock.patch.object(spatial._h3, "h3shape_to_cells_experimental",
                               side_effect=TypeError("older h3"), create=True):
            region = spatial.region_from_geojson(_viewport(-170, 170, s=-60, n=70))
        self.assertTrue(self._inside(region, self.LONDON))

    def test_too_many_cells_at_resolution_3(self):
        self._check(-133, 40, [self.SPRINGFIELD, self.LONDON], [self.TOKYO])

    def test_wider_than_180_degrees(self):
        region = self._check(-133, 133, [self.SPRINGFIELD, self.LONDON], [self.TOKYO])
        self.assertEqual(region.bbox_geojson["type"], "MultiPolygon")
        for polygon in region.bbox_geojson["coordinates"]:
            xs = [pt[0] for pt in polygon[0]]
            self.assertLessEqual(max(xs) - min(xs), spatial._MAX_SLICE_DEG)

    def test_two_boxes_either_side_of_the_antimeridian(self):
        region = spatial.region_from_geojson({"type": "GeometryCollection", "geometries": [
            _viewport(100, 180), _viewport(-180, -100)]})
        self.assertTrue(self._inside(region, self.TOKYO))
        self.assertFalse(self._inside(region, self.LONDON))
        self.assertFalse(self._inside(region, self.SPRINGFIELD))

    def test_an_antimeridian_edge_still_means_the_short_way(self):
        region = spatial.region_from_geojson(_square(170, -20, -170, -10))
        self.assertEqual(region.bbox_geojson["type"], "Polygon")
        self.assertTrue(self._inside(region, (178.4, -18.1)))   # Suva
        self.assertFalse(self._inside(region, (0.0, -15.0)))


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestRegionBuild(unittest.TestCase):
    def test_cover_built_and_bounded(self):
        region = spatial.region_from_geojson(_square(0, 0, 2, 2))
        self.assertIsNotNone(region)
        self.assertTrue(region.has_cover)
        self.assertIsNotNone(region.prepared)  # bounds-built region has geometry
        self.assertTrue(region.resolutions)
        total = sum(len(c) for c in region.cover_by_res.values())
        self.assertGreater(total, 0)
        self.assertLessEqual(total, spatial.H3_POLYFILL_MAX_CELLS)
        self.assertTrue(region.h3_terms)

    def test_continent_scale_stays_bounded(self):
        region = spatial.region_from_geojson(_square(-60, -40, 60, 40))
        self.assertIsNotNone(region)
        total = sum(len(c) for c in region.cover_by_res.values())
        self.assertLessEqual(total, spatial.H3_POLYFILL_MAX_CELLS)

    def test_cache_hit_returns_same_object(self):
        a = spatial.region_from_geojson(_square(10, 10, 11, 11))
        b = spatial.region_from_geojson(_square(10, 10, 11, 11))
        self.assertIs(a, b)


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestFuzzyContains(unittest.TestCase):
    def setUp(self):
        self.region = spatial.region_from_geojson(_square(0, 0, 2, 2))

    def test_point_inside_passes(self):
        h = _hit(geoms=[{"type": "Point", "coordinates": [1, 1]}], rp=[1, 1])
        self.assertTrue(spatial.hit_matches(h["_source"], self.region, "fuzzy", "intersects"))

    def test_point_far_outside_fails(self):
        h = _hit(geoms=[{"type": "Point", "coordinates": [20, 20]}], rp=[20, 20])
        self.assertFalse(spatial.hit_matches(h["_source"], self.region, "fuzzy", "intersects"))

    def test_areal_overlap_via_cover(self):
        # Polygon straddling the region border; its repr_point lies OUTSIDE the
        # region, so fuzzy must rely on the stored h3_cover to detect overlap.
        straddle = _square(1.5, 1.5, 3.0, 3.0)
        h = _hit(rp=[2.25, 2.25], cover=_cover_for(straddle))
        self.assertTrue(spatial.hit_matches(h["_source"], self.region, "fuzzy", "intersects"))


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestExactContains(unittest.TestCase):
    def setUp(self):
        self.region = spatial.region_from_geojson(_square(0, 0, 2, 2))

    def test_point_inside_outside(self):
        inside = _hit(geoms=[{"type": "Point", "coordinates": [1, 1]}], rp=[1, 1])
        outside = _hit(geoms=[{"type": "Point", "coordinates": [9, 9]}], rp=[9, 9])
        self.assertTrue(spatial.hit_matches(inside["_source"], self.region, "exact", "intersects"))
        self.assertFalse(spatial.hit_matches(outside["_source"], self.region, "exact", "intersects"))

    def test_straddle_intersects_but_not_within(self):
        straddle = _square(1.5, 1.5, 3.0, 3.0)
        h = _hit(geoms=[straddle], rp=[2.25, 2.25])
        self.assertTrue(spatial.hit_matches(h["_source"], self.region, "exact", "intersects"))
        self.assertFalse(spatial.hit_matches(h["_source"], self.region, "exact", "within"))

    def test_fully_inside_within(self):
        inner = _square(0.5, 0.5, 1.5, 1.5)
        h = _hit(geoms=[inner], rp=[1, 1])
        self.assertTrue(spatial.hit_matches(h["_source"], self.region, "exact", "within"))


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestApplyContainment(unittest.TestCase):
    def test_filters_and_exact_subset_of_fuzzy(self):
        region = spatial.region_from_geojson(_square(0, 0, 2, 2))
        straddle = _square(1.5, 1.5, 3.0, 3.0)
        hits = [
            _hit(geoms=[{"type": "Point", "coordinates": [1, 1]}], rp=[1, 1]),       # in
            _hit(geoms=[{"type": "Point", "coordinates": [50, 50]}], rp=[50, 50]),   # out
            _hit(geoms=[straddle], rp=[2.25, 2.25], cover=_cover_for(straddle)),     # overlap
        ]
        fuzzy = spatial.apply_containment(hits, region, "fuzzy", "intersects")
        exact = spatial.apply_containment(hits, region, "exact", "intersects")
        # The far-outside point is dropped by both.
        self.assertEqual(len(fuzzy), 2)
        self.assertEqual(len(exact), 2)
        # Exact ⊆ fuzzy (fuzzy is the tolerant gate; with cover populated they agree here).
        fuzzy_ids = {id(h) for h in fuzzy}
        for h in exact:
            self.assertIn(id(h), fuzzy_ids)


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestApplyContainmentAsync(unittest.TestCase):
    """place#165: the exact path now does real work, so it runs off the loop.

    ``apply_containment_async`` must be a drop-in for ``apply_containment`` —
    same results — while keeping the Shapely refine out of the event loop.
    """

    def setUp(self):
        self.region = spatial.region_from_geojson(_square(0, 0, 2, 2))
        straddle = _square(1.5, 1.5, 3.0, 3.0)
        self.hits = [
            _hit(geoms=[{"type": "Point", "coordinates": [1, 1]}], rp=[1, 1]),
            _hit(geoms=[{"type": "Point", "coordinates": [50, 50]}], rp=[50, 50]),
            _hit(geoms=[straddle], rp=[2.25, 2.25], cover=_cover_for(straddle)),
        ]

    def test_matches_sync_results_for_fuzzy_and_exact(self):
        for mode in ("fuzzy", "exact"):
            sync = spatial.apply_containment(self.hits, self.region, mode, "intersects")
            got = asyncio.run(
                spatial.apply_containment_async(
                    self.hits, self.region, mode, "intersects",
                    # A bounds-built region already carries its geometry, so a
                    # sentinel reader is enough to select the threaded path.
                    reader=object() if mode == "exact" else None,
                )
            )
            self.assertEqual([id(h) for h in got], [id(h) for h in sync], mode)

    def test_none_region_passes_hits_through(self):
        got = asyncio.run(
            spatial.apply_containment_async(self.hits, None, "exact", "intersects")
        )
        self.assertEqual(got, self.hits)

    def test_exact_runs_off_the_event_loop(self):
        import threading

        seen: list[int] = []
        real = spatial.hit_matches

        def _spy(*a, **kw):
            seen.append(threading.get_ident())
            return real(*a, **kw)

        spatial.hit_matches = _spy
        try:
            asyncio.run(
                spatial.apply_containment_async(
                    self.hits, self.region, "exact", "intersects", reader=object(),
                )
            )
        finally:
            spatial.hit_matches = real
        self.assertTrue(seen, "hit_matches was never called")
        self.assertNotIn(
            threading.get_ident(), seen,
            "exact containment ran on the calling (event-loop) thread",
        )


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestLoadGeometryConcurrency(unittest.TestCase):
    """A cached region is shared; load_geometry must be done once, atomically.

    Regression guard for the window this opened: with the load running off the
    event loop, a second thread could see ``_geom_loaded=True`` before
    ``prepared`` was assigned and silently fall back to fuzzy.
    """

    def test_concurrent_load_geometry_all_observe_the_result(self):
        import threading

        square = _square(0, 0, 2, 2)

        class _SlowReader:
            """Widens the load window so an unsynchronised race would show."""
            calls = 0

            def get(self, key):
                type(self).calls += 1
                import time
                time.sleep(0.02)
                return square

        region = spatial.ResolvedRegion(
            cover_by_res={}, resolutions=(), bbox_geojson=square, h3_terms=[],
            geom_keys=("un:x_0",),
        )
        reader = _SlowReader()
        results: list[bool] = []
        lock = threading.Lock()

        def _worker():
            ok = region.load_geometry(reader)
            with lock:
                results.append(ok)

        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(results), 8)
        self.assertTrue(all(results), "a thread saw the region as unloaded")
        self.assertIsNotNone(region.prepared)
        # Loaded exactly once despite 8 concurrent callers.
        self.assertEqual(_SlowReader.calls, 1)

    def test_no_usable_geometry_is_sticky_and_reports_false(self):
        region = spatial.ResolvedRegion(
            cover_by_res={}, resolutions=(), bbox_geojson={}, h3_terms=[],
            geom_keys=("un:missing_0",),
        )

        class _EmptyReader:
            calls = 0

            def get(self, key):
                type(self).calls += 1
                return None

        reader = _EmptyReader()
        self.assertFalse(region.load_geometry(reader))
        self.assertFalse(region.load_geometry(reader))
        # Second call must not re-read the store.
        self.assertEqual(_EmptyReader.calls, 1)


class _StubResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _StubClient:
    """Minimal async stand-in for httpx.AsyncClient used by resolve_region."""
    def __init__(self, hits):
        self._hits = hits
        self.calls = 0

    async def post(self, url, json=None, auth=None, headers=None):
        self.calls += 1
        return _StubResp({"hits": {"hits": self._hits}})


@unittest.skipUnless(_DEPS, "h3 + shapely required")
@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestPreparedGeometryConcurrency(unittest.TestCase):
    """Predicates must not share one PreparedGeometry across threads.

    GEOS builds a prepared geometry's spatial index lazily on first use and mutates
    it as it goes, so concurrent predicate calls on ONE instance corrupt it. It does
    not raise — it segfaults the process. On 2026-08-18 that killed gateway workers
    four times in three minutes under a 25-query reconcile batch, and every request
    in flight on a dying worker returned empty, so rows silently recorded "no match".

    A segfault would take this test process down with it, which is the point: the
    failure is loud here and silent in production.
    """

    def test_threads_get_their_own_prepared_geometry(self):
        import threading

        square = _square(0, 0, 10, 10)
        region = spatial.ResolvedRegion(
            cover_by_res={}, resolutions=(), bbox_geojson=square, h3_terms=[],
            geom_keys=("un:x_0",),
        )

        class _Reader:
            def get(self, key):
                return square

        self.assertTrue(region.load_geometry(_Reader()))

        seen: list = []
        errors: list = []
        lock = threading.Lock()

        def _worker(i):
            try:
                p = region.prepared_local()
                # Hammer the predicates: this is what corrupted the shared index.
                inside = all(p.intersects(spatial._Point(5, 5)) for _ in range(200))
                outside = any(p.intersects(spatial._Point(50, 50)) for _ in range(200))
                with lock:
                    # Keep a REFERENCE to the prepared object, not just its id:
                    # once a thread ends its thread-local is released, and CPython
                    # happily reuses the id for the next thread's object — which
                    # makes an id-only check report sharing that never happened.
                    seen.append((p, inside, outside))
            except Exception as exc:  # pragma: no cover
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [], f"predicate calls raised: {errors}")
        self.assertEqual(len(seen), 16)
        # Every thread must have got a DISTINCT prepared geometry …
        self.assertEqual(len({id(p) for p, _, _ in seen}), 16,
                         "threads shared a PreparedGeometry — the crash is back")
        # … and every one must still give the right answers.
        self.assertTrue(all(inside for _, inside, _ in seen))
        self.assertFalse(any(outside for _, _, outside in seen))

    def test_same_thread_reuses_its_prepared_geometry(self):
        square = _square(0, 0, 4, 4)
        region = spatial.ResolvedRegion(
            cover_by_res={}, resolutions=(), bbox_geojson=square, h3_terms=[],
            geom_keys=("un:x_0",),
        )

        class _Reader:
            def get(self, key):
                return square

        region.load_geometry(_Reader())
        self.assertIs(region.prepared_local(), region.prepared_local(),
                      "a thread should prepare once, not per call")


class TestResolveRegion(unittest.TestCase):
    def test_builds_from_source_h3_cover_and_caches(self):
        # Real postbarrier _source carries h3_cover/bounds/geometry_index — NOT
        # the full geom. resolve_region builds the region cover from h3_cover.
        # Only area geometries (has_geom=True) define a usable container.
        cover = _cover_for(_square(0, 0, 3, 3))
        bounds = [0, 0, 3, 3]
        hits = [{"_source": {
            "place_id": "un:XX",
            "geometries": [{"h3_cover": cover, "bounds": bounds,
                            "geometry_index": 0, "has_geom": True}],
        }}]
        client = _StubClient(hits)
        region = asyncio.run(spatial.resolve_region(["un:XX"], client, None))
        self.assertIsNotNone(region)
        self.assertTrue(region.has_cover)
        self.assertEqual(region.geom_keys, ("un:XX_0",))
        self.assertEqual(client.calls, 1)
        # A point inside the region passes the fuzzy test.
        h = _hit(rp=[1.5, 1.5])
        self.assertTrue(spatial.hit_matches(h["_source"], region, "fuzzy", "intersects"))
        # Second call for the same id is a cache hit — no further ES fetch.
        region2 = asyncio.run(spatial.resolve_region(["un:XX"], client, None))
        self.assertIs(region, region2)
        self.assertEqual(client.calls, 1)

    def test_point_only_container_without_a_co_referent_returns_none(self):
        # place#144: a point-only container (has_geom=False) has an h3_cover of a
        # single centroid cell — useless as a region. No geometry is invented, so
        # resolve_region returns None and the ENDPOINT must fail closed rather
        # than run the query unconstrained.
        hits = [{"_source": {
            "place_id": "wd:Q60576135",
            "geometries": [{"h3_cover": [h3.latlng_to_cell(51.0, -1.3, 7)],
                            "h3_centroid": h3.latlng_to_cell(51.0, -1.3, 7),
                            "repr_point": {"lon": -1.3, "lat": 51.0},
                            "bounds": [-1.3, 51.0, -1.3, 51.0],
                            "geometry_index": 0, "has_geom": False}],
        }}]
        region = asyncio.run(spatial.resolve_region(
            ["wd:Q60576135"], _StubClient(hits), None, link_fallback=False))
        self.assertIsNone(region)

    def test_point_only_container_borrows_a_co_referent_polygon(self):
        # The real shape of the gap: gn:3017382 (France) is point-only, its
        # sameAs twin wd:Q142 carries the boundary. Following the identity edge
        # beats buffering the point.
        cover = _cover_for(_square(0, 0, 3, 3))
        by_id = {
            "gn:3017382": {"_source": {"place_id": "gn:3017382", "geometries": [
                {"repr_point": {"lon": 2.0, "lat": 47.0},
                 "geometry_index": 0, "has_geom": False}]}},
            "wd:Q142": {"_source": {"place_id": "wd:Q142", "geometries": [
                {"h3_cover": cover, "bounds": [0, 0, 3, 3],
                 "geometry_index": 0, "has_geom": True}]}},
        }

        class _ByIdClient:
            def __init__(self):
                self.calls = 0

            async def post(self, url, json=None, auth=None, headers=None):
                self.calls += 1
                ids = json["query"]["terms"]["place_id"]
                return _StubResp({"hits": {"hits": [by_id[i] for i in ids if i in by_id]}})

        class _Edge:
            def __init__(self, a, b, rel):
                self.a, self.b, self.relation_type = a, b, rel

        edges = [_Edge("gn:3017382", "wd:Q142", "sameAs"),
                 _Edge("gn:3017382", "whg:1:2", "closeMatch")]  # weaker — must be ignored
        real_expand = spatial._linked_container_ids

        async def _fake_linked(ids):
            return [e.b for e in edges
                    if e.a in ids and e.relation_type in spatial._GEOM_LENDING_RELATIONS]

        spatial._linked_container_ids = _fake_linked
        try:
            region = asyncio.run(
                spatial.resolve_region(["gn:3017382"], _ByIdClient(), None))
        finally:
            spatial._linked_container_ids = real_expand

        self.assertIsNotNone(region)
        self.assertEqual(region.source, "linked-polygon")
        self.assertEqual(region.linked_ids, ("wd:Q142",))
        self.assertEqual(region.point_ids, ("gn:3017382",))
        # The borrowed boundary now scopes candidates for real.
        self.assertTrue(spatial.hit_matches(
            _hit(rp=[1.5, 1.5])["_source"], region, "fuzzy", "within"))
        self.assertFalse(spatial.hit_matches(
            _hit(rp=[40, 40])["_source"], region, "fuzzy", "within"))

    def test_no_geometry_at_all_returns_none(self):
        # Nothing to seed a buffer from → still None, and the endpoint must then
        # refuse to answer with an unscoped result set.
        hits = [{"_source": {"place_id": "x:1", "geometries": [{}]}}]
        client = _StubClient(hits)
        self.assertIsNone(asyncio.run(spatial.resolve_region(["x:1"], client, None)))

    def test_polygon_plus_point_only_uses_only_polygon(self):
        # One polygon container + one point-only container → region built from
        # the polygon alone (same as passing the polygon id by itself).
        cover = _cover_for(_square(0, 0, 3, 3))
        hits = [
            {"_source": {"place_id": "ukhc:CMB", "geometries": [
                {"h3_cover": cover, "bounds": [0, 0, 3, 3],
                 "geometry_index": 0, "has_geom": True}]}},
            {"_source": {"place_id": "wd:Q60576135", "geometries": [
                {"h3_cover": [h3.latlng_to_cell(51.0, -1.3, 7)],
                 "bounds": [-1.3, 51.0, -1.3, 51.0],
                 "geometry_index": 0, "has_geom": False}]}},
        ]
        client = _StubClient(hits)
        region = asyncio.run(
            spatial.resolve_region(["ukhc:CMB", "wd:Q60576135"], client, None))
        self.assertIsNotNone(region)
        self.assertEqual(region.geom_keys, ("ukhc:CMB_0",))
        self.assertEqual(region.area_ids, ("ukhc:CMB",))
        # ...but the ignored point-only container is reported, so the endpoint
        # can tell the client its scope was only partly honoured.
        self.assertEqual(region.point_ids, ("wd:Q60576135",))

    def test_no_coverage_returns_none(self):
        # Resolved place with no geometries → no usable container → unconstrained.
        hits = [{"_source": {"place_id": "x:1", "geometries": []}}]
        client = _StubClient(hits)
        self.assertIsNone(asyncio.run(spatial.resolve_region(["x:1"], client, None)))

    def test_unknown_ids_return_none(self):
        # Nonexistent id resolves to nothing → unconstrained (no error).
        client = _StubClient([])
        self.assertIsNone(asyncio.run(spatial.resolve_region(["nope:1"], client, None)))

    def test_place_prefix_is_stripped(self):
        # A client passing the canonical candidate id form (place:ukhc:CMB) must
        # resolve to the bare namespaced id rather than hitting the no-resolve path.
        cover = _cover_for(_square(0, 0, 3, 3))
        captured = {}

        class _CapturingClient(_StubClient):
            async def post(self, url, json=None, auth=None, headers=None):
                captured["ids"] = json["query"]["terms"]["place_id"]
                return await super().post(url, json=json, auth=auth, headers=headers)

        hits = [{"_source": {"place_id": "ukhc:CMB", "geometries": [
            {"h3_cover": cover, "bounds": [0, 0, 3, 3],
             "geometry_index": 0, "has_geom": True}]}}]
        client = _CapturingClient(hits)
        region = asyncio.run(spatial.resolve_region(["place:ukhc:CMB"], client, None))
        self.assertIsNotNone(region)
        self.assertEqual(captured["ids"], ["ukhc:CMB"])




@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestIsArealAndContainerShape(unittest.TestCase):
    def test_is_areal_predicate(self):
        # geom_class is authoritative when present
        self.assertTrue(spatial.is_areal({"geom_class": "area", "has_geom": True}))
        self.assertFalse(spatial.is_areal({"geom_class": "line", "has_geom": True}))
        self.assertFalse(spatial.is_areal({"geom_class": "point"}))
        # transitional fallback for legacy docs w/o geom_class: has_geom => areal
        self.assertTrue(spatial.is_areal({"has_geom": True}))
        self.assertFalse(spatial.is_areal({"has_geom": False}))
        self.assertFalse(spatial.is_areal({}))

    def test_line_container_is_not_a_region(self):
        # A restored LineString (has_geom=true, geom_class=line) carries an
        # h3_cover but must NOT define a containment region (place#145).
        cover = _cover_for(_square(0, 0, 3, 3))
        hits = [{"_source": {"place_id": "osm:w1", "geometries": [
            {"h3_cover": cover, "bounds": [0, 0, 3, 3], "geometry_index": 0,
             "has_geom": True, "geom_class": "line",
             "repr_point": {"lon": 1.5, "lat": 1.5}}]}}]
        region = asyncio.run(spatial.resolve_region(
            ["osm:w1"], _StubClient(hits), None, link_fallback=False))
        # no areal container -> no region (the line is recorded as point-only)
        self.assertIsNone(region)

    def test_polygon_container_with_geom_class_area_builds_region(self):
        cover = _cover_for(_square(0, 0, 3, 3))
        hits = [{"_source": {"place_id": "osm:w2", "geometries": [
            {"h3_cover": cover, "bounds": [0, 0, 3, 3], "geometry_index": 0,
             "has_geom": True, "geom_class": "area"}]}}]
        region = asyncio.run(spatial.resolve_region(["osm:w2"], _StubClient(hits), None))
        self.assertIsNotNone(region)
        self.assertEqual(region.area_ids, ("osm:w2",))

    def test_legacy_polygon_without_geom_class_still_builds_region(self):
        # transitional: a pre-backfill relation (has_geom, no geom_class) is
        # treated as areal so containment keeps working before the corpus
        # backfill lands.
        cover = _cover_for(_square(0, 0, 3, 3))
        hits = [{"_source": {"place_id": "osm:r9", "geometries": [
            {"h3_cover": cover, "bounds": [0, 0, 3, 3], "geometry_index": 0,
             "has_geom": True}]}}]
        region = asyncio.run(spatial.resolve_region(["osm:r9"], _StubClient(hits), None))
        self.assertIsNotNone(region)
        self.assertEqual(region.area_ids, ("osm:r9",))


class TestRegionFromCircle(unittest.TestCase):
    """A radial filter resolves to an H3 disc — at the FINEST resolution that
    fits the cell budget, not the coarsest.

    The resolution search walks ``sorted(_H3_EDGE_KM)``, which is ascending by
    resolution *number* = descending by cell size = coarse → fine, keeping the
    last one that fits. Reversing that order broke it both ways: it bailed on the
    first (finest) resolution for anything over ~11 km, so `region_from_circle`
    returned None and every such query failed closed with zero hits; and below
    that it ran to the coarsest resolution, answering a 1 km request with a
    res-4 two-ring disc ~68 km across.
    """

    def setUp(self):
        if not spatial._H3_AVAILABLE:
            self.skipTest("h3 not installed")

    def _disc(self, radius_km):
        return spatial.region_from_circle(51.09, -1.80, radius_km)

    def test_large_radius_still_resolves(self):
        for km in (25, 100, 400):
            with self.subTest(km=km):
                region = self._disc(km)
                self.assertIsNotNone(region, f"{km} km must resolve, not fail closed")
                self.assertEqual(region.source, "h3-disc")
                self.assertTrue(region.h3_terms)

    def test_resolution_is_the_finest_that_fits_the_budget(self):
        # Finer radius ⇒ finer (higher-numbered) resolution, never coarser.
        resolutions = [self._disc(km).resolutions[0] for km in (400, 100, 25, 5, 1)]
        self.assertEqual(resolutions, sorted(resolutions),
                         f"resolution must not coarsen as the radius shrinks: {resolutions}")
        self.assertEqual(self._disc(1).resolutions[0], max(spatial._H3_EDGE_KM))

    def test_disc_stays_within_the_cell_budget(self):
        for km in (1, 5, 11, 25, 100, 400):
            with self.subTest(km=km):
                region = self._disc(km)
                cells = sum(len(c) for c in region.cover_by_res.values())
                self.assertLessEqual(cells, spatial._DISC_MAX_CELLS)
                self.assertGreater(cells, 0)

    def test_bbox_brackets_the_centre(self):
        region = self._disc(25)
        ring = region.bbox_geojson["coordinates"][0]
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        self.assertLess(min(xs), -1.80)
        self.assertGreater(max(xs), -1.80)
        self.assertLess(min(ys), 51.09)
        self.assertGreater(max(ys), 51.09)

    def test_degenerate_input_returns_none(self):
        self.assertIsNone(spatial.region_from_circle(51.09, -1.80, 0))
        self.assertIsNone(spatial.region_from_circle(51.09, -1.80, -5))
        self.assertIsNone(spatial.region_from_circle(None, -1.80, 25))


class TestCoverOverlapsRegion(unittest.TestCase):
    """The fuzzy containment test walks parents only — never children.

    Expanding a candidate's cover to the region's resolution multiplies by 7 per
    step and materialises every child as a Python string. Against a county-sized
    container that pinned both gateway workers at 100% CPU until the watchdog
    killed them (prod, 2026-08-19). Overlap is an ancestor test, so the finer
    side can always be walked UP instead — same answer, no expansion.
    """

    def setUp(self):
        if not spatial._H3_AVAILABLE:
            self.skipTest("h3 not installed")
        import h3
        self.h3 = h3
        # A mixed-resolution region, as real containers are (ukhc:WTS is 5/6/7).
        self.inside = h3.latlng_to_cell(51.09, -1.80, 7)
        self.outside = h3.latlng_to_cell(48.85, 2.35, 7)
        self.region = spatial.ResolvedRegion(
            cover_by_res={
                5: {h3.cell_to_parent(self.inside, 5)},
                6: {h3.cell_to_parent(self.inside, 6)},
                7: {self.inside},
            },
            resolutions=(5, 6, 7), bbox_geojson={}, h3_terms=[],
        )

    def _overlaps(self, cover):
        self.region._ancestor_cache.clear()
        return spatial._cover_overlaps_region(cover, self.region)

    def test_same_resolution(self):
        self.assertTrue(self._overlaps([self.inside]))
        self.assertFalse(self._overlaps([self.outside]))

    def test_candidate_finer_than_the_region(self):
        fine_in = list(self.h3.cell_to_children(self.inside, 9))[:3]
        fine_out = list(self.h3.cell_to_children(self.outside, 9))[:3]
        self.assertTrue(self._overlaps(fine_in))
        self.assertFalse(self._overlaps(fine_out))

    def test_candidate_coarser_than_the_region(self):
        # The direction that used to expand to children.
        self.assertTrue(self._overlaps([self.h3.cell_to_parent(self.inside, 4)]))
        self.assertFalse(self._overlaps([self.h3.cell_to_parent(self.outside, 4)]))

    def test_empty_and_malformed_covers_are_safe(self):
        self.assertFalse(self._overlaps([]))
        self.assertFalse(self._overlaps(["not-a-cell", ""]))

    def test_no_child_expansion_happens(self):
        # The guarantee, pinned directly: a coarse candidate against a fine
        # region must not call cell_to_children even once.
        calls = []
        real = self.h3.cell_to_children

        def spy(*a, **kw):
            calls.append(a)
            return real(*a, **kw)

        self.h3.cell_to_children = spy
        try:
            self._overlaps([self.h3.cell_to_parent(self.inside, 3)])
        finally:
            self.h3.cell_to_children = real
        self.assertEqual(calls, [], "overlap test must never expand to children")

    def test_ancestor_lift_is_memoised_on_the_region(self):
        self.region._ancestor_cache.clear()
        coarse = self.h3.cell_to_parent(self.inside, 4)
        spatial._cover_overlaps_region([coarse], self.region)
        self.assertIn(4, self.region._ancestor_cache)
        self.assertEqual(self.region._ancestor_cache[4],
                         {self.h3.cell_to_parent(self.inside, 4)})


@unittest.skipUnless(_DEPS, "h3/shapely not installed")
class TestEsH3TermsCap(unittest.TestCase):
    """place#266 — the ES recall terms must never silently shed the region.

    ``_es_h3_terms`` is a PREFILTER: ``hit_matches`` re-tests survivors against
    the true ``cover_by_res``, so a wide term set costs work and changes no
    answer, while a narrow one drops places silently. The old implementation
    truncated (``list(flat)[:CAP]`` over a set) *and* dropped every ancestor,
    and did so from an accumulator test inside the loop — so the ancestors went
    while the returned count still read under the cap.

    Two invariants, both offline — no live index, no oracle, no threshold:

    * **coverage** — every region cell is represented, by itself or an ancestor;
    * **ancestor-closure** — if a term is present, so is every one of its
      ancestors. This is the one that fires at the silent onset.

    ⚠ Term COUNT is deliberately NOT asserted monotonic in region size:
    coarsening legitimately shrinks it (measured: 3,620 terms at 3 containers,
    2,180 at 4). Monotonicity detects the old defect but would reject this fix.
    """

    def setUp(self):
        import h3
        self.h3 = h3

    def _cover(self, k, res=7):
        """A cover big enough to force coarsening: a grid disk at ``res``."""
        origin = self.h3.latlng_to_cell(47.0, 8.0, res)
        return set(self.h3.grid_disk(origin, k))

    def _uncovered(self, cells, terms):
        T = set(terms)
        missing = []
        for c in cells:
            r = self.h3.get_resolution(c)
            if c in T:
                continue
            if any(self.h3.cell_to_parent(c, pr) in T
                   for pr in range(r - 1, -1, -1)):
                continue
            missing.append(c)
        return missing

    def _unclosed(self, terms):
        T = set(terms)
        bad = []
        for t in T:
            r = self.h3.get_resolution(t)
            if any(self.h3.cell_to_parent(t, pr) not in T
                   for pr in range(r - 1, -1, -1)):
                bad.append(t)
        return bad

    def test_small_region_is_untouched(self):
        cells = self._cover(5)
        terms = spatial._es_h3_terms(spatial._group_by_res(cells))
        self.assertLess(len(terms), spatial._ES_H3_TERMS_CAP)
        self.assertEqual(self._uncovered(cells, terms), [])
        self.assertTrue(cells.issubset(set(terms)),
                        "an uncapped region keeps its own cells verbatim")

    def test_region_far_over_the_cap_still_covers_every_cell(self):
        cells = self._cover(60)          # ~11k cells, well past the 4,000 cap
        terms = spatial._es_h3_terms(spatial._group_by_res(cells))
        self.assertLessEqual(len(terms), spatial._ES_H3_TERMS_CAP)
        self.assertEqual(self._uncovered(cells, terms), [],
                         "coarsening must never drop part of the region")

    def test_result_is_always_ancestor_closed(self):
        # Fires at the SILENT onset: the old code returned a flat, ancestor-less
        # set whose length was still under the cap, so a length check saw nothing.
        for k in (5, 20, 40, 60, 90):
            with self.subTest(k=k):
                terms = spatial._es_h3_terms(
                    spatial._group_by_res(self._cover(k)))
                self.assertEqual(self._unclosed(terms), [])

    def test_growing_the_region_never_uncovers_what_was_covered(self):
        # The defect's real signature: adding area removed area from the filter.
        import h3
        origin = h3.latlng_to_cell(47.0, 8.0, 7)
        acc = set()
        for k in (10, 25, 40, 55, 70, 85):
            acc |= set(h3.grid_disk(origin, k))
            terms = spatial._es_h3_terms(spatial._group_by_res(acc))
            self.assertEqual(self._uncovered(acc, terms), [],
                             f"region of {len(acc)} cells lost coverage at k={k}")

    def test_mixed_resolution_cover_is_handled(self):
        cells = self._cover(30, res=7) | self._cover(6, res=4)
        by_res = spatial._group_by_res(cells)
        self.assertGreater(len(by_res), 1, "fixture must span resolutions")
        terms = spatial._es_h3_terms(by_res)
        self.assertEqual(self._uncovered(cells, terms), [])
        self.assertEqual(self._unclosed(terms), [])

    def test_empty_and_degenerate_inputs(self):
        self.assertEqual(spatial._es_h3_terms({}), [])
        self.assertEqual(spatial._es_h3_terms({7: set()}), [])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestContainerKeysFollowGeomRef(unittest.TestCase):
    """place#319: a container's exact polygon is read by its ``geom_ref``.

    og places carry wd polygons under wd's key; the positional
    ``"<pid>_<idx>"`` does not exist in the store, so exact containment
    silently degraded to the fuzzy cover for them.
    """

    def test_geom_ref_wins_positional_falls_back(self):
        cover = _cover_for(_square(0, 0, 1, 1))
        hits = [{"_source": {"place_id": "og:1", "geometries": [
            {"geometry_index": 0, "geom_class": "area", "h3_cover": cover,
             "bounds": [0, 0, 1, 1], "geom_ref": "wd:Q1_0"},
            {"geometry_index": 1, "geom_class": "area", "h3_cover": cover,
             "bounds": [0, 0, 1, 1]},
        ]}}]
        found = spatial._collect_containers(hits)
        self.assertEqual(found.geom_keys, ["wd:Q1_0", "og:1_1"])
        self.assertIn("geometries.geom_ref", spatial._CONTAINER_SOURCE)

    def test_candidate_geometry_reads_by_geom_ref(self):
        class Reader:
            def __init__(self):
                self.asked = []

            def get(self, key):
                self.asked.append(key)
                return _square(0, 0, 1, 1) if key == "wd:Q1_0" else None
        reader = Reader()
        src = {"place_id": "og:1", "geometries": [{"geometry_index": 0, "geom_ref": "wd:Q1_0"}]}
        g = spatial._candidate_geometry(src, reader)
        self.assertEqual(reader.asked, ["wd:Q1_0"])
        self.assertIsNotNone(g)
        self.assertAlmostEqual(g.area, 1.0)


class TestRegionCacheFollowsStoreEpoch(unittest.TestCase):
    """place#341: the geom store changes under a running gateway (an overlay
    written by a dataset job, a compaction replacing index.sqlite). A region
    cached under the previous generation must not keep serving its exact
    geometry from the cache."""

    def setUp(self):
        self._saved = (spatial._reader, spatial._reader_init, spatial._reader_next_retry)
        self._cache = dict(spatial._region_cache)
        spatial._region_cache.clear()

    def tearDown(self):
        spatial._reader, spatial._reader_init, spatial._reader_next_retry = self._saved
        spatial._region_cache.clear()
        spatial._region_cache.update(self._cache)

    def _region(self):
        return spatial.region_from_geojson(_square(0, 0, 1, 1))

    def test_entry_discarded_when_the_epoch_moves(self):
        class _Reader:
            overlay_epoch = 0
        spatial._reader = _Reader()
        region = spatial.ResolvedRegion(cover_by_res={}, resolutions=(), bbox_geojson={}, h3_terms=[])
        spatial._cache_put("k", region)
        self.assertIs(spatial._cache_get("k"), region)
        self.assertEqual(region.store_epoch, 0)
        _Reader.overlay_epoch = 1
        self.assertIsNone(spatial._cache_get("k"), "stale generation served from cache")
        self.assertNotIn("k", spatial._region_cache)
        spatial._cache_put("k", region)
        self.assertIs(spatial._cache_get("k"), region)
        self.assertEqual(region.store_epoch, 1)

    def test_no_reader_means_a_stable_epoch(self):
        spatial._reader = None
        region = spatial.ResolvedRegion(cover_by_res={}, resolutions=(), bbox_geojson={}, h3_terms=[])
        spatial._cache_put("k", region)
        self.assertIs(spatial._cache_get("k"), region)
        self.assertEqual(region.store_epoch, -1)

    def test_region_from_geojson_is_rebuilt_after_an_epoch_change(self):
        class _Reader:
            overlay_epoch = 5
        spatial._reader = _Reader()
        first = self._region()
        self.assertIs(self._region(), first)
        _Reader.overlay_epoch = 6
        self.assertIsNot(self._region(), first)


class TestGeomReaderRetry(unittest.TestCase):
    """A failed open is retried after a backoff instead of pinning None for
    the life of the process; a success is cached; a pinned None without a
    scheduled retry (what the geometry tests set) is never retried."""

    def setUp(self):
        self._saved = (spatial._reader, spatial._reader_init, spatial._reader_next_retry)
        spatial._reader, spatial._reader_init, spatial._reader_next_retry = None, False, 0.0

    def tearDown(self):
        spatial._reader, spatial._reader_init, spatial._reader_next_retry = self._saved

    def test_retry_after_backoff_then_cached(self):
        calls: list[dict] = []
        sentinel = object()

        def fake_reader(store_dir, **kw):
            calls.append(kw)
            if len(calls) == 1:
                raise FileNotFoundError("index missing")
            return sentinel
        with mock.patch("processing.geom_store.GeomStoreReader", fake_reader):
            self.assertIsNone(spatial.get_geom_reader(now=100.0))
            self.assertEqual(len(calls), 1)
            self.assertEqual(spatial._reader_next_retry, 100.0 + spatial.READER_RETRY_S)
            self.assertIsNone(spatial.get_geom_reader(now=110.0), "inside the backoff")
            self.assertEqual(len(calls), 1, "no attempt inside the backoff")
            self.assertIs(spatial.get_geom_reader(now=131.0), sentinel)
            self.assertEqual(len(calls), 2)
            self.assertTrue(calls[1].get("heartbeat"), "the gateway's reader announces itself")
            self.assertIs(spatial.get_geom_reader(now=10_000.0), sentinel)
            self.assertEqual(len(calls), 2, "a success is cached")

    def test_pinned_none_is_not_retried(self):
        spatial._reader, spatial._reader_init, spatial._reader_next_retry = None, True, 0.0
        with mock.patch("processing.geom_store.GeomStoreReader",
                        side_effect=AssertionError("must not be called")):
            self.assertIsNone(spatial.get_geom_reader(now=1e9))


def _pt_geom(lon, lat, geom_class="point", **extra):
    """A point geometry entry as ingest writes it: res-7 single-cell cover."""
    g = {"repr_point": {"lon": lon, "lat": lat},
         "h3_cover": [h3.latlng_to_cell(lat, lon, 7)], **extra}
    if geom_class is not None:
        g["geom_class"] = geom_class
    return g


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestFuzzyWithinSmallDisc(unittest.TestCase):
    """A nameless 5 km circle at London (51.5, -0.12), relation ``within``.

    The disc is res 8; a point's cover is its res-7 cell. The extent test could
    never lift a res-7 cell to res 8, so every point place was rejected and the
    query returned 0 places (radius 50 → a res-6 disc, which worked).
    """
    LAT, LNG = 51.5, -0.12

    def setUp(self):
        self.region = spatial.region_from_circle(self.LAT, self.LNG, 5)
        self.assertGreater(max(self.region.resolutions), 7,
                           "fixture premise: the 5 km disc is finer than a point's cover")

    def _within(self, src):
        return spatial.hit_matches(src, self.region, "fuzzy", "within")

    def test_point_place_inside_the_disc_is_within(self):
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT + 0.018},   # ~2 km N
               "geometries": [_pt_geom(self.LNG, self.LAT + 0.018)]}
        self.assertTrue(self._within(src))

    def test_point_place_outside_the_disc_is_not_within(self):
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT + 0.09},    # ~10 km N
               "geometries": [_pt_geom(self.LNG, self.LAT + 0.09)]}
        self.assertFalse(self._within(src))

    def test_legacy_point_without_geom_class_is_within(self):
        src = {"repr_point": {"lon": self.LNG + 0.02, "lat": self.LAT},
               "geometries": [_pt_geom(self.LNG + 0.02, self.LAT, geom_class=None)]}
        self.assertTrue(self._within(src))

    def test_point_without_its_own_repr_point_uses_the_places(self):
        g = _pt_geom(self.LNG, self.LAT)
        del g["repr_point"]
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT}, "geometries": [g]}
        self.assertTrue(self._within(src))

    def test_every_point_geometry_must_be_inside(self):
        near = _pt_geom(self.LNG, self.LAT + 0.01)
        far = _pt_geom(self.LNG, self.LAT + 0.5)                            # ~55 km N
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT + 0.01},
               "geometries": [near, far]}
        self.assertFalse(self._within(src))
        src["geometries"] = [near, _pt_geom(self.LNG + 0.02, self.LAT - 0.01)]
        self.assertTrue(self._within(src))

    def test_multipoint_members_are_judged_by_location(self):
        cells_in = sorted({h3.latlng_to_cell(self.LAT + d, self.LNG, 7) for d in (0.0, 0.02)})
        g = {"geom_class": "point", "repr_point": {"lon": self.LNG, "lat": self.LAT},
             "h3_cover": cells_in}
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT}, "geometries": [g]}
        self.assertTrue(self._within(src))
        g["h3_cover"] = cells_in + [h3.latlng_to_cell(self.LAT + 0.5, self.LNG, 7)]
        self.assertFalse(self._within(src))

    def test_large_overlapping_polygon_is_still_excluded(self):
        # A country-sized polygon whose repr_point happens to sit in the disc.
        big = _square(-6.0, 50.0, 2.0, 55.5)
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT},
               "geometries": [{"geom_class": "area", "has_geom": True,
                               "repr_point": {"lon": self.LNG, "lat": self.LAT},
                               "h3_cover": _cover_for(big, res=5)}]}
        self.assertFalse(self._within(src))
        self.assertTrue(spatial.hit_matches(src, self.region, "fuzzy", "intersects"))

    def test_legacy_polygon_cover_without_geom_class_is_still_excluded(self):
        big = _square(-6.0, 50.0, 2.0, 55.5)
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT},
               "geometries": [{"h3_cover": _cover_for(big, res=5)}]}
        self.assertFalse(self._within(src))

    def test_point_plus_overlapping_polygon_is_excluded(self):
        big = _square(-6.0, 50.0, 2.0, 55.5)
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT},
               "geometries": [_pt_geom(self.LNG, self.LAT),
                              {"geom_class": "area", "has_geom": True,
                               "h3_cover": _cover_for(big, res=5)}]}
        self.assertFalse(self._within(src))

    def test_small_polygon_inside_is_within(self):
        small = _square(self.LNG - 0.01, self.LAT - 0.01, self.LNG + 0.01, self.LAT + 0.01)
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT},
               "geometries": [{"geom_class": "area", "has_geom": True,
                               "h3_cover": _cover_for(small, res=9)}]}
        self.assertTrue(self._within(src))

    def test_line_keeps_the_extent_test(self):
        # A line running far out of the disc: not within, though it starts inside.
        cells = [h3.latlng_to_cell(self.LAT + d, self.LNG, 9) for d in (0.0, 0.2, 0.4)]
        src = {"repr_point": {"lon": self.LNG, "lat": self.LAT},
               "geometries": [{"geom_class": "line", "has_geom": True, "h3_cover": cells}]}
        self.assertFalse(self._within(src))


@unittest.skipUnless(_DEPS, "h3 + shapely required")
class TestCircleDiscReach(unittest.TestCase):
    """The disc covers the whole circle and not much more. It used to count
    rings in EDGE lengths, so a 5 km circle at London reached ~11.5 km
    (1.4-2.6x the radius across sites) and `intersects` returned the Wimbledon
    Windmill Museum, 10.4 km away."""

    SITES = ((51.5, -0.12), (0.1, 0.1), (65.0, 25.0), (-33.9, 151.2), (78.0, 15.0))

    def _offset(self, lat, lng, km, bearing_deg):
        b = math.radians(bearing_deg)
        dlat = km * math.cos(b) / 110.574
        dlng = km * math.sin(b) / (111.320 * math.cos(math.radians(lat)))
        return lat + dlat, lng + dlng

    def _in(self, region, lat, lng):
        return spatial._point_in_region_h3([lng, lat], region)

    def test_wimbledon_windmill_is_not_near_central_london(self):
        # gn:10103852, 10.4 km from (51.5, -0.12): returned by a live 5 km
        # `intersects` query before the fix.
        region = spatial.region_from_circle(51.5, -0.12, 5)
        src = {"repr_point": {"lon": -0.23173, "lat": 51.43801},
               "geometries": [_pt_geom(-0.23173, 51.43801)]}
        self.assertFalse(spatial.hit_matches(src, region, "fuzzy", "intersects"))

    def test_whole_radius_is_covered(self):
        for lat, lng in self.SITES:
            for km in (1, 5, 11, 50, 200):
                region = spatial.region_from_circle(lat, lng, km)
                for bearing in range(0, 360, 15):
                    with self.subTest(site=(lat, lng), km=km, bearing=bearing):
                        self.assertTrue(self._in(region, *self._offset(lat, lng, 0.99 * km, bearing)))

    def test_reach_is_bounded(self):
        for lat, lng in self.SITES:
            for km in (5, 11, 50, 200):
                region = spatial.region_from_circle(lat, lng, km)
                for bearing in range(0, 360, 15):
                    with self.subTest(site=(lat, lng), km=km, bearing=bearing):
                        self.assertFalse(self._in(region, *self._offset(lat, lng, 1.5 * km, bearing)))
