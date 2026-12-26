"""``GET /api/coverage`` (gateway/coverage.py, place#179).

Run package-qualified: ``python -m unittest tests.test_gateway_coverage``.

The aggregation is faked at the ``search`` seam by a tiny in-memory evaluator of
the composite request, so paging, the missing-country bucket and the row assembly
are exercised. The date clauses themselves are Elasticsearch queries and are
checked against the live index, not here.
"""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

try:
    from fastapi import HTTPException
    from gateway import coverage
except ModuleNotFoundError as exc:  # pragma: no cover - dev machines without the API deps
    raise unittest.SkipTest(f"gateway serving deps unavailable: {exc}")


DOCS = [  # dataset_id, ccodes, dated
    ("whg:1", ["GB", "IE"], True),
    ("whg:1", [], False),
    ("whg:12", ["FR"], True),
    ("gn", ["FR"], False),
]


def fake_search(body):
    """Answers the composite; a ``must_not`` query is the undated pass."""
    query = body.get("query", {}).get("bool", {})
    if "must_not" in query:
        docs = [d for d in DOCS if not d[2]]
    elif query:
        docs = [d for d in DOCS if d[2]]
    else:
        docs = DOCS
    spec = body["aggs"]["c"]["composite"]
    by_country = len(spec["sources"]) == 2
    counts = {}
    for dataset, ccodes, _ in docs:
        for cc in (ccodes or [None]) if by_country else [None]:
            counts[(dataset, cc)] = counts.get((dataset, cc), 0) + 1
    keys = sorted(counts, key=lambda k: (k[0], k[1] or ""))
    if "after" in spec:
        last = (spec["after"]["ds"], spec["after"].get("cc"))
        keys = keys[keys.index(last) + 1:]
    page = keys[:2]  # small pages, so paging is exercised
    buckets = [{"key": {"ds": d, **({"cc": c} if by_country else {})},
                "doc_count": counts[(d, c)]} for d, c in page]
    agg = {"buckets": buckets}
    if buckets:
        agg["after_key"] = buckets[-1]["key"]
    return {"timed_out": False, "_shards": {"failed": 0}, "aggregations": {"c": agg}}


class BuildTable(unittest.TestCase):
    def test_rows(self):
        rows = {r["dataset_id"]: r for r in coverage.build_table(fake_search, "evidence")}
        self.assertEqual(sorted(rows), ["gn", "whg:1", "whg:12"])
        one = rows["whg:1"]
        # Two records, one in two countries: totals are distinct records.
        self.assertEqual((one["total"], one["undated"], one["namespace"]), (2, 1, "whg"))
        self.assertEqual(sorted(one["countries"]), ["GB", "IE"])
        self.assertEqual(one["countries"]["GB"]["total"], 1)
        self.assertEqual((one["uncoded"]["total"], one["uncoded"]["undated"]), (1, 1))
        self.assertEqual(one["periods"]["1901-2000"], 1)
        self.assertEqual(rows["gn"]["periods"], {})
        self.assertEqual(rows["gn"]["undated"], 1)

    def test_partial_answer_is_refused(self):
        def partial(body):
            return {**fake_search(body), "timed_out": True}
        with self.assertRaises(RuntimeError):
            coverage.build_table(partial, "evidence")

    def test_periods_are_contiguous(self):
        for (_, _, last), (_, first, _) in zip(coverage.PERIODS, coverage.PERIODS[1:]):
            # Year 0 does not exist, so -1 is followed by 1.
            self.assertEqual(first, last + (2 if last == -1 else 1))


class Serve(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(coverage, "COVERAGE_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        # Only this module's `threading`: the read guard needs real threads.
        thread = mock.patch.object(coverage, "threading")
        self.thread = thread.start().Thread
        self.addCleanup(thread.stop)
        coverage._read_guard.reset()

    def write(self, index="places_a", age=0):
        path = coverage._paths("evidence")[0]
        path.write_text(json.dumps({"status": "ready", "index": index, "datasets": [
            {"dataset_id": d} for d in ("gn", "whg:1", "whg:12")]}))
        os.utime(path, (time.time() - age,) * 2)

    def body(self, response):
        return json.loads(response.body)

    def test_first_request_starts_one_build(self):
        first = coverage._serve("evidence", [], "places_a")
        second = coverage._serve("evidence", [], "places_a")
        self.assertEqual((first.status_code, second.status_code), (202, 202))
        self.assertEqual(self.thread.call_count, 1)

    def test_fresh_table_is_served_without_a_build(self):
        self.write()
        response = coverage._serve("evidence", [], "places_a")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.body(response)["stale"])
        self.assertEqual(self.thread.call_count, 0)

    def test_old_or_moved_index_is_served_stale_and_rebuilt(self):
        for kwargs in ({"age": coverage.COVERAGE_TTL_S + 1}, {"index": "places_old"}):
            self.write(**kwargs)
            coverage._paths("evidence")[1].unlink(missing_ok=True)
            response = coverage._serve("evidence", [], "places_a")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(self.body(response)["stale"])
        self.assertEqual(self.thread.call_count, 2)

    def test_dataset_filter_does_not_match_a_longer_id(self):
        self.write()
        ids = lambda d: [r["dataset_id"] for r in self.body(
            coverage._serve("evidence", d, "places_a"))["datasets"]]
        self.assertEqual(ids(["whg:1"]), ["whg:1"])
        self.assertEqual(ids(["whg"]), ["whg:1", "whg:12"])

    def test_failed_build_is_reported_and_not_retried_at_once(self):
        coverage._paths("evidence")[2].touch()
        with self.assertRaises(HTTPException) as raised:
            coverage._serve("evidence", [], "places_a")
        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(self.thread.call_count, 0)


if __name__ == "__main__":
    unittest.main()
