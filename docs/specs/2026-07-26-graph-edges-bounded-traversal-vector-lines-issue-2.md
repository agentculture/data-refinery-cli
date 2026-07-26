# graph edges + bounded traversal + vector lines (issue 20)

> data-refinery's store grows real graph edges, a bounded scope-filtered neighbors traversal, and persisted vector/chunk lines — eidetic's composite recall bundle (eidetic-cli#37) upgrades from client-side degrade to full tiers entirely through data_refinery.store imports
> instruction: verify at the end by grepping eidetic's diff for 'cypher|jsonl|_MATCH|MERGE' — the consumer change must contain none of it, only data_refinery.store call sites

## Audience

- eidetic-cli first (the pinned consumer, importing data_refinery.store directly — backend.py:31-34); transitively embodiment's muse memory-compiler (eidetic#37's requester); and any mesh consumer of the generic store surface

## Before → After

- Before: the neo4j backend is a flat KV wearing a graph costume — four fixed single-node Cypher queries, metadata an opaque JSON string, zero relationship Cypher (s2); no traversal or multi-get endpoint exists and no bound parameter exists anywhere in the store surface (s1); eidetic BFS-walks client-side over metadata ids and re-embeds full record text per query (s10)
- After: one store.neighbors() call returns a scope-safe bounded neighborhood — envelopes with depth/via, an edge list, and an honest truncated flag — on any backend; neo4j additionally carries real LINKS_TO/SUPERSEDES relationships reconciled at every upsert; tier 3 is closed by the documented 'record text is the atomic citable unit' decision; eidetic reaches full bundle tiers by swapping `_traverse` for a passthrough and bumping its pin past 0.6

## Why it matters

