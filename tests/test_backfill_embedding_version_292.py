"""place#292: backfill_embeddings must not stamp a version that disagrees with the index."""
import unittest
from processing.embedding_version import (
    prevailing_embedding_version, resolve_embedding_version)


class FakeES:
    def __init__(self, buckets):
        self.buckets = buckets

    def search(self, index, size, aggs):
        return {"aggregations": {"v": {"buckets": [{"key": k, "doc_count": c}
                                                    for k, c in self.buckets.items()]}}}


class TestResolveVersion(unittest.TestCase):
    def test_prevailing_is_the_largest_bucket(self):
        self.assertEqual(prevailing_embedding_version(FakeES({7: 5, 8: 73_544_149}), "t"),
                         (8, {7: 5, 8: 73_544_149}))

    def test_mismatch_is_refused(self):                  # the case the stale help text caused
        with self.assertRaises(SystemExit) as cm:
            resolve_embedding_version(7, FakeES({8: 73_544_149}), "toponyms")
        self.assertIn("REFUSED", str(cm.exception))

    def test_match_passes(self):
        self.assertEqual(resolve_embedding_version(8, FakeES({8: 10}), "t"), 8)

    def test_omitted_uses_the_index(self):
        self.assertEqual(resolve_embedding_version(None, FakeES({8: 10}), "t"), 8)

    def test_omitted_with_empty_index_refuses(self):
        with self.assertRaises(SystemExit):
            resolve_embedding_version(None, FakeES({}), "t")

    def test_deliberate_migration_needs_the_flag(self):
        self.assertEqual(resolve_embedding_version(9, FakeES({8: 10}), "t", allow_change=True), 9)

    def test_empty_index_accepts_an_explicit_version(self):
        self.assertEqual(resolve_embedding_version(8, FakeES({}), "t"), 8)


if __name__ == "__main__":
    unittest.main()
