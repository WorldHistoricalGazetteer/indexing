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
2. [ ] **Small fixes:** ~~#291~~ done, #364 (install pipeline), #290 (merge
   (2026-12-22: #285, #291 closed; #290 merged; #364 installed; #341 compaction confirmed, deleted=36.)
   `origin/fix/wd-qid-titles`), #285 (browser check), #341 (overlay cleanup).
3. [ ] **Batched rebuild:** settle #312, #305, #175 first. Land #290, #270,
   #259, #258, #389, #288, #369, #249, #246 → re-extract wd (~96 h), tgn, osm,
   gn once → full stage chain with `aat_enrich` AFTER `ccode_merge` → index →
   toponyms + embeddings → hard-link overlay → retile.
4. [ ] **Website-led:** #334, #341, #342, #372; then #214, #277, #179, #294.

## Decisions (made by Fable, 2026-12-22) — all issue actions DONE
- Closed #110, #163 (not planned); #109, #294 (completed). #294 split into
  #403 (website) and #404 (gb type filter, deferred).
- Labels: `needs-decision` off #286 #372 #287; `blocked-by-order` off #341;
  `repo:indexing` off #319; #389 retitled.
- #312 stays OUT of the rebuild batch. #305 IN, additive half only (`types.scheme`,
  `schemeVersion`, URI, label via one shared stage; `identifier`/`label` kept).
  #175 stays deferred.
- **Crosswalk: do NOT write from the current `typesystem/data` files.** Static
  tables carry wrong ids (lakes→bays, islands→lakes; ~3.44M gn records). Use
  `developer/aat-crosswalk-2026-12/`:
  - gn: rebuild `geonames.json` `aat_mapping` from the `types` index
    `gn_fcodes` (ignore keys `A.` `S.` `H.`); keep file entries only for codes
    the index lacks AND `es_exact`, or `curated` with matching live term; drop
    all `es_fuzzy`, S.PSN, T.PTS; then apply `gn_crosswalk_proposed.json`
    (already the final merged table, 403 codes, 99.08% of records).
  - osm/ohm: apply `osm_ohm_corrections.json`; drop `es_fuzzy` except
    natural=coastline and landuse=construction; keep `es_exact` only under
    path 300264550.
  - wd: drop `es_fuzzy`; prefer `types`-index mapping, except Q16970, Q1076486,
    Q207326 keep the file's id. pl: drop `es_fuzzy`.
  - `manual_aat_maps.py`: "archaeological site" 300000809 → 300000810.
  - Guards: test that `aat_term` equals the live term for the id and target is
    not a guide term / hierarchy name / facet; dry run printing count → id →
    term; write overrides back to the `types` index (`save_mapping` path).
  - Wrong ids are sticky: an unmapped-later code keeps old `aat_ids`.
  - `fclasses` translation is an explicit id roll-up (P = 300008347 subtree +
    300000745 + 300387200).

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
- 2026-12-22: gate fix (649cd7c), #290 merged, #291 fixed+closed, #341
  heartbeat fix; pushed and gateway restarted on e8bf8d3, verified. Restart
  route: `ssh pitt 'cd /vast/ishi/elastic && bash scripts/gaz_run.sh
  gateway-restart 360'`. Fable decisions applied.
