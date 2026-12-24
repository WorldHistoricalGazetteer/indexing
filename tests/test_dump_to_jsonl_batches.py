"""STEP 3 must survive more than one fetch batch (the cursor was once shadowed)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from phonetics.extraction import rebuild_toponyms_index as rti


def _row(n):
    return (f"Name{n}@en", f"Name{n}", "en", None, "LATIN", None, None, "osm", f"osm:{n}")


class _Cursor:
    def __init__(self, batches):
        self.batches = list(batches)

    def fetchone(self):
        return (2,)

    def fetchmany(self, _size):
        return self.batches.pop(0) if self.batches else []


class DumpToJsonlBatches(unittest.TestCase):
    def test_second_batch_is_read(self):
        conn = mock.Mock()
        conn.execute.return_value = _Cursor([[_row(1)], [_row(2)]])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(rti.mp, "Pool"):
            total, _ = rti.dump_to_jsonl(conn, Path(d) / "b.jsonl", num_workers=1)
            self.assertEqual(total, 2)
            self.assertEqual(len((Path(d) / "b.jsonl").read_text().splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
