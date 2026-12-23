import unittest

from processing import helpers
from processing.helpers import language_subtag_or_none as tag


@unittest.skipIf(helpers._LANG_ALLOWLIST is None, "pycountry not installed")
class NameSubkeyTests(unittest.TestCase):
    def test_underscore_variants_are_names(self):
        for key in ("ja_kana", "ja_rm", "zh_pinyin", "bg_Ltn", "eng_x_variant", "be_x_old", "fiu_vro", "zh_min_nan"):
            self.assertEqual(tag(key), key)

    def test_numbered_names_take_the_base_language(self):
        for key, want in (("en1", "en"), ("en_6", "en"), ("ar1", "ar"), ("ar2", "ar")):
            self.assertEqual(tag(key), want)

    def test_iso15919_romanisations_declare_latin_script(self):
        self.assertEqual(tag("kn:iso15919"), "kn-Latn")
        self.assertEqual(tag("iso15919"), "und-Latn")
        self.assertIsNone(tag("prefix:iso15919"))

    def test_country_code_aliases(self):
        self.assertEqual(tag("al"), "sq")
        self.assertEqual(tag("zht"), "zh-Hant")

    def test_non_languages_still_rejected(self):
        for key in ("prefix", "fixme", "source", "etymology", "left", "genitive",
                    "start_date", "prefix_short", "ga:genitive", "be:word_stress",
                    "1086", "-2024", "Bus_Faial", "PKS_Nysa",
                    "IDS_JMK", "alt_prefix", "alt_name", "end_date"):
            self.assertIsNone(tag(key), key)
