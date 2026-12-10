# Agent Instructions

## Package manager

Use **uv**: `uv sync`, `uv run <cmd>`. Dev tooling lives in
`[dependency-groups] dev` in `pyproject.toml` — do not move it to
`[project.optional-dependencies]`. CI runs `uv sync` (no extras / groups
needed; uv installs the default dev group).

## File-scoped commands

| Task | Command |
|------|---------|
| Lint | `uv run ruff check path/to/file.py` |
| Format | `uv run ruff format path/to/file.py` |
| Test | `uv run pytest charmtally/tests/test_X.py` |
| Type-check | `uv run ty check` (whole package; not file-scoped) |

Full suite: `make lint`, `make format`, `make unit`. `make pre-commit` runs
every hook against every file. `make lint` is what CI runs — ruff, ty and
codespell, repo-wide.

## Commit attribution

AI commits MUST include a `Co-Authored-By` trailer with the model name —
e.g. `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

## Project shape

`charmtally` scans a corpus of public charms for which `ops` / `pebble` /
`jubilant` / `charmlibs` features each charm uses, and renders a static
HTML dashboard. There is no service, no DB, no auth.

Pipeline (also the order of the CLI subcommands in `charmtally/cli.py`):

```
corpus CSV ─┬─► scan ─► results.json ─► score ─► scored.json ─┐
            │                                     ▲           │
overrides ──┘                       (optional) llm-score ─────┤
                                               pairs ─► pairs.json
rocks.csv ─────────────────► scan-rocks ─────────┘            │
                             (__rocks__ block)   snapshot     │
                    snapshots/scored-*.json ─┬─► trend ─► trend.html
                                             │         + trend.timeline.json
                                             │                │
                                             └─► adoption ─► adoption.html
                                                              │
                                          dashboard ─► dashboard.html
