# CLAUDE.md — Agent Briefing for WHG Indexing Repository

> **Repository:** `WorldHistoricalGazetteer/indexing`
> **Last updated:** 3 September 2026

---

## ✅ READ FIRST — the completion campaign is CLOSED (3 September 2026)

🛑 **Everything in this block is a RECORD, not live work.** It was written as
work-in-progress on 31 August and the work finished on 3 September: the retile,
the `h3_cover` remediation, the MultiPoint and point-class covers, the field
cleanup, the water tileset rebuild, both cleanup rows and the corpus
fallback-free census are all complete and verified.

⚠️ **The individual ⚠️/🛑 markers below are PRESERVED DELIBERATELY** — the traps,
failure modes and prohibitions still apply to future work. **But do not read any
of them as describing something outstanding today.** A heading is a status claim
about everything beneath it, and this one stood three days stale over a block
every session reads first.

**[`developer/HANDOVER-2026-08-31-rebuild-audit.md`](developer/HANDOVER-2026-08-31-rebuild-audit.md)**

✅ **FOUND AND FIXED 2 Sep — no live `h3_cover` defect remains.** For most of
2 Sep production *was* serving hull-derived covers: `clio` 3,522 of 15,683
(22.5%) and `whg` 1,746 of 2,565 (68.1%), **5,268 geometries**, written by
`h3ccode-20260805T120000Z` — the run behind the live index — so unlike `un`'s
they shipped. **79% of the damage was UNDER-covering**, i.e. `containment=fuzzy`
silently omitting places that should have matched: a false negative nobody
reports. **Remediated the same day** (§2.11): 5,268 `_bulk` updates, 0 errors,
re-census **0 defective of 18,248 examined** — the whole frame, so no regression
among the 12,980 already correct. Rollback retained at
`/vast/ishi/elastic/logs/s9_rollback_geometries.json`.

✅ **The 248 `whg` `point`-class geometries are CLOSED** (audited 3 Sep):
**0 of 213,081** point-class `whg` geometries carry a cover of more than one
cell, with two positive controls whose answers were known in advance. And
`geom_class` was never wrong — `helpers.py:1053` folds `Point` **and**
`MultiPoint` → `"point"` deliberately, and a MultiPoint genuinely is not areal.

✅ **FIXED 3 Sep (`760ffba`, 340 docs, 0 errors), and the count was 295 not 248** —
the rollback could not see features that never had a correct cover to lose. The
reasoning below is retained because it is the value; the status line was not.
~~🛑 But the audit found the MIRROR defect, which is live: 248 `whg` features
whose `h3_cover` was shrunk to a single cell by 2.11.** All 7,529 `whg`
point-class geometries with a stored geometry are MultiPoints carrying
single-cell covers; **546 have real extent, and the rollback comparison splits
those cleanly**:

* **248 — ACTIONABLE, caused by 2.11.** Found in the retained rollback, and
  **248 of 248 were shrunk**, no exceptions: `whg:1361:9` (Danube) went
  **1,230 cells → 1**, `whg:1381:18` (Silk Roads corridor, 46.27° of longitude)
  **892 → 1**. Since `h3_cover` drives `containment=fuzzy`, **a fuzzy scope over
  Austria, Hungary or Germany no longer returns the Danube** — a recall failure
  invisible to any count, because the field is present and populated.
* **298 — NOT a defect, no action.** Absent from the rollback, so untouched by
  2.11, and a 1-cell cover is *correct* for them: the widest spans **0.02°**
  (~2 km), inside one cell at the resolutions in use.
* **233 `wd` — pre-existing, marginal.** The corpus-wide sweep (3 Sep) found
  MultiPoints in only **two** of 27 namespaces: `whg` 7,529 and `wd` 1,170,
  **all other 25 exactly zero** (namespace agg summing to 51,187,900, the live
  total, so the zeros are real and not missing data). Of `wd`'s 1,170, 233 have
  real extent — but the **widest spans 0.09° (~10 km)** against `whg`'s 46.27°,
  and `h3_centroid` is r7 (~1.2 km/cell), so `wd`'s worst case is under-covered
  by ~8 cells where `whg`'s is under-covered by four orders of magnitude more.
  `wd` was never in 2.11's rollback, so these were always 1-cell: **not caused,
  and worth including only because the fix is the same code path.**

⚠️ **Why 25 namespaces are clean — a zero with a mechanism.** `enrich_geometry`
sets `has_geom=true` only when a non-bare-`Point` geometry reaches the store, so
"point-class **with** storage" *is* the MultiPoint set by construction. An
authority emitting one coordinate per place produces bare `Point`s and never
enters this population. Only contributed LPF (`whg`) and Wikidata's multiple
coordinate statements (`wd`) emit multi-coordinate point features.

Mechanism: `select_h3_cover_geometry` returns non-polygonal geometry unchanged,
so a MultiPoint never reaches the areal path and `compute_h3_fields` yields the
single centroid cell whatever the extent.

🛑 **The fix is NOT to restore the rollback values.** Those covers were
**hull-derived** — precisely what 2.11 was correctly built to remove — so
restoring them reinstates the over-coverage defect to cure the under-coverage
one. **2.11 was right to change them and wrong about what to change them to.**
The proposed fix is to cover a MultiPoint's **member cells** (one cell per
member point), *not* its hull: the Silk Roads hull is a 46°-wide swath across
Asia the corridor never touches, which is over-coverage arriving by a new door.
Member cells cover where the place is and nowhere else. `geom_class` stays
`point`, so these remain findable *within* a scope and can never *define* one —
the two fields are independent by design.

✅ **DONE 3 Sep — fix `760ffba`, backfill 340 docs, 0 errors.**

🛑 **The fix was NOT where this document said it was, and the wrong location was
independently "confirmed" before being found wrong.** This entry named
`select_h3_cover_geometry` (`helpers.py:652`), and a second session verified that
it does return a MultiPoint unchanged — **true, and not the defect.** Passing a
MultiPoint through is *correct*; the flattening is downstream in
**`compute_h3_fields`**, which branches on Point / Polygon / LineString /
GeometryCollection and let MultiPoint fall to `return centroid_cell,
[centroid_cell]`. The fix is a new MultiPoint branch there;
`select_h3_cover_geometry` needed **no change at all**.
⚠️ **Verifying that a premise is true is not verifying that it is the cause** —
two readers agreed about the wrong function.

**Result, verified against the dry run through the shipped helper (one
implementation, demonstrated not asserted):**

```
ACTIONABLE   340/340 now match computed member-cell count, all > 1
             sizes {2:313, 3:17, 4:4, 6:2, 7:2, 10:1, 32:1}
LEAVE-ALONE  439/439 still exactly 1 cell — untouched
whg:1381:18  Silk Roads   1 -> 32   (2.11's hull: 892)
whg:1361:9   Danube       1 ->  2   (2.11's hull: 1,230)
```

Artefacts `/vast/ishi/s5-dryrun/`. The `h3_stage.py:125` /
`osm_boundary_geometry.py:273` / `un-geoscheme-boundaries.py:429` /
`helpers.py:1131` call graph is still the reason a code fix was required —
without it the next re-ingest re-flattens all 340.

✅ **MEASURED 3 Sep — the actionable population is 340, and 481 was wrong in
BOTH directions.** Dry run over all 779 (job 11113760, 2 s, wrote nothing;
per-feature result at `/vast/ishi/s5-dryrun/result.json`). 779 read, **0 store
misses**, all `MultiPoint`. Predicate: `len(member_cells) > len(stored_cover)` —
the fix's own computation, so no threshold to argue.

