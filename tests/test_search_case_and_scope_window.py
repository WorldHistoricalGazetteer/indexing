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
    def __init__(self, *a, **k): self.toponym_bodies = []
    async def __aenter__(self): return self
    async def __aexit__(self, *e): return False
    async def post(self, url, json=None, auth=None, headers=None):
        if "/toponyms" in url:
            self.toponym_bodies.append(json)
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


if __name__ == "__main__":
    unittest.main()