```

- The corpus is **fetched at run time** from canonical/hyrum's
  `charm-list/charms.csv` (`corpus.HYRUM_CHARMS_CSV_URL`); there is no CSV
  checked into this repo. `--corpus <local.csv>` pins it for offline runs.
  A failed fetch retries, then falls back to the cached copy under the
  workdir rather than failing the run.
- `charmtally/features.yaml` — catalogue of features the detectors look for,
  plus the `architecture:` patterns. It lives **inside the package**, not at
  the repo root: it is package data, and resolving it relative to the repo
  root left every installed wheel with a CLI that died on a missing file.
  Reach for it via `catalogue.default_path()`, never `__file__` arithmetic.
- `corpus-overrides.yaml` — per-charm exclusions and feature-skip rules
  (silences shim-charm FPs, etc.). Loaded by `charmtally/corpus.py`.
- `charmtally/rocks.py` — the rocks half of the scan. Reads `rocks.csv` and
  fetches each row's `rockcraft.yaml` from `raw.githubusercontent.com`;
  rocks are **not cloned**, because every fact the scorecard wants of a rock
  is in that one file and the CSV already records its path. Archived repos
  and forks are dropped. `scan-rocks --into scored.json` parks the result in
  a `__rocks__` block, so the weekly dated snapshot carries it and a
  rocks-backed metric gets history without a second snapshot series. Every
  consumer of a scored file already skips `__`-prefixed keys, which is why
  the block can live there. Reach for the charm-side clone machinery only
  when a metric needs to see the rest of a rock's tree — or its history, the
  one existing exception: `backfill.py --rocks` clones, because raw serves
  HEAD and nothing else. It reuses `facts_from_rockcraft`, so a replayed
  reading cannot drift from a scanned one.
- `charmtally/charmhub.py` — asks the store, once per declared charm name,
  whether it lists that charm publicly (`result.unlisted` on
  `api.charmhub.io/v2/charms/info/<name>`). Run as one pass in the parent
  after the scan, not from a worker, so there is nobody to share a fetch with
  and no disk cache: a cached listing would be wrong at the weekly cadence,
  since a charm that was listed last week and is not now is the event the
  metric exists to show. **Opt-in** (`scan --charmhub`, which `scan.yaml`
  passes) rather than opt-out like `--no-follow-uses`, because it fires once
  per charm in *every* scan instead of only for charms whose CI delegates
  somewhere — default-on would have put 760 requests into the test suite. The
  verdict is stamped straight into `__meta__` alongside `architecture`, not
  routed through `CharmMeta`: everything `to_dict` emits is emitted always,
  and a key that is always present cannot say whether this run looked. `None`
  means the store did not answer, key-absent means nobody asked, and
  `adoption` needs both.
- `charmtally/adoption.py` — the charm-tech adoption scorecard: a
  deliberately tiny set (3–6) of headline metrics over the same dated
  snapshots `trend` reads. Distinct from `trend.py`, which covers the whole
  catalogue and answers "what changed". A metric returns `None` for a
  snapshot whose inputs weren't scanned yet, so a newly added metric shows a
  short series rather than a fake run of zeros. Every denominator sits on
  `active_charms` — charms whose repo saw a commit in the two years before
  *that snapshot's* date, read off `__meta__.last_commit` — because a charm
  nobody has touched since before an API existed measures abandonment, not
  adoption. Dormancy is dated per snapshot so a point reports the corpus as
  it stood then, and a snapshot with no `last_commit` keeps every charm and
  is flagged `partial`: the committed history pre-dates the field, so its
  points ride a wider denominator than today's and must say so. The default
  denominator narrows once more to `eligible_charms` — active minus reactive
  and legacy-classic — but that is a default, not a law: it excludes charms
  that could never adopt an *ops-era API*, so a metric about tooling that
  works whatever the charm is built on (jubilant) or about a population that
  isn't charms at all (rootless, which spans rocks + k8s charms) sets its own
  denominator and names it in `Metric.denominator_note`, which the card
  renders. Activity is not one of the cuts a metric opts out of.
- `charmtally/ceilings.py` — the Juju ceiling a charm *inherits* from its
  relation partners, as distinct from the one it asserts itself. A corpus
  join, not a per-charm reading, so it runs at render time over the
  `__meta__` blocks rather than being written into them by the scan: nothing
  derived goes into a snapshot that is recomputable from the bytes beside it.
  An interface hands its ceiling on only when **every** in-corpus provider
  declares one — a single-capped-provider rule caps a third of the corpus
  because `postgresql-k8s` also happens to be a scrape target — and
  `any-charm` is excluded from the provider side, being a test fixture that
  provides 263 interfaces and is nobody's deployment choice. A provider that
  also *requires* the interface (pgbouncer, mysql-router) is a proxy, not an
  alternative backend: unanimity is asked of the other providers, and the
  proxy inherits their ceiling. An endpoint nothing in the corpus provides
  reads as `unknown`, never as "no ceiling".
  Optional-vs-mandatory is not knowable from the metadata, so the claim is
  about the interface rather than the deployment.
- `metadata._load_yaml` reads a `charmcraft.yaml` as **packed**, not as
  written: a charm using a 12-factor framework extension (`flask-framework`
  and its five siblings) gets the container, ingress, logging,
  metrics-endpoint and grafana-dashboard endpoints charmcraft merges in
  (`metadata.apply_extensions`). Read as written, every such charm had no
  container, no relations it hadn't spelled out, and — with no container —
  was workload-less. Detectors and `metadata.read` share the loader, so they
  agree; if charmcraft grows an extension's snippet, update the constant.
- `iface.*` features — the "standard integrations" a workload is expected
  to offer (ingress, metrics, logs, dashboards, tracing, TLS), plus
  descriptive `iface.object-storage` / `iface.identity`. Scoring
  (`scoring._score_iface`) only calls the first six a gap, and only for a
  charm with a *visible workload* — a container, or `ops.open-ports` — not
  `is_workload_less`, which labels every machine charm workload-less. The
  charm on the other end (Prometheus for metrics, traefik for ingress) and
  subordinates are not-applicable; TLS is not-applicable behind ingress.
  The dashboard's Integrations section (`dashboard._integration_view`)
  renders them as a charm × integration grid; it is omitted until a scan
  carries an `iface.*` reading, and its cell tooltips are interned into one
  `#iface-notes` JSON list (a few thousand cells, a few dozen rationales).
