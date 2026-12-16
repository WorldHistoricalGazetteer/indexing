"""place#400: a circle is a query on its own, and answers nearest first.

Drives the real endpoint function; only Elasticsearch is replaced.
"""

import asyncio
import unittest
from unittest.mock import patch

from gateway import reconcile
from gateway.reconcile import ReconcileRequest

CIRCLE = {"lat": 52.0, "lng": 0.0, "radius": 10}


def _place(pid, lat):
    return {"_source": {"place_id": pid, "title": pid, "namespace": "gn",
                        "geometries": [{"repr_point": {"lat": lat, "lon": 0.0}}]}}


class _Resp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


class _FakeES:
    """Returns the places in the order given, and records every request body."""

    places: list = []
    bodies: list = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, content=None, **kw):
        type(self).bodies.append((url, json))
        hits = self.places if "/places" in url else []
        return _Resp({"hits": {"hits": hits, "total": {"value": len(hits)}}})


def _run(**kw):
    _FakeES.bodies = []
    with patch("httpx.AsyncClient", _FakeES), \
            patch.object(reconcile, "_es_auth", return_value=None), \
            patch.object(reconcile.spatial, "apply_containment_async",
                         side_effect=_keep_all):
        response = asyncio.run(
            reconcile._reconcile_search(ReconcileRequest(**kw), reconcile._NullStages()))
    places = [b for url, b in _FakeES.bodies if "/places" in url]
    return response, places


async def _keep_all(hits, *a, **kw):
    return hits


class TestNamelessCircle(unittest.TestCase):
    def setUp(self):
        # Deliberately not in place_id order: the response must keep ES's order.
        _FakeES.places = [_place("gn:3", 52.0), _place("gn:1", 52.01), _place("gn:2", 52.02)]

    def test_bare_circle_is_answered_nearest_first(self):
        response, places = _run(**CIRCLE)
        self.assertEqual([h.place_id for h in response.hits], ["gn:3", "gn:1", "gn:2"])
        self.assertTrue(response.scope.applied)
        sort = places[0]["sort"][0]["_geo_distance"]
        self.assertEqual(sort["geometries.repr_point"], {"lat": 52.0, "lon": 0.0})
        self.assertEqual((sort["order"], sort["mode"]), ("asc", "min"))

    def test_offset_pages_through_that_order(self):
        response, _ = _run(size=1, offset=1, **CIRCLE)
        self.assertEqual([h.place_id for h in response.hits], ["gn:1"])

    def test_named_circle_is_not_sorted_by_distance(self):
        _, places = _run(query="x", mode="exact", **CIRCLE)
        for body in places:
            self.assertNotIn("sort", body)

    def test_nameless_bounds_is_not_sorted(self):
        box = {"type": "Polygon",
               "coordinates": [[[-1, 51], [1, 51], [1, 53], [-1, 53], [-1, 51]]]}
        _, places = _run(bounds=box)
        self.assertNotIn("sort", places[0])

    def test_no_query_and_no_scope_is_still_empty(self):
        response, places = _run()
        self.assertEqual((response.hits, places), ([], []))


if __name__ == "__main__":
    unittest.main()