```
            extent-bearing   actionable   already correct
whg                    546          295               251
wd                     233           45               188
TOTAL                  779          340               439
```

* **`wd` 45, not 233** — 188 have every member point inside a *single* r7 cell
  despite non-zero span (0.0001°–0.0141°, all under one ~0.02° cell). A 1-cell
  cover is **already correct** for them; treating all 233 as actionable would
  have been 188 no-op rewrites.
* **`whg` 295, not 248** — 47 more than the rollback found, which is exactly the
  blind spot: features that never had a correct cover to lose.
* **The "do not touch" set is 439, not 298**, and each is correct *by
  construction* (exactly 1 member cell) rather than by prior list.
* Corrections are small: 313 → 2 cells, 21 → 3–5, 5 → 6–20, 1 → 21–100.

🛑 **THE MOTIVATING EXAMPLE IS NOT FIXED BY THIS. Do not read "MultiPoint covers
fixed" as meaning the Danube search symptom went away.**

```
whg:1361:9  "Danube"   MultiPoint, TWO member points:
   [29.743333, 45.221944]  Black Sea mouth
   [ 8.154889, 48.095111]  Black Forest source
   span 21.588°  ·  stored cover 1  ·  member cells 2  ·  2.11 rollback 1,230
```

**The mouth and the source, and nothing in between.** Member cells therefore
yields two cells at the two endpoints, and **a fuzzy scope over Austria or
Hungary still will not return the Danube** — there is no member point there and
the fix invents none. The rule is right and works: Silk Roads `whg:1381:18` has
**32 real member points → 32 cells** against 2.11's hull-derived 892, covering
where the corridor is instead of 46° of Asia it never touches.

⚠️ **Interpolation is NOT the answer** — synthesising intermediate points is
inventing geometry, which is the standing prohibition and precisely how the hull
defect arose. The honest options are to accept that sparse MultiPoints stay
sparse, or to treat "the Danube should be findable from Austria" as a **data**
problem needing a denser geometry or a `LineString`. **That is separate work.**

**This package fixes the REPRESENTATION — faithfully, for 340 features — not the
search symptom that motivated it.**

⚠️ **Still open:** a **top-level `h3_cover`** that is stale, diverged from the
nested truth, and read by nothing — **`geometries.h3_cover` is the real one.**

The July/August re-ingestion is complete in production — 51.2 M
places, 73.5 M toponyms, Symphonym embeddings at 100%. Its *publication* half is
not: a partial retile on 7 August ran against the geom store while it was
destroyed, so **nine gazetteer boundary layers are on the live map today as
points with no polygons** (`clio`, `kain_par`, `po`, `vob_lgd`, `vob_rd`,
`hgis`, `vob_rc`, `vob_cty`, `ukhc`). That document was the authoritative
statement of what landed, what was left, and in what order — every line of it
measured against the live indices and the deployed tilesets rather than against
a manifest or a plan's own claim. ⚠️ **It now carries its own scope banner saying
its body beyond §1 has NOT been re-verified against 2–3 Sep. Read that banner,
not this sentence** — a pointer asserting more authority than its target still
claims will override the target's own qualification.

⚠️ **Before retiling anything, read its §3.1.** ~~The geom store holds **0**
`un` geometries, so retiling `un` today would replace the country boundaries
with points.~~ ✅ **FIXED 31 Aug and re-verified 2 Sep — the store now holds all
247 `un` geometries** (job 11074309; `index.sqlite` `un:` keys = 247 = the full
`un` corpus; bounds delta 0.0 against the live index). **`un` is no longer a
retile blocker.** The rule the warning encodes still stands, and §3.1 is still
required reading: **a tile job that reports success is not evidence it read any
geometry** — check the store's per-namespace key count before retiling a
boundary layer, rather than trusting the job's exit status.

Why these faults keep recurring, grouped into classes with the permanent code
fix for each, is
[`developer/postmortem-ingestion-faults.md`](developer/postmortem-ingestion-faults.md)
— **read it before writing pipeline code**, not only after something breaks.
Nine of the thirteen originally-registered faults are one fault — eleven of
sixteen once this campaign's are added: *a required input is absent,
something plausible is substituted, and the stage reports success.*

The ordered remediation is
[`developer/plan-completion-2026-08-31.md`](developer/plan-completion-2026-08-31.md).
It is meant to be worked **one session per row of its Session map** — find your
session there first, and update its status before the session ends.

Its predecessor, [`HANDOVER-2026-08-09-geom-store.md`](developer/HANDOVER-2026-08-09-geom-store.md),
remains the record of the geom-store loss and rebuild; where the two disagree
about the retile, the 31 August audit is the measured one.

The shortest version, if you read nothing else:

* **Never run `python -m unittest discover -s tests`** against real settings. It
  skips `tests/__init__.py`, so the sandbox is never installed and the writing
  tests target the real `/vast` paths — that is exactly what destroyed the store
  and stubbed `gn`/`wd` staging. Safe forms: `python -m unittest tests.test_module`
  (package-qualified), or `discover -s tests -t .`. A guard now refuses the
  dangerous case, but don't rely on it.
* `crc0` is the **smp login node** — never run pipeline compute there. Submit to
  Slurm with `sbatch -M htc`; query with `squeue -M htc` / `sacct -M htc`.
* **A tile job that reports success is not evidence it read any geometry.** Check
  the `poly=` count in its log and the polygon count in the built tileset — the
  7 August run printed `geom-store: opened … (2 entries)`, streamed `poly=0` for
  every bucket, and deployed.

---

## Project Overview

This repository powers the **World Historical Gazetteer (WHG)** search
infrastructure — a system that indexes ~51.2 million place records from multiple
independent gazetteers into Elasticsearch, clusters co-referent records, and
serves search/reconciliation queries via a FastAPI gateway.

WHG is an NEH-funded digital humanities project. The production ES instance
runs on the University of Pittsburgh Center for Research Computing (CRC), with
a Django front-end on DigitalOcean proxying to the CRC gateway.

## Agent Runtime Paths (CRC)

When operating on CRC via `ssh crc0`, agents should use these canonical paths:

- **Repository root:** `/vast/ishi/elastic` (relocated 2026-05-01 from
  `/ix1/ishi/elastic` to put Python imports / log writes / Slurm WorkDir on
  flash storage; the `/ix1` NFS volume was buckling under the small-file
  read pattern from concurrent boundary/tile workers).
- **Conda activation script:** `/ihome/ishi/stg135/miniconda3/etc/profile.d/conda.sh`
- **Conda env name:** `whg`

Example activation sequence:

```bash
source /ihome/ishi/stg135/miniconda3/etc/profile.d/conda.sh
conda activate whg
cd /vast/ishi/elastic
```

**What stays on `/ix1`** (deliberately, to keep `/vast` free for ES):

- Authority data files: `/ix1/ishi/data/authorities/*` (the 92 GB OSM PBF, etc.)
- Credentials: `/ix1/ishi/secrets/`, `/ix1/ishi/es/config/`
- Snapshot exchange: `/ix1/ishi/snapshots/`

**Storage retention is governed by `developer/storage-retention-policy.md`** (how many ES
snapshots and toponym DB generations to keep, what is never deleted, how to delete safely, and
`umask 002`). Read it before creating snapshots, working databases or model downloads, and before
deleting anything on `/ix1` or `/vast`.

The boundary planner reads the OSM PBF from `/ix1` once per rebuild (its
prefilter output is persisted to `/vast` so workers never read `/ix1`).