- `charmtally/layout.py` — where a charm's integration tests are, which is
  not always under its root. Three layouts: `tests/integration/*.py` beside
  `src/`; a monorepo's one shared `tests/integration/` at the repo root (or
  an intermediate `charms/` dir) covering every sub-charm beneath it; and
  zaza, the OpenStack charms' harness, whose suite is `tests/tests.yaml` (or
  `tests/<suite>/tests.yaml`, how `sunbeam-charms` keeps one set for 80-odd
  charms; `src/tests/` in the reactive layout; `tests/functional/tests/` in
  BootStack's) and no `integration/` dir at all. `tests/functional/*.py` is
  BootStack's name for a pytest suite that deploys the charm and counts too. Read from the charm root alone,
  the second two populations — about 220 charms — report as having **no**
  integration tests, which is what the adoption page's "none" bucket was
  mostly made of. `metadata.read` (`has_integration_tests`), the
  `tests`-scoped detector sweep and the `zaza-config` detector all ask this
  module, so they cannot disagree. The walk is *up only*, stops at the repo
  root, and the charm's own suite always wins: a sibling sub-charm's tests
  are that charm's, and a repo-root suite is only a fallback, never an
  addition. Evidence found above the charm root carries `..` segments like
  `repo-file`'s does, so `SourceFile.rel` is a `relpath`, not a
  `relative_to`. `testing.zaza` is the catalogue feature that comes of it,
  and `adoption`'s integration-testing metric has a `zaza` bucket, dropped
  (and the point flagged `partial`) for snapshots that pre-date the feature.
- `charmtally/ci_juju.py` — which Juju channels a repo's CI installs, by
  evaluating its workflows rather than searching them; see `ci-juju-channel`
  under Detector kinds. The adoption page has two Juju cards for that
  reason: `juju-versions` reads what `assumes:` *declares* (silent for two
  thirds of charms), `juju-tested` what CI *runs*, pass or fail.
- `charmtally/snapshot.py` — thins a scored file into the dated snapshot the
  trend and adoption pages read. The snapshots are the entire history and
  cannot be regenerated, so what goes in stays in git forever; `evidence` and
  `rationale` do not, being 45% of the bytes, read by nothing downstream, and
  regenerable from a fresh scan of the same commit. Feature records are an
  **allowlist** (`present`, `score`) because there are only four keys; the
  per-charm `__meta__` block is kept **whole**, because an allowlist there
  would bet that no future metric wants a field today's metrics ignore — a bet
  already lost once, when `adoption.py` grew `charm_user` and `charmlibs_count`
  readers and could only backfill them because the fat snapshots had kept
  them. Key *presence* is preserved rather than defaulted: several callers
  read a missing key as "this scan didn't look". Thinning is shape-preserving,
  so `trend.load_snapshots` reads thin and fat snapshots out of one directory
  without knowing which is which — which it must, since the already-committed
  fat ones are the whole history.

## Generated artefacts — do NOT hand-edit

`results.json`, `dashboard.html`, `trend.html`, `trend.timeline.json`,
`adoption.html` and `snapshots/scored-*.json` are rewritten by the weekly
`scan` workflow
(`.github/workflows/scan.yaml`). Treat them as build output that happens to
live in git (the dashboard is served via GitHub Pages from `main`). Don't
revert their contents when rebasing; rebase your work *onto* the latest
scan commit instead.

`trend.timeline.json` is the History page's timeline matrix, split out of
`trend.html` and fetched by it on demand. It is one (charms × features ×
snapshots) grid, so inline it dominated the page and grew with every
snapshot; it is run-length-encoded per row with the state names interned
(`trend.encode_timeline`, decoded by `expand()` in `trend.html.j2` — the two
are one format and must change together). The page must keep working without
it: the static tables are the fallback, and are what a `file://` reader sees,
since fetch is blocked there.

`dashboard.html` carries the charm view's evidence column inline, as one
compacted index (`dashboard._evidence_index`, read by `paintEvidence` in
`dashboard.html.j2` — again one format, changed together): per charm a
blob-URL prefix, per present feature up to three (path index, line) pairs.
Inline rather than a sidecar because it is ~400 KB, not the timeline's
megabytes. Adoption points carry `members` (who is in each bucket) on the
latest point only; `compute_series` strips the rest.

`scored.json`, `llm-scored.json` and `pairs.json` are intermediates: the
workflow produces them but does not commit them, and they're gitignored.
Snapshots are thinned (`charmtally snapshot`, see above) but stay
uncompressed — near-identical text deltas well in git, whereas gzipped
snapshots would each be an undeltifiable blob. Thinning and compression
answer different questions: *which* bytes to keep, and *how* to store the
ones that are kept. Do not re-thin the existing snapshots to shrink the
working tree — git keeps every blob it has already seen, so rewriting them
adds bytes rather than removing any.

## Test conventions

