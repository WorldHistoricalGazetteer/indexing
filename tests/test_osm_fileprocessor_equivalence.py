"""The C++ prefilter must reject only what the Python predicate would reject.

WHY THIS IS THE DANGEROUS PART. ``FileProcessor`` with a ``KeyFilter`` is inert
only if the filter discards nothing the handler would have kept. Get that wrong
and objects vanish SILENTLY: no error, a smaller corpus. It happened (place#389):
``KeyFilter("name")`` matched a predicate that itself demanded ``name``, so every
feature named only in ``name:<lang>`` or ``old_name`` went missing. The filter is
now on the type tags, and this runs it over a real fixture file.
"""
import unittest

try:
    import osmium
    import osmium.filter
    HAVE = hasattr(osmium, "FileProcessor") and hasattr(osmium.filter, "KeyFilter")
except ImportError:
    HAVE = False

KEYS = ("place", "natural", "water", "waterway", "historic", "landuse", "boundary")


FIXTURE = [
    ({"name": "Kept Village", "place": "village"}, "Kept Village"),
    ({"name:en": "Stanley Falls", "waterway": "waterfall"}, "Stanley Falls"),
    ({"name:ru": "Лишний порог", "natural": "rapids"}, "Лишний порог"),
    ({"old_name": "Fort Rae;Old Rae", "historic": "fort"}, "Fort Rae"),
    ({"name:etymology": "a person", "place": "hamlet"}, None),
    ({"name": "Just A Name"}, None),
    ({"place": "town"}, None),
    ({"amenity": "bench", "name": "Bench"}, None),
]


def _process_tags(script):
    import importlib
    return importlib.import_module(f"authorities.{script}")


@unittest.skipUnless(HAVE, "pyosmium 4 with FileProcessor/KeyFilter not installed")
class KeyFilterEquivalenceTest(unittest.TestCase):

    def test_the_filter_keeps_everything_the_predicate_keeps(self):
        import os
        import tempfile
        module = _process_tags("osm-places")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "f.osm")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('<?xml version="1.0"?><osm version="0.6">')
                for i, (tags, _) in enumerate(FIXTURE, 1):
                    body = "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items())
                    fh.write(f'<node id="{i}" version="1" lat="1" lon="1">{body}</node>')
                fh.write("</osm>")
            kept = {}
            fp = osmium.FileProcessor(path).with_filter(osmium.filter.KeyFilter(*module.TYPE_KEYS))
            for obj in fp:
                result = module.process_tags(obj.tags)
                if result:
                    kept[obj.id] = result["name"]
        expected = {i: name for i, (_, name) in enumerate(FIXTURE, 1) if name}
        self.assertEqual(kept, expected)


class ConversionSiteTest(unittest.TestCase):
    """Guards the fix sites. Runs with or without pyosmium."""

    def test_both_handlers_override_apply_file_with_fileprocessor(self):
        """Assert via AST, not string search.

        The first version of this test did `src.replace("def apply_file", "")`
        and then looked for the call site — which mangled the definition and
        flagged `apply_file(str(active_pbf), locations=True, idx='flex_mem')` as
        a leftover. That call site is CORRECT: the new signature takes
        `**_ignored` precisely so it keeps working. The test was wrong, not the
        code, and a string search over source is how it got that way.
        """
        import ast
        from pathlib import Path
        repo = Path(__file__).resolve().parents[1]
        for name, cls in (("osm-places.py", "OSMHandler"),
                          ("ohm-places.py", "OHMHandler")):
            path = repo / "authorities" / name
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
            klass = next(n for n in ast.walk(tree)
                         if isinstance(n, ast.ClassDef) and n.name == cls)
            methods = [m.name for m in klass.body if isinstance(m, ast.FunctionDef)]
            self.assertIn("apply_file", methods,
                          f"{name}: {cls} does not override apply_file, so "
                          f"SimpleHandler's C++-to-Python firehose is still in use")
            body = ast.get_source_segment(
                src, next(m for m in klass.body
                          if isinstance(m, ast.FunctionDef) and m.name == "apply_file"))
            self.assertIn("osmium.FileProcessor", body, f"{name}: not FileProcessor")
            self.assertIn("KeyFilter(*", body,
                          f"{name}: does not prefilter on the type keys")
            self.assertNotIn("KeyFilter('name')", body, f"{name}: the old name filter")
            self.assertIn("with_locations", body,
                          f"{name}: dropped node locations, which way/relation "
                          f"geometry construction needs")


if __name__ == "__main__":
    unittest.main()
