"""place#358 (exact/starts case-insensitive) and place#357 (scoped discovery window).

Pure-function / stubbed tests: no live Elasticsearch.
"""

from __future__ import annotations

import unittest
from unittest import mock

from gateway import spatial
from gateway.es_helpers import build_toponym_query
from gateway.search import (
    DISCOVERY_WINDOW, SCOPED_DISCOVERY_WINDOW, SearchRequest, discovery_window, search,
)


class TestExactAndStartsUseNameRaw(unittest.TestCase):

    def test_exact_is_a_lowercased_term_on_name_raw(self):
        body = build_toponym_query("Lidgate", "exact")
        self.assertEqual({"term": {"name.raw": "lidgate"}}, body["query"])

    def test_exact_lowercase_input_gives_same_query(self):
        self.assertEqual(build_toponym_query("lidgate", "exact")["query"],
                         build_toponym_query("Lidgate", "exact")["query"])

    def test_starts_prefix_is_on_name_raw_and_lowercased(self):
        should = build_toponym_query("Lid", "starts")["query"]["bool"]["should"]
        self.assertIn({"prefix": {"name.raw": {"value": "lid"}}}, should)
        self.assertNotIn("name.keyword", str(should))


class _Resp:
    def __init__(self, p): self._p = p
    def raise_for_status(self): return None
    def json(self): return self._p


class _Client:
    def __init__(self, *a, **k):
        self.toponym_bodies = []
        self.places_bodies = []
        self.toponym_hits = []
    async def __aenter__(self): return self
    async def __aexit__(self, *e): return False
    async def post(self, url, json=None, auth=None, headers=None):
        if "/toponyms" in url:
            self.toponym_bodies.append(json)
            return _Resp({"hits": {"hits": self.toponym_hits, "total": {"value": len(self.toponym_hits)}}})
        if "/places" in url:
            self.places_bodies.append(json)
        return _Resp({"hits": {"hits": [], "total": {"value": 0}}, "aggregations": {}})


def _region():
    return spatial.ResolvedRegion(
        cover_by_res={7: {"871f9a1ffffffff"}}, resolutions=(7,),
        bbox_geojson={"type": "Polygon", "coordinates": [
            [[2.0, 48.0], [3.0, 48.0], [3.0, 49.0], [2.0, 49.0], [2.0, 48.0]]]},
        h3_terms=["871f9a1ffffffff"], source="polygon", area_ids=("un:fin",))


class TestDiscoveryWindow(unittest.TestCase):

    def test_helper(self):
        self.assertEqual(DISCOVERY_WINDOW, discovery_window(False, False))
        self.assertEqual(SCOPED_DISCOVERY_WINDOW, discovery_window(False, True))
        self.assertLess(SCOPED_DISCOVERY_WINDOW, 10000)


class TestSearchDiscoverySize(unittest.IsolatedAsyncioTestCase):

    async def _size(self, **kw):
        client = _Client()
        with mock.patch.object(spatial, "resolve_region",
                               new=mock.AsyncMock(return_value=_region())), \
             mock.patch("gateway.search.httpx.AsyncClient",
                        side_effect=lambda *a, **k: client):
            await search(SearchRequest(query="Loh", mode="in", **kw))
        self.assertEqual(1, len(client.toponym_bodies))
        return client.toponym_bodies[0]["size"]

    async def test_unscoped_in_keeps_narrow_window(self):
        self.assertEqual(DISCOVERY_WINDOW, await self._size())

    async def test_contained_in_widens_window(self):
        self.assertEqual(SCOPED_DISCOVERY_WINDOW, await self._size(contained_in=["un:fin"]))

    async def test_bounds_widens_window(self):
        bounds = {"type": "Polygon", "coordinates": [
            [[24.0, 60.0], [25.0, 60.0], [25.0, 61.0], [24.0, 61.0], [24.0, 60.0]]]}
        self.assertEqual(SCOPED_DISCOVERY_WINDOW, await self._size(bounds=bounds))


class TestScopedPrefilter(unittest.IsolatedAsyncioTestCase):
    """place#357: the area filter must see the WHOLE discovery window, not the top-K pool slice."""

    def _hits(self, n):
        return [{"_score": 100.0 - i * 0.01,
                 "_source": {"name": f"Loh{i}", "attestations": [f"gn:{i}"]}}
                for i in range(n)]

    async def _run(self, **kw):
        client = _Client()
        client.toponym_hits = self._hits(1000)
        with mock.patch.object(spatial, "resolve_region",
                               new=mock.AsyncMock(return_value=_region())), \
             mock.patch("gateway.search.httpx.AsyncClient",
                        side_effect=lambda *a, **k: client):
            await search(SearchRequest(query="Loh", mode="in", size=50, **kw))
        return client

    async def test_scoped_search_prefilters_the_whole_window_without_geometry(self):
        client = await self._run(contained_in=["un:fin"])
        light = [b for b in client.places_bodies if b.get("size", 0) >= 1000]
        self.assertTrue(light, "no pre-filter request covering the discovery window was sent")
        self.assertEqual(1000, light[0]["size"])

    async def test_filtered_search_prefilters_the_whole_window(self):
        """place#412: a type or country filter must not be applied after the pool cut."""
        for kw in ({"types": ["PPLC"]}, {"ccodes": ["FI"]}, {"start_year": 1500}):
            client = await self._run(**kw)
            self.assertTrue([b for b in client.places_bodies if b.get("size", 0) >= 1000], kw)

    async def test_unscoped_search_sends_no_prefilter(self):
        client = await self._run()
        self.assertFalse([b for b in client.places_bodies if b.get("size", 0) >= 1000])


if __name__ == "__main__":
    unittest.main()