- Tests live in `charmtally/tests/`, mirroring the module under test.
- `pytest` only — no async, no fixtures-as-modules. The full suite runs in
  about a second; keep it that way. `test_scan_clone.py` shells out to real
  git because the behaviour under test *is* the git interaction — keep its
  repo setup to as few `git` invocations as possible.
- Tests are excluded from `ty` (see `[tool.ty.src]`); the package is not.

## Detector kinds (`charmtally/detectors/`)

All triggered from `features.yaml`, in three groups.

Per Python file in scope: `import` · `call` · `call-kwarg` · `observe-event` ·
`regex`.

Per Python file, backing the architecture and component-graph axes:
`ast-init-call` · `ast-observe-shared-handler` · `ast-shared-method` ·
`ast-subclass-module`.

File-independent, reading the charm root directly (these are the only ones
that can see non-Python files — `_select_files` returns `*.py` only):
`yaml-key` · `pytest-config-key` · `requires-interface` · `relation-count` ·
`requirement` · `zaza-config`. The last reads wherever `layout.zaza_configs`
says the charm's zaza suite is, which may be above the charm root.

File-independent, reading the *repo* root: `repo-file` and `ci-juju-channel`.
They are the only detectors that read above the charm root, and the only
ones that descend into dotted directories, because the questions it answers — how is
this charm built, tested and released — are answered in `.github/`, which a
monorepo sub-charm does not own. The repo root is found by walking up for
`.git` (`CharmSource.repo_root`), the same search `scan.head_sha` does, so
the evidence and the SHA it is linked against agree; a charm root outside a
checkout is its own repo root rather than escaping into whatever is above
it. Its evidence paths stay charm-root-relative and keep their `..`
segments, so `dashboard._repo_path` normalises the join with `subpath`
rather than concatenating it. One workflow covering five sub-charms reads as
present for all five: that is the honest per-charm answer, but it counts
repos once per charm, so anything wanting a count of *decisions* groups by
`repo_url`.

`ci-juju-channel` asks `charmtally/ci_juju.py` which Juju channels the
repo's CI installs, and matches a major or major.minor; it backs the
`testing.juju-*` features. It is not a text match, because the answer is
rarely written where it is used: `operator-workflows`' `integration_test.yaml`
*defaults* `juju-channel` to `2.9/stable` and nearly every caller overrides
it, so following `uses:` with a regex reports all of them as testing on 2.9.
`ci_juju` evaluates the workflows instead — matrices, `with:` over callee
defaults, `env`, `needs`/`steps` outputs, composite actions, a small bash
`if`/`elif` evaluator for `$GITHUB_OUTPUT`, a Concierge config a script
writes from a heredoc, and spread's `CONCIERGE_JUJU_CHANNEL/<variant>` (or its
`$(HOST: ...)` passthrough, which a workflow step's env then feeds) from every
`spread.yaml` in the repo (a monorepo keeps one per sub-charm) — and carries
anything it cannot know (`vars.*`, `fromJSON` of a job output) as an unknown
marker, so only an install that actually depends on one comes out unresolved.
`fromJSON` of a known value — identity-team's callers pass
`juju-channels: '["3.6/stable", "4/stable"]'` into a matrix — is parsed. Unresolved and unpinned installs match
no version.

The OpenStack charms run their zaza suites on **Zuul**, not Actions, so
`ci_juju` reads Zuul config too: the repo's `.zuul.yaml` / `zuul.d/` /
`osci.yaml` project stanza, its templates, and each job's `juju_channel` or
`juju_snap_channel` — variant over definition over parent, then project
`vars:`, then the default of a role the job's playbooks apply, which is
Zuul's precedence. The classic `charm-*` repos only *name* their template, so
the jobs it expands to live in a Zuul tenant's config repo that nothing in the
charm repo points at; `ci_juju.ZUUL_CONFIG_REPOS` names it
(`openstack-charmers/zosci-config`) and it is fetched like a remote workflow,
so only with `follow` and a cache installed, and dated in a replay. The reading is computed once per `CharmSource`, and
`ci_juju.memoised()` shares it across a monorepo's sub-charms in a replay.

`repo-file` and `ci-juju-channel` are the only detectors that can reach the
*network*, the latter through `workflows.fetch`, the former via
`follow_uses: true` and `charmtally/workflows.py`: a charm whose CI delegates
to a reusable workflow in another repo has nothing in its own `.github/` to
match, which is a third of `testing.concierge`'s real population. That module
fetches the called workflow from `raw.githubusercontent.com` — the same shape
`rocks.py` uses, and for the same reason: one file answers the question and
the `uses:` value already spells out its path — and follows `uses:`
transitively, since some workflows only provision at the second hop.

