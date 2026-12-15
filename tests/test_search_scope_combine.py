"""place#400: `/api/search` intersects `bounds` with `contained_in`.

`bounds` was silently dropped whenever `contained_in` was also sent. Endpoint
tests over the stubbed ES round trips from test_search_scope_fail_closed.
"""

from __future__ import annotations

import unittest
from unittest import mock

from gateway import spatial
from gateway.search import SearchRequest, search
from tests.test_search_scope_fail_closed import _FakeClient, _real_region

BOX = {"type": "Polygon",
       "coordinates": [[[0, 40], [1, 40], [1, 41], [0, 41], [0, 40]]]}


def _passthrough():
    return mock.AsyncMock(side_effect=lambda hits, *a, **k: hits)


class TestSearchCombinesScopes(unittest.IsolatedAsyncioTestCase):

    async def _run(self, extra_filter, **req):
        client = _FakeClient()
        region = _real_region(area_ids=("un:fra",))
        calls = []

        async def containment(hits, reg, *a, **k):
            calls.append(reg)
            return extra_filter(hits, reg, len(calls))

        with mock.patch.object(spatial, "resolve_region",
                               new=mock.AsyncMock(return_value=region)), \
             mock.patch.object(spatial, "apply_containment_async",
                               new=containment), \
             mock.patch("gateway.search.httpx.AsyncClient",
                        side_effect=lambda *a, **k: client):
            resp = await search(SearchRequest(query="Paris", mode="exact", **req))
        return resp, calls, region

    async def test_bounds_is_applied_in_addition_to_contained_in(self):
        # Primary region keeps the hit; the bounds refine (2nd call) drops it.
        resp, calls, region = await self._run(
            lambda hits, reg, n: hits if n == 1 else [],
            contained_in=["un:fra"], bounds=BOX)
        self.assertEqual(2, len(calls))
        self.assertIs(region, calls[0])
        self.assertIsNot(region, calls[1])
        self.assertEqual([], resp.hits)            # bounds really narrowed it
        self.assertTrue(resp.scope.applied)
        self.assertIn("intersected with: bounds", resp.scope.message)

    async def test_contained_in_alone_is_unchanged(self):
        resp, calls, _ = await self._run(
            lambda hits, reg, n: hits, contained_in=["un:fra"])
        self.assertEqual(1, len(calls))
        self.assertEqual(["tgn:8723013"], [h.place_id for h in resp.hits])
        self.assertIsNone(resp.scope.message)

    async def test_unbuildable_bounds_fails_closed(self):
        with mock.patch.object(spatial, "region_from_geojson",
                               return_value=None):
            resp, calls, _ = await self._run(
                lambda hits, reg, n: hits, contained_in=["un:fra"], bounds=BOX)
        self.assertEqual([], resp.hits)
        self.assertFalse(resp.scope.applied)
        self.assertEqual(0, len(calls))


if __name__ == "__main__":
    unittest.main()
