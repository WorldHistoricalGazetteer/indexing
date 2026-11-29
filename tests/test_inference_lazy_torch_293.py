"""place#293: the ES-only backfill path must import with torch absent.

Each check runs in a fresh subprocess so that no torch (or phonetics.inference)
already imported by another test can make it pass.  ``sys.modules['torch'] = None``
makes any ``import torch`` raise ImportError, whether or not torch is installed.
"""
import os
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BLOCK_TORCH = "import sys; sys.modules['torch'] = None\n"


def _run(code):
    return subprocess.run([sys.executable, "-c", code], cwd=REPO,
                          capture_output=True, text=True, timeout=120)


def _torch_available():
    return _run("import torch").returncode == 0


class TestTorchFreeImports(unittest.TestCase):

    def test_harness_can_fail(self):
        # Presence half: the blocker really does make a torch import fail, and the
        # encoder (which imports torch at module scope) is refused under it.  If this
        # passed vacuously the other tests would prove nothing.
        r = _run(BLOCK_TORCH + "import phonetics.inference.encoder\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("torch", r.stderr)

    def test_backfill_embeddings_imports_without_torch(self):
        r = _run(BLOCK_TORCH +
                 "import phonetics.inference.backfill_embeddings as b\n"
                 "import processing.embedding_version as v\n"
                 "assert callable(v.resolve_embedding_version)\n"
                 "assert 'phonetics.inference.encoder' not in sys.modules\n"
                 "print('OK')\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OK", r.stdout)

    def test_package_import_is_torch_free_and_keeps_public_names(self):
        r = _run(BLOCK_TORCH +
                 "import phonetics.inference as p\n"
                 "assert p.__all__ == ['ToponymEncoder', 'search_similar'], p.__all__\n"
                 "assert {'ToponymEncoder', 'search_similar'} <= set(dir(p))\n"
                 "assert 'phonetics.inference.encoder' not in sys.modules\n"
                 "try:\n"
                 "    p.ToponymEncoder\n"
                 "except ImportError:\n"
                 "    print('LAZY-IMPORTERROR')\n"
                 "try:\n"
                 "    p.no_such_name\n"
                 "except AttributeError:\n"
                 "    print('ATTRERROR')\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        # Touching a public name is what loads torch, so under the block it fails then.
        self.assertIn("LAZY-IMPORTERROR", r.stdout)
        self.assertIn("ATTRERROR", r.stdout)

    def test_torch_free_submodule_from_import_still_works(self):
        r = _run(BLOCK_TORCH +
                 "from phonetics.inference import symphonym_cache\n"
                 "print(symphonym_cache.__name__)\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("phonetics.inference.symphonym_cache", r.stdout)


@unittest.skipUnless(_torch_available(), "torch not installed in this interpreter")
class TestPublicNamesWithTorch(unittest.TestCase):

    def test_lazy_names_resolve_to_the_encoder_objects(self):
        r = _run("from phonetics.inference import ToponymEncoder, search_similar\n"
                 "import phonetics.inference.encoder as e\n"
                 "assert ToponymEncoder is e.ToponymEncoder\n"
                 "assert search_similar is e.search_similar\n"
                 "import phonetics.inference as p\n"
                 "assert p.ToponymEncoder is e.ToponymEncoder\n"
                 "print('OK')\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
