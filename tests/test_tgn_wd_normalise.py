import unittest

from clustering.harvest.tgn_wd_links import normalise_name


class Marks(unittest.TestCase):

    def test_diacritics_fold(self):
        self.assertEqual(normalise_name("Paris-Évry"), normalise_name("paris evry"))

    def test_devanagari_vowel_signs_are_kept(self):
        self.assertNotEqual(normalise_name("काल"), normalise_name("कील"))


if __name__ == "__main__":
    unittest.main()
