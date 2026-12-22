# Audit — the July/August re-ingestion, what landed and what is left

**Written 2026-08-31.** Everything below was measured today against the live
indices, the live geom store, the live tileserver and the deployed tilesets —
never against a manifest status or a plan's own claim. Sources audited:
`plan-temporal-model.md` §10, `plan-atlas-data-architecture.md` §8,
`HANDOVER-2026-08-09-geom-store.md`.

> ✅ **SWEPT 2 Sep 2026 — summary AND body.** Written 31 Aug and cited as
> authoritative by CLAUDE.md and by `plan-completion-2026-08-31.md`, this
> document had gone stale in **both** directions. Corrected: the one-line
> summary; **§3.1 preconditions 1 and 2** (both refuted — the section CLAUDE.md
> marks required reading before any retile); **§3.4** (`un` resolved); the
> `gn`/`wd`/`nl` stub claims (restored by 2.5); and the `whg` store gap (fixed
> in 2.3). **Checked and deliberately NOT changed** — still true: the nine
> boundary layers deployed as points (store coverage ≠ tileset contents);
> `toponyms-temporal-…db` lacking `ipa`/`panphon_features` (2.6 has not run);
> `og`'s wd-link fallback contributing 0; Symphonym at 100%.
>
> *(This replaces a "read as of 31 Aug unless a line says otherwise" banner.
> That was a disclaimer, not a schedule — it asserted nothing testable and so
> could never fail, which is this campaign's own "a comment cannot fail" in
> documentation form. The sweep it stood in for has now been done.)*

**One-line summary:** the re-ingestion is complete in production, and ~~correct~~
**was NOT wholly correct — see the 2 Sep correction below.** The *publication*
half is also not: a partial retile on 7 August ran against the geom store while
it was destroyed, and **nine gazetteer boundary layers are on the live map today
as points with no polygons** (still true — the geom store now holds all nine
layers' geometries, 62,603 of them, but **the deployed tilesets are unchanged
until S5 retiles**; store coverage and tileset contents are different claims).
~~A second, unrelated defect turned up while verifying that one: the gateway
answers an *unresolvable* containment scope globally instead of failing
closed (§2b).~~ ✅ **FIXED 31 Aug — `4286a0f`, "a scope that cannot be applied
must not answer globally", deployed and verified on prod the same day
(`ScopeInfo` / `mark_scope_degraded` in `gateway/spatial.py`). §2b's body still
reads as outstanding work; it is not.**

🛑 **2 Sep correction to "correct in production".** It was not. Production was
serving **hull-derived `h3_cover`s** for two namespaces — `clio` 3,522 of 15,683
(22.5%) and `whg` 1,746 of 2,565 (68.1%), **5,268 geometries**, both censused
rather than estimated. Their covers were written by
`h3ccode-20260805T120000Z`, *the run behind the live index*, so unlike `un`'s
they shipped. **79% of the damage was UNDER-covering**, i.e. `containment=fuzzy`
silently omitting places that should have matched. ✅ **Remediated the same day**
(§2.11 of the plan): 5,268 `_bulk` updates, 0 errors, re-census **0 defective of
18,248 examined**. Two things it did not fix remain open there: 248 `whg`
`point`-class geometries whose `geom_class` may be wrong, and a stale top-level
`h3_cover` that nothing reads.

---

## 1. Completed — verified today

