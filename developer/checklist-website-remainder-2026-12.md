# Checklist: what was not done in the December 2026 issue plan

Started 26 December 2026. Worked jointly by two sessions:
`xmas-reindex` (this repo) and `xmas-issues` (website repo, `whg3`).
Each session edits only its own repo. Tick a box only when the change is verified.
Companion record: `progress-issue-plan-2026-12.md`.

## Website work (`whg3`) — owner: `xmas-issues` unless said otherwise

- [ ] #334 v4 reconciliation pilot (no dataset had entered the lifecycle on 16 Nov)
- [ ] #341 publication and per-dataset indexing: website boxes ticked 26 Dec; open, since no v4 publish has run on prod
- [ ] #342 legacy link migration leftovers: overlay replay checked (below); Stephen to decide the `align_wdlocal` freeze release and the repair offer to an owner
- [x] #214 `confidence` presence, and `/suggest/entity` merging two score scales (on prod 26 Dec, issue closed)
- [x] #403 `namespaces_searched` derived from results on unrestricted queries (on prod 26 Dec, issue closed)
- [x] #179 website half: admin panel reads coverage from the gateway; retire `_contributed_coverage()` (on prod 26 Dec, issue closed)
- [x] #277 show a container's area when it is selected (website half) (on prod 26 Dec, issue closed)
- [ ] #372 deployed to prod; tileset side checked; live removal test needs Stephen (public throwaway dataset)

## Indexing work — owner: `xmas-reindex`

- [x] #179 gateway coverage endpoint: design, build, deploy (live 26 Dec; `gateway/coverage.py`)
- [ ] #249 mechanism 2: editorial-notation audit of names
- [x] Dated OSM/OHM names (`name:-2007` and similar) get their own timespans (code and tests; applies at the next extract)
- [x] China/Vietnam outline gap: measured 26 Dec and accepted. 2,867 places fall between the two
      geoBoundaries outlines (window 102–108°E, 21.2–23.6°N); only 32 are coded VN while nearer China.
      Filling it would mean inventing boundary geometry.
- [x] Hard-link publish pruned live links that never reached the overlay (found 26 Dec; fixed 2f7f1a8)
- [x] #342 migrated Links: cause was core datasets; 149 of 170 now served (037693b)
- [ ] #342: 21 Links into core datasets 20 and 1212 (own ids) need Stephen's decision; legacy
      `close_matches`/`place_link` rows into core datasets are still dropped
- [x] Search date filter reads geometry and place dates as well as name dates (deployed 26 Dec, b987604)
- [ ] #372 live removal test (whg:1815): withdrawal checked 26 Dec (search and tiles clean; suggest fixed, 2b5b2a3); awaiting delete
- [ ] Retraction leaves unattested name documents in `toponyms`; deleting them needs Stephen's yes
- [ ] Dataset job indexed a stale download (1 of 3 on whg:1815): cause is the website download cache; `xmas-issues` fixing
- [ ] #369 convert historical years to astronomical (must switch together with the website)

## Needs both

- [ ] #288 `source_year` (needs a website registry field first)
- [ ] #305 breaking switch
- [ ] #369 website side of the year convention

## Not in scope here

Rollback files on `/ix1` (rollback set 94 GB, tile backup 4.9 GB, tile build 16 GB):
kept for now; deleting them needs Stephen's yes.