**Kibana binaries live on `/vast`** (`KIBANA_HOME=${IX3_BASE}/kibana-bin`,
i.e. `/vast/ishi/kibana-bin`, moved there 2026-05-20). Loading Kibana's ~173
plugins is thousands of small-file reads — pathologically slow on the `/ix1`
NFSv4 mount (~30 min cold start, process pinned in `D`/I-O-wait) versus ~60s
from `/vast` flash. The same small-file pathology is why ES data lives on
`/vast`. Only `kibana-bin` moved; Kibana's `path.data` and PID file stay on
`/ix1` (small, infrequent I/O).

---

## Architecture

```
Browser → Django (DigitalOcean) → CRC Gateway (FastAPI) → Elasticsearch 9.x (CRC)
                                                            ├── places   (51.2M docs)
                                                            └── toponyms (73.5M docs)
                                                     (clusters: RETIRED, see below)
```

- **Gateway** (`gateway/`): FastAPI app on port 9200 (the only port open
  through the CRC firewall). Routes Kibana traffic by `Host` header, proxies
  all other HTTP to ES on localhost:9201. Custom endpoints under `/api/`:
  - `POST /api/search` — full filtered search (3-step: discovery → filtering → enrichment).
    Supports **spatial containment** via `contained_in` (place_ids defining the region) or
    `bounds` (raw GeoJSON), with `containment` = `fuzzy` (H3) | `exact` (Shapely) and
    `relation` = `intersects` | `within`. `query` is optional — omit for a pure-spatial query.
    `fuzzy`/`phonetic` discovery blends TWO lexical passes with the phonetic KNN —
    see `/api/reconcile` below; search has no `variants`, so only `query` is looked up.
    **Scope fails closed here too, since 31 Aug 2026** — a `contained_in` that
    resolves to no usable geometry returns 0 hits plus a `scope` saying why,
    where it used to return the byte-identical *unscoped* result set with no
    `scope` at all (audit §2b). `ScopeInfo` and its builder live in
    `gateway/spatial.py` and are shared with `/api/reconcile`: the two endpoints
    answered this differently for four months because each owned a copy.
    ⚠ A scope can also apply at the **wrong precision**: `hit_matches` degrades
    `containment=exact` to the H3 test whenever no polygon is behind the region
    (geom-store miss, no reader, no Shapely, or an `h3-disc` radial region).
    That is now reported as `scope.approximate=true` with the reason — before
    31 Aug 2026 it was detectable only by noticing that exact and fuzzy returned
    identical counts, which is how `un` served cell-accurate country containment
    for three weeks unnoticed.
  - `GET /api/suggest` — fast typeahead on toponyms index
  - `POST /api/reconcile` — reconciliation search (same 3-step architecture; same
    `contained_in`/`containment`/`relation` spatial-containment params as `/api/search`).
    Optional `variants[]` (alt name forms) are tried alongside `query` in discovery.
    In `fuzzy`/`phonetic` modes each form is a **separate** KNN pass, so each pass is
    normalised by its own top score before the union takes the per-place max — raw
    cosines to different query vectors are not comparable, and comparing them let a
    variant's junk neighbours outrank (and evict) the correct match (place#197).
    Those modes also run **two lexical passes** over the primary + variants in the
    same round trip, because KNN answers only "what sounds like this":
    * **exact** (case-insensitive, on `name.raw`) — KNN demonstrably misses
      toponyms spelled *exactly* as asked (`Newton with Scales` is indexed yet
      never entered the 200-candidate KNN pool). Earns `LEXICAL_EXACT_BOOST`
      (2.5), deliberately above the phonetic ceiling of 1.0.
    * **near-miss** (`multi_match`, `fuzziness: AUTO`) — scored in Python on how
      much the retrieved name really resembles a queried form
      (`name_resemblance`, ≥ `LEXICAL_FUZZY_FLOOR`), earning up to
      `LEXICAL_FUZZY_BOOST` (0.75). Without it a *variant* could only ever help
      by being spelled exactly as indexed, which is the opposite of what variants
      are for now that Map your Data derives them (place#188/#199): `Broxbourn`
      finds Broxbourne perfectly as a query and contributed nothing at all as a
      variant.
    Both are **added** to any phonetic score, so a place found several ways
    outranks one found a single way and phonetic proximity survives as the
    within-tier tiebreak. The tiers are strictly ordered — exact (≥ 1.8) >
    near-miss + phonetic (≤ 1.75) > phonetic alone (≤ 1.0). Side-effect worth
    knowing: when an exact match exists the phonetic band falls to ~half of it, so
    junk drops well below Map your Data's auto-confirm threshold instead of
    riding at 99.
    **Bracketed and comma-qualified queries are re-read server-side**
    (`derive_name_forms`, capped at `MAX_DERIVED_FORMS`): a parenthetical
    qualifier is the asker's apparatus and no toponym is indexed with it, so
    `Broxbourn (St. Augustine)` also runs as `Broxbourn` and `Broxbourn St.
    Augustine`; and the `Place, County` shape of gazetteer columns also runs as
    its head word and its inversion — `Bury St. Edmunds, Suffolk` → `Bury St.
    Edmunds` + `Suffolk Bury St. Edmunds` (place#205). Both readings, always,
    because the string cannot say which it is (`Melford, Long` wants the
    inversion, `Bury St. Edmunds, Suffolk` wants the head). Each is a full pass
    (KNN + both lexical tiers), **graded by how much of the query it keeps**
    (`derived_form_weight`): a rearrangement that preserves every token is worth
    `VARIANT_SCORE_WEIGHT` (0.9), a truncation `DERIVED_LOSSY_WEIGHT` (0.8).
    Without that grading `Melford` took rank 1 from `Long Melford` — and a
    resemblance tiebreak makes it *worse*, since `difflib` rewards the shared
    prefix (0.70 vs 0.56) and cannot see that tokens were reordered not dropped.
    An **unpunctuated** trailing qualifier is handled too — `Bury St Edmunds
    Suffolk` → `Bury St Edmunds`, `Kingston Surrey` → `Kingston` — but only when
    the trailing phrase *names an administrative unit* (`gateway/data/
    place_qualifiers.json`, built by `processing.build_place_qualifiers` from the
    ukhc variants + ISO countries). ⚠ The morphological guard tried first ("don't
    drop the last word after *upon*/*on*/*le*/*St*") **fired on 82.7% of 1,178
    real 3+-word toponyms** — the index is global and `Tamarack Creek Spring` is
    an ordinary name. The vocabulary test fires on 0.4% and is strictly more
    capable. Known limit: British counties + countries only, so a trailing US
    state or French département is not yet recognised.
    Deduped against the caller's own `variants` (so Map
    your Data, which derives these client-side since place#188, pays nothing) and
    held inside the `MAX_VARIANTS` budget. Reported back as `derived_forms[]`,
    distinct from `variants_used[]`. `/api/search` has the same derivation —
    it is the caller that CAN'T send variants, so it needed it most.
    ⚠ Form weights have a hard **floor**, not a preference: the tier
    ordering needs `LEXICAL_EXACT_BOOST × weight > LEXICAL_FUZZY_BOOST + 1.0`,
    i.e. > 0.7 at the current boost. `LEXICAL_EXACT_BOOST` was raised 2.0 → 2.5
    (place#205) precisely to open room beneath 0.9 for grading derived forms —
    at 2.0 the floor was 0.875 and no discount was expressible.
    Every tier being absolute is what lets each hit carry **`confidence`** (0–100,
    fuzzy/phonetic only) beside the pool-relative `score`, which is ~100 for the
    top hit even when nothing matched (place#198).
    🛑 **`confidence` MEASURES NAME MATCH AND NOTHING ELSE** (place#264). Every
    term of the raw score is a name term — flat constant for exact,
    `name_resemblance` for near-miss, `knn_pass_quality` for phonetic — so it
    carries **no geographic term** and **cannot separate two places that share a
    name**. A perfect-confidence hit is a statement that the STRING matches, not
    that the PLACE is right; `Newcastle` in Australia scores exactly as well as
    the one in England. ⚠ Callers using it to auto-confirm need a second,
    non-name signal (scope, ccode, type) — an external consumer read "match
    quality" as meaning place identity and spent an audit discovering otherwise.
    ⚠ Do NOT try to derive
    confidence from the KNN cosine: measured 2026-08-20, genuine cross-script
    matches (`Marsails → مارساليس` 0.9878) sit *inside* the junk band, so no
    cosine threshold separates them — see `knn_pass_quality`.
    Requested scope is **never silently dropped**: a point-only container borrows
    a `sameAs` co-referent's polygon, and a scope that cannot be applied at all
    **fails closed** (no hits) rather than answering unscoped — either way the
    response's `scope` object records exactly what was applied. Both the model
    and the builder (`spatial.ScopeInfo` / `spatial.build_scope_info`) are shared
    with `/api/search`; don't reintroduce a per-endpoint copy.
  - `GET /api/search/phonetic` — Symphonym KNN phonetic search
  - `GET /api/embed`, `POST /api/embed` — Symphonym embedding generation
  - `GET /api/health` — gateway + ES cluster health check
- **Processing** (`processing/`): Slurm-orchestrated scripts for fetching
  authority data, ingesting into ES, and production deployment.
- **Authorities** (`authorities/`): One script per data source, each producing
  documents conforming to the `places` index schema.
- **Clustering** (`clustering/`): 4-phase pipeline discovering co-referent
  place records across gazetteers (hard links → exact toponyms → phonetic
  similarity → composite scoring + graph clustering).
- **Phonetics** (`phonetics/`): Symphonym model training, inference, and
  toponym embedding extraction. The model produces 128-d int8 embeddings
  capturing phonetic similarity across scripts.

---

## `es.sh` — Operations Orchestrator (`scripts/es.sh`)

The `es.sh` script is the primary management interface for the entire WHG
Elasticsearch infrastructure. It is aliased as `es` in the user's shell
(set up by `es -install`) and covers installation, production services,
staging environments, the full Symphonym training pipeline, clustering,
and DigitalOcean migration.

### Script modules

`es.sh` is the single CLI entry point but sources domain-specific modules
for maintainability:

| File | Lines | Role |
|------|-------|------|
| `_common.sh` | ~70 | Shared bootstrap: paths, `.env`, conda, `activate_environment()`, `es_curl()` |
| `es.sh` | ~1400 | Core ES/Kibana/Gateway management, staging, forcemerge, case dispatcher + help |
| `symphonym.sh` | ~1300 | Symphonym training pipeline (toponym rebuild, training data, model training, embeddings) |
| `ingest.sh` | ~480 | Authority ingestion, boundary extraction, tile generation, ccode augmentation |

### Production services (run on CRC VM)

| Command | Description |
|---------|-------------|
| `es -start` | Start ES + Kibana + Gateway |
| `es -stop` | Stop all three |
| `es -restart` | Restart all three |
| `es es-start` / `es-stop` / `es-restart` | ES only |
| `es kibana-start` / `kibana-stop` / `kibana-restart` | Kibana only |
| `es gateway-start` / `gateway-stop` / `gateway-restart` | Gateway only |

> **Restart runbook (place#318):** `gateway-restart` pulls as `gazetteer` (read-only deploy key) and prints the running HEAD beside `origin/main`; a WARNING + exit 3 means the pull failed and old code is running. A pull run as `stg135` fails and proves nothing about the restart.

| `es -health` | Production health check (cluster, indices, disk, memory) |

### Staging ES (Slurm compute node)

Staging runs a disposable single-node ES on ephemeral NVMe scratch via Slurm.
Connection info is written to `$STAGING_INFO_FILE` and sourced by downstream
jobs. The `htc` partition has four QOS tiers:

| QOS | Max wall time |
|-----|--------------|
| `htc-htc-s` | 1 day |
| `htc-htc-n` | 3 days |
| `htc-htc-l` | 6 days |
| `htc-htc-ll` | **21 days** (maximum available) |

| Command | Description |
|---------|-------------|
| `source es.sh -staging-start` | Launch staging ES; restores latest snapshot |
| `source es.sh -staging-start --places-only` | Restore only the `places` index |
| `source es.sh -staging-start --no-snapshot` | Start with empty `places` + `toponyms` indices (no snapshot restore) |
| `source es.sh -staging-stop` | Cancel Slurm job, clean up |
| `es -staging-status` | Show node, port, index counts |
| `es -staging-health` | Cluster health + Slurm job status |
| `es -staging-logs` | Tail recent Slurm logs |

### Ingestion & data maintenance

| Command | Description |
|---------|-------------|
| `es -ingest [OPTIONS]` | Submit authority ingestion Slurm job (requires staging ES) |
| `es -forcemerge [INDEX]` | Purge deleted docs, iteratively merge segments |

### Symphonym pipeline

| Command | Description |
|---------|-------------|
| `es -rebuild-toponyms VERSION` | Extract toponyms + Epitran IPA + PanPhon → ES (Slurm) |
| `es -precompute-phonetics VERSION` | Neural G2P on GPU (CharsiuG2P + Phonikud) |
| `es -generate-training-data VERSION` | Generate training sets from ES toponyms |
| `es -train-model VERSION [START [END]]` | Train Teacher→Student→Fine-tune (GPU Slurm) |
| `es -update-embeddings VERSION` | Compute Symphonym embeddings (GPU) + auto-submit index job |
| `es -update-embeddings-index VERSION` | Index precomputed embeddings to ES (CPU Slurm) |
| `es -train-and-update VERSION` | Full pipeline: train + compute + index |
| `es -partial-update-es VERSION --languages LANG…` | Update specific languages without full rebuild |

### Clustering

⚠️ **RETIRED — these commands no longer exist.** `-cluster`, `-cluster-finalize`
and `-augment-ccodes` were removed from the dispatcher (`scripts/es.sh:1113`),
and **`scripts/cluster.sh` is not in the repository.** Verified 2 Sep 2026:
`ls scripts/*.sh` returns 21 files without it, and grepping the case labels
returns nothing. What replaced them:

* **ccode enrichment** → staged: `processing/ccode_enrichment.py` via
  `processing/submit_ccode_slurm.py`.
* **clustering** → the SQLite hard-link overlay built by
  `processing/submit_hardlinks_slurm.py` and queried at search time, plus
  client-side Union-Find in the browser. The `clusters` **index** is legacy
  (see Key Indices) and `CLUSTERS_INDEX` is gone from `gateway/config.py`.

### Setup & maintenance

| Command | Description |
|---------|-------------|
| `es -install` | Download + install ES and Kibana, set up alias |
| `es -update` | `git pull` latest code |
| `es -setup-security` | One-time TLS + password setup (after certbot) |

### DigitalOcean backend switching

| Command | Description |
|---------|-------------|
| `es -do-check` | Show current DO ES backend status |
| `es -do-switch pitt` / `local` | Switch DO Django app between Pitt and local ES |
| `es -do-revert` | Alias for `-do-switch local` |
| `es -do-stop-es` / `-do-start-es` | Stop/start bare-metal ES on DO |
| `es -do-clone` | Clone DO indexes to Pitt |

---

## Key Indices (ES 9.x)

| Index | Schema | Content |
|-------|--------|---------|
| `places` | `schemas/places.json` | **51,187,900** place records with nested toponyms, geometries, types, relations (measured 2 Sep 2026) |
| `toponyms` | `schemas/toponyms.json` | **73,479,069** deduplicated toponym records with Symphonym embeddings and attestation lists (measured live 8 Sep 2026 against the alias) |
| `clusters` | `schemas/clusters.json` | ⚠️ **LEGACY / being retired** — static offline cluster membership (`clusters_20260325`). Superseded by **client-side clustering**: the gateway ships hard-link edges + per-hit signal fuel and the browser (`clustering.js`) runs Union-Find at a user θ. See `developer/plan-outstanding-2026-07.md` §1. |
| `types` | `schemas/types.json` | AAT place-type hierarchy with cross-vocabulary mappings, fclasses, materialized paths, multilingual labels/notes |

### Places schema (key fields)

Field definitions are in `schemas/places.json`.

---

## Gateway Architecture (`gateway/`)

### Module structure

| Module | Role |
|--------|------|
| `app.py` | FastAPI application, lifespan (pre-warms Symphonym), health endpoint, phonetic search + embed endpoints, catch-all HTTP/WebSocket proxy |
| `reingest.py` | `POST /api/registry/reingest` + `GET /api/registry/reingest/{job_id}`. **Since 30 Oct 2026** a `whg:<id>` request (bearer `REINGEST_DATASET_TOKEN`; optional `action: index\|retract`) starts a **VM-local detached job** — `gateway/dataset_jobs.py` → `python -m processing.local_dataset_job` under `nice`/`ionice`, one global lock, state in `.reingest_jobs/<job_id>.json`, log in `logs/dataset-job-<job_id>.log`; job ids are ms timestamps (≥ 10¹²). 409 carries the live job's `job_id` **and** `namespace`; GET adds a machine `reason` code (null unless failed). The runner indexes **polygon datasets too**: every non-Point geometry is packed by `processing/geom_overlay.py` into a per-dataset **geom overlay** (`<GEOM_STORE_DIR>/overlays/whg-<id>/CURRENT → <generation>`, served by `GeomStoreReader` ahead of the main store, generation recorded in the job's state file) **before** any enrichment or ES write; `h3_cover` is polyfilled from that stored polygon, and a hard post-condition refuses (`stage_error`) any `has_geom` geometry the reader cannot return. Over a cap is `overlay_budget` with nothing written — env `GEOM_OVERLAY_MAX_GEOMETRIES` (50 000/overlay), `GEOM_OVERLAY_MAX_MB` (256), `GEOM_OVERLAY_MAX_OVERLAYS` (200/reader); reader rescan `GEOM_OVERLAY_RESCAN_S` (2 s). Retract removes the overlay only after the ES delete succeeded. Overlays are folded into the main store by the **nightly** `scripts/compact_overlays_cron.sh` → `processing/compact_overlays.py` (03:17 on pitt as `gazetteer`, under the same job lock; `touch .compact_overlays.disabled` suppresses) — never by the job. A plain namespace is **501** (the VM has no Slurm); the old ssh → `sbatch scripts/reingest.sbatch` path is intact behind `REINGEST_PLAIN_VIA_SLURM=1`, and `sacct` still serves Slurm-sized ids. |
| `config.py` | Loads `.env`; exports `ES_BACKEND` (localhost:9201), `KIBANA_BACKEND` (localhost:5601), index **aliases** (`places`, `toponyms` — not wildcards; `CLUSTERS_INDEX` is gone), Symphonym model dir |
| `search.py` | `POST /api/search` and `GET /api/suggest` — the main search router |
| `reconcile.py` | `POST /api/reconcile` — reconciliation search (same 3-step architecture as search) |
| `es_helpers.py` | Shared ES query builders: `build_toponym_query`, `build_phonetic_knn`, `collect_place_ids`, `build_places_filter`, `build_toponym_lookup`, `build_suggest_query`; geometry extractors `extract_place_geoms`/`extract_repr_point` |
| `spatial.py` | Spatial-containment engine (no reindex): `resolve_region` (place_ids → region), `region_from_geojson` (bounds → region), `apply_containment` (fuzzy H3 / exact Shapely). H3 prefilter + Shapely `prep()` refine ported from `processing/ccode_enrichment.py`; exploits `repr_point ∈ geom` guarantee. Used by `search.py` + `reconcile.py` Step 2.5. A container with no polygon of its own borrows the boundary of a `sameAs`/`exactMatch` co-referent (`source="linked-polygon"` — e.g. point-only `gn:3017382` France → `wd:Q142`, via `hard_link_expansion`); **no geometry is ever synthesised**, so when no real boundary exists `resolve_region` returns None and the caller must fail closed rather than run unconstrained (place#144). |
| `proxy.py` | Async reverse proxy (httpx + websockets) with connection pooling |
| `symphonym.py` | Lazy-loads Symphonym v7 UniversalEncoder; provides `embed()`, `embed_batch()`, `quantize_to_byte()`, `build_knn_query()` |

### Three-step search pipeline (`/api/search` and `/api/reconcile`)

Both endpoints share the same architecture via `es_helpers.py`:

1. **Discovery** — query the `toponyms` index to collect candidate `place_id`s:
   - `fuzzy`/`phonetic` modes → Symphonym KNN (`build_phonetic_knn`, 128-d int8 vectors, similarity ≥ 0.7)
   - `exact`/`starts`/`in` modes → BM25 text search (`build_toponym_query`)
   - Each toponym doc carries `attestations[]` (list of place_ids) — scores are accumulated per place_id

2. **Filtering + Aggregations** — fetch candidate places from the `places` index:
   - `terms` filter on `place_id` (inverted-index lookup, fast for thousands of IDs)
   - Optional filters: `ccodes` (country codes), `bounds` (geo_shape intersects), temporal range (nested timespans), `exclude_namespaces`
   - Aggregations on `types.identifier` (nested) and `ccodes` for faceted UI
   - `geom` parameter controls geometry detail: `"full"` or `"repr_point"` only

3. **Enrichment** — fetch full toponym inventory (+ legacy cluster membership):
   - `build_toponym_lookup`: `terms` filter on `attestations` for surviving place_ids → full name inventory (label + lang; optional per-name `phon_emb` when `include_embeddings`)
   - ~~`build_cluster_lookup`~~ **RETIRED 2026-07-12** — the `clusters`-index membership join (`cluster_id`/`cluster_size`) is removed from `search.py` + `reconcile.py` (client-side clustering replaces it; verified no consumer read those fields). Prominence tiebreaker is now name-variant count.

**Clustering fuel (opt-in, additive):** `include_hard_links` → result-set `edges[]`; `include_clustering_fields` → per-hit `h3`/`h3_cover`/`temporal_range`/`aat_ids`/`aat_paths`/`query_match` + top-level `clustering_params`/`toponym_stoplist`; `include_embeddings` → per-name int8 `phon_emb`. The browser (`clustering.js`) computes all pair signals + Union-Find. See `developer/plan-outstanding-2026-07.md` §1.

**Links (opt-in, `/api/search` only):** `include_links` → per-hit `links[]` (`{type, identifier}`, Wikipedia first, capped at `MAX_HIT_LINKS`) + `links_total`. Off, the hit carries **neither key** (a wrap `model_serializer` on `SearchHit` drops them) and `build_places_filter(links=False)` keeps `links` out of `_source`. `/api/reconcile` always selects and returns `links` (the filter's default).

**Source-attribution echo (place#157):** every multi-record response
(`/api/search`, `/api/reconcile`, `/api/places`) carries `namespaces[]` — the
distinct authorities represented in its results — so Django resolves per-source
licence terms in one registry lookup instead of string-splitting every result id.
`/api/search` + `/api/reconcile` also carry `namespaces_searched[]` (the explicit
positive namespace scope of the request, echoed even on empty responses): the
only way to see that a namespace was queried but matched nothing, which
id-derivation cannot express. Both default to `[]`; `gateway.es_helpers.collect_namespaces`
is the shared builder. Licence data itself originates in `processing.settings.AUTHORITIES`
(+ `CUSTOM_LICENCES` for bespoke non-SPDX terms) — verify it actually landed in
the registry with `python -m processing.verify_licences`, because the registry
endpoint silently skips a `license_spdx` its own License table doesn't know.

**Response ranking:** Results are sorted by normalised toponym-match score (0–100), with **name-variant count** as the prominence tiebreaker — well-attested places carry more name forms across languages. ⚠️ The legacy `clusters`-index `cluster_size` tiebreaker was **retired 2026-07-12** with client-side clustering (`gateway/search.py:788`). This line described that retirement as a *future* change for two months after it happened, seventeen lines below the entry recording it — **a claim that went stale with no correction anywhere to propagate to it.**

### Search modes

| Mode | Discovery method | Query fields |
|------|-----------------|--------------|
| `exact` | BM25 | `name.keyword` (term) |
| `starts` | BM25 | `name.keyword` (prefix) + `name.prefix` (edge_ngram) |
| `in` | BM25 | `name.raw` (wildcard) |
| `fuzzy` | Symphonym KNN **+ exact + near-miss lexical passes** | 128-d embedding, k=200, similarity≥0.7; plus `name.raw` terms; plus `name`/`name_romanized`/`name.prefix` fuzzy |
| `phonetic` | Symphonym KNN **+ exact + near-miss lexical passes** | same as fuzzy |

### Suggest (`GET /api/suggest`)

Lightweight typeahead querying only the `toponyms` index via `name.prefix`
(edge_ngram) + `name.raw` (exact keyword boost). Returns deduplicated name
strings — no filters, no place lookups.

### Configuration (`gateway/config.py`)

The gateway queries **aliases**, not wildcards: `PLACES_INDEX = "places"`,
`TOPONYMS_INDEX = "toponyms"` (defaults in `gateway/config.py`, matching
`.env`). `CLUSTERS_INDEX` is **gone** — clustering is client-side.

This matters when retiring a superseded index. Under the old `places_*`
wildcard a second dated index would silently join every query; under an alias it
cannot, so several generations can coexist safely and a cutover is one atomic
alias re-point. Before deleting one, still confirm it holds no alias **and**
that a SUCCESS snapshot exists (`_snapshot/staging_repo/_all`) — deletion is
otherwise irreversible.

ES password is read from `{IX1_BASE}/es/config/elastic.password`.

---

## Authority Sources

| Namespace | Source | Records | Type vocabulary |
|-----------|--------|---------|-----------------|
| `gn` | GeoNames | ~13M | Feature codes (e.g. `PPL`, `ADM1`); label = feature class (`P`, `A`, etc.) |
| `osm` | OpenStreetMap | **20.6M** | OSM tag keys (`place`, `natural`, `water`, `waterway`, `historic`, `landuse`); identifier = tag value (e.g. `city`, `river`) |
| `wd` | Wikidata | ~11M | P31 Q-items (e.g. `Q515` = city) |
| `tgn` | Getty TGN | ~3M | Currently generic `place`; should carry AAT type IDs |
| `pl` | Pleiades | ~37K | Pleiades place type vocabulary (string labels like `settlement`, `fort`, `temple`) |
| `gb` | GB1900 | ~1.2M | None currently |
| `loc` | Library of Congress | Relations only | N/A |
| `nl` | Native Land | ~4K | Territory/language/treaty types |
| `ukhc` | UK Historic Counties (Historic County Borders Project) | 92 | `historic-county` (polygon boundaries; `boundary=historic-county`; end 1974, Welsh counties start 1542, others open) |
| `dp` | D-PLACE | ~2.6K | Language point data |
| `iv` | Index Villaris | ~24K | Historical gazetteer |
| `un` | ISO3166 countries | **247** | Country entities |
| `ohm` | OpenHistoricalMap | **945K** | Same tag schema as OSM; excellent temporal coverage (`start_date`/`end_date`) |
| `chgis` | CHGIS (China Historical GIS) | ~81K | CHGIS feature-type names (`identifier`); AAT-mapped |
| `tm` | Trismegistos | ~64K | Ancient-world place references |
| `ofs` | Ottoman NFS Gazetteer (Kabadayı et al. 2022) | ~16.3K | ~16.3K mid-19thC populated places from Ottoman population registers (1830–1849) |
| `clio` | Cliopatria (Seshat) | ~15.7K | Polities (`polity`); no AAT yet |
| `whg` | Contributed WHG datasets (public and not `core`; Django `authority` plays no part) | **228,918** across **48 datasets** (both measured live 2 Sep 2026; was recorded here as ~14.2K / "7 datasets live" — a **16× understatement**) | Mixed LPF. ⚠️ The dataset count is **not pipeline-derived** — a contributor making a dataset public moves it with no run. Refresh from the index, not from here: `cardinality` on `dataset_id` over a `whg:` prefix (there is **no** `dataset` field; the id is `whg:<dataset_id>:<src_id>`) |
| `hgis` | HGIS de las Indias | ~14.1K | Spanish-American historical admin units |
| `po` | PeriodO | ~9.0K | Periods with spatial coverage (`period`); geo-enriched |
| `og` | Ottoman Gazetteer (ottgaz, Hanley/FSU) | ~6.3K | Ottoman admin units (eyalet/vilayet/sancak/kaza/nahiye) |
| `dgsd` | Digital Gazetteer of the Song Dynasty | ~3.8K | Song-dynasty (Chinese) places |
| `alc` | Alcedo / TopUrbi | ~18.2K | Colonial Spanish-American gazetteer |

---

## Type System

The AAT type-system pipeline (vocabulary building, AAT mapping, ES `types` index sync,
`scripts/types.sh`) is documented in the **type-system** skill — invoke it when working on
place types or AAT alignment.

---

## Environment & Paths

Configuration is in `.env` (root) and `processing/settings.py`.

## Key Commands

```bash
# Fetch/update authority source files
python -m processing.fetch_authorities                    # skip files < 1 year old
python -m processing.fetch_authorities --age 0            # force refresh all
python -m processing.fetch_authorities -n osm --age 0     # force refresh OSM only

# Ingest authorities into ES
python -m processing.ingest_all_authorities               # all (skip existing)
python -m processing.ingest_all_authorities -n osm -r     # replace OSM
python -m processing.ingest_all_authorities --check-only  # dry run

# Incremental single-namespace add to the LIVE index (no full rebuild; see workflow below)
python -m processing.index_namespace --namespace ukhc --es-host URL --execute   # places + toponym augment (dry-run by default)
python -m processing.update_tileserver_config --bucket ukhc --execute           # safe tileserver config rewrite + restart + verify
python -m processing.push_gazetteer_inventory --namespace ukhc                   # Django registry upsert (gated on tileset serving)

# Repair h3_cover in the live index in place (one-off remediation)
python -m processing.recompute_h3_index compute --namespaces osm,ohm --of 4 --slice K --out FILE
python -m processing.recompute_h3_index apply   --patch '/path/part.*.jsonl' --rps 1500

# Staging ES (via es.sh)
source es.sh -staging-start                               # restore latest snapshot
source es.sh -staging-start --places-only                 # restore only places index
source es.sh -staging-start --no-snapshot                 # empty indices, no snapshot
source es.sh -staging-stop                                # stop staging

# Rebuild toponyms index (PanPhon embeddings)
python -m phonetics.extraction.rebuild_toponyms_index     # full 5-step pipeline

# Symphonym embeddings (GPU)
python -m phonetics.inference.update_es compute ...       # GPU inference → Parquet
python -m phonetics.inference.update_es index ...         # DuckDB + embeddings → ES

# Gateway
python -m gateway                   # production
uvicorn gateway.app:app --reload    # development

# Type system — build vocabulary files
python -m typesystem.build_geonames_types                      # fetch GeoNames feature codes
python -m typesystem.build_wikidata_types --es-host URL        # aggregate P31 Q-items from ES
python -m typesystem.build_pleiades_types                      # fetch Pleiades vocabulary

# Type system — AAT mapping
python -m typesystem.aat_mapper static                         # curated static mappings
python -m typesystem.aat_mapper wikidata                       # Wikidata → AAT via P1014
python -m typesystem.aat_mapper sparql                         # SPARQL label matching
python -m typesystem.aat_mapper report                         # coverage stats

# Type system — ES types index
python -m typesystem.sync_aat_types --es-host URL              # AAT hierarchy → ES
python -m typesystem.merge_mappings --es-host URL              # cross-vocab fields → ES

# Fetch OSM/OHM tag statistics
python scripts/fetch_osm_taginfo.py                       # OSM TagInfo → typesystem/data/osm.json

# Slurm jobs
sbatch processing/refresh_authorities.slurm
sbatch processing/es_staging.sbatch
```

---

## Development Notes

- **SSH access to production ES**: The production ES instance runs on the CRC
  VM (`ssh pitt`). ES listens on `localhost:9200` (gateway) / `localhost:9201`
  (direct) and requires HTTP Basic auth (`elastic` user). The password is
  stored at `/ix1/ishi/es/config/elastic.password`. Example ad-hoc query:
  ```bash
  ssh pitt 'ES_PASS=$(cat /ix1/ishi/es/config/elastic.password); \
    curl -s -u "elastic:${ES_PASS}" "http://localhost:9200/places/_search" \
    -H "Content-Type: application/json" -d '"'"'{"size":1}'"'"''
  ```
  Note: the gateway on port 9200 also requires auth; port 9201 is the direct
  ES backend. **Always query the ALIAS (`places` / `toponyms`), never a dated
  name** — the example above does, deliberately.

  Index names are dated and the generation moves. **Verified live 15 Sep 2026:**

  | alias | concrete index | built |
  |-------|----------------|-------|
  | `places` | `places_h3ccode-20260805t120000z` | created 2026-08-06, promoted 6 Aug |
  | `toponyms` | `toponyms_v8-20260914t120000z` | promoted 15 Sep 2026 — Symphonym **v8**, 54.1 GB, **no `panphon_embedding`** |

  🛑 **`toponyms_undscript-20260906t160000z` NO LONGER EXISTS** — deleted 15 Sep
  once v8 was serving and the A/B capture was done (plan-symphonym-v8 §106). A
  SUCCESS snapshot remains in `staging_repo` if it is ever needed back.
  ⚠ **The v8 index carries NO `panphon_embedding` field.** Anything that KNNs over
  it — `phonetics/extraction/es_knn_helper.py`, and through it the training-pair
  generator — must read the rebuild's own index, its snapshot, or the DuckDB, not
  production. A preflight now refuses rather than returning `[]`, which is what it
  did silently before.

  ⚠ **The asymmetry is correct, not a half-finished swap.** There is no
  `toponyms_h3ccode-*`: the `h3ccode` run rebuilt **places only** — H3 is a
  places-level field — so `toponyms` carries its own generation. A mismatched
  pair is *also* what a missed alias swap looks like, so check before concluding
  either way.

  🛑 **THIS TABLE WAS 776,000 DOCUMENTS AND ONE GENERATION STALE FOR TWO DAYS**
  (it named `toponyms_temporal-20260731t160000z` / 72,703,777 until 8 Sep), and
  four sessions scoped work from it in that window. ⚠ **The warning below about
  dated names rotting was already here and did not help** — it sits *under* the
  table, and the table is what people read. A caveat placed after the thing it
  qualifies is decoration.

  ⚠ **A dated name written here is a snapshot of a fact, and it rots.** This entry
  claimed `*_postbarrier-20260502` for four months after two promotions superseded
  it. Resolve the truth from the cluster — `GET /_alias/places`, or
  `_cat/aliases` — and treat any generation named in this file as a hint, never an
  answer.

  ⚠ **Enrichment does NOT create a new generation.** The Sept 2026 work (h3_cover
  remediation, MultiPoint covers, field cleanup, the Symphonym re-embed) was
  in-place `_bulk` updating of the indices above — which is why they still carry
  August run-ids while containing September fixes. **Do not read an August name as
  an out-of-date corpus.**
- **Python 3.11+** required (uses `str | None` union syntax, match statements).
- Key dependencies: `elasticsearch`, `httpx`, `fastapi`, `uvicorn`, `pydantic`,
  `osmium`, `ijson`, `orjson`, `shapely`, `torch` (for Symphonym).
- All authority scripts are designed to be idempotent (use `_id` = `place_id`).
- The `places` index uses `refresh_interval: -1` during bulk ingestion for
  performance; refresh manually after ingestion.
- The `hf/` directory contains the Symphonym model for HuggingFace deployment.
- **Tile-gen banding** reads `tileserver/styles/whg-context/style.json` from the
  sibling **tileboss** repo (`WorldHistoricalGazetteer/tileboss`, branch
  `production`) — clone it next to indexing (`<indexing>/../tileboss`) for
  local dev or set `WHG_STYLE_PATH`; on CRC `processing/tilegen_bands.load_bands`
  falls back to fetching the file from GitHub raw. The generator
  `scripts/build_whg_context_style.py` writes directly into the sibling
  tileboss clone — commit & push from there.

### Toponym pipeline (two-stage embedding)

The toponyms index is built in two separate stages, each producing different
embeddings:

1. **PanPhon 192-d embeddings** — computed by
   `phonetics/extraction/rebuild_toponyms_index.py` (5-step pipeline):
   ES places → DuckDB → vocabulary → JSONL with IPA + PanPhon embeddings → ES.
   IPA backends: Epitran (many scripts), Phonikud (Hebrew), CharsiuG2P
   (Mandarin, Korean, Cantonese, Gan, Wu).

2. **Symphonym 128-d int8 embeddings** — computed separately by
   `phonetics/inference/update_es.py` in two modes:
   - `compute`: training Parquet → GPU inference → embeddings Parquet
   - `index`: DuckDB + embeddings Parquet → full ES toponyms index rebuild

After authority re-ingestion, both stages must be re-run for a clean rebuild.

### Re-ingestion workflow (e.g. OSM expansion)

To cleanly re-ingest an authority (e.g. adding new OSM tag keys):
1. Delete existing `osm:` docs from the `places` index
2. Re-ingest with the updated authority script
3. Rebuild the toponyms index (stage 1: PanPhon) — this also cleans up
   orphaned attestations
4. Recompute Symphonym embeddings (stage 2)
5. Rebuild the hard-link overlay (`processing/submit_hardlinks_slurm.py`) —
   **not** `es -cluster`, which no longer exists

🛑 **OSM/OHM ONLY — A RE-INGEST DESTROYS 10.76 M WAY POLYGONS UNLESS THE HANDLER
IS FIXED FIRST** ([`place#256`](https://github.com/WorldHistoricalGazetteer/place/issues/256)).
`osm-places.py:305` and `ohm-places.py:313` build **every** way with
`create_linestring`, area-tagged or not. The 10.5 M polygons restored in July
(`place#145`) were an **in-place augmentation pass, not an ingest-handler fix** —
measured 8 Sep 2026 as still present (`osm:w*` 10,078,925, `ohm:w*` 681,970).

So a re-ingest silently returns every closed area-way to a LineString:
`has_geom: true` with no usable polygon, `h3_cover` collapsed to one centroid
hex, and **`containment=exact` degrading to a `repr_point` test with no error**.

**Either** fix the handler first (port the `area()` handling from
`processing/osm_way_area_geometry.py`, which is a working reference), **or**
re-run `processing.osm_way_area_geometry` afterwards as a mandatory step, exactly
as the relation boundary pass is re-run. ⚠ **The eligibility gates are
source-specific — `osm` 7 tag keys, `ohm` 13; using the OSM set for OHM silently
drops ~57 k ways.**

### Incremental single-namespace add (one authority, between full rebuilds)

To fold **one** (small) authority into the **live** indices without a full
rebuild — e.g. `ukhc` (UK Historic Counties), added 2026-05-27. **Order matters:**

1. **Fetch + extract** — `fetch_authorities -n <ns>`, then the staging-aware
   authority script (→ staged `extract/` + geom-store staging).
2. **Merge geoms → main store** — `python -m processing.geom_store --merge
   --keep-staging` (incremental; existing shards untouched, `index.json` written
   atomically). Must precede H3 so `h3_stage` polyfills the *real* polygon, not
   the convex hull.
3. **Stage chain → `final/places.parquet`** — `h3_stage` → `h3_merge` →
   `ccode_merge` (an empty `ccode/places.ccode.jsonl` patch passes ccodes
   through untouched; `--allow-missing-patch` does the same with no patch file
   at all). ⚠️ **`ccode_merge` is the ONLY writer of `final/`, so a namespace
   whose ccode stage is skipped must still come through it** — else its
   re-extract stops at `h3_merged/` and the indexer keeps serving the previous
   run's `final/`, which is self-consistent and therefore invisible to the
   freshness gate. That is Fault 12; `submit_ccode_slurm._mark_un_skipped` now
   runs the pass-through for `un` rather than marking `ccode_merge` skipped.
4. **`processing.index_namespace --namespace <ns> --source-stage final
   --execute`** — bulk-indexes places into the concrete index **behind the
   `places` alias** (NOT `index_from_stage`, which builds a *new* index + swaps
   the alias = full-rebuild cutover), and **augments** toponyms (appends
   `place_id` to `attestations` + ns to `namespaces`; **never overwrites the
   embedding**). Dry-run by default; guards against indexing geometries with no
   `h3_cover`.
5. **Aggregates** — `gazetteer_h3_coverage` + `gazetteer_temporal_extent
   --namespace <ns>` (feed the registry push).
6. **Tiles** — register the bucket in `generate_tiles._PER_NAMESPACE_BUCKETS`,
   generate on a compute node, deploy, then **`processing.update_tileserver_config
   --bucket <ns> --execute`** — one safe rewrite of the tileserver `config.json`
   (preserves all other entries; atomic write + timestamped backup + restart +
   serving-verify + auto-rollback on failure).
7. **Registry (LAST)** — **`processing.push_gazetteer_inventory --namespace
   <ns>`** — cumulative single-namespace upsert to the Django gazetteer registry
   (prod + dev); a **preflight gate refuses to push unless the tileset serves**.
8. **`es gateway-restart`** so the gateway re-reads the geom-store index for
   exact containment.

Notes: the prod `places` index references the `extract_namespace` ingest pipeline
— recreate it from `schemas/places_pipeline.json` if a snapshot-restore dropped
it (otherwise writes 400). It keeps nested `toponyms[].toponym_id` **raw**
(`name@lang` as written; dropped only if malformed, oversize or an exact
duplicate). Generations built before 2026-11-29 hold CUT ids (`Westerly, RI@en`
→ `Westerly@en`, single-character names dropped) — see
`schemas/field-notes.md` and `processing/toponym_forms.py`. Full `index` writes
and `_update_by_query` run it; partial `_bulk` updates do NOT (an upsert's
insert branch does — verified on ES 9.1.5). Secrets (`WHG_API_TOKEN`, `TILESERVER_SSH_KEY`) live in
the gitignored **`.env.local`**, never the tracked `.env`.

---

## Codebase Conventions

- Authority scripts live in `authorities/` and are named `{source}-places.py`
  or `{source}-{update-type}.py`.
- All ES documents use namespaced `place_id` values: `{namespace}:{source_id}`.
- Toponym IDs use LST format: `{name}@{lang}` (e.g. `London@en`, `Лондон@ru`).
- Type documents use `{identifier, label, sourceLabel}` where `label` indicates
  the source vocabulary (e.g. `osm`, `wikidata`, `pleiades`, `P` for GeoNames
  feature class).
- Full geometries live in the `/vast` geom store (keyed
  `{place_id}_{geometry_index}`), **not** in ES `_source`. The store's key→shard
  index is **`index.sqlite`** (`processing.geom_store.GeomStoreReader` prefers it,
  falling back to the legacy `index.json`). This matters: `json.load()`-ing the
  1.02 GB `index.json` cost ~5.4 GB of RSS, which is why `containment=exact`
  silently never loaded in prod until 2026-07-30 (place#165). `consolidate_geom_store`
  writes both; rebuild the SQLite index alone with
  `python -m processing.build_geom_index_sqlite build` (then `verify`). Each ES `geometries[]`
  entry carries `repr_point` (geo_point, guaranteed *within* the geometry),
  `bounds`, and `h3_cover` / `h3_centroid` — the latter computed from the real
  geom-store polygon (incl. GeometryCollections; large polygons are simplified
  before polyfill) by `h3_stage` / `helpers.compute_h3_fields`.
- Two orthogonal geometry flags (see `schemas/field-notes.md`): **`has_geom`** =
  *retrievability* (is the full geom in the `/vast` store right now?) — the
  original "is the point the full picture?" flag; **`geom_class`** ∈
  `{point,line,area}` = *shape* (computed once at ingest, GeometryCollections
  resolved by members). Key "is it areal / usable as a `contained_in` scope
  region" off `geom_class == "area"`, NOT `has_geom` (a LineString is
  `has_geom:true` but not areal). `geom_class ∈ {area,line} AND NOT has_geom` is
  a standing incomplete-ingestion defect predicate — ⚠️ **incomplete in both
  directions**: blind to `MultiPoint`→`point` (a never-written geometry leaves
  no trace) and to its inverse, `geom_class = point` carrying an areal
  `h3_cover` — ⚠️ ~~248 of 248 defective~~ **now 0 of 213,081, closed 3 Sep**.
  The live problem is the opposite one and the predicate is blind to it too:
  **a MultiPoint with real extent carrying a ONE-CELL cover** (of `whg`'s 7,529
  stored MultiPoints, 546 have real extent and **248 are actionable** — shrunk
  by 2.11, up to 46° of span; the other 298 are genuinely point-like at ≤0.02°),
  which silently fails `containment=fuzzy` recall. **`h3_cover` size is independent of `geom_class`
  and neither field constrains the other** — that independence is the point of
  the separation, and it is also where both defects hide. See
  `schemas/field-notes.md`.
- All coordinates are rounded to **6 decimal places** (~0.11 m) at ingestion
  time per RFC 7946, via `round_coordinates()` / `enrich_geometry()` in
  `processing/helpers.py`.  This mitigates storage bloat from pseudo-precision
  in upstream sources.  The constant `COORDINATE_PRECISION` controls this.