Two switches, and both are needed. `features.yaml` says which detectors *want*
resolution; `workflows.configure()` says whether this run can do it, and
nothing is fetched until a caller installs a cache. So the test suite,
`charmtally local` and `scan --no-follow-uses` behave exactly as they did
before, and no detector reaches the network by accident. `cmd_scan` uses
`workflows.session()` rather than `configure()` so a command cannot leave the
resolver installed for whatever runs next in the process.

The cache under `<workdir>/workflow-cache` is a *within-run* cache — its job is
to stop the scan's worker processes each fetching the same seven files — and
entries expire after six hours so no two weekly runs read the same bytes: a
workflow that stops provisioning with Concierge has to be able to say so.
Misses are never written to disk, and a fetch is retried once, because an
unreadable workflow makes every charm delegating to it read as *not doing* the
thing, which the output cannot distinguish from having looked and found
nothing.

The `tests` scope has one exception to "per-file kinds see the charm tree
only": when the charm has no `tests/integration/` of its own,
`_select_files` adds the monorepo's shared one that `layout` finds above it,
so `jubilant.integration-tests` and `testing.pytest-operator` read a
coordinator/worker pair's suite rather than reporting both as untested.

A charm is matched against every feature and pattern, so `scan_charm`
builds one `CharmSource` and passes it to every `detect_feature` call;
each file is read and parsed once per charm, not once per feature. New
per-file detector kinds must read from the `SourceFile` they're handed
rather than re-reading the path. That extends to the *tree*: `SourceFile`
walks it once into a type-bucketed index and hands out any slice of it via
`src.nodes(ast.ClassDef, ...)` (`imports` and `calls` are the two named
shorthands), and `CharmSource` caches the metadata glob, the YAML sweep and
every parse. A detector that re-walks or re-globs for itself pays that cost
once per detector per file, which is what made the scan 5x slower than it
needed to be.

`nodes()` returns what a filtered `ast.walk` returns, **order included** —
evidence order is part of the scan's output, so an index that returned the
right set in the wrong order would be a silent output change. Two things
follow. Ask for the concrete node classes `ast.parse` produces, never the
deprecated `ast.Num` / `ast.Str` aliases, whose `isinstance` answer no
subclass relation backs. And never walk a whole file for yourself; a
sub-tree walk (one method body, say) is still fine, since the index is
per file.