| area | evidence |
|---|---|
| `places` rebuilt and promoted | alias `places` → `places_h3ccode-20260805t120000z`, 51,187,900 docs — exactly the 6 Aug figure |
| `toponyms` rebuilt and promoted | alias `toponyms` → `toponyms_temporal-20260731t160000z`, 72,703,741 docs |
| **Symphonym embeddings** | **72,703,741 / 72,703,741 = 100.0%** — no backfill outstanding. Sampled `ukhc` names added on 20 Aug: real 128-d int8 vectors (112/128 non-zero), so the names-only refresh path embeds correctly too |
| ccodes | 49,731,096 (97.15%, was 73.90%) |
| AAT types on places | ~~51,014,923 (99.7%)~~ **WRONG** (place#402): that counted documents with *any* type. `aat_ids` were on ~6% until the 22 Dec 2026 re-run; see `aat-typing-status.md` |
| `gn` alternate names (the `update_merge` loss) | recovered — `gn:2643743` (London) carries 185 toponyms; 17,210,516 toponyms attest `gn` |
| `wd` links / geoshapes | 3,093,094 docs with links; 51,094 areal geometries |
| toponyms infix-ngram mapping (place#127) | retained through the rebuild — `name.{keyword,ngram,prefix,raw}` |
| hard-link overlay | `/ix1/ishi/hardlinks/hard_links.sqlite`, 1.33 GB, 6 Aug — the 7.6 M-row rebuild is published |
| registry inventory + licences | pushed 6 Aug (67/67 batches prod + dev, 26 licences verified) |
| old index generations | `places_postbarrier-20260502…` and `toponyms_ngram-20260722` **deleted** — the ~75 GB reclaim happened |
| geom store | live at `/vast/ishi/geom`, **11,758,768** rows in `index.sqlite`, two backups on `/ix1`. Holds every polygon the affected tilesets need (see §2) |
| retile #1 + `tileboss` style | 27 tilesets deployed 7 Aug; deployed `style.json` carries the `["has","label"]` filter on 10/10 label layers, matching `tileboss` `origin/production` |

The user's two specific worries are therefore both closed: **the Symphonym
backfill is done**, and **tilesets were regenerated** — but see §2 for how.

---

## 2. ⚠️ THE MAIN DEFECT — nine boundary layers are points on the live map

The 7 August retile happened in **two waves**, and the second ran after the geom
store had been destroyed:

* **Wave 1** (deployed 11:02–11:09) — `osm`, `osm_misc`, `ohm`, `gn`, `wd`,
  `tgn`, `nl`, `un`. Healthy store, polygons intact, label anchors present.
  Built *before* `c5c209c`, so they carry the **old collapsed temporal stamps**
  and no `start_def` / `end_def`.
* **Wave 2** (deployed 16:35–16:37) — the 19 per-namespace gazetteer buckets,
  rebuilt to pick up `c5c209c`. Their job logs read
  `geom-store: opened /vast/ishi/geom/index.sqlite (2 entries, sqlite backend)`
  and every bucket streamed `poly=0`. `ohm` failed outright
  (`ERROR: no tileset produced`), `osm` / `osm_misc` / `tgn` were cancelled at
  12:37:55 — but the gazetteer buckets "succeeded" and were deployed.

Decoded from the deployed `.mbtiles` today (first 60 tiles each):

| tileset | polygons before | polygons now |
|---|---:|---:|
| `clio` | 12,704 | **0** |
| `kain_par` | ~23,177 | **0** |
| `po` | 7,815 | **0** |
| `vob_lgd` | 9,765 | **0** |
| `vob_rd` | 4,418 | **0** |
| `hgis` | 892 | **0** |
| `vob_rc` | 385 | **0** |
| `vob_cty` | 369 | **0** |
| `ukhc` | 92 | **0** |

(`un` and `nl` still render polygons — wave 1. `alc`, `chgis`, `dgsd`, `dp`,
`gb`, `iv`, `ofs`, `og`, `pl`, `tm`, `gn`, `tgn` are point gazetteers and lost
nothing.)

The same emptiness cost wave 2 its label anchors, so **place#159 phase 2 is not
actually deployed** either, despite the plan recording all 27 rebuilt with
anchors — the verification only sampled `ohm`.

**The geom store now holds all of it** (`clio` 15,690, `kain_par` 23,177,
`po` 7,815, `vob_lgd` 9,765, `vob_rd` 4,418, `hgis` 892, `vob_rc` 385,
`vob_cty` 369, `ukhc` 92), so a retile fixes it with no re-extraction.

---

## 2b. Second defect, found in passing — an unresolvable scope answers unscoped

Not a rebuild fault; a gateway one, and a silent-wrong-answer class. `CLAUDE.md`
and place#144 both state that a scope which cannot be applied **fails closed**,
and that the response's `scope` object records what was applied. Neither holds:

```
POST /api/search {"query":"Paris","contained_in":["un:not_a_real_place"],
                  "containment":"fuzzy","relation":"intersects"}
  → scope: null | 3 hits — Paris (TR), Paris (GA), Paris (GA)
```

A client with a typo'd or stale place id gets a confident *global* answer that
looks scoped. The containment engine itself is fine — the same request with the
real id returns correctly:

```
POST /api/search {"query":"Paris","contained_in":["un:fra"], …}
  → 1 hit, tgn:8723013, ccodes ["FR"]
```

Note `scope` is `null` in **both** responses, so even the successful case fails
to report what it applied. Two things to fix: fail closed when
`resolve_region` returns nothing for every requested id, and populate `scope`.

(Checked while testing whether the store's missing `un` polygons had broken
country-scoped search. They have not — `resolve_region` borrows a `sameAs`
co-referent's polygon, so `un:fra` scopes correctly today. That is the only
reason `un`'s absence from the store is invisible to search.)

> ⚠️ **That parenthesis is wrong, and was corrected by measurement on 31 August
> (S2, step 2.1).** It is true of `containment=fuzzy`, which works off the
> `h3_cover` in ES and never opens the store. `containment=exact` is a different
> path, and `apply_containment`'s own docstring says what it does: *"if the
> region geometry could not be loaded, exact silently degrades to the fuzzy
> test."* So for as long as the store lacked `un`, **every country-scoped exact
> query was answering fuzzily** — live and wrong, not latent.
>
> The same request before the merge and after the gateway restart:
>
> ```
> contained_in:["un:fra"], containment=fuzzy -> 15 hits   (both times)
> contained_in:["un:fra"], containment=exact -> 15 hits   BEFORE  <- identical to fuzzy
>                                            ->  4 hits   AFTER
> ```
>
> The 11 that dropped are Swiss-only (`wd:Q71 Geneva ['CH']`, `gn:2660646`,
> `tgn:7007279` …); the 4 that survive are exactly the `['CH','FR']` cross-border
> features that really do intersect France — so the post-merge answer is the
> correct one, not merely a different one. Both responses reported
> `scope: {applied: true, mode: "polygon"}` throughout: nothing in the API ever
> said the constraint had been weakened.
>
> This is the same shape of fault as §2's retile — a component reporting success
> for work it had not done — and it generalises past `un`. **A namespace whose
> geometries are missing from the store does not fail exact containment; it
> quietly downgrades it.** The `whg` case S3 found on the same day is the same
> class: 2,320 areal and linear shapes that never reached the store, so any
> `contained_in` scoped to a contributed dataset degraded identically. ✅
> **FIXED inside 2.3 — the `whg` store went 0 → 9,849 keys**, and
> `whg-places.py` no longer passes `geom_key` without `configure_module_writer`. So "which
> namespaces claim `has_geom` but hold no store keys" is a **search-correctness**
> question, not only a tile-generation one.

---

## 3. What remains — by area (see §4 for the sequenced plan)

### 3.1 Retile all 27 buckets — one operation, fixes §2 and the deferred work

```bash
python -m processing.submit_tiles_slurm --run-id h3ccode-20260805T120000Z
```

It settles four things at once: restores the nine lost boundary layers; gives
the eight wave-1 buckets the `start_def`/`end_def` props they lack (the reason
the Atlas date filter is still switched off); publishes the label anchors; and
puts `clio`'s 2,986 newly-addressable polygons on the map for the first time
(§3 of the 9 Aug handover — a visible change to that layer, worth a look).

Three preconditions, all of them traps:

1. ~~**⚠️ EXCLUDE `un`, or restore its geometries first.** The store holds
   **0** `un` geometries~~ ✅ **RESOLVED 31 Aug — DO NOT EXCLUDE `un`.** The
   store holds all **247** (job 11074309; `index.sqlite` `un:` keys = 247 =
   the full corpus; bounds delta 0.0 against the live index; re-verified 2 Sep).
   **`un` is no longer a retile blocker.** The rule the trap encoded still
   stands: **a tile job that reports success is not evidence it read any
   geometry** — check the store's per-namespace key count before retiling any
   boundary layer.
2. ~~**Set `TILE_ES_DOC_NAMESPACES=gn,wd`** — their staged trees are still test
   stubs (6.5 KB / 14 KB)~~ ❌ **WITHDRAWN — this does not do what the
   precondition assumes, and the premise is gone.** `submit_tiles_slurm` **never
   consults** the variable (verified: it appears only in `generate_tiles.py:951`
   and `settings.py:158`), so it **cannot make an ineligible bucket eligible** —
   eligibility gates on `final/` regardless. And the stubs were restored by 2.5:
   `gn` 13,454,817 / `wd` 11,459,393 / `nl` 4,363, delta 0.
3. **Assert a non-zero polygon count per bucket before deploying**, and restart
   the tileserver promptly afterwards (it holds descriptors on the old inodes;
   last push hit 99% disk. It is at 83% / 8.5 GB free now).

### 3.2 whg3 — the two-mode `setFilter` on the map layers

The last client-side piece of place#176; a few lines, spelled out in the issue.
Pointless before 3.1, since the props it filters on only exist afterwards.

### 3.3 Re-ingest the `whg` namespace — its place ids disagree with the website

`f835b26` (18 Aug) mints `whg:<dataset>:<src_id>`; production was indexed on
6 Aug and still carries `whg:<dataset>:<WHG place key>`. Confirmed against the
v3 clone: prod holds `whg:1052:6954931`, whose `src_id` is `8`. So WHG's own
reconciliation service and the index name the same place differently — which is
what the commit was written to stop. ~229 k docs, one namespace.

Measured while planning the re-ingest: the id is also a join key in the hard-link
overlay, where **10,732 of 13,466 distinct `whg:` endpoints (79.7%) already
dangle** — `clustering/harvest/contributor_replay.py` mints ids for datasets that
ingestion never accepted (89 referenced, 48 in the index). Both problems are
handled by the emitted id map in `plan-completion-2026-08-31.md` §2.3.

### ✅ 3.4 `un` — RESOLVED 31 Aug (was: still awaiting SG's decision)

~~Unchanged from the 9 Aug handover §2: 247 geometries absent from the store,
untouched because of the geoBoundaries-vs-BNDA question. Now blocks a clean
retile (§3.1 precondition 1), so it is no longer cost-free to defer.~~ ✅ **SG
decided and it ran: job 11074309, all 247 merged, 247/247 resolved from the
store, bounds delta 0.0, `repr_point` outside its polygon 0. `un` no longer
blocks the retile.** The source question was already settled in code —
`un-countries.py` takes identifiers/names/timespans from BNDA and overrides the
polygon with geoBoundaries HPSC where it has one.

### 3.5 Housekeeping — ~145 GB, no risk

| item | size | note |
|---|---:|---|
| `/ix1/ishi/DELETABLE-AFTER-2026-08-31--geom-broken` | **57 GB** | SG asked for this "as soon as practical"; the name's deadline is **today** |
| `/vast/ishi/geom_rebuild/staging` + `staging_pending` | 22 GB | redundant since the merge |
| ~~`/vast/ishi/tiles-verify`~~ **`/ix1/ishi/data/tile-band-fixtures`** | ~~17 GB~~ **8.87 GB** | **Moved 3 Sep 2026.** The 29 band `.geojsonl` only — the 38 `.mbtiles`, 10 journals and 4 scripts were released (9.2 GB). ⚠️ **8 of the 29 are zero bytes**, so 21 files carry content |
| `/ix1/ishi/data/tiles/_step0` | 2.7 GB | place#160 diagnostic; keep until 3.1 verifies, then delete |
| stale `*.geojsonl` in `/ix1/ishi/data/tiles` | ~20 GB | incl. `osm_admin.*` from the May 2025 pre-rename era |
| `places_temporal-20260731t160000z` | 23 GB | the rollback index; retire once 3.1 is verified |

### 3.6 Pipeline debt — before the *next* rebuild, not before the retile

* **Fault 12 is still unfixed in code.** `submit_ccode_slurm._mark_un_skipped`
  still only marks `un`'s ccode stages `skipped`; nothing regenerates `final/`
  from `h3_merged`, so `un` will again index a stale `h3_cover`. It was fixed by
  hand for this run only. (Fault 13, the wall-time floors, **is** committed.)
* ✅ **RESOLVED by 2.5 — restored to `gn` 13,454,817 / `wd` 11,459,393 / `nl`
  4,363, delta 0 against prod.** ~~**`gn` / `wd` staged trees are stubs** (6.5 KB
  / 14 KB — in fact **one row each**), collateral from the `unittest discover`
  accident, **and `nl` is missing entirely**~~ ⚠️ *(Data restored; **stage depth**
  is a separate question — see the plan's 2.5 for what that does and does not
  unblock.)* Original text retained for the diagnosis: — no directory at all, against 4,363 `nl` places in prod (S4's
  census, 31 Aug). `nl` **belongs with this accident after all** — I first
  recorded it as older, on the 9 August handover's "already missing before any of
  this", then found the tile log `tiles-ns-10756173_*.out` of **2026-08-07T01:21**
  reading `nl → nl: 4,363 features` from a staged tree that has since vanished.
  The builder reads staging, and `TILE_ES_DOC_NAMESPACES` did not exist until
  8 August, so `staged/nl` was intact on 7 August. Together they mean a staged-corpus read today sees **26,269,329 of
  51,188,772 places, 51.3%**, and reports success.

  **The blast radius is bounded, and now measured** (S4, 31 Aug): comparing the
  pre-restore staged census against the live index per namespace, **24 of the 27
  match exactly** — not approximately, equal — from `osm` at 20,622,228 down to
  `vob_rc` at 55. Only `gn`, `wd` and `nl` are damaged, so nothing else went
  quiet on 7 August. Worth establishing rather than assuming, once the accident
  turned out to have taken `nl` too. `wd`'s re-run extract exists at
  `/vast/ishi/staged_geomrebuild/wd` (9.7 GB) and can be promoted rather than
  re-run; `gn` needs a re-extract. Staging is the pipeline's canonical input, so
  the next rebuild regresses both without this.
* **`toponyms-temporal-20260731T160000Z.db` has no `ipa` / `panphon_features`** —
  ⚠️ **not because stage 1 timed out.** This audit inherited that from
  `plan-temporal-model.md` §10 without checking it, and S4 measured it on 31 Aug:
  the columns are skipped **by design**. The preserved sbatch ends
  `--training-namespaces _none_`, an unmatched sentinel `submit_batch9_slurm`
  passes by default unless `--for-retrain` is given (`ef31016`, 2 May: *"IPA +
  PanPhon are training-only artefacts"*). Both stage-1 jobs COMPLETED inside a
  3:41 wall; the 12 h TIMEOUT was a *separate* job, `whg-toponyms-rerun` on
  4 August, a backfill that reached 87.7% before being killed. Nothing in the
  search stack reads these columns; the next **Symphonym training** run does.
  Allow ~9 h and raise the wall — for the rerun's reason, not stage 1's.
* `geom_store --merge` still has no prune step for keys absent from the current
  corpus, and `authorities/backfill_admin_levels.py` still has its broken
  `BOUNDARIES_INDEX` import.

### 3.7 Data residuals — recorded, none blocking

* **`og`'s 251 of 6,260 geometries is the sources' ceiling, not a fault**
  (measured after the first draft of this audit said otherwise). The extract log
  reads `ofs point index: 16,296 places → 1,123 admin keys`, so the ofs input was
  complete; og simply has 6,260 admin units and ofs attests only 1,123 of them,
  and a hull can only be computed where settlements attest the unit. The `wd`
  fallback contributed **0** because **no og doc carries a wd link at all**
  (0 / 6,260 in the staged extract) — so raising og's coverage is a *reconciliation*
  task (establish og↔wd links), not a pipeline fix. Its 3.9% ccode coverage is a
  consequence, not an independent problem.
* **The 2,569 `has_geom=false` docs are now diagnosed** (31 Aug, by S3 and
  confirmed here) — they are not a diffuse "incomplete ingestion" tail but two
  named authority bugs, and the geometry was **never written, not lost**:

  | | area | line | cause |
  |---|---:|---:|---|
  | `whg` | 1,248 | 1,072 | `whg-places.py` passes `geom_key` to `enrich_geometry` but never calls `configure_module_writer`, and `enrich_geometry` writes only when a module writer is configured. **Fixed inside 2.3** |
  | `og` | 249 | 0 | `ottgaz-places.py` calls `enrich_geometry(geo, timespans=ts)` with **no `geom_key` at all**, so its computed hulls are never keyed for the store. Not yet fixed |
  | corpus | 1,497 | 1,072 | those two are the whole of it |

  Consequence beyond the count: a polygon in neither the store nor the index is
  unservable and untileable, so `og`'s 249 hulls cannot render even where they
  exist. Plus 1 areal doc with no `h3_cover`, unrelated.

  The check that generalises: `grep -L configure_module_writer` across the
  authorities that compute areal geometry. 14 configure a writer; `ottgaz` is the
  one that computes geometry and does not.
* Out of this campaign's scope but still the standing tail: AAT coverage
  4,436/15,448 = 28.7% (place#142), and the legacy per-dataset contributed
  tilesets (`whg-*.mbtiles`, 23 July) awaiting migration
  (`plan-outstanding-2026-07.md` §8).

---

## 3b. One staged-tree oddity, recorded because it is invisible unless you list the directory

**`ukhc` is the only namespace whose `final/` is JSONL-only** (S8, 31 Aug;
confirmed unique across all 27):

```
staged/ukhc/final/   places.jsonl 502,597 (20 Aug)   places.jsonl.bak 392,614
                     places.parquet.stale 141,445 (5 Aug)   ← renamed, not rebuilt
staged/ukhc/extract/ places.jsonl 477,585 (20 Aug)   places.jsonl.pre204 179,100
```

That is the signature of the place#204 county-name-variants refresh: the JSONL was
regenerated and the Parquet deliberately marked `.stale` rather than rebuilt — a
defensible defensive act, since a stale Parquet that still *looked* current would
be the more dangerous artefact.

⚠️ **The sizes above carry NO staleness signal — do not read a ratio into them**
(S5, 31 Aug). Parquet is columnar and compressed and is *always* far smaller than
the same data as JSONL. Two independent controls: `ukhc`'s own `h3_merged` is
507,010 JSONL against 141,417 Parquet **for identical data**, and `clio`'s `final`
is 218,721,276 against 62,947,999 — both ≈28%, from encoding alone. So
141,445-vs-502,597 is unremarkable. What establishes staleness here is the
**timestamp** (5 Aug against 20 Aug) and the deliberate rename, which are
sufficient on their own. Recorded because a size-ratio heuristic written into an
audit will be reused, and this one would false-positive on every correctly built
Parquet in the corpus. (Read the other way it is mildly useful: a Parquet that is
*not* ≈28% of its JSONL is worth a look.)

⚠️ **Latent hazard — a superseded artefact renamed in place still sits inside the
resolver's search path** (S5). `places.parquet.stale` is one `mv` from outranking
the correct JSONL, because every chain prefers Parquet within a stage; restoring
it would silently serve pre-place#204 `ukhc` and lose the 1,109 county name
variants, with no error anywhere. The realistic trigger is a tidy-up — someone
reads `.stale` as an accidental rename and "fixes" it. The same applies to
`places.jsonl.bak` and `extract/places.jsonl.pre204`. **Superseded artefacts
should be moved OUT of stage directories rather than renamed within them**,
precisely because the preference order makes a same-directory rename dangerous.
Housekeeping for after 2.7 — nobody should touch these while S8's chain runs.

⚠️ **I first wrote "currently harmless — every consumer that matters falls back".
That was WRONG, and the way it was wrong is the point.** I reached it from a
`grep … | head -10` over `places.parquet`. Re-run uncapped, there are **71**
references, and two consumers outside my truncated window do **not** fall back:

* **`backfill_uncoded_ccodes`** — `_iter_final` requires `final/places.parquet`
  and silently `return`s when it is absent, yielding nothing. Worse, its default
  namespace discovery `_namespaces()` filters on
  `(p / "final" / "places.parquet").exists()`. So **`ukhc` is silently excluded
  from the un-BNDA ccode backfill entirely** — both undiscovered by default and,
  if named explicitly, contributing zero rows. No error either way.
* **`staging_orchestrator`** inventory (`:748`) sets `final_path` from
  `final/places.parquet` alone, so it reports `ukhc` as having **no final stage**,
  which is false.

The consumers I *did* check do fall back and my statement about them holds —
`_staged_namespace_source` in all five copies, `ccode_merge._iter_source_docs`,
and `submit_tiles_slurm._eligible_buckets`, so **the retile is genuinely
unaffected**. But "every consumer that matters" was a universal claim drawn from
a listing I had truncated myself, which is precisely the error S8 made about
`antimeridian` an hour earlier and which I then explained back to it. **A capped
output can support "X exists"; it can never support "X does not exist".**

**Recommended fix, after 2.7:** regenerate `ukhc`'s `final/places.parquet` from
its current JSONL (`write_parquet_from_jsonl`), which removes the anomaly rather
than documenting it. Not during — nobody touches staged files while S8's chain
runs.

What it leaves is a divergence nobody would see: `ukhc` is the one bucket reading
from JSONL at `final` depth while the other 26 read Parquet. Worth knowing before
the retile, and worth knowing if a future consumer is ever written that assumes
Parquet without a fallback.

---

## 4. Ordered plan

See **[`plan-completion-2026-08-31.md`](plan-completion-2026-08-31.md)** — the
sequenced version of §3, ordered on SG's steer of 31 August: *the tilesets are
consumed only by the Beta-gated Atlas UI, so getting everything updated properly
and stable comes first, and the retile comes last.*
