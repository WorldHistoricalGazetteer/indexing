# Progress: `repo:indexing` issue plan (started 2026-12-22)

**Resume here.** Read this file top to bottom, then the "Log" at the end.
Work happens in the worktree `../indexing-plan` (branch `plan/issues-2026-12`,
from `origin/main` f087788). Issues are in `WorldHistoricalGazetteer/place`.
The front end is `/home/stephen/Documents/GitHub/whg3`.

## Instruction from Stephen (2026-12-22)
"Fable should make those decisions. Otherwise I am happy with all of your
proposals. Proceed, and do not stop until completed, unless you absolutely
cannot proceed without my input. Commit and push whenever appropriate. Ensure
that progress is recorded as you proceed so that any interruption can easily be
resumed."

## Done so far
- [x] Audit of 52 open issues (#103+). Closed #103, #104, #166, #273.
- [x] Labels `priority:high|medium|low` created; these and `deferred` applied to
      all remaining issues except #110 and #163. `deferred` removed from #364.

## Plan
1. [ ] **AAT** (#402, then #286; with #142): gate refuses stale enrichment →
   fix crosswalk → dry run → pilot `pl`, `tm` → all namespaces → staged
   `final/` files → measure → clustering parity → fclasses translation and
   deprecation.
2. [ ] **Small fixes:** #291, #364 (install pipeline), #290 (merge
   `origin/fix/wd-qid-titles`), #285 (browser check), #341 (overlay cleanup).
3. [ ] **Batched rebuild:** settle #312, #305, #175 first. Land #290, #270,
   #259, #258, #389, #288, #369, #249, #246 → re-extract wd (~96 h), tgn, osm,
   gn once → full stage chain with `aat_enrich` AFTER `ccode_merge` → index →
   toponyms + embeddings → hard-link overlay → retile.
4. [ ] **Website-led:** #334, #341, #342, #372; then #214, #277, #179, #294.

## Decisions (delegated to Fable)
To decide: apply-labels extras (drop stale `needs-decision` on #286 #372 #287
and `blocked-by-order` on #341; retitle #389; drop `repo:indexing` from #319);
close #110?; close #163?; #294 keep or split; #109 enough without full
geometry?; the GeoNames crosswalk before the live write; #312; #305; #175.
Outcomes: _not yet recorded_.

## Key findings (audit, 2026-12-22)
- **#402 root cause.** Run `temporal-20260731T160000Z` ran `aat_enrich` on 2-4
  Aug (~42.6M of 51.2M places). Run `h3ccode-20260805T120000Z` `ccode_merge`
  rewrote every `final/places.*`; `/vast/ishi/staged/make_run.py` carried
  `aat_enrich` as "completed", and `processing/index_from_stage.py`
  `_eligible_namespaces` checks status only, not freshness.
- **Live (nested counts over 51,305,989):** `aat_ids` 3,045,847 (tgn 100%, alc,
  ofs, hgis, og; all others 0); `aat_paths` 16,296 (ofs only); 51,839 whg
  records have `aat:` identifiers but no `aat_ids`.
- **Writing AAT:** `processing/apply_aat_enrich.py`, partial `_update` only.
  Those do not re-run the ingest pipeline; `_update_by_query` does, so never
  use it. Index 24 GB, 213 GB free on `/vast`.
- **Crosswalk errors** in `typesystem/data/geonames.json`: ADM1 → "boroughs",
  PRSH → "parish houses", ZN → "zone cups", ADM3/4/5 → "municipalities" (under
  inhabited places); historical ADM codes unmapped (ADM5H 36,038). Mapped by
  record weight: P 98.5%, S 75%, H 76%, R 47%, L 40%.
- The type-mapping UI writes to the ES `types` index but enrichment reads
  `typesystem/data/*.json` (inferred: edits never reach places; #142).
- **#291:** `hf/config.json` says v8; weight and vocab symlinks point to v7.
- **#341:** nightly overlay compaction has kept 36 folded overlays since 12 Dec
  ("no live reader heartbeat", `deleted=0`); gateway restarted 16 Dec.

## Safety rules for this work
- `origin/main` is a deploy channel: the pitt watchdog pulls it when the
  gateway is unhealthy. Push only tested, safe-to-serve commits.
- No heavy compute on pitt or CRC login nodes; use Slurm (`sbatch -M htc
  --account=ishi`). pitt: one light `nice`d stream at most.
- Never `python -m unittest discover -s tests` against real settings.
- Before a bulk write: a current `prod_repo` snapshot (latest seen
  `prod-weekly-20261220`, SUCCESS) and a dry run with a denominator.

## Log
- 2026-12-22: audit, four closures, labels, worktree, this file.
