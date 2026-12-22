"""place#291: a v8 config over a v7 vocabulary must not load."""

import json
import tempfile
import unittest
from pathlib import Path

from gateway.symphonym import vocab_mismatch


class VocabMatchesConfig(unittest.TestCase):

    def _model_dir(self, vocab_size, chars):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        (base / "vocab").mkdir()
        (base / "config.json").write_text(json.dumps(
            {"version": "v8", "vocab_size": vocab_size}))
        (base / "vocab" / "char_vocab.json").write_text(json.dumps(
            {"char_to_id": {str(i): i for i in range(chars)}}))
        return base

    def test_matching_pair_passes(self):
        self.assertIsNone(vocab_mismatch(self._model_dir(5, 5)))

    def test_older_vocabulary_is_refused(self):
        self.assertIn("expects 5", vocab_mismatch(self._model_dir(5, 4)))


if __name__ == "__main__":
    unittest.main()
