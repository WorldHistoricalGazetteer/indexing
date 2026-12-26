# Checklist: what was not done in the December 2026 issue plan

Started 26 December 2026. Worked jointly by two sessions:
`xmas-reindex` (this repo) and `xmas-issues` (website repo, `whg3`).
Each session edits only its own repo. Tick a box only when the change is verified.
Companion record: `progress-issue-plan-2026-12.md`.

## Website work (`whg3`) — owner: `xmas-issues` unless said otherwise

- [ ] #334 v4 reconciliation pilot (no dataset had entered the lifecycle on 16 Nov)
- [ ] #341 publication and per-dataset indexing: website boxes ticked 26 Dec; open, since no v4 publish has run on prod
- [x] #342 leftovers: overlay replay checked (below); Stephen decided 26 Dec: do not release the `align_wdlocal` freeze; nothing more on the 21 links
- [x] #214 `confidence` presence, and `/suggest/entity` merging two score scales (on prod 26 Dec, issue closed)
- [x] #403 `namespaces_searched` derived from results on unrestricted queries (on prod 26 Dec, issue closed)
- [x] #179 website half: admin panel reads coverage from the gateway; retire `_contributed_coverage()` (on prod 26 Dec, issue closed)
- [x] #277 show a container's area when it is selected (website half) (on prod 26 Dec, issue closed)
- [x] #372 closed 26 Dec: removal verified; the backlog was published 3–4 Dec (42 datasets, from the job records)

## Indexing work — owner: `xmas-reindex`

- [x] #179 gateway coverage endpoint: design, build, deploy (live 26 Dec; `gateway/coverage.py`)
- [x] #249 audit done (`developer/toponym-audit-2026-12.md`); plain forms built (`processing/derived_names.py`, runs in `aat_enrich`)
- [ ] At the next full rebuild: the derived names go live; then have the dataset job add them too (`processing/local_dataset_job.py`)
- [x] Dated OSM/OHM names (`name:-2007` and similar) get their own timespans (code and tests; applies at the next extract)
- [x] China/Vietnam outline gap: measured 26 Dec and accepted. 2,867 places fall between the two
      geoBoundaries outlines (window 102–108°E, 21.2–23.6°N); only 32 are coded VN while nearer China.
      Filling it would mean inventing boundary geometry.
- [x] Hard-link publish pruned live links that never reached the overlay (found 26 Dec; fixed 2f7f1a8)
- [x] #342 migrated Links: cause was core datasets; 149 of 170 now served (037693b)
- [x] #342: the 21 unserved Links were withdrawn on prod (Stephen's decision, reported by `xmas-issues` 26 Dec);
      active migrated Links 149, matching what is served. Legacy `close_matches`/`place_link` rows into core
      datasets are still dropped
- [x] Search date filter reads geometry and place dates as well as name dates (deployed 26 Dec, b987604)
- [x] #372 live removal test (whg:1815): publish, withdraw and delete all verified 26 Dec
- [x] Retraction deletes names nothing else attests (39febbf); the three test names deleted
- [x] Dataset job indexed a stale download (1 of 3 on whg:1815): website cache fixed, on prod 2963753a0
- [x] #369 historical sources (wd, pl, tgn, tm) converted to astronomical years: live since the 25 Dec rebuild (checked 26 Dec)
- [x] #369 numbering established: CHGIS and Cliopatria historical; contributed data historical wherever testable; OSM has no stated convention (21 records)
- [x] #369 `chgis` and `clio` converted to astronomical years with the website (26 Dec, live)
- [x] #369 contributed data converted to astronomical years, website database, live index and tiles; delimited uploads now stored as ISO (26 Dec, live)
- [ ] At the next full rebuild: `chgis` and `clio` must be re-extracted; only their `final/` staged files were converted

## Needs both

- [x] #288 `source_year` live on prod 26 Dec (kain_par 1851, un 2025, nl 2026); the documentation table can now show it
- [x] #305 identifiers are URIs in the live `places` index (26 Dec); API docs updated
- [ ] #305 remainder: `types.label` still names the vocabulary; categories with no vocabulary keep their old identifier
- [x] #369 website side on prod 26 Dec (`xmas-issues`); search edges verified

## Not in scope here

Rollback files on `/ix1` (rollback set 94 GB, tile backup 4.9 GB, tile build 16 GB):
kept for now; deleting them needs Stephen's yes.
