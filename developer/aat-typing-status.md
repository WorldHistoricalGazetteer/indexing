# AAT place-type coverage — status & the road ahead

> **Updated:** 22 December 2026 (coverage re-run, place#402). Companion to
> `plan-outstanding-2026-07.md` §2. Purpose: a single view of which sources are
> typed against the Getty **AAT** hierarchy, what remains, and the note for the
> public `/development` list.

## Why this matters (the §7 search overlap — explicit)

AAT place types are what make **type filtering** and **type facets** in search
work. Two §7 items depend directly on this coverage:

- **`fclasses` → type facets** — replacing the legacy A/P/S/R/L/T/H checkboxes with
  a real, *hierarchical* type filter (pick "inhabited places" and also match its
  subtypes) needs records carrying `aat_ids` / `aat_paths`.
- **Type-facet labels** — friendly facet labels (instead of raw source codes) come
  from the AAT `term` for each id.

So **until a source is typed, its records can't be filtered or faceted by place
type.** Getting everything typed is a multi-month, source-by-source effort.

## Coverage (measured 22 Dec 2026, live `places`, after the place#402 re-run)

Share of documents carrying `types.aat_ids`. Count documents with `aat_ids`, never
documents with *any* type: that mistake is how 6% was once reported as 99.7%.

| ns | documents | with `aat_ids` | share |
|----|----------:|---------------:|------:|
| gn | 13,454,817 | 13,331,268 | 99.1% |
| osm | 20,622,228 | 19,432,398 | 94.2% |
| wd | 11,459,393 | 9,165,396 | 80.0% |
| tgn | 2,991,143 | 2,991,143 | 100.0% |
| ohm | 947,387 | 892,198 | 94.2% |
| whg | 331,541 | 202,666 | 61.1% |
| pl | 38,796 | 31,878 | 82.2% |
| tm | 64,196 | 59,310 | 92.4% |
| chgis | 81,292 | 81,292 | 100.0% |
| gb | 1,174,449 | 0 | 0.0% |
| un | 247 | 247 | 100.0% |
| dp | 2,599 | 2,599 | 100.0% |
| nl | 4,363 | 4,363 | 100.0% |
| ukhc | 92 | 92 | 100.0% |
| vob_rd | 674 | 674 | 100.0% |
| vob_rc | 55 | 55 | 100.0% |
| vob_cty | 65 | 65 | 100.0% |
| vob_lgd | 2,056 | 2,056 | 100.0% |
| kain_par | 23,177 | 22,628 | 97.6% |
| iv | 24,000 | 24,000 | 100.0% |
| dgsd | 3,828 | 3,827 | 100.0% |
| ofs | 16,296 | 16,296 | 100.0% |
| og | 6,260 | 6,260 | 100.0% |
| hgis | 14,105 | 14,105 | 100.0% |
| alc | 18,223 | 18,043 | 99.0% |
| po | 9,017 | 9,017 | 100.0% |
| clio | 15,690 | 15,690 | 100.0% |
| **all** | **51,305,989** | **46,327,566** | **90.3%** |

`types.aat_paths` matches `aat_ids` on every namespace except `tgn` (17 short).

**Why the July figures vanished:** the 5-6 August H3/ccode rebuild rewrote `final/`
after `aat_enrich` had run and carried the stage forward as completed. The index
gate (`processing/index_freshness.py`) now refuses that. GeoNames/OSM/OHM crosswalk
errors were corrected first: `aat-crosswalk-2026-12/`.

## What remains

- **gb (1.17M)** — no native feature type; genuinely hard. Idea (unbuilt): a VLM/CV
  reading OS map typography — see `authorities/gb1900-places.py`.
- **wd residual 25%** — a long tail of specific Wikidata Q-items. The right tool is
  the aat_mapper **P1014/P279 derivation pass** (bridges Q-item→AAT via Wikidata's
  Getty-AAT property). The Wikidata API is firewalled from pitt → run it from a
  net-connected host and rebuild `typesystem/data/wikidata.json`.
- **pl residual** — mostly non-place metadata (`unlocated`/`label`/`unknown`/`false`),
  legitimately untypeable.
- **Cross-cutting (§2/§7):** the `type_mappings` index + post-retrieval consanguinity
  engine, and the AAT-based type-facet UI (server facets on `aat_ids` with friendly
  labels + a hierarchical filter) — the visible §7 payoff.

---

## Ready-to-paste note for the whg3 `/development` list

Add to `main/views.py` → `BETA_STATUS_SECTIONS` → "In development & beta preview"
`items` (marked `staff: True` so it shows to staff and is hidden from the public
until ready). Matches the existing item shape:

```python
{"name": "Standardised place types across every source (Getty AAT)",
 "stage": "dev", "version": "3.5", "staff": True,
 "body": "We're giving every place in WHG a standardised place type from the Getty "
         "Art & Architecture Thesaurus (AAT) — a shared, hierarchical vocabulary — so "
         "you can filter and browse by the *kind* of place (city, river, temple, "
         "administrative area…) consistently, whichever gazetteer a record came from. "
         "This powers the search experience directly: a hierarchical type filter (choose "
         "'inhabited places' and also get its subtypes) and friendly, human-readable "
         "type labels, replacing today's raw source codes. It's a large, source-by-source "
         "effort spanning several months: the biggest sources — GeoNames, OpenStreetMap, "
         "Wikidata, OpenHistoricalMap, and now the Getty Thesaurus of Geographic Names "
         "(~3M records) — are typed, but a number of smaller and specialist gazetteers "
         "still need their type vocabularies mapped to AAT before their records become "
         "fully filterable by type. Coverage is growing steadily."},
```
