"""A second close() must be a no-op: boundary_stage closes on SIGTERM and again in finally."""
import json
import tempfile
import unittest
from pathlib import Path

from processing.geom_store import GeomStoreWriter


class CloseTwice(unittest.TestCase):
    def test_second_close_keeps_index(self):
        with tempfile.TemporaryDirectory() as d:
            w = GeomStoreWriter(d, "x")
            self.assertTrue(w.write("x:1_0", "", {"type": "Point", "coordinates": [1, 2]}))
            w.close()
            w.close()
            index = json.loads((Path(d) / "x.index.json").read_text())
            self.assertEqual([e["key"] for e in index], ["x:1_0"])


if __name__ == "__main__":
    unittest.main()
