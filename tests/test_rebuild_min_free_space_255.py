"""place#255 fix 2: rebuild_toponyms_index asserts free space at stage boundaries.

The stage once grew a DuckDB to 198 GB on a volume shared with production ES and
took all 22 indices read-only. shutil.disk_usage is monkeypatched throughout:
nothing here measures, or writes to, a real large volume.
"""
import os
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from phonetics.extraction import rebuild_toponyms_index as r

_Usage = namedtuple("_Usage", "total used free")
GB = 1024 ** 3


def _usage(free_gb):
    return lambda path: _Usage(1024 * GB, (1024 - free_gb) * GB, int(free_gb * GB))


class TestResolveMinFreeGb(unittest.TestCase):

    def test_default_when_nothing_set(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(r.resolve_min_free_gb(None), r.DEFAULT_MIN_FREE_GB)
        self.assertEqual(r.DEFAULT_MIN_FREE_GB, 250.0)  # 198 GB worst file + ~51.2 GB ES flood stage

    def test_env_then_cli_precedence(self):
        with mock.patch.dict(os.environ, {r.MIN_FREE_GB_ENV: "400"}):
            self.assertEqual(r.resolve_min_free_gb(None), 400.0)
            self.assertEqual(r.resolve_min_free_gb(10.0), 10.0)

    def test_zero_is_allowed(self):
        with mock.patch.dict(os.environ, {r.MIN_FREE_GB_ENV: "0"}):
            self.assertEqual(r.resolve_min_free_gb(None), 0.0)

    def test_bad_values_abort_rather_than_default(self):
        with mock.patch.dict(os.environ, {r.MIN_FREE_GB_ENV: "lots"}):
            with self.assertRaises(SystemExit) as cm:
                r.resolve_min_free_gb(None)
            self.assertIn("not a number", str(cm.exception))
        with self.assertRaises(SystemExit):
            r.resolve_min_free_gb(-1.0)


class TestAssertFreeSpace(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_aborts_below_floor_with_a_clear_nonzero_exit(self):
        with mock.patch.object(r.shutil, "disk_usage", _usage(23)):   # the 7 Sep figure
            with self.assertRaises(SystemExit) as cm:
                r.assert_free_space([self.dir], 250, "STEP 3")
        msg = str(cm.exception)
        # SystemExit with a string code exits with status 1 and prints the message.
        self.assertNotIn(cm.exception.code, (None, 0))
        for part in ("ABORT before STEP 3", "23.0 GB free", "250 GB floor",
                     "--min-free-gb", r.MIN_FREE_GB_ENV, str(self.dir)):
            self.assertIn(part, msg)

    def test_passes_above_floor(self):
        calls = []

        def fake(path):
            calls.append(path)
            return _usage(800)(path)

        with mock.patch.object(r.shutil, "disk_usage", fake):
            r.assert_free_space([self.dir], 250, "STEP 1")
        self.assertEqual(calls, [self.dir.absolute()])   # it did measure: not vacuous

    def test_zero_is_a_true_no_op(self):
        with mock.patch.object(r.shutil, "disk_usage",
                               side_effect=AssertionError("must not be called")):
            r.assert_free_space([self.dir], 0, "STEP 1")
            r.assert_free_space([self.dir], 0.0, "STEP 1", need_bytes=10 ** 15)

    def test_bytes_still_to_write_count_against_the_floor(self):
        with mock.patch.object(r.shutil, "disk_usage", _usage(300)):
            r.assert_free_space([self.dir], 250, "copy", need_bytes=40 * GB)
            with self.assertRaises(SystemExit) as cm:
                r.assert_free_space([self.dir], 250, "copy", need_bytes=121 * GB)
        self.assertIn("after writing 121.0 GB more", str(cm.exception))

    def test_measures_the_path_written_even_before_it_exists(self):
        # --db-path's parent is created later; measure its nearest existing ancestor,
        # never a guessed mount point (place#255: `df /vast` read the root fs).
        missing = self.dir / "not" / "yet" / "made"
        seen = []
        with mock.patch.object(r.shutil, "disk_usage",
                               lambda p: seen.append(p) or _usage(800)(p)):
            r.assert_free_space([missing], 250, "STEP 1")
        self.assertEqual(seen, [self.dir.absolute()])

    def test_one_volume_is_measured_once(self):
        a, b = self.dir / "a", self.dir / "b"
        a.mkdir(); b.mkdir()
        seen = []
        with mock.patch.object(r.shutil, "disk_usage",
                               lambda p: seen.append(p) or _usage(800)(p)):
            r.assert_free_space([a, b, None], 250, "STEP 1")
        self.assertEqual(len(seen), 1)

    def test_any_short_volume_aborts(self):
        a, b = self.dir / "a", self.dir / "b"
        a.mkdir(); b.mkdir()
        devs = {str(a.absolute()): 1, str(b.absolute()): 2}
        free = {str(a.absolute()): 800, str(b.absolute()): 100}
        real_stat = os.stat

        def fake_stat(p, *args, **kw):
            st = real_stat(p, *args, **kw)
            if str(p) in devs:
                return os.stat_result((st.st_mode, st.st_ino, devs[str(p)]) + tuple(st)[3:])
            return st

        with mock.patch.object(r.os, "stat", fake_stat), \
                mock.patch.object(r.shutil, "disk_usage",
                                  lambda p: _usage(free[str(p)])(p)):
            with self.assertRaises(SystemExit) as cm:
                r.assert_free_space([a, b], 250, "STEP 3")
        self.assertIn(str(b.absolute()), str(cm.exception))

    def test_copy_need_bytes_nets_out_the_file_being_replaced(self):
        src, dst = self.dir / "src", self.dir / "dst"
        src.write_bytes(b"x" * 1000)
        self.assertEqual(r._copy_need_bytes(src, dst), 1000)
        dst.write_bytes(b"x" * 400)
        self.assertEqual(r._copy_need_bytes(src, dst), 600)
        dst.write_bytes(b"x" * 5000)
        self.assertEqual(r._copy_need_bytes(src, dst), 0)


class TestWiredIntoMain(unittest.TestCase):
    """The guard is only worth something if main() calls it before any work."""

    def test_preflight_aborts_before_step_1(self):
        with tempfile.TemporaryDirectory() as d:
            argv = ["rebuild", "--confirm", "--skip-es-index", "--namespaces", "gn",
                    "--db-path", str(Path(d) / "db" / "t.duckdb"),
                    "--scratch-dir", d, "--min-free-gb", "250"]
            with mock.patch("sys.argv", argv), \
                    mock.patch.object(r.shutil, "disk_usage", _usage(23)), \
                    mock.patch.object(r, "create_db",
                                      side_effect=AssertionError("STEP 1 started")) as cdb:
                with self.assertRaises(SystemExit) as cm:
                    r.main()
            self.assertIn("ABORT before STEP 1 (pre-flight)", str(cm.exception))
            cdb.assert_not_called()

    def test_disabled_guard_lets_main_reach_step_1(self):
        # Presence half of the test above: with the floor at 0 the same invocation
        # does get as far as STEP 1, so the abort above is the guard, not the setup.
        with tempfile.TemporaryDirectory() as d:
            argv = ["rebuild", "--confirm", "--skip-es-index", "--namespaces", "gn",
                    "--db-path", str(Path(d) / "db" / "t.duckdb"),
                    "--scratch-dir", d, "--min-free-gb", "0"]

            class _Reached(Exception):
                pass

            with mock.patch("sys.argv", argv), \
                    mock.patch.object(r.shutil, "disk_usage", _usage(23)), \
                    mock.patch.object(r, "create_db", side_effect=_Reached) as cdb:
                with self.assertRaises(SystemExit) as cm:   # main's handler: exit(1)
                    r.main()
            self.assertEqual(cm.exception.code, 1)
            cdb.assert_called_once()


if __name__ == "__main__":
    unittest.main()
