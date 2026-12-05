"""A large result set must not lose every name (place#374).

The toponym lookup asked for 30 rows per candidate. Past 333 candidates that
exceeds Elasticsearch's 10,000 result window, ES answers 400, the caller treats
it as non-fatal, and every hit came back with an empty ``names``.
"""

from __future__ import annotations

import asyncio
import unittest

try:
    from gateway import es_helpers as eh
except ModuleNotFoundError as exc:  # pragma: no cover
    raise unittest.SkipTest(f"gateway serving deps unavailable: {exc}")


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._body


class WindowedES:
    """Refuses a search over the result window, as ES does. Every place has one
    toponym of its own, and all share one more."""

    def __init__(self):
        self.bodies = []

    async def post(self, url, json=None, auth=None, headers=None):
        self.bodies.append(json)
        if json["size"] > eh.ES_MAX_RESULT_WINDOW:
            return _Resp(400, {"error": "Result window is too large"})
        ids = json["query"]["terms"]["attestations"]
        hits = [{"_id": f"t-{p}", "_source": {"name": p, "attestations": [p]}} for p in ids]
        hits.append({"_id": "shared", "_source": {"name": "Nowa", "attestations": list(ids)}})
        return _Resp(200, {"took": len(ids), "hits": {"hits": hits}})


def _ask(n, **kw):
    es = WindowedES()
    out = asyncio.run(eh.fetch_toponyms(es, [f"p{i}" for i in range(n)], **kw))
    return es, out["hits"]["hits"], out


class ToponymWindow(unittest.TestCase):
    def test_the_double_refuses_what_es_refuses(self):
        with self.assertRaises(RuntimeError):
            asyncio.run(WindowedES().post("u", json=eh.build_toponym_lookup(["a"], size=10_001))).raise_for_status()

    def test_small_set_is_one_request_sized_as_before(self):
        es, hits, _ = _ask(80)
        self.assertEqual([b["size"] for b in es.bodies], [2400])
        self.assertEqual(len(hits), 81)

    def test_large_set_is_batched_within_the_window_and_loses_nothing(self):
        for n in (334, 400, 2000):
            es, hits, out = _ask(n, with_embeddings=True)
            self.assertGreater(len(es.bodies), 1, n)
            self.assertTrue(all(b["size"] <= eh.ES_MAX_RESULT_WINDOW for b in es.bodies), n)
            self.assertTrue(all("embedding" in b["_source"] for b in es.bodies), n)
            asked = [p for b in es.bodies for p in b["query"]["terms"]["attestations"]]
            self.assertEqual(sorted(asked), sorted(f"p{i}" for i in range(n)), n)
            self.assertEqual(len(hits), n + 1, n)          # the shared toponym once
            self.assertEqual(out["took"], eh.TOPONYM_BATCH, n)

    def test_an_explicit_size_over_the_window_is_batched_too(self):
        es, hits, _ = _ask(50, size=12_000)
        self.assertEqual([b["size"] for b in es.bodies], [eh.ES_MAX_RESULT_WINDOW])
        self.assertEqual(len(hits), 51)


if __name__ == "__main__":
    unittest.main()
