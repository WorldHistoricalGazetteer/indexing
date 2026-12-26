# Toponym audit, 26 December 2026 (place#249, mechanism 2 and non-names)

Read-only. Census: `scripts/toponym_audit.py` over every namespace's `final/places.jsonl` from run
`rebuild-20261222T100000Z` (27 namespaces; per-namespace JSON with samples in `/vast/ishi/audit249/out`).

## Findings

* 1,130,945 of 51,991,075 named places have **no name free of notation** (brackets, comma, slash, semicolon,
  `?`, lacuna marks). `wd` 661,388, `gn` 205,263, `osm` 196,785, `gb` 46,814. A census of patterns, not of failures.
* A plain searchable form can be derived for 1,107,285 of them; 20,970 leave nothing usable and 2,690 are
  damaged fragments.
* Mechanism 1 (the one-character discard) was fixed by the rebuild.
* Non-names: 163,085 name entries of digits only (`osm` 127,483), 3,088 of punctuation only, 1,058 placeholders.

## Can they be found?

Up to 25 derivable places per namespace (338 searched; 14 namespaces with 100 or more affected places), live
`/api/search`, restricted to the place's namespace, top 50:

* the full stored label, fuzzy: finds almost all (the control);
* the plain form, exact: finds none;
* the plain form, fuzzy: finds 225 of 338, misses 113.

Of the 113 misses, 69 have fewer than 10 places in that namespace carrying the plain name exactly, so it is the
stored notation that hides them; the other 44 compete with many namesakes. By source the fuzzy hit rate on the
plain form runs from 8/25 (`wd`, `tgn`) to 25/25 (`kain_par`). The sample is per namespace, not weighted by size,
so no corpus total is given.

## Proposed remedy (not built; needs a decision)

Add the plain form as an **extra** name; never change or remove the original.

| notation | proposal |
|---|---|
| parenthetical, square-bracket group | add the name without it |
| expansion `k(a)stel(l)u(m)` | add the expanded word |
| slash, semicolon | add **each** part (`Abbasid Caliphate/Buyid Dynasty` must not become the first only) |
| comma | add the part before it (as the query side already does) |
| lacuna inside a word | add nothing |
| `gb` | leave: its brackets are map annotations (`church (remains of)`), and it is hidden by default |

Cost: new names need embeddings. Simplest at the next rebuild; an in-place pass over the live indices is possible.

Non-names: drop punctuation-only names and placeholders at the next rebuild (a place left with no name needs a
rule first). Digits-only names are **not** proposed for removal: some are real, and nothing yet separates them.

## Not done

Type-as-name junk (`Pond`) needs hand judgement of a sample; no source specialist has confirmed what each
convention means; CHGIS glyph descriptions are treated as fragments.

## Census tables

| ns | places_with_names | names | names_with_notation | places_notation_only | notation_only_derivable | no-letter names |
|---|---|---|---|---|---|---|
| wd | 12,080,635 | 61,782,647 | 5,473,694 | 661,388 | 656,686 | 32,884 |
| gn | 13,454,814 | 26,367,855 | 295,787 | 205,263 | 203,834 | 103 |
| osm | 20,686,190 | 28,698,691 | 285,749 | 196,785 | 185,264 | 127,483 |
| gb | 1,174,449 | 1,174,449 | 46,814 | 46,814 | 46,274 | 8 |
| ohm | 947,381 | 1,797,662 | 21,434 | 7,801 | 6,147 | 5,417 |
| whg | 331,455 | 443,641 | 9,784 | 3,104 | 3,093 | 15 |
| clio | 15,690 | 15,690 | 2,716 | 2,716 | 13 | 0 |
| tm | 64,186 | 107,317 | 4,267 | 1,704 | 676 | 1 |
| po | 9,017 | 22,282 | 3,125 | 1,655 | 1,654 | 3 |
| tgn | 2,991,143 | 5,309,634 | 188,971 | 1,178 | 1,135 | 42 |
| pl | 38,783 | 78,234 | 9,049 | 888 | 866 | 214 |
| nl | 4,363 | 4,363 | 698 | 698 | 696 | 0 |
| kain_par | 23,177 | 32,326 | 830 | 450 | 450 | 0 |
| hgis | 14,105 | 14,477 | 341 | 334 | 333 | 0 |
| dp | 2,599 | 4,661 | 2,085 | 83 | 82 | 0 |
| chgis | 81,292 | 242,427 | 456 | 78 | 76 | 0 |
| un | 247 | 494 | 15 | 5 | 5 | 0 |
| ofs | 16,296 | 48,090 | 402 | 1 | 1 | 0 |
| alc | 18,223 | 22,894 | 1 | 0 | 0 | 0 |
| dgsd | 3,828 | 8,202 | 11 | 0 | 0 | 3 |
| iv | 24,000 | 51,744 | 582 | 0 | 0 | 0 |
| og | 6,260 | 15,717 | 77 | 0 | 0 | 0 |
| ukhc | 92 | 1,109 | 14 | 0 | 0 | 0 |
| vob_cty | 65 | 65 | 0 | 0 | 0 | 0 |
| vob_lgd | 2,056 | 2,107 | 0 | 0 | 0 | 0 |
| vob_rc | 55 | 55 | 0 | 0 | 0 | 0 |
| vob_rd | 674 | 694 | 0 | 0 | 0 | 0 |
| **all** | 51,991,075 | 126,247,527 | 6,346,902 | 1,130,945 | 1,107,285 | 166,173 |

**patterns** (all namespaces): parenthetical 3,539,937, comma 3,094,238, slash 256,715, leading_punctuation 40,250, square 31,239, semicolon 25,648, question 6,908, brace_or_angle 5,783, expansion 5,263, lacuna 3,262, double_dash 1,957

**notation_only_outcome** (all namespaces): pattern:parenthetical 592,440, drop-group 539,637, first-part 501,186, pattern:comma 497,183, pattern:slash 91,913, drop-group+first-part 28,874, empty 20,970, pattern:square 19,891, drop-empty-group 17,178, pattern:semicolon 12,497, expand 10,280, punctuation 3,555, pattern:question 3,234, fragment 2,690, drop-empty-group+first-part 2,183, pattern:lacuna 1,916, first-part+first-part 1,667, drop-empty-group+drop-group 1,259, pattern:brace_or_angle 736, drop-empty-group+drop-group+first-part 666, expand+first-part 291, drop-group+first-part+first-part 241, expand+drop-group 192, expand+drop-group+first-part 55, drop-empty-group+first-part+first-part 7, drop-empty-group+expand 4, first-part+first-part+first-part 4, expand+first-part+first-part 4, drop-group+first-part+first-part+first-part 1, drop-empty-group+expand+first-part 1

**single_character_names** (all namespaces): LATIN 24,527, CJK 8,096, HANGUL 498, CYRILLIC 251, ARABIC 73, HIRAGANA 56, KATAKANA 46, GREEK 18, MICRO 10, MALAYALAM 10, ETHIOPIC 8, TIBETAN 6, ARMENIAN 5, GEORGIAN 3, TIFINAGH 2, EGYPTIAN 2, KANNADA 2, DEVANAGARI 2, FULLWIDTH 2, TELUGU 2, GLAGOLITIC 2, MASCULINE 1, VERTICAL 1, RUNIC 1, THAI 1, BENGALI 1, TAMIL 1, SYLOTI 1, HEBREW 1

**non_names** (all namespaces): no-letters:digits 163,085, no-letters:punctuation 3,088, placeholder 1,058

namespaces read: 27