- TO VERIFY after 03:17 (pitt clock): compaction log shows `deleted>0` (#341).
- Note: `processing/local_dataset_job.py` runs no AAT enrichment; contributed
  datasets get no `aat_ids` (add under #402).
- Test baseline on origin/main: 33 failing entries before this work (missing
  local deps and older failures); compare, do not expect green.
- 2026-12-22 07:35 UTC: #364 pipeline installed (rollback in
  `logs/extract_namespace.pipeline.rollback-20261222.json`). Crosswalk fixed,
  committed, and synced to `types` index (rollback
  `logs/types-crosswalk-rollback-20261222.jsonl`). Pilot pl 31,878 and tm 59,310
  enriched, 0 errors.
- **RUNNING: live AAT write** on pitt, `scripts/aat_apply_all.sh` (all
  namespaces but gb, small to large; gn, wd, osm last; hours). Log
  `logs/aat_apply_20261222.log`; markers `logs/aat_apply_20261222/*.done`,
  `STOPPED`, `ALL_DONE`. To resume, rerun the script with the same list.
- Pulling on pitt as stg135 needs `ssh -A pitt 'cd /vast/ishi/elastic && umask
  002 && git pull --ff-only origin main'`.
- 2026-12-22 07:55 UTC: dataset-job AAT enrichment and #286 fclasses
  translation committed and pushed (530c991; goes live at next gateway
  restart, after the AAT run). `aat_enrich` namespaces in the run so far: 0
  errors.
- Rebuild code (step 3) delegated to three agents, local branches only:
  `rebuild/wd-extract` (../indexing-wd), `rebuild/tgn-extract`
  (../indexing-tgn), `rebuild/osm-gn-shared` (../indexing-shared). Review,
  merge, push.
- #285 DONE and closed (accepted=16, discarded=0, v8). Stephen OK'd dropping
  the saved Map your Data dataset.
- Branch `rebuild/osm-gn-shared` merged and pushed (77c2370); `types.scheme`,
  `schemeVersion`, `uri`, `conceptLabel` added to the live mapping.
  FOLLOW-UPS for the rebuild: re-extract `pl`, `tm`, `chgis`, `ohm` as well as
  wd/tgn/osm/gn; run osm with a NEW run id and without resuming (SIGTERM
  checkpoint does not flush the doc buffer, up to 2,000 docs lost); `kain_par`
  `un` `nl` publish `source_year` (whg3 needs a registry field); search/app
  years still historical vs astronomical pl/tm (website switch needed).

### 2026-12-22 ~08:30 UTC
- #405 (from whg3 session "edops"): `geom_class` on hits and place records, LIVE
  (af8c15e); commented on #405 and replied. Gateway restarted on af8c15e, which
  also deployed #286 (fclasses -> AAT): verified, fclasses=["P"] 0.16 s.
- #406 filed: OSM/OHM area ways are LineStrings in the live index. Fixed by the
  osm/ohm re-extract; verify `osm:w` has a large `area` count afterwards.
- `rebuild/wd-extract` and `rebuild/tgn-extract` merged and pushed (4cf9987).
  `toponyms.historic_flag` added to the live mapping.
- Rebuild notes from the wd/tgn work: wd was reading the 2025-07 dump, now reads
  /ix1/ishi/data/authorities/wd/latest-all.json.gz (gzip check: Slurm job
  12606164, log /vast/ishi/elastic/logs/wd-gzip-t-12606164.log). Delete old wd
  docs on re-index (off-Earth places no longer staged). Run wd via
  `ingest_all_authorities`. Do not use `scripts/reingest.sbatch tgn`.
- Open: Fable deciding TGN-Wikidata co-reference (#259) and TGN title language.

### 2026-12-22 ~10:30 UTC — BATCHED REBUILD STARTED
- wd dump passed `gzip -t`. wd extract submitted: **job 12607042** (htc, 96 h),
  run id **`rebuild-20261222T100000Z`**, CRC code be74ac0. Old tree kept at
  `staged/wd.prev-rebuild-20261222T100000Z`. New geometries go to the PRIVATE
  dir `/vast/ishi/staged/geom-rebuild-20261222` (export GEOM_STORE_STAGING_DIR
  for every extract in this run, and consolidate from there).
  Log `/vast/ishi/staged/parallel-logs/extract-wd-12607042.out`.
- TRAP: `submit_extract_slurm` skipped wd as "already completed" for the NEW run
  id, because the completion check falls back to the previous run's
  events.jsonl. `--force` is needed (it rotates the tree). Same family as #402:
  never trust a stage status in this run without checking it is this run's event.
- Next extracts (same run id): tgn, gn, osm (new run id clears checkpoint; do
  not resume), ohm, pl, tm, chgis. PUT of mappings already done.

## ~11:30 UTC — extracts (run rebuild-20261222T100000Z)

| ns | job | result | previous |
|----|-----|--------|----------|
| tm | 12607084 | 64,196 ✓ | 64,196 |
| chgis | 12607085 | 81,292 ✓ | 81,292 |
| tgn | 12607081 | 2,991,143 ✓ | 2,991,143 |
| ohm | 12607082 | 947,387 (0 lost, 2,231 added) ✓ | 945,156 |
| pl | 12607083 | 37,844 ✗ — read the July 2025 dump | 38,765 |
| pl (redo) | 12607766 | running | |
| wd | 12607042 | running (96 h wall) | |
| gn, osm | — | **not yet submitted** (after the AAT run) | |

- pl: extractor hardcoded `DATA_DIR/pleiades/`; fetcher writes `DATA_DIR/authorities/pl/`. Fixed (b78548e).
- OHM relations are NOT in extract (geom_errors=106,977 there is expected). Boundary chain submitted:
  planner 12607767, mega 12607768, regular 12607769, finalize+merge 12607770 (same private geom dir).
  Required before ohm h3. **osm needs the same chain after its extract.**
- AAT live run: wd ok=9,165,396 errors=0; gn ok=13,331,268 errors=0; osm started 11:07:50Z.
- `--force` on a namespace with an existing `.prev-<run_id>` clears staged/<ns> and keeps the rollback.

## ~13:30 UTC — AAT backfill DONE; #402 and #286 closed

- All 23 namespaces, errors=0. 46,327,566 / 51,305,989 have aat_ids (90.3%); table in aat-typing-status.md.
- Clustering parity verified on a fresh live Oxford response (worst diff 2e-16; type signal 3,160/4,950 pairs).
- pl redo 12607766 COMPLETED (check count against 38,765 before indexing).
- ohm boundary: planner done; mega 12607768 / regular 12607769 running; finalize 12607770 pending.
- **gn extract 12608349 and osm extract 12608351 submitted** (--force; osm checkpoint dropped).
  osm still needs its boundary chain after the extract.
- Disk: rollback trees `staged/{wd,tgn,ohm,gn,osm}.prev-rebuild-*` are being MOVED (job 12608352,
  rsync + checksum, then symlink at the old path) to
  `/ix1/ishi/rollback/staged-rebuild-20261222T100000Z/<ns>`. Delete them only once the rebuild is verified.

## ~14:00 UTC — osm extract OOM, resubmitted

- Move job 12608352 COMPLETED (all five rollback trees on /ix1, checksum-verified); /vast 741G used, 73%.
- osm 12608351 OUT_OF_MEMORY at 120G, 2.25M areas in: first full-planet run of the #256 area pass.
  Memory raised to 360G (3c13f85); resubmitted from scratch as **12609477** (checkpoint and partial
  geom bin removed). If it OOMs again: pass `with_areas()` a filter that skips relation assembly
  (only from_way areas are used) rather than asking for more.
- gn 12608349 and wd 12607042 running; ohm boundary finalize 12607770 waiting on its arrays.

## ~15:30 UTC — osm: the 360G resubmission replaced

- The memory fix already existed and had not been carried into the extractor: the way-polygon and
  boundary passes keep node locations on scratch (`dense_file_array`; way pass did the planet in 96G).
  Now `processing.helpers.node_location_storage()`, used by osm- and ohm-places (47dd14f).
- 12609477 (360G, flex_mem) cancelled; **12610080** at 120G is the live osm extract.
  Verify once areas start: log says `Node index: dense_file_array,...` and the .idx is on scratch.

## Checks on 12610080 and the other jobs (22 Dec)

- osm 12610080: VERIFIED file-backed — `Node index: dense_file_array,/scratch/slurm-12610080/nodes_osm.idx`
  (105G file); RssAnon 6.5G of the 120G. 150,000 of ~2.25M+ areas at 76/s and rising when checked.
  Next on completion: submit the osm boundary chain.
- pl 12607766: 38,783 places staged (needed >= 38,765). Done.
- Rollback move 12608352 completed; /vast 666G used (65%).
- ohm boundary: mega done; regular array 12607769 still running at 5h (1-day limit; August's longest
  comparable task took 16h); finalize 12607770 waits on it.
- wd 12607042 and gn 12608349 running.

## Stage chain started for the point-only namespaces

- tm, chgis, tgn have no stored geometry → H3 submitted on its own: job **12611494**
  (`staged/runs/rebuild-20261222T100000Z/h3_points.sbatch`). Next for them: ccode → ccode_merge → aat_enrich.
- Do NOT run `submit_h3_slurm` yet: it would include pl, whose polygons are still only in the private
  geom dir (8,518 has_geom docs). Merge that dir into the main store ONCE, after boundary finalize
  12607770 and the osm chain have stopped writing to it; then H3 for pl, ohm, osm, wd, gn.

## tm, chgis, tgn: staged chain complete (ready to index)

H3 12611494 → ccode 12611551 → aat_enrich + temporal_extent 12612100, all COMPLETED.
`final/` AAT coverage: tm 59,310/64,196 (92.4%, as live), chgis 81,292/81,292, tgn 2,991,143/2,991,143.
Indexing waits for the whole batch (one new places index). Still to stage: pl, ohm, osm, wd, gn.

## gn extract done; full gn chain submitted

- gn 12608349 COMPLETED: 13,454,817 places (identical to previous). Update patch 8,112,130 lines
  vs 8,125,650 (-0.17%) — name counts are compared inside the chain job; CHECK before indexing.
- Chain job **12613734** (`staged/runs/<run_id>/chain_gn.sbatch`): update_merge → h3 → ccode →
  aat_enrich → temporal_extent (gn has no stored polygons).
- wd, when its extract ends, needs the same shape of chain (update_merge first) but AFTER the
  geom-store merge if it has stored geometries.

## gn: staged chain complete and verified (ready to index)

Chain 12613734 COMPLETED: 13,454,817 docs (as before), 13,331,268 with aat_ids (= live).
Name entries 26,460,645 → 26,367,858; diff job 12615284 accounts for all of it: 92,787 lauc/uicn/
geoid/nuts codes removed (intended, place#249) and 6 '@'-containing names retagged. Nothing else.
Ready: tm, chgis, tgn, gn. Outstanding: pl, ohm (wait boundary + geom merge), wd, osm.

## 23 Dec ~08:15 UTC — OHM boundary shard 19 would have hit its 24 h limit (rescue in progress)

- 12607769_19 had 2,296 of 2,330 boundaries at 19.5 h; recent ones took 1-2 h each. A timeout would
  have left its geometries without an index and blocked finalize 12607770.
- Sent SIGTERM to the python worker (it saves index + patches and exits non-zero). It takes effect
  when the current geometry call returns. CHECK: `geom-rebuild-20261222/ohm_boundary_shard_19.index.json`
  exists. If the job was killed without it, shard 19 must be rerun in full, split into small shards.
- Rescue array **12622001** (`rescue19.sbatch`, `rescue19_shard_map.json`): the 36 unpatched relations,
  one per task, shard ids 100-135, 3-day limit.
- THEN: append shard_100..135 jsonl to `ohm/boundary/places.boundary.shard_19.jsonl` SKIPPING
  place_ids already there; `scancel -M htc 12607770`; `sbatch -M htc boundary_finalize_ohm.sbatch`.
- For the OSM boundary chain: watch the slowest shards against the wall limit the same way.
- 08:13 UTC: shard 19 SAVED (2,297 patches, all with index entries, none past end of .bin).
  Rescue: 32/36 done. Before the append, confirm every empty rescue file is a geometry error or tag
  rejection in its log. Double-close bug fixed (d267a09).
- Rescue 36/36 done. 27 empty = 22 geometry errors, 4 unassemblable, 1 tag-rejected. 6 new boundaries
  appended to shard_19 (now 2,303); total 73,810 patches. TRAP: a hand-written sbatch does not inherit
  `GEOM_STORE_STAGING_DIR` — rescue geometry landed in `/vast/ishi/geom/staging`; copied the 6 into
  the private dir and removed the rescue files from the default one. EXPORT it for the OSM chain.
  (`pl.bin` dated 10 Dec sits in the default dir; not from this run, left alone.)
- Finalize + boundary_merge resubmitted as **12622174**.

## Geometry merge for pl + ohm (23 Dec)

- Merge dir `staged/geom-merge-pl-ohm` (hard links), job `merge_geoms.sbatch` with a duplicate-key
  check. First run 12622203 STOPPED before merging: 269 keys with two shapes.
- TRAP: `GeomStoreWriter` APPENDS. A re-extract into the same staging dir keeps the old run's
  entries — delete `<ns>.bin` + `<ns>.index.json` first. (pl.bin still held the July-source run.)
- pl also had a key bug (44 places: key numbered by source position, not geometry_index), fixed
  42f7724. Stale pl files deleted; pl re-extract **12622237**.
- THEN: re-link pl.* into the merge dir, `sbatch merge_geoms.sbatch`, then h3 → ccode → aat for pl, ohm.
- pl re-extract 12622237: 38,783 places; 8,945 geom keys, all matching. Merge **12622340** COMPLETED:
  766,044 written into /vast/ishi/geom (11,808,895 rows; index backed up). Gateway needs its restart
  at cutover to re-read the store.
- pl + ohm chain **12622408** (h3 → ccode → aat → temporal).
- wd (when the extract ends): geoshapes are in the private dir → merge wd.* the same way (check
  duplicate keys), then update_merge + chain. osm: boundary chain (export GEOM_STORE_STAGING_DIR).

## wd extract done (23 Dec)

- 12607042: 12,083,310 places (previous 11,459,393, older dump); 64,332 geoshapes.
- Geom merge **12622547** → chain **12622548** (lost-id compare → update_merge → h3 → ccode → aat).
  Lost ids are written to `staged/runs/<run_id>/wd_lost_ids.txt`; explain them (off-Earth removal
  is expected) before indexing. Wikipedia links are native in the extractor now — counted in-job.
- Still running: osm extract 12610080, pl+ohm chain 12622408.

### wd verified: READY TO INDEX (23 Dec)
- Merge 12622547 and chain 12622548 COMPLETED; patches_unmatched 0 at update, H3 and ccode merges.
- Geom: 64,332 written; index.sqlite 11,814,653 rows; backup index-20261223T093808Z.sqlite.
- final/: 12,083,310 docs (prev 11,459,393); name entries 61,782,647 (58,309,998); with_wikipedia 3,162,482 (3,093,094);
  with_aat_ids 9,659,670 (previous *staged* final had none, so compare with live at index time); has_geom 64,332 (58,610); area 53,956 (51,094).
- Lost ids 37,853 (runs/<run>/wd_lost_ids.txt). Random sample of 400 against the live Wikidata API: 182 deleted/merged,
  115 coordinates since removed, 93 off-Earth (intended), 8 deprecated/valueless P625 (intended), 2 with Earth P625
  (one is a human, excluded by design; one edited after the dump). Explained; no extractor defect found.
- Waiting: ohm chain 12622408 (ccode running), OSM extract 12610080.

### OSM extract done, boundary chain submitted (23 Dec ~12:45 UTC)
- Extract 12610080 COMPLETED 20h25m: 20,686,190 docs (prev 20,622,228), 0 failed; nodes 9,004,039; way()+area() ~10.12M;
  relations 1,561,395 point fallbacks (same shape as previous; the boundary chain replaces them). Node index file-backed.
- Boundary chain: planner 12623478, mega 12623479, regular 12623480 (wall raised to 48h; August max was 16h15m),
  finalize+merge 12623481. GEOM_STORE_STAGING_DIR = staged/geom-rebuild-20261222.
- Queued behind it: geom merge 12623486 (merge_geoms_osm.sbatch, duplicate-key check) -> stage chain 12623487
  (chain_osm.sbatch: lost ids -> runs/<run>/osm_lost_ids.txt, name counts, h3, ccode, aat, temporal, area counts).
- Note: manifest still carries stage_errors.extract "script failed" for osm from the OOM run; extract is completed.
- If a shard nears its wall: SIGTERM the worker, then rescue the unpatched relations (see the OHM shard 19 entry).
- Waiting: ohm chain 12622408 (ccode nearly done).

### pl verified (ready to index); ohm shapes OK but NAMES REGRESSION FOUND (23 Dec ~14:30 UTC)
- pl: 38,783 docs (+18), name entries 78,234 (+18), has_geom 8,518 (8,507), with_aat_ids 31,870; patches_unmatched 0.
- ohm: 947,387 docs; geometry old->new by key (job 12624338): nothing lost or downgraded; 132,903 way lines became polygons (#256).
- ohm names: 18,918 removed / 79 added (job 12624389). Mostly non-names (prefix, fixme, etymology, source: intended #249),
  but BUG: helpers._LANG_SHAPE allows only '-' segments, so name:ja_kana, ja_rm, zh_pinyin, be_x_old, bat_smg, fiu_vro,
  cbk_zam... are rejected although the code then splits on '_'. Also in the OSM extract already run.
  Plan: measure (job 12624401), fix the pattern, then PATCH osm+ohm staged docs from a tags-only PBF pass
  (no re-extract). Do not index ohm/osm before this.

### Name-filter fix and patch (23 Dec ~15:30 UTC)
- Measured in the previous finals: underscore subkeys rejected ohm 6,466 / osm 7,256 entries; numbered names too (ar1 25,474 in osm).
  Fixed (d410d17): '_' suffixes, numbered names -> base language, al/jp/kz/cz/zht aliases.
- patch_osm_names via runs/<run>/patch_names.sbatch = job 12624536 (osm extract; ohm extract, boundary_merged, final).
  OSM finalize 12623481 now depends on it (and on regular array 12623480), so the names flow into boundary_merged.
  If 12624536 fails, fix and resubmit, then: scontrol -M htc update jobid=12623481 dependency=afterok:12623480,afterok:<new>.
  If it fails AFTER rewriting some targets, rerunning is safe (apply adds nothing twice).
- Regular shards: my 48h wall was beyond htc-htc-s (1 day), so they sat pending; restored to 24h, all 22 running
  from ~15:30 UTC. Submitter now picks the QOS from the wall. Watch for shards near 24h (August max 16h15m).
- 12624536 COMPLETED: osm extract +9,697 names (32,676 records; numbered ar1 mostly duplicated `ar`), ohm extract,
  boundary_merged and final +6,975 (4,646 records). ohm reconciles with previous: 1,809,543 - 18,918 + 79 + 6,975
  = 1,797,679, the remainder intended non-names. ohm READY TO INDEX once 12625043 completes.
- My first fix let in iso15919 as `iso`, Bus_Faial, alt_prefix, end_date: tightened (bba1676); job 12625043 removes
  those from the patched files (finalize 12623481 depends on it).

- OSM boundary: all 32 array elements + finalize 12623481 COMPLETED. docs_written
  20,686,190 (= extract), docs_updated 793,130, patches_unmatched 0. Geom merge
  12623486 running, chain 12623487 queued (2026-12-23). Next: verify chain (areas
  #406, lost ids in runs/<run>/osm_lost_ids.txt, name counts, with_aat_ids), then index.
  A local waiter was killed once for low machine memory; jobs unaffected.

- OSM geom merge 12623486 COMPLETED (index.sqlite 11,856,757 rows). Chain 12623487 running.
  compare_wd on osm extract: lost=1 (osm:n6774945413), added=63,963.
  OPEN BEFORE INDEXING: toponym entries 29,050,037 -> 28,688,701 (-361,336). Diff job
  12627721 (runs/<run>/diff_osm_names.sbatch).
- Note: the merge's automatic backup rotation pruned index-20261211T081706Z.sqlite
  (pre-rebuild geom index). /ix1/ishi/backups/geom now holds only 23 Dec copies.

- OSM name drop EXPLAINED (diff jobs 12627721/12627807): on the 20,622,227 common docs
  505,882 entries removed, 4,961 added; new docs add the rest of the net -361,336.
  Removed = affixes, genitive, word_stress, etymology, pronunciation, left/right,
  source, dates etc. (intended). Exception fixed (0702fac, deployed): <lang>:iso15919
  (9,702 kn + 126 bare) now <lang>-Latn. Job 12627929 (patch_iso.sbatch, afterok chain
  12623487) re-patches osm+ohm extract/boundary_merged/final; counts must show additions only.
- FOLLOW-UP (not blocking): dated names (name:-2007, name:de:-1945, name:1938) are former
  names; previously stored with a date as "language", now dropped. They need timespans.

- 2026-12-24: OSM chain 12623487 and name patch 12627929 COMPLETED, patches_unmatched 0.
  final: 20,686,190 docs, with_aat_ids 19,487,367 (live 19,432,398), has_geom 10,913,856,
  area 4,836,432. LIVE has area 792,827 (relations only) and 10,078,925 way LineStrings,
  so the July way polygons are not in the live index; this build restores them (#406/#256).
  Romanisations restored: osm +10,006, ohm +4. Verifying shapes vs store: job 12633420.

### whg was stale: re-extracting (24 Dec)
- Live `whg` 331,541 vs staged 228,918: 41 datasets (102,623 docs) published since the
  last full extract were indexed straight into live by the VM dataset job. The 48 staged
  datasets match exactly. A rebuild from staged alone would have dropped them.
- Submitted whg extract 12633578 (private geom staging). Then: chain as for pl/ohm, and
  require every live dataset_id present with >= live count.
- TRAP: submit_extract_slurm --force rmtree'd staged/whg INCLUDING datasets/ and replay
  files. Restored from /ix1/ishi/rollback/staged-rebuild-20261222T100000Z/whg (datasets
  verified identical); old chain outputs in staged/whg.prev-rebuild-20261222T100000Z.
- AT PROMOTION: datasets published/retracted after this extract must be replayed
  (dataset jobs) after the alias swap; re-compare live dataset_ids just before swapping.
- Every other non-rebuilt namespace matches live counts; pl live 38,796 vs staged 38,783 to check.
- OSM shape/store verification: job 12633430.
- whg verified against Django (user asked whether the 41 had been deleted): they had NOT.
  Extract 12633578: 87 published datasets, 331,455 docs, each identical to live by count.
  The "published since" wording above was an inference; job records show the VM dataset job
  indexed them 17 Nov - 10 Dec. Live's other two, whg:892 (63, Antarctica) and whg:1381
  (23, Eurasia UNESCO sites), are now public=false in Django: correctly left out, and they
  disappear at the alias swap. Until then they remain in live.
- whg geom merge 12634338 -> chain 12634339 submitted.
- Decision (user, 24 Dec): do NOT remove whg:892 / whg:1381 from live; the alias swap drops them.
- whg chain 12634339 COMPLETED: 331,455 docs (was 228,918), patches_unmatched 0,
  with_aat_ids 202,646, has_geom 45,194; store check 12634657.
- pl live 38,796 vs new 38,783: the 13 extra ids are not in the 10 Dec Pleiades dump
  (42,440 records), so their absence follows the source. Indexed 6 Aug; why upstream
  dropped them not established.
- 24 Dec 06:05 EST: whg store check 12634657 PASSED (claimed 45,194, missing 0). OSM check 12634355
  cancelled (per-key lookups would have overrun its 6h limit); replaced by 12636235, which loads
  the store's osm keys first (10,913,856, the same number as the final has_geom count).
  Next after it passes: staging ES, then index_from_stage.
- 24 Dec 06:2x EST: OSM check 12636235 PASSED (nothing missing from the store; w area 4,043,302,
  w line 6,077,424, r area 793,130). Staging ES up: job 25209841 (smp, 6 days, qos long, smp-n242,
  empty indices; info in /ix1/ishi/esinfo/es-staging.env).
- DO NOT run index_from_stage yet. 17 namespaces were not re-extracted: their final/ (August) has no
  aat_enrich marker, and the live index has had in-place writes. Field-by-field parity check running:
  runs/<run>/parity/ (files: array 12636358 -> <ns>.json; live: live.jsonl, done).
- 24 Dec ~07:00 EST PARITY FINDINGS (runs/<run>/parity/): loading final/ as-is would have lost live
  data. 18 namespaces not re-extracted lack aat_ids/paths and (clio, po, kain_par...) the in-place
  h3_cover fixes; nl lacks the moved links. Plan: final = live doc (export done, parity/export/) with
  the staged toponym list; report every other difference first (merge job 12637128, writes
  *.merged.jsonl beside, installs nothing), then install via atomic_staged_snapshot after moving old
  final/ aside, run aat_enrich for marker+status. Rebuilt namespaces: record compare 12637035
  (whg, chgis all; gn, ohm, osm 5,000 samples) - names/cells/shapes/links.
- 24 Dec ~08:00 EST: REGRESSION found and fixed: 65c3306 (3 Sep) picks the polyfill start resolution from
  the bounding box, and the ladder only steps down, so irregular polygons got covers up to ~49x
  coarser than live. helpers._start_resolution now uses polygon area (8/8 records then match live
  exactly). This run's final/ covers (osm ohm whg pl wd un) must be recomputed for big geometries
  before loading (parity/recompute_covers.py).
- 24 Dec ~08:40 EST parity RESOLVED. Rebuilt namespaces verified: whg lost names are all old-pipeline
  cuts, lost links all "wd:None", ccodes mostly nearer (374/400); chgis losses are 0-longitude junk;
  gn/ohm/osm name losses are intended filters. Note: un CHN/VNM outlines leave a thin gap, points in
  it now get VN where live had CN (follow-up, not blocking). Running: 12637494 (install merged
  final/ for 17 namespaces, old in final.prev-parity; aat_enrich those + un) and 12637495 (cover
  recompute osm ohm whg pl wd, old in final.prev-covers). Scripts in runs/<run>/parity/.
  NEXT: check both logs, re-run parity/staged_fields.py array vs live.jsonl, then index_from_stage.
- 24 Dec ~09:30 EST: 17 merged final/ installed, those + un enriched; covers recomputed: osm 1,645,
  ohm 2,780, whg 586, pl 82, un 74 geometries. wd failed on 2 geometries without repr_point (script now
  skips them), rerun 12637787. osm/ohm aat_enrich markers were stale (patch_iso ran after enrichment),
  rerun 12637788. THEN: parity/fields.sbatch again vs live.jsonl, then index_from_stage into staging
  (ES job 25209841, smp-n242:9201).

**24 Dec ~10:30 EST.** Parity recount (job 12638084) done: remaining shortfalls
are load-time `toponyms.label`, `""` values ES counts as present (whg type and
relation ids, chgis/dgsd relation labels), and the changes already explained.
One check open before the load: fewer `h3_cover` cells in osm/ohm than live
(job 12638556, `parity/cells.py`).

**Capacity blocks promotion, not the load.** Prod ES on /vast: 90 GB free, 91%
(high watermark), restore needs about 90 GB. Usage being measured (job 12638562).
- 24 Dec ~10:35 EST: the osm/ohm cell shortfall traced to the May sub-cell shortcut
  in h3_stage (bbox < 0.01 deg got the centroid cell even when straddling a cell
  edge; boundary stage and live had both cells). Fixed (helpers.fits_one_h3_cell).
  Recomputing this run's affected covers (parity/recompute_subcell.py, array osm
  ohm whg pl wd), then aat_enrich osm/ohm, recount, then load staging.
- 24 Dec ~11:20 EST: the fix is limited to AREAS (live has one cell for every small
  line; padding lines added 500 m buffer cells live never had). parity/revert_lines.py
  restores small lines in final/; then load staging. Follow-up (not blocking): a short
  line crossing a cell edge has only its centroid cell, as before.
- 24 Dec ~11:45 EST: RUNNING. Load into staging = job 12639471 (log
  logs/whg-load-staging-12639471.out; 27 namespaces). Toponym rebuild = job 12640052
  (runs/<run>/toponyms.sbatch, --skip-es-index; DB
  /ix1/ishi/data/toponyms-rebuild-20261222T100000Z.db; about 15 h last time).
  THEN: (a) compare staging place counts and h3_cover totals with live;
  (b) v8 embeddings on GPU from that DB, --no-cache (template
  /ix1/ishi/models/phonetic/v8_compute_nocache.sbatch, about 2-3 h);
  (c) update_es index into staging as a NEW dated toponyms index (plan-symphonym-v8
  §83 runbook: forcemerge to 2-4 segments, snapshot naming the concrete index);
  (d) free /vast (this run's final.prev-covers, geom-merge-*, intermediate stages)
  until prod has room for ~90 GB; re-check live whg datasets; promote both aliases.
  Staging job 25209841 expires about 30 Dec.
- 24 Dec ~14:00 EST: load 12639471 COMPLETED, 27 namespaces, 51,993,769 docs, all
  per-namespace counts equal the staged counts. Its STALE list was false (stale check
  used the pre-load manifest; fixed); staging alias `places` set by hand to
  places_rebuild-20261222t100000z. Cell totals vs live: explained (closed ways are now
  areas, so fewer cells than the old buffered lines; chgis -6,122 are the lon=0 junk;
  pl/whg/un gain from the area-based polyfill) EXCEPT small MultiPoints given one cell
  by the sub-cell shortcut (fixed fbd76bf; job 12641081 recomputes whg+wd and reloads
  them into the same staging index). Toponym job 12640052 still running.
- 24 Dec ~14:20 EST: job 12641088 (after 12641081) MOVES this run's intermediates,
  final.prev-covers and geom-merge-* (~200 GB) from /vast/ishi/staged to
  /ix1/ishi/rollback/staged-rebuild-20261222T100000Z/intermediates/. Nothing deleted
  without a verified copy. After the toponym job: embeddings, index, snapshot, promote.
- 24 Dec ~14:00 EST: toponym job 12640052 FAILED at STEP 3 batch 2 (shadowed cursor,
  fixed f266f6c). STEP 1's DB is intact (not yet deduplicated). Smoke 12641422, then
  full resume 12641423 (afterok; runs/<run>/toponyms_resume.sbatch, --resume, 48 cpu;
  log logs/whg-toponyms-resume-12641423.out). If the smoke fails, 12641423 never starts.
- 24 Dec ~16:13 EST: 12641081 COMPLETED (whg 229 and wd 24 covers corrected; reloaded into the
  staging index, 0 errors, total still 51,993,769; reloaded-manifest stale check: none).
  12641088 COMPLETED: 38 directories moved, 201 GB apparent size now under
  /ix1/ishi/rollback/staged-rebuild-20261222T100000Z/intermediates/. /vast 934 -> 755 GB;
  prod ES 269 GB free, 73% used, so a ~100 GB restore stays under the 85% low watermark.
  No further space needs freeing. (Prod is yellow from one unassigned replica of the old
  zz_ct3 index, dating from 13 Nov; not from this run, left alone.)
  Waiting only on toponym resume 12641423.
- 24 Dec ~17:22 EST: prod was yellow from zz_ct3 (empty test index of 10 Jul, one unassignable
  replica). Replicas set to 0, then the index DELETED with the user's approval. Prod green.
- 25 Dec ~04:45 EST: toponym resume 12641423 COMPLETED (14h28m). 76,221,435 names (live 73,656,802);
  35,691,875 with IPA (live 34,210,114); 60,665 neural-language names without IPA (no precomputed row).
  DB /ix1/ishi/data/toponyms-rebuild-20261222T100000Z.db (217 GB). Embeddings job 4995396 (-M gpu)
  submitted. WHEN IT COMPLETES: sbatch -M smp --account=ishi runs/<run>/nameindex.sbatch (cross-cluster
  dependency is refused). It checks doc_id, then builds staging toponyms_rebuild-20261222t100000z
  (--no-panphon). Its end-of-run snapshot is EXPECTED to report failure (§83 step 2). Then: verify count
  and mapping, es -forcemerge to 2-4 segments, snapshot naming the concrete index, re-check live whg
  datasets, promote both aliases.
- 25 Dec 06:16 EST: embeddings 4995396 COMPLETED (76,221,435 in 80 min, no cache); name-index job 25215146 (-M smp,
  log logs/whg-name-index-25215146.out) submitted and running.
- 25 Dec ~10:10 EST: name index 25215146 COMPLETED: toponyms_rebuild-20261222t100000z, 76,221,435 docs, 0 errors,
  35,691,875 with ipa, no panphon_embedding. Force-merge of both rebuild indices to 3 segments started on staging.
  Live whg datasets re-compared: only whg:892 and whg:1381 differ (the known 86 unpublished); no dataset job since
  10 Dec. NEXT: python -m processing.promote_to_production --run-id rebuild-20261222T100000Z --manifest-path
  /vast/ishi/staged/runs/rebuild-20261222T100000Z.json --staging-host http://smp-n242:9201 (dry run, then
  --execute). It resolves the concrete {alias}_{run_id} names, so staging needs no toponyms alias.
- 25 Dec ~14:15 EST: PROMOTED. places -> places_rebuild-20261222t100000z (51,993,769), toponyms ->
  toponyms_rebuild-20261222t100000z (76,221,435), swapped atomically; gateway restarted on b8c3db5.
  Smoke: health green, symphonym v8 loaded, fuzzy/phonetic/dated/exact-containment/reconcile all answer.
  Field comparison old vs new: every drop is the year-0 "unknown" sentinel (chgis/dgsd root dates, chgis
  relation end dates) or empty legacy fields. Root timespans is now nested: query it with a nested query.
  ROLLBACK: repoint aliases to places_h3ccode-20260805t120000z and toponyms_v8-20260914t120000z
  (both still on prod; deleting them needs the user's yes). Staging job 25209841 stopped.
  NEXT: hard-link overlay rebuild, retile, aggregates + registry push; then close/verify #290 #364 #406.
- 25 Dec: hard-link build 12651249 (-M htc) submitted with --no-enforce-barrier (the barrier only lacks manifest
  entries for the 18 reused namespaces; all 26 final/places.parquet exist) and WITHOUT publishing. When done:
  compare per-source row counts with /ix1/ishi/hardlinks/hard_links.sqlite, then
  python -m processing.publish_hardlinks --run-id <run> --db-path /vast/ishi/hardlinks/hard_links_<run>.sqlite
  --marker-path runs/<run>.hardlink_ship.json --cutoff <harvest start from its log> --execute
- 25 Dec 16:21 EST: 12651249 FAILED at Phase 1B only (1A authority + TGN + LOC rows are in the DB; nothing
  published). Cause: CRC stg135 ~/.ssh/config `whg` still names the old London address 144.126.204.70, which
  now answers with a different host key. The server is at 157.230.49.27 (whg-nyc1; checked against the
  operator's known_hosts). Re-ran 1B only as job 12652587 with runs/<run>/replay_nyc.py (pinned host key,
  no config change). OPEN for the user: update the CRC ssh alias, or the next overlay build fails the same way.
  Also stale: scripts/switch_do_es_backend.py lines 283, 1015 carry the old address. Harvest cutoff to pass
  to publish_hardlinks: 2026-12-25T19:20:38.790619+00:00.
- 25 Dec 16:33 EST: hard-link overlay PUBLISHED (7,771,560 rows; previous kept as hard_links.sqlite.previous;
  live delta pruned 170). Replay job 12652587 OK. Checks: authority counts equal or slightly up vs 5 Sep;
  contributor closeMatch 2,038 -> 22,199 (selection widened 3 Dec, f44d4c4); 2,000 sampled wd-tgn exactMatch
  have both ends in live; 50 area pairs match on name+position (#259 hand-check: TGN record TYPES not yet
  compared, do that before closing); live /api/search returns the Germany and Paris pairs.
  NEXT: retile, aggregates + registry push; then close/verify #290 #364 #406 #259.
- 25 Dec ~17:00 EST: RETILE submitted, build only (nothing pushed): arrays 12652645/65/66/67/68 (27 gazetteer
  buckets, --no-deploy --points-drop-rate 1, output /ix1/ishi/data/tiles-rebuild-20261222). whg-* dataset
  buckets deliberately excluded (their own jobs keep them; rebuilding could restore a withdrawn one).
  Live-tile backup 12652669 -> /ix1/ishi/data/tiles-live-backup-20261225; geom-store count 12652670.
  NEXT: per-bucket gates of plan-tile-channels-166.md §4.3, then push (§4.4: rename for >200 MB,
  update_tileserver_config per bucket), §4.5 rollback from the backup.
- 25 Dec: closed #406, #290, #364, #259 after live checks (comments on each). #259: reporter's Ysyk-Köl ids
  have no Wikidata P1667; minor: gateway says "no representative point" for a point-only unlinked container.
  Source summaries (h3_coverage, temporal_extent) are already current from the stage chain; only the registry
  push remains (after tiles). Backup job resubmitted as 12652677.
- 25 Dec: with the user's yes, CRC stg135 ~/.ssh/config `whg` HostName -> 157.230.49.27 and the verified key
  added to known_hosts (backups *.bak-20261225); strict-checking connection OK. Resolves the OPEN item above
  (scripts/switch_do_es_backend.py still carries the old address).
- 25 Dec: CRC `whg` alias moved to the reserved IP 168.144.13.214 (user's yes; strict check OK).
  switch_do_es_backend.py old address replaced. The NYC1 droplet has no bare-metal ES.
- 25 Dec: retired the DO-local-search tooling (user's instruction): switch_do_es_backend.py, clone_do_indexes.py,
  es -do-* commands and their CLAUDE.md section. Recoverable from git history.
- 25 Dec: all 27 tile builds and the live backup (27 files match live) COMPLETED; build-log gates PASS.
  Verification job 12653573 (tileverify.py in the run dir: channels, coverage, newly-oversize tiles, fields
  lost vs backup) submitted. Push only after reading its report.
- 26 Dec: verification read. Coverage holes identical in live (regional layers); chgis -6,122 is the deliberate
  place#246 fix (longitude 0 placeholders); nl -37 is the withheld-footprint fix. wd: one new >500 kB tile
  (9/269/343). osm/osm_misc were bloated by --points-drop-rate 1 reaching label passes (live built without):
  REBUILDING them without it, job 12654211 (tiles_osm_nodrop.sbatch); do not push until re-compared.
  PUSH of the other 25 submitted: job 12654217 (push25.sbatch in the run dir; hash check at end of log).
  Rollback: plan-tile-channels-166.md §4.5 from /ix1/ishi/data/tiles-live-backup-20261225.
- 26 Dec: RETILE COMPLETE: all 27 gazetteer layers live, hashes match (jobs 12654217, 12654621).
  CORRECTION to the entry above: osm/osm_misc growth was NOT the --points-drop-rate flag; label passes always
  use --drop-rate 1 since 3893699 (place#166), and live osm predated it (rebuild job 12654211 was unnecessary).
  Named >500,000-byte exceptions, served whole (raw/gzip bytes, z/x/y TMS): osm 61 tiles (live had 5), worst
  7/61/86 2,603,189/816,286; osm_misc 13 (had 2), worst 6/30/43 1,236,911/498,033; wd one new, 9/269/343.
  Rollback: /ix1/ishi/data/tiles-live-backup-20261225 (§4.5).
  Registry push: whole-run barrier is over-strict (boundary_merge "missing" for non-OSM), so pushing per
  namespace; temporal_extent was stale for 23 namespaces (older than aat_enrich's final) - recomputing, job 12654281.
- 26 Dec: REGISTRY PUSH COMPLETE (job 12654706): all 27 namespaces (87 whg rows, matching the live index
  exactly) HTTP 200 on prod and dev. Plan step 3 (rebuild → tiles → registry) is DONE.
  NEXT: step 4, website-led issues. Still open from the rebuild: #249 remainder, #288 source_year field
  (needs whg3), historical vs astronomical years in search/app, dated OSM names, un CHN/VNM outline gap;
  rollback copies and old prod indices not yet deleted.
- 26 Dec: rebuild outcomes verified on the live index; closed #246 #258 #270 #389 #405; status comments on
  #249 #288 #305 #277 #372. 33 issues (#103 onwards) remain open under repo:indexing. CLAUDE.md index table and
  way-polygon warning updated.
  STEP 4 REMAINDER is website work (whg3, owned by another session): #334 #341 #342 #214 #403 #179 and the
  area-at-selection half of #277. Indexing-side still open: #249 mechanism 2 (audit), dated OSM names
  (name:-2007 need timespans), un CHN/VNM outline gap, #369 (convert historical years to astronomical, with the
  website switch).
- 26 Dec: with the user's yes, deleted places_h3ccode-20260805t120000z and toponyms_v8-20260914t120000z from
  prod (checked first: no alias, SUCCESS snapshots in prod_repo incl. prod-weekly-20261220). Health green,
  /vast free 269 GB (ES disk 73%). The 25 Dec alias-repoint ROLLBACK no longer applies: restore from snapshot.
  Still on /ix1, not deleted: rollback/staged-rebuild-20261222T100000Z (94 GB, only copy),
  data/tiles-live-backup-20261225 (4.9 GB), data/tiles-rebuild-20261222 (16 GB).
