# Build Plan — graph edges + bounded traversal + vector lines (issue 20)

slug: `graph-edges-bounded-traversal-vector-lines-issue-2` · status: `exported` · from frame: `graph-edges-bounded-traversal-vector-lines-issue-2`

> data-refinery's store grows real graph edges, a bounded scope-filtered neighbors traversal, and persisted vector/chunk lines — eidetic's composite recall bundle (eidetic-cli#37) upgrades from client-side degrade to full tiers entirely through data_refinery.store imports

## Tasks

### t1 — Shared bounded BFS engine: data_refinery/store/neighbors.py + export via __all__ + tests/test_store_neighbors.py

- instruction: read the spec's Requirements for c5/c6/c17/c23-c25/c30 first (docs/specs/2026-07-26-graph-edges-bounded-traversal-vector-lines-issue-2.md); touch ONLY data_refinery/store/neighbors.py (new), data_refinery/store/__init__.py (export), tests/test_store_neighbors.py (new); resolve hops through backend.get + can_serve — never backend.all(); write the no-leak and equivalence tests before the engine
- covers: c1, c5, c6, c17, c23, c24, c25, h4, h10, h11, h20, h21
- acceptance:
  - neighbors(seed_ids, *, scope, depth, max_nodes, backend) is importable from data_refinery.store and listed in __all__; result carries nodes as (envelope, depth, via) in discovery order, edges as (src, rel, dst), truncated: bool
  - parametrized equivalence test: identical node set, edge list, and truncated flag across files/mongo/neo4j on the same dataset (shared backend fixture)
  - per-hop no-leak: a planted private link is never returned and never expanded through; a private seed produces output byte-identical to a nonexistent seed (seeds are hop zero)
  - edge-list no-side-channel: a served node linking to a private target and one linking to a nonexistent id produce byte-identical output
  - truncated only fires when genuinely admissible material was cut (resolve-and-test before setting); depth=0 returns seeds only, non-truncated
  - a self-link and a two-node cycle terminate within bounds, each node returned exactly once; malformed links/supersedes shapes (non-list, non-str, None) mean no edges, never a crash

### t2 — neo4j edge projection: LINKS_TO/SUPERSEDES constants, transactional reconcile, placeholder nodes, placeholder dedup-as-insert — data_refinery/store/backends/neo4j.py + extended _FakeNeo4jSession (tests/conftest.py) + tests/test_store_adapters.py

- instruction: read the spec's c2/c3/c16/c26-c28 requirements + instructions first; touch ONLY data_refinery/store/backends/neo4j.py, tests/conftest.py, tests/test_store_adapters.py; extend the fake BEFORE the adapter (unknown Cypher failing loudly is the guard); the reconcile must be one statement/tx; remember the existing-id branch skips `_DEDUP_BY_HASH` — placeholder conversion must dedup as an insert (the three-put test)
- covers: c2, c3, c8, c16, c26, c27, c28, h2, h3, h9, h22, h23, h24
- acceptance:
  - upsert with links=[a,b], supersedes=c yields exactly (d)-[:LINKS_TO]->(a),(b) and (d)-[:SUPERSEDES]->(c); re-upsert with links=[a] removes the stale b edge; an identical second upsert changes nothing
  - LINKS_TO and SUPERSEDES exist only as module-level literal constants; no caller data ever reaches relationship-type or label position (the issue-18 whitelist gate still guards every interpolation)
  - placeholders: MERGE ... ON CREATE SET t.placeholder=true, no content/hash/scope/type; get/list/all/_node_to_envelope skip them; real upsert converts in place with edges intact and no duplicate node
  - placeholder conversion runs {hash,scope} dedup as an insert: put A(hash H, scope S); put B(links=[X]); put X(hash H, scope S) leaves exactly one node with hash H in S
  - stale-delete + edge-MERGE execute as one Cypher statement/transaction; a fault injected between node write and reconcile (via the fake) leaves either the old or the new edge set, never a mix
  - rebuild test: drop every LINKS_TO/SUPERSEDES edge, re-upsert all envelopes, edge set is identical — edges proven derivable from metadata
  - the extended fake recognizes every new query against the adapter's own constants and still fails loudly on unknown Cypher; test_no_optional_top_import passes (import neo4j stays inside function bodies)

### t3 — Scope no-leak suite additions for neighbors: tests/test_scope_no_leak.py gains parametrized neighbors cases

- instruction: additions-only to tests/test_scope_no_leak.py, parametrized over the shared backend fixture (conftest.py:202-209); mirror the existing five tests' style; never modify an existing assertion — the diff to existing tests must be pure additions
- depends on: t1
- covers: c10, h7, h12
- acceptance:
  - planted-private-link, private-seed, and edge-side-channel cases run over the shared files/mongo/neo4j backend fixture in test_scope_no_leak.py
  - every pre-existing assertion in test_scope_no_leak.py and test_store_backends.py is unmodified (the diff to those files is additions-only)
  - the full pytest suite passes offline — no docker, no network, no DATA_REFINERY_LIVE

### t4 — CLI verb 'store neighbors': cli/_commands/store.py register + shim + bound validation, tests in tests/test_store_cli.py

- instruction: touch ONLY data_refinery/cli/_commands/store.py + tests/test_store_cli.py; follow cmd_store_migrate (store.py:138-160) as the shim template and _add_scope_flags/_add_backend_flag/_add_json_flag for flags; validate bounds before dispatch so negatives exit 1 with hint in both output modes
- depends on: t1
- covers: c7, c29, h25
- acceptance:
  - store neighbors emits a one-line JSON result on stdout in --json mode and readable text otherwise; stdout and stderr never mix
  - negative --depth or --max-nodes exits 1 with a hint in both --json and text modes (structured {code,message,remediation} on stderr in JSON mode)
  - with the [store] extra absent, --backend mongo|neo4j exits 2 with the install hint; argv carries only scalars and id lists

### t5 — Docs + Contract 6 + tier-3 closure + version bump: explain catalog, learn, overview, README, docs/contract.md, mongo docstring check, pyproject/CHANGELOG

- instruction: six-surface checklist in one commit: catalog.py ENTRIES + a `_STORE_NEIGHBORS` block, learn.py `_TEXT`, overview.py `_VERBS`, README table, docs/contract.md Contract 6 (neighbors JSON shape, default bounds, edge projection + placeholder convention, tier-3 closure VERBATIM: 'record text is the atomic citable unit, a verbatim quote/copy backup of source; anything LLM-written is degraded from source'), contract version 5->6; bump package minor via the version-bump skill; run teken cli doctor . --strict before done
- depends on: t2, t4
- covers: c7, c15, h6, h8
- acceptance:
  - explain 'store neighbors' resolves; learn stays >=200 chars with all rubric markers and names the verb; overview and the README table list it; teken cli doctor --strict passes
  - docs/contract.md gains a Contract 6 section: the neighbors JSON shape, default bounds, the edge-projection + placeholder convention, and the tier-3 closure verbatim ('record text is the atomic citable unit, a verbatim quote/copy backup of source; anything LLM-written is degraded from source'); contract version bumps 5 to 6
  - package minor version bump via the version-bump skill (pyproject + Keep-a-Changelog entry); mongo.py's no-embeddings docstring revised only if its wording contradicts the closure

### t6 — Cross-backend e2e demo + invariant sweep: new tests/test_store_neighbors_e2e.py

- instruction: new file tests/test_store_neighbors_e2e.py only; fresh-store per backend via the fixtures; assert relationships in the neo4j fake's graph state; the quality/refine-untouched and files-layout-unchanged checks are diff assertions recorded for the PR description, not runtime tests
- depends on: t1, t2
- covers: c11, c12, c19, c20, h13, h14, h16, h17
- acceptance:
  - fresh-store e2e per backend: put envelopes with links/supersedes, call store.neighbors(), receive nodes+edges+truncated; on the neo4j fake the relationships are present in the graph state
  - the shipped diff contains zero changes under data_refinery/quality/ and data_refinery/refine/ (asserted by the PR diff, recorded in the PR description)
  - no new on-disk shape: the files backend's glob, gitignore body, and file layout are byte-identical before and after; the spec's before-state claims (no relationship Cypher, no neighbors symbol pre-change) remain verifiable in git history at the parent commit

### t7 — Consumer follow-up: post the adoption brief on issue #20 and eidetic-cli#37

- instruction: use the communicate skill's post-comment script so signing is automatic; the mapping in the brief may reference ONLY public data_refinery.store names (neighbors, Envelope, Scope, get_backend) — if a draft mentions Cypher, labels, or file formats, it violates spec claim c1/h1; post only after the release version exists on PyPI
- depends on: t5, t6
- covers: h1, h5, c18, h15, c21, h18, c22, h19
- acceptance:
  - comments posted on agentculture/data-refinery-cli#20 and agentculture/eidetic-cli#37 stating the released version, the pin bump needed (past 0.6), and the _traverse -> store.neighbors passthrough mapping expressed only in public store API names (no Cypher, no file formats)
  - the brief restates the two merge-point success signals (data-refinery PR green with the no-leak suite; eidetic follow-up green with its bundle e2e suite over the passthrough) so eidetic's side is filed, not assumed; posts auto-sign per repo convention

## Risks

- [unknown_nonblocking] files-BFS per-hop cost: each hop re-scans every scope file via the can_serve-gated get path (files.py:280-286), O(store) per node — acceptable at current store sizes; batching/multi-get is the known later optimization (park v3 from the challenge pass) (task t1)
- [unknown_nonblocking] transactionality of edge reconciliation is proven against the offline fake only — CI is hermetic by design, so live-bolt behavior is exercised solely via the opt-in DATA_REFINERY_LIVE path; residual fake-vs-real drift risk (task t2)
- [follow_up] eidetic's adoption (pin bump + passthrough swap) is outside this repo's control — merge-point 2 of the success signal lands on their timeline; t7 files the brief so it is tracked, not assumed (task t7)
- [follow_up] neo4j real-edge read swap (replacing the metadata-BFS with edge Cypher under the same signature) and the pre-population backfill it would need are deliberately deferred (park v2) — the equivalence test is the guard when that lands