Anything derived from one file that several detectors want goes in
`src.analysis`, keyed by whichever detector module owns it — `_ast`'s
`build_observe_context` is the one that does, holding the parent map, the
`framework.observe` aliases, the class-literal relation names, the
loop-literal event lists, and which `self.<attr>` relation-library objects
were built for which endpoint (follow-up #18: their events count as that
relation's for cut #1, though their names carry no relation prefix). Those are facts about the file rather than about
any pattern's config, which is why `tools/bindings.py` can ask for the same
tables the `reconcile` detector uses instead of rebuilding them and drifting.

The package is laid out along those three groups. `_files.py` selects, reads
and parses what the detectors run over (`_select_files`, `SourceFile`,
`CharmSource`, the YAML sweep); `_ast.py` and `_config.py` hold the kinds
themselves; `_registry.py` dispatches to them and owns `detect_feature`.

Dispatch is two `{kind: handler}` registries in `_registry.py`, and adding a
kind is one entry in one of them. A file-independent kind is a function of
`(CharmSource, config)` run once per charm. A per-file kind is a *factory*:
`detect_feature` calls it once per feature to get back a runner, and the
runner is then called once per file. Anything a kind wants precompiled —
`observe-event`'s patterns, `regex`'s pattern, `import`'s check of whether
the charm is its own library's provider — is done in the factory, so it
costs once per feature rather than once per file. A factory returning `None`
disables its detector for that charm outright. Keep per-detector state in
the closure: threading it through the per-file loop by positional index into
`feature.detectors` is what the registry replaced.

When adding a new detector kind, also add at least one positive and one
negative test in `tests/test_detectors.py`.

## Tools (`charmtally/tools/`)

Not part of the pipeline; each is run with `uv run python -m charmtally.tools.X`.

- `audit.py` — calibration sampling over `scored.json`.
- `calibration_check.py` — asserts the detectors still agree with
  `calibration-ledger.yaml`, so a detector change that silently re-breaks a
  charm an earlier round fixed fails CI. Run by `make calibration` and the
  `calibration` job in `ci.yaml`. Covers `reconcile`, `delta` and
  `clear-gap:ops.collect-status`; the rest of the ledger's buckets are 14 rows
  and down, thin enough that a failure would be as likely to mean the
  extraction missed a row. A bucket joins the check only once its rows have
  been read back against the prose — collect-status's 44 rows and the 8
  superseded events in their `history` lists were, and all 52 resolve to a
  CALIBRATION.md line naming the slug with the verdict the prose gives. Reads
  the committed `results.json` rather than re-scanning — 265 of the 284
  in-scope rows resolve to a charm in it — so it costs seconds, not ~344
  clones. A `clear-gap:<feature>` row's membership is the **feature's own
  `present` flag, not its `score`**: the score folds in the architecture axis,
  `is_reactive`, `is_legacy_classic` and the relation list, so comparing
  against it asks "did any of those move" rather than the single-detector
  question the round put. Read against the score, 5 round-15 TPs read as
  regressions purely because `reconcile` charms now short-circuit to
  `not-applicable`. Twelve collect-status rows carry a slug the scan never
  emits — rounds 1-4's informal display names, round 15's abbreviated monorepo
  paths — and are skipped rather than normalised, because the ledger is a
  transcription; resolving them wants an alias field, not an edit to `slug`.
  Architecture-bucket membership comes off the raw `__meta__.architecture`
  list, **not** `dashboard._primary_arch`: that one picks a single label per
  charm by priority, so folding `paas_charm` into `component-graph` moved charms out of
  the *displayed* `reconcile` bucket while the `reconcile` detector went on
  matching them. Comparing against the displayed label reports three such
  charms as regressions with no detector change. `delta` has no detector — it
  is the residual — so membership there is an empty list, which is why
  `ARCH_PATTERNS` has a test against `features.yaml`: a new pattern landing
  without being listed would shrink the residual and clear `delta` rows that
  should have failed.
- `bindings.py` — dumps every shared-handler binding in a charm tree as JSON,
  with the resolved event set, the relation endpoints the resolvable half
  names, and the first cut that stops it. The `reconcile` detector only
  *yields* the bindings that survive its three cuts, which is right for a scan
  and wrong for auditing one, so calibration rounds kept writing throwaway
  re-implementations of its accumulation logic — and a sweep that restates the
  detector quietly stops agreeing with it. This calls the accumulation the
  detector calls instead — `detectors._ast.iter_observe_bindings`, over the
  per-file tables `build_observe_context` hands the detector — and only
  reports more of what comes back. Keep it that way: the accumulation has
  one implementation, and both callers are on it.
- `backfill.py` — recomputes `snapshots/scored-<date>.json` for weeks that
  were never scanned, by full-cloning each corpus repo and checking it out at
  its last commit before each date's 02:00 UTC cutoff. Separate workdir from
  the weekly scan's on purpose: that one is shallow, and a shallow clone
  cannot be checked out at a past commit. **The corpus list is fixed across
  dates and only the readings move** — hyrum's `charms.csv` records when a
  charm was *listed*, not when it appeared, so replaying membership would read
  curation lag as adoption. Absence is therefore split three ways per repo per
  date (`NOT_YET_CREATED` — history starts after the cutoff; `NO_CHARM_YET` —
  repo older than its charm; `UNREADABLE`), each landing in `__skipped__` with
  a reason naming the date, so a charm that did not exist never sits in a
  denominator. Snapshots carry a `__backfill__` provenance block (cutoff,
  corpus origin, catalogue digest, outcome tally). Existing snapshots are left
  alone unless `--force`.
  Replayed snapshots are thinned like the weekly one, so this is not the one
  place fat snapshots keep being created.
  `--rocks` replays the other half: it clones each `rocks.csv` repo and reads
  `rockcraft.yaml` with `git show <sha>:<path>` (one commit resolved per repo,
  so a monorepo's dozens of rocks cost one walk), then **merges** a `__rocks__`
  block into snapshots that already exist — the charm half is expensive and
  already right, and a date with no snapshot has nothing to merge into.
  Absence splits the same three ways, with `NO_ROCK_YET` in place of
  `NO_CHARM_YET`; the first two are omitted from `__rocks__` rather than
  written as `readable: false`, which means "we looked and failed". Fixed
  membership applies here too, and `git show` does not follow renames, so a
  rockcraft.yaml that has moved reads as absent before the move.
  `--commit-dates` is the cheap third mode: it fills `__meta__.last_commit`
  into snapshots that pre-date the field by resolving the `repo_sha` each
  reading already records to its committer date, so `adoption.active_charms`
  can filter the whole history instead of flagging most of it `partial`. It
  **merges** like `--rocks`, and it does **not** re-scan — a SHA dates
  itself, so this is one clone pass over the corpus rather than 37 replays
  of it. Every charm gets the key even when the SHA is gone (a force-push
  drops commits the snapshots still name); the value is then null, because
  `adoption` reads key *presence* to tell "we looked" from "we never did".
  `--refresh F1,F2 --refresh-meta K1` is the fourth mode, for when a
  detector was wrong and the fix is known: it re-reads only the named
  features (and `__meta__` keys) into every snapshot that exists, at the
  `repo_sha` each record already names rather than re-resolving by date, so
  the refreshed reading is of exactly the tree the original was. It
  **merges** like the other two — every other reading stays byte-for-byte,
  a thin snapshot stays thin, a fat one keeps evidence, an adoption-only one
  gets no scores — and a feature the snapshot never carried is added, which
  is how a detector that post-dates the history gets one. Readings are
  memoised on `(repo, sha, subpath)` across dates, so the whole history
  costs one checkout per distinct commit (~15k) rather than one per record
  (~76k). Only the refreshed features are re-scored: a score elsewhere that
  reads a refreshed value (`testing.concierge` reads
  `has_integration_tests`) keeps its old verdict, because re-scoring the lot
  would also pick up every rule change since, which is a different edit.
  Each snapshot gains a `__refreshed__` list recording what was re-read and
  how many records git could no longer find a commit for. First used for
  the integration-test layout fix (`layout.py`), which added `testing.zaza`
  to 128 snapshots and moved ~100 charms a week out of "no integration
  tests".
  `--juju-versions` is `--commit-dates`' sibling for
  `__meta__.max_juju_version`, which the 2026-01 → 2026-09 weekly snapshots
  pre-date: it checks out each `repo_sha` and asks `metadata.read`, so it
  needs full clones rather than blobless ones. The opposite rule on absence, though: None is a real
  ceiling value ("none"), so a charm it cannot read is left *without* the
  key, and `adoption`'s juju-versions metric drops it from the denominator.
  `--merge-features a,b` is `--refresh` for features whose reading leaves
  the repo: it too reads at each snapshot's recorded `repo_sha`, but a
  reading is a function of (commit, date), not commit alone, because shared
  workflows are served by `DatedWorkflows` from clones as of that date's cutoff — a
  moving `@main` must not read as it does today in 2024. Tags are the
  exception, read at today's target since git keeps no history of a tag
  moving, and the provenance names every tag so read.
  `--adoption-only` replays dates for the scorecard alone: each date scans
  only `adoption.replay_inputs(date)` — the `inputs` of metrics whose
  `Metric.since` has passed — plus `__meta__`, skipping architecture
  patterns, and marks the snapshot `__backfill__.scope: adoption`. `trend`
  drops those, because its diff compares only the features both ends of the
  range scanned; `compute_series` drops each metric's points before its
  `since`, which is the release that made the metric mean anything.
- `rockfind.py` — builds a rocks corpus CSV from GitHub code search
  (`filename:rockcraft.yaml`). The REST search endpoint speaks the *legacy*
  query language: `path:` matches a directory there, so only `filename:`
  finds the file — `path:rockcraft.yaml` returns zero hits. Queries are capped
  at 1000 results, hence the `size:` partitioning; the ecosystem is already
  over that cap. Results are scoped to the caller's token and *do* include
  private/internal repos (~6% of hits on a Canonical token), so `public_only`
  drops every non-public repo before the CSV is written — that filter is not
  optional and must not become a flag.

`rocks.csv` is **source data, not build output**: unlike `results.json` and
friends it is meant to be hand-edited. The weekly `rocks` workflow refreshes it
via `--merge`, which preserves the `Team` and `Notes` columns a human curates
and never deletes a row that fell out of the search index. Edit those columns
freely; the sweep will not clobber them.

`calibration-ledger.yaml` and `calibration-exceptions.yaml` are source data
too. The ledger is a **transcription** of `CALIBRATION.md`'s 48 rounds of
adjudication, keyed on `(slug, bucket)`; the companion write-up lives in
canonical-work-queue at `non-roadmap/feature-dashboard/LEDGER-EXTRACTION.md`.
A row that disagrees with the prose is a transcription bug and should be
corrected against the prose, never deleted to make a check pass. When
`calibration_check` reports a disagreement there are three things it can be,
and it prints the round, date, `source_line`, reason and current detector
output so you can tell them apart:

- the detector regressed — fix the detector;
- the ledger row is now stale — update it, moving the current top-level event
  into its `history` list and writing the new verdict, `round`, `date`,
  `reason` and `source_line` in its place;
- the charm changed upstream, or a later round moved it between buckets — add
  an entry to `calibration-exceptions.yaml` with a reason and a citation.

`scanned_sha` separates the first of those from the third. Where a round cited
a permalink — 206 of the ledger's 363 verdict events, essentially everything
from #21 on — the SHA it read is on the row, and the check compares it against
the `repo_sha` the committed scan read, so it can say "this charm moved" rather
than leaving that to whoever reads the output. Most cannot be blamed upstream:
111 of the 160 comparable in-scope rows are at a different commit today, so a
charm having moved narrows the search rather than settling it. A row carrying
no SHA is checked exactly as before — the field qualifies a divergence, it
never causes or excuses one. New rows should carry one; it comes off the
evidence permalink (GitHub, opendev and Launchpad all appear). The
collect-status bucket contributes none of the 160: all 52 of its events come
from rounds 1-4 and 15, which predate the habit of citing one, so those 44 rows
are checked for their verdict but never for movement.

Exceptions name the verdict they were written against, so correcting a ledger
row invalidates its exception rather than carrying it over, and the check
reports entries that no longer accept anything so the list shrinks as the gaps
close. The 17 false-positive entries in it are the open detector gaps behind
LEDGER-EXTRACTION.md's live-bucket census of 120 TP / 133; each names the
follow-up that tracks it.

## Workflows

- `ci.yaml` — pytest matrix (3.10 / 3.12) + `make lint` + `make calibration`.
- `zizmor.yaml` + `actionlint.yaml` — audit workflow files.
- `dependency-review.yaml` — PR-only gate on new dependency CVEs / licences.
- `rocks.yaml` — weekly cron + `workflow_dispatch`. Re-runs `rockfind` and
  opens/updates a PR against `rocks.csv` (a rolling `rocks-refresh` branch,
  force-pushed). Needs `ROCKS_TOKEN`: a fine-grained PAT scoped to this
  repo only, stored as an *environment* secret on the `rocks` environment
  (repo-level secrets are readable by every workflow; this token can write).
  The default `GITHUB_TOKEN` won't do — it can only code-search the repo it
  belongs to, and a PR opened with it would not trigger `ci.yaml`. Unlike
  `scan.yaml` this proposes rather than pushes, because the CSV is source data
  that wants review.
- `scan.yaml` — weekly cron + `workflow_dispatch`. Runs
  scan → score → (optional llm-score) → scan-rocks → pairs → dashboard →
  snapshot → trend, then pushes refreshed artefacts back to `main` via an explicit
  token-in-URL remote. The charm workdir is cached between runs and
  `ensure_clone` refreshes each clone, so a cached charm is re-scanned at
  the current commit rather than the one it was first cloned at. A refresh
  that fails is not fatal — a week-old reading beats dropping the charm — but
  it is recorded as `__meta__.stale`, because a silently-frozen charm is
  indistinguishable from one that simply has not changed.

Pin third-party actions to a commit SHA with the version in a trailing
comment. `actions/*` and `pypa/*` may ride a tag (matches the wider
ecosystem convention).

## What's worth asking before changing

- Scoring rules in `charmtally/scoring.py` — the rationale strings are
  user-facing; if you change a rule, update the rationale too.
- `charmtally/features.yaml` — adding a feature is fine; renaming or removing
  one breaks every downstream snapshot. Prefer additive changes.
- `adoption.METRICS` — the point of the scorecard is that it is short and
  stable. Adding a metric is a product decision, not a refactor; metric keys
  are also bookmark/JSON identifiers, so rename nothing.
- The LLM prompt or model in `charmtally/llm_score.py` — both feed
  `prompt_version()`, so editing either invalidates every cached verdict
  and the next run re-spends against the budget.