- the storage mechanics land on the side of the boundary that owns node labels and file formats (the #8 settlement: consumers never construct storage paths or Cypher) — eidetic gets full tiers without hand-rolling graph knowledge against data-refinery internals, and every other consumer inherits the same traversal for free

## Requirements

- neo4j upsert projects metadata['links'] (list[str]) / metadata['supersedes'] (str|None) into first-class relationships between :Document nodes — today backends/neo4j.py has zero edge Cypher (four fixed single-node queries, neo4j.py:41-92, metadata an opaque JSON string at :170); upsert (:119-174) must additionally MERGE edges and reconcile them on re-upsert; delete already DETACH DELETEs (:194-198) so edges drop with the node
  - instruction: project edges inside upsert after the node MERGE: read metadata['links'] (list) / metadata['supersedes'] (single id), tolerate absent or malformed values as no-edges; MERGE each edge and delete stale LINKS_TO/SUPERSEDES edges not in the new set so re-upsert reconciles; extend `_FakeNeo4jSession` with the new query constants
  - honesty: after upsert of an envelope with links=[a,b] and supersedes=c, the graph holds exactly (d)-[:LINKS_TO]->(a),(b) and (d)-[:SUPERSEDES]->(c); a re-upsert with links=[a] removes the stale b edge; a second identical upsert changes nothing (reconciliation is idempotent)
- relationship types stay fixed identifiers (LINKS_TO / SUPERSEDES), never interpolated from data; any dynamic Cypher fragment follows the issue-18 validate-before-interpolate double-gate precedent (`_type_label` at neo4j.py:49-64, re-validated at :135-151 including read-back of stored values)
  - instruction: declare relationship types as module-level literal constants next to the existing Cypher constants; no f-string ever places caller data in type/label position; if Sonar flags the query building, mirror the recorded S6353 pushback rationale rather than widening the whitelist
  - honesty: LINKS_TO and SUPERSEDES appear only as literal constants in the adapter — no caller-supplied string ever reaches relationship-type or label position without passing the issue-18 whitelist re-validation
- scope filtering applies at every hop: each discovered node passes can_serve exactly like list does today (files.py:280-286 `_visible`, mongo.py:108-114, neo4j.py:176-189), and a scope-rejected node is a dead end whose edges are never expanded — mirroring eidetic's proven no-leak predicate (eidetic recall.py:140-166, traverse.py:96-174) and its planted-private-link e2e test
  - instruction: resolve every hop through the backend's scope-filtered get path; a can_serve-rejected node is a dead end whose edges are never enqueued; write the planted-private-link test first, parametrized over the files/mongo/neo4j fixture
  - honesty: a public-scope neighbors() call whose seed links to a private record never returns that record AND never traverses through it to anything beyond — proven by planted-private-link tests parametrized over all three backends
- neighbors() returns what the consumer already reads: per-node (envelope, depth, via-kind) plus an edge list and a truncated flag — eidetic's `_traverse` (recall.py:206-223) reads node.record/node.depth and surfaces TraversalResult.truncated verbatim; its tests pin truncated = genuinely-admissible material actually cut (traverse.py:123-145 resolves-and-tests before counting), so the server-side flag matches that semantic or eidetic keeps resolving client-side
  - instruction: return a small result type — nodes as (envelope, depth, via) in discovery order, edges as (src, rel, dst), truncated: bool — and set truncated only after resolving-and-testing that cut material was genuinely admissible (mirror eidetic traverse.py:123-145)
  - honesty: eidetic's `_traverse` becomes a thin mapping from the neighbors() result to TraversalNode(record, depth, via) + truncated with every existing eidetic traversal/bundle test passing unmodified — including truncated meaning genuinely-admissible material actually cut
- the store neighbors CLI verb repeats the six-surface checklist every prior verb touched: register() in cli/_commands/store.py:229-274, explain catalog ENTRIES (catalog.py:342-373), learn text (learn.py:14-57), overview subjects (overview.py:27-37), README verb table (:73-89), and docs/contract.md — new verb = minor bump per the versioning table (:449-459), contract version 5 to 6
  - instruction: run the six-surface checklist as one commit: register() parser + cmd_store_neighbors shim, catalog entry, learn text, overview line, README row, contract.md Contract 6 section; minor package version bump via the version-bump skill
  - honesty: explain 'store neighbors' resolves, learn/overview mention the verb, the README table lists it, docs/contract.md pins its exact JSON shape under contract version 6, and teken cli doctor --strict passes
- tests join the existing offline harness: extend the recorded-Cypher fake (`_FakeNeo4jSession`, conftest.py:99-170, which asserts Cypher against the adapter's own constants), add neighbors no-leak cases to the parametrized backend suite (test_scope_no_leak.py over conftest.py:202-209), keep 'import neo4j' inside function bodies (test_no_optional_top_import.py AST walk), and test the capability gate at both library level and CLI level in --json and text modes (test_store_migrate.py:403-408, :469-477 precedent)
  - instruction: extend the conftest fakes before touching the adapter (the fake asserting unknown Cypher loudly is the guard); keep every 'import neo4j' inside function bodies; add neighbors cases to test_scope_no_leak.py over the shared backend fixture
  - honesty: the full pytest suite passes offline (no docker, no network): the extended _FakeNeo4jSession recognizes the new edge/traversal Cypher against the adapter's own constants, test_no_optional_top_import still passes, and test_scope_no_leak gains neighbors cases over the three-backend fixture
- dangling link/supersedes targets are MERGEd as placeholder :Document nodes at upsert so the edge exists before the target arrives; a documented convention distinguishes placeholders in all()/list until re-upsert of the real envelope fills them in (q2)
  - instruction: implement placeholders as MERGE (t:Document {id}) ON CREATE SET t.placeholder=true (no content/hash/scope/type); make _node_to_envelope and all()/list skip placeholder nodes; upsert of the real id clears the flag via the existing MERGE path; document the convention in contract.md
  - honesty: a placeholder node created by edge projection never surfaces as an envelope through get/list/all (the convention marks it and readers skip it), and a later real upsert of that id converts it in place — edges intact, no duplicate node
- neighbors() ships backend-neutral: a can_serve-gated metadata-BFS over links/supersedes serves files and mongo (the get/list-shaped path), and neo4j may later swap real-edge Cypher underneath the same signature — full function on the default files backend, no capability gate, no silent partiality (q3)
  - instruction: implement one shared BFS in data_refinery/store/ (not per-backend) that resolves ids via the backend's can_serve-gated get path; neo4j may later override with real-edge Cypher behind the same signature — keep the parametrized equivalence test as the guard
  - honesty: on the same dataset, neighbors() returns the same node set, edge list, and truncated flag on files, mongo, and neo4j — proven by a parametrized equivalence test over the shared backend fixture
- neighbors() lands as a module-level store function dispatching outside the 5-method Backend Protocol (the migrate placement precedent, minus its gate): the shared metadata-BFS serves every backend, so the only error path is missing-optional-driver exit 2 for mongo/neo4j (neo4j.py:208-215) — supersedes c4's migrate-style exit-1 capability gate, obsoleted by the q3 decision (c17)
  - instruction: place neighbors() beside migrate() (module-level in data_refinery/store/, exported via __all__); driver absence surfaces naturally through get_backend's build path as CliError code 2 — add no verb-level backend gate
  - honesty: calling neighbors(backend='files'|'mongo'|'neo4j') all succeed on a populated store; the only raised error is CliError code 2 when the optional driver is absent — no exit-1 unsupported-backend path exists for this verb
- edges appear in a neighbors() result only between two served nodes: an edge to a scope-rejected target and an edge to a nonexistent target produce identical output (no edge, no marker) — otherwise the edge list becomes a side-channel confirming a private record exists; also matches eidetic's silent dangling-skip and makes the cross-backend equivalence test (h10) achievable
  - honesty: tests on all three backends assert: a served node linking to a private record and a served node linking to a nonexistent id produce byte-identical neighbors() output — no edge, no marker, no count difference
- seed ids pass can_serve exactly like discovered nodes: neighbors(seeds=[private_id], scope=public) serves nothing from that seed and does not expand it — indistinguishable from a nonexistent seed; entry is hop zero, not an exemption
  - honesty: neighbors(seeds=[private_id], scope=public) returns empty nodes and edges with truncated=false — byte-identical to neighbors(seeds=['no-such-id'], scope=public)
- edge reconciliation is transactional: the stale-edge delete + new-edge MERGE execute as one Cypher statement (or one explicit transaction), so a crashed or concurrently-raced upsert leaves either the old or the new edge set, never a mix — today's upsert is already three separate _run() calls (neo4j.py:136-173), and edges must not add a fourth partial-failure seam
  - honesty: a fault injected between the node write and the edge reconcile (via the fake session) never leaves a half-reconciled edge set observable — the graph shows either the pre-upsert or the post-upsert edges
- placeholder conversion preserves insert-dedup: upsert onto an existing node skips `_DEDUP_BY_HASH` by design (neo4j.py:120-126, :153-162), so a real envelope arriving at a placeholder id must still run the {hash,scope} dedup as an insert — without this, put A(hash H), put B(links=[X]), put X(hash H) leaves two nodes with the same hash in the same scope, silently breaking the dedup invariant c10 promises unchanged
  - honesty: put A(hash H, scope S); put B(links=[X]); put X(hash H, scope S) leaves exactly one node with hash H in scope S — behavior identical across files, mongo, and neo4j (the parametrized dedup test gains this placeholder case)
- the CLI verb validates caller-stated bounds — negative --depth/--max-nodes exit 1 with a hint (mirroring eidetic's _validate_bounds, recall.py:105-118) — and docs/contract.md documents the defaults so the caller-stated-budget contract is pinned, not implied
  - honesty: store neighbors --depth -1 (and --max-nodes -1) exits 1 with a hint in both --json and text modes; contract.md's Contract 6 section states the default bounds

## Honesty conditions

- eidetic can build all four bundle tiers through data_refinery.store imports alone — zero Cypher or file-format knowledge crosses the boundary (the issue's own final acceptance criterion)
- the existing scope-no-leak and CRUD/dedup-idempotency suites (test_scope_no_leak.py, test_store_backends.py) pass with zero modified expectations — the change never edits an existing assertion in them
- the shipped diff contains zero changes under data_refinery/quality/ and data_refinery/refine/
- the change adds no new on-disk file shape at all (tier 3 closed, edges live inside neo4j) — the files backend's glob, gitignore body, and file layout are byte-identical before and after
- docs/contract.md records the closure verbatim — record text is the atomic citable unit, a verbatim quote/copy backup of source (LLM-written text is degraded from source) — and no chunk/embedding field, sidecar, or endpoint ships anywhere in the change
- eidetic-cli#37 names exactly these tiers and embodiment's muse spec as the requester, and eidetic adopts through the pinned [store] extra — no other consumer needs changes to keep working (the surface is additive)
- re-checkable claims about today: grep finds no relationship Cypher in the adapter, no neighbors symbol in the store surface, and eidetic's traverse.py client-side walk exists at its cited lines — all verified in scope entries s1/s2/s10
- end-to-end demo works on a fresh store: put envelopes with links/supersedes on each backend, call store.neighbors(), receive nodes+edges+truncated; on neo4j the relationships are visible in the graph; contract.md carries the tier-3 closure
- the #8 boundary settlement stays intact: after adoption, eidetic's repo contains no Cypher, no store-path construction, and no data-refinery file-format knowledge — only data_refinery.store call sites
- measurable at two merge points: data-refinery's PR lands with the parametrized neighbors no-leak tests + teken gate green; eidetic's follow-up PR lands with its bundle e2e suite (incl. the planted-private-link test) green over the passthrough
- a rebuild test proves derivability: drop every LINKS_TO/SUPERSEDES relationship, re-upsert all envelopes from their stored metadata, and the edge set is identical to before the drop
- a store containing a self-link and a two-node cycle terminates within bounds and returns each node exactly once, on all three backends

## Success signals

- eidetic replaces its client-side discover() walk with the store call and its bundle e2e suite still passes unchanged — including the planted-private-link leak test; on data-refinery's side the parametrized no-leak suite covers neighbors across files/mongo/neo4j and teken cli doctor --strict stays green

## Scope / boundaries

- scope and dedup semantics stay unchanged (the issue's own 'same additive spirit as 0.11 typed labels'): dedup key {hash, scope} never gains an edge dimension, can_serve stays fail-closed, and all() remains the unfiltered maintenance path (`test_all_is_unfiltered_maintenance_path`, test_scope_no_leak.py:22-51) — neighbors takes the get/list-shaped filtered tier, never the all() tier
- quality and refine stay untouched by construction: checks.py sees only Envelope lists via the Backend protocol (checks.py:123-154, zero filesystem knowledge), and refine/dataset.py uses Envelope/content_hash as in-memory primitives only (dataset.py:40-41) — no change to either package is in scope
- any new on-disk shape must not collide with the files backend's naive `*.jsonl` glob — all() (files.py:113-118) and migrate() (:164) sweep every `*.jsonl` in the base dir through Envelope.from_dict, and the fail-closed .gitignore whitelist only un-ignores literally `*__public.jsonl` (files.py:24-26) — so chunk/vector sidecars either use a non-`jsonl` shape, or ride as first-class Envelopes with a distinct type inside the existing scope files
- tier 3 is closed, not built: record text is the atomic citable unit — a record's text is a verbatim quote/copy backup of its source (anything LLM-written is degraded from source), so no persisted chunk/embedding shape ships; the closure is documented in docs/contract.md per the issue's own 'or a documented decision' acceptance clause (q1)
  - instruction: write the closure as a short 'Tier 3 — closed' subsection in docs/contract.md's Contract 6 section, citing issue #20's acceptance clause; revise mongo.py's docstring disclaimer only if its wording contradicts the closure
- metadata stays the single source of truth for graph structure; neo4j edges are a derived, rebuildable projection — recovery from any edge-projection bug is: drop all LINKS_TO/SUPERSEDES relationships, re-upsert (or re-project) from metadata, and the graph is restored; no data lives only in edges

## Non-goals

- no memory semantics leak in: metadata stays an opaque uninterpreted bag (envelope.py:6-9, free dict, no schema), lifecycle/source filtering and reinforcement stay eidetic's client-side concern (recall.py:140-166 layers them on top; reinforcement is eidetic#37's own open question) — the store stays fetch-only and mechanical, no synthesis
- CI stays hermetic: tests.yml has no services block and DATA_REFINERY_LIVE is never set, so the new features are tested entirely against the injected fakes (conftest.py:49-181) — no live neo4j/mongo container becomes a test dependency; test_live_stack.py stays opt-in reachability only

## Assumptions

- eidetic consumes purely via imports — backend.py:31-34 is the sole data_refinery import site and the pin is 'data-refinery-cli[store]>=0.6,<0.7' (eidetic pyproject:24) — so shipping requires an eidetic-side pin bump; eidetic keeps its client-side can_serve predicate as defense-in-depth regardless (recall.py:151 comment), so the store-side per-hop filter is necessary but never solely relied upon
  - instruction: when shipped, comment on issue #20 and eidetic-cli#37 with the new version + the passthrough swap needed (pin bump past 0.6, `_traverse` to store.neighbors mapping) so the consumer-side follow-up is filed, not assumed
- the shared BFS is cycle-safe: links are arbitrary caller ids so self-links and cycles are normal data, and a visited-set guarantees termination with each node returned exactly once — eidetic's discover() already behaves this way and the equivalence test would catch a divergence

## Scope exploration

- `s1` — `data_refinery/store/__init__.py + store/backend.py`: public API is put/get/list/migrate/get_backend only (__init__.py:31-86); the Backend Protocol is exactly five methods, upsert/get/list/all/delete (backend.py:33-44), with no traversal and no bound/limit parameter anywhere in the store surface — depth/max_nodes are net-new shapes; migrate.py:63-71 is the function-level capability-gate precedent that keeps the Protocol uniform
  - seeds: `c4`
- `s2` — `data_refinery/store/backends/neo4j.py`: flat KV wearing a graph costume, confirmed: four fixed single-node Cypher constants (:41-92), metadata written as an opaque JSON string (:170), zero relationship Cypher anywhere; the issue-18 label projection shows the validate-before-interpolate double-gate (:49-64, :135-151); get/list can_serve per row (:176-189), all() unfiltered (:191-192), delete is DETACH DELETE (:194-198)
  - seeds: `c2`, `c3`
- `s3` — `data_refinery/store/envelope.py`: metadata is a free dict with zero structural validation (a non-dict is silently coerced to {}, :102-103) and the docstring pins 'no memory semantics' (:6-9); only type (:43-66) and, in from_dict, visibility are validated — so links/supersedes shape-checking would be net-new, and dangling/cross-scope ids are unvalidated at ingest by design
  - seeds: `c2`, `c13`
- `s4` — `data_refinery/store/backends/files.py`: one JSONL per scope (`<name>__<visibility>.jsonl`) under DR_DATA_DIR; list/get route through `_visible` which applies can_serve per record across ALL scope files (:280-286) — the exact per-node gate a traversal degrade reuses; all() and migrate() glob `*.jsonl` naively (:113-118, :164) and the fail-closed .gitignore whitelist only un-ignores `*__public.jsonl` (:24-26), constraining any sidecar shape
  - seeds: `c5`, `c12`
- `s5` — `data_refinery/store/backends/mongo.py`: single flat 'envelopes' collection, document = Envelope.to_dict() + `_id`, metadata as native nested BSON (unlike neo4j's string), no explicit indexes; get/list apply can_serve per document (:101-114) — the same per-node gate; docstring explicitly disclaims embeddings and memory fields (:9-11), the current-state text tier 3 would revise
  - seeds: `c5`
- `s6` — `data_refinery/quality/checks.py + data_refinery/refine/dataset.py`: quality verbs see only Envelope lists via the Backend protocol — dedup calls backend.all() and backend.delete (checks.py:123-141), integrity/freshness take materialized lists (:147-216), zero filesystem knowledge; refine imports only Envelope/content_hash as in-memory primitives (dataset.py:40-41) — both packages untouched unless a sidecar leaks into all()
  - seeds: `c11`
- `s7` — `cli/_commands/store.py + explain/catalog.py + learn.py + overview.py + README.md`: every prior store verb touched the same six surfaces — register() (store.py:229-274), catalog ENTRIES (catalog.py:342-373), learn `_TEXT` (learn.py:14-57), overview _VERBS (overview.py:27-37), README table (:73-89), contract doc; store migrate (store.py:138-160) is the thin argv-to-library shim template, and no callable-across-argv issue arises since neighbors takes only scalars/id lists
  - seeds: `c7`
- `s8` — `docs/contract.md`: contract version 5; pinned JSON shapes for put/get/list/migrate (:68-105); the documented capability gate is exit 1 for unsupported-backend vs exit 2 for missing driver; versioning table (:449-459): new verb = minor, tag-scheme change = major; convention suggests a Wave 5 (verb) and/or Contract 6 (shape) section mirroring Contract 5's structure
  - seeds: `c7`, `c10`
- `s9` — `docker-compose.yml + docs/stack-image.md + .github/workflows/publish-stack.yml`: stack pins neo4j:5-community (minor-unpinned, apoc only — no GDS) and mongo:8.0 with no vector config; publish-stack.yml republishes the GHCR stack image on any docker-compose.yml change since the previous tag (compose-diff gate, :70-84) — so a plugin/tag change for tier 3 auto-republishes; only binds if tier 3 goes the vector-index route
- `s10` — `eidetic-cli (consumer: traverse.py, recall.py, memory/backend.py, record.py, pyproject)`: v1 client-side bundle already shipped: BFS over exactly links (list, record.py:48) + supersedes (single id, :53) with --depth default 1 / --max-nodes default 20 (seeds exempt), per-hop can_serve predicate with rejected nodes as dead ends (recall.py:140-166, traverse.py:96-174), truncated = genuinely-admissible-cut (traverse.py:123-145); links/supersedes ride as top-level metadata keys (backend.py:264-311); imports data_refinery.store directly, pin >=0.6,<0.7 (pyproject:24); no chunking, no persisted embeddings anywhere — embeds fresh per query (scoring.py:354-365)
  - seeds: `c6`, `c9`
- `s11` — `tests/ + .github/workflows/tests.yml`: all backend tests are offline via injected fakes — the recorded-Cypher `_FakeNeo4jSession` asserts queries against the adapter's own constants (conftest.py:99-170) so new edge Cypher must extend it; test_scope_no_leak.py is a parametrized files/mongo/neo4j suite neighbors must join; test_no_optional_top_import.py AST-walks for lazy imports; migrate's gate is tested at lib + CLI in both output modes (test_store_migrate.py:403-408,:469-477); CI is hermetic single-python 3.12, no new Sonar/coverage config needed
  - seeds: `c8`, `c14`
- `s12` — `grep links|supersedes|embed|vector|chunk across data_refinery/`: zero matches for links/supersedes anywhere in the package; embed/vector/chunk exist only as negations ('no embeddings' mongo.py:9-10) or future markers ('mongo (vectors) and neo4j (graph) are a later granularity', migrate.py:12) — all three asks are greenfield here, extending nothing partial
  - seeds: `c2`
- `s13` — `challenge pass / security lens: neighbors() output as a side-channel (edge list + seed handling)`: the served envelope's own metadata already exposes raw link ids, so the leakable bit is existence-confirmation, not the id — private and nonexistent targets must be indistinguishable in output; seeds are hop zero and get no exemption
  - seeds: `c24`, `c25`
- `s14` — `challenge pass / concurrency lens: neo4j upsert write path (neo4j.py:119-174)`: upsert is already three separate _run() calls with no transaction; adding edge reconcile as further statements creates a partial-failure seam a crash or concurrent writer can expose — reconciliation must be atomic
  - seeds: `c26`
- `s15` — `challenge pass / adjacent-systems lens: placeholder convention x the existing-id upsert branch (neo4j.py:120-126, :136-162)`: the existing-id branch skips `_DEDUP_BY_HASH` by design, so a placeholder makes the real envelope's arrival look like a replace and silently defeats {hash,scope} dedup — placeholder conversion must dedup as an insert
  - seeds: `c27`
- `s16` — `challenge pass / reversibility lens: edges as derived state`: links/supersedes in metadata remain authoritative; edges are a pure projection, so the recovery path from any projection bug is drop-and-reproject — worth pinning as a boundary so no future change stores graph-only data in edges
  - seeds: `c28`
- `s17` — `challenge pass / operations lens: CLI bound validation + defaults`: the spec stated caller-passed bounds but neither validation nor defaults; eidetic validates negatives (recall.py:105-118) and the contract should pin defaults
  - seeds: `c29`
- `s18` — `challenge pass / failure-mode lens: cycles, self-links, malformed metadata in the shared BFS`: links are arbitrary caller ids — self-links, cycles, and non-list/non-str shapes are normal inputs; upsert-side tolerance was already specced (c2 instruction), BFS-side cycle-safety was assumed but unstated
  - seeds: `c30`
- `s19` — `challenge pass / lifecycle lens: pre-populated stores (eidetic committed .eidetic/memory + home-dir stores)`: records upserted before this version have no projected edges; because neighbors() v1 is metadata-BFS everywhere, traversal works on day one with zero backfill — backfill parked as follow_up for the real-edge-read swap
- `s20` — `challenge pass / observability lens: seeing and undoing a bad projection`: no new observability surface needed: the edge set is fully derivable from metadata (c28), stack logs stay docker-side, and the rebuild test doubles as the recovery drill; residual perf uncertainty on the files-BFS hop cost parked nonblocking

## Open / follow-up

- neo4j edge backfill for stores populated before this version: neighbors() v1 reads the metadata-BFS on every backend, so traversal needs no backfill — edges materialize per-record on re-upsert; a backfill/re-project helper becomes relevant only when neo4j swaps real-edge Cypher in for reads (the c17 later-swap)
