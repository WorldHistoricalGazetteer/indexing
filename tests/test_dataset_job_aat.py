"""place#402: datasets published by the VM job must carry AAT types too."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from processing import local_dataset_job as job


class DatasetAatEnrichment(unittest.TestCase):

    def run_job(self, aat):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        (base / "extract").mkdir()
        (base / "extract" / "places.jsonl").write_text(json.dumps({
            "place_id": "whg:1:a", "ccodes": ["GB"], "geometries": [],
            "types": [{"identifier": "aat:300008347", "label": "town"}]}) + "\n")
        with mock.patch.object(job, "dataset_dir", return_value=base), \
                mock.patch.object(job, "_load_aat", return_value=aat):
            stats = job.enrich_dataset("1", country_index_factory=lambda: None)
        out = json.loads((base / "final" / "places.jsonl").read_text())
        return stats, out["types"][0]

    def test_contributed_aat_identifier_gets_ids_and_paths(self):
        stats, entry = self.run_job(({}, {300008347: {"path": "1.300008347"}}))
        self.assertEqual(entry["aat_ids"], [300008347])
        self.assertEqual(entry["aat_paths"], ["1.300008347"])
        self.assertEqual(stats["types_aat_augmented"], 1)

    def test_missing_hierarchy_is_counted_not_silent(self):
        stats, entry = self.run_job(None)
        self.assertEqual(stats["aat_unavailable"], 1)
        self.assertNotIn("aat_ids", entry)


if __name__ == "__main__":
    unittest.main()
