# data-refinery-cli consumer contract

This is the surface a consumer (eidetic-cli first) may **pin against**. It is
versioned and governed by semver discipline: a change to any documented JSON
shape, exit-code meaning, or the image tag scheme requires a **version bump** in
[`pyproject.toml`](../pyproject.toml) (the `version-check` CI job enforces a bump
on every PR).

- **Contract version:** `6` (adds `store neighbors` — bounded, scope-filtered
  graph traversal — plus the neo4j `LINKS_TO`/`SUPERSEDES` edge projection;
  issue #20).
- **Package version pinned by a consumer:** see `pyproject.toml` `version`.

## Wave 1 — the storage stack (stable)

### Image / OCI artifact

Documented in full in [`docs/stack-image.md`](stack-image.md). Summary a consumer
can pin:

- **Name:** `ghcr.io/agentculture/data-refinery-stack`
- **Tag scheme:** release version without leading `v` (e.g. `0.4.0`); `latest`
  floats. A version tag is immutable.
- **Ports/auth (pinnable):** mongo `27018`, neo4j `7687` (bolt) + `7474` (UI),
  `apoc`, no auth — matching eidetic's defaults so its env connects unchanged.
  Ports bind to **`127.0.0.1` only** by default (the DBs are unauthenticated);
  set `DR_BIND=0.0.0.0` to expose on all interfaces on a trusted network.

### `data-refinery stack` verbs (stable)

All verbs accept `--json`. Results → stdout, diagnostics → stderr, never mixed.

`data-refinery stack status --json`:

```json
{
  "compose_file": "/abs/path/docker-compose.yml",
  "running": false,
  "healthy": false,
  "services": [
    {"name": "data-refinery-mongo", "service": "mongo",
     "state": "running", "health": "healthy", "status": "Up 3 minutes"}
  ],
  "command": "status"
}
```

`data-refinery stack up --json` → the `status` payload with `"command": "up"`.
`data-refinery stack down --json` → `{"command": "down", "compose_file": "...", "running": false}`.

### Exit codes (stable)

- `0` success
- `1` user-input error (bad flag, unknown verb/path)
- `2` environment/setup error (docker absent, compose missing, compose failed) —
  always accompanied by a `hint:` on stderr; **never a Python traceback**.
- `3+` reserved

## Wave 2 — store + data-quality surface (stable)

The store moves **opaque** documents — data-refinery never interprets them as
memories. All verbs accept `--json`; results → stdout, diagnostics/errors →
stderr, never mixed. The same implementation is importable as
`data_refinery.store.*` / `data_refinery.quality.*` (a consumer may shell out OR
import).

### Generic storage envelope

```json
{"id": "...", "type": "document", "hash": "...", "content": "...",
 "scope": {"name": "...", "visibility": "public|private"},
 "metadata": {}}
```

`hash` is `sha256(content)`, filled when omitted. `type` describes *what the
record is* (default `"document"`); it is validated at every construction against
`^[A-Za-z][A-Za-z0-9_]{0,63}$`, a falsy value coerces to `"document"`, and an
invalid value is **rejected** (exit `1` with a `hint:`, never a traceback). A
document stored before this contract (no `"type"`) reads back as `"document"`.
`scope.visibility` is constrained to exactly `public` or `private`: an envelope
carrying any other value is **rejected at ingestion** (`store put` / the
importable API exit code `1` with a `hint:`). The privacy check itself **fails
closed** — only an explicitly `public` record is served across scopes; a
`private` record (or any unrecognised visibility) is served only to a query in
the *same* scope. `type` and `scope` are orthogonal: scope isolates (who may
read), type describes (what the record is) — see Contract 5. There are **no**
memory fields: a consumer's `lifecycle` / `signal` / `recall_count` / `created`
ride inside `metadata` and are never read by data-refinery.

### `data-refinery store` verbs

- `store put` — reads a JSON envelope on stdin (or `--id`/`--content` flags),
  upserts (idempotent by `id`; on insert, dedups by `hash` **within the same
  scope** — identical content under a new id collapses to one survivor;
  identical across backends), echoes the stored envelope. `--backend
  files|mongo|neo4j` (default `files`). `--type` sets the envelope type
  (default `document`); a stdin-piped envelope carrying its own `"type"` wins.
- `store get <id> --json` → the envelope plus `"found": true`, or
  `{"id": "...", "found": false}`. Scope-filtered (`--scope`/`--visibility`).
- `store list --json` → a JSON array of envelopes visible to the scope.
  `--type <t>` filters to envelopes of that type.
- `store migrate --json` → `{"backend", "files", "migrated", "migrated_files":
  [...], "skipped", "dry_run"}`. Re-canonicalises data-refinery's **own**
  Envelope-JSONL (self-heal / format-version pass); `--dry-run` reports without
  writing. **Idempotent** — a second run rewrites nothing (`migrated: 0`).
  Files-only today; `--backend mongo|neo4j` exits `1` with a `hint:`.

### `data-refinery` data-quality verbs

- `validate` (stdin: object or array) → `{"valid", "count", "results":[{index,id,valid,errors}]}`.
- `dedup --backend … --json` → `{"duplicates_removed", "removed_ids", "kept", "groups"}`.
  Idempotent: a second run removes 0.
- `integrity --backend … --json` → `{"ok", "checked", "mismatches":[{id,stored_hash,actual_hash}]}`.
- `freshness --field <k> --max-age <s> [--now <iso>] --json` →
  `{"checked", "field", "max_age", "now", "stale", "results":[{id, <k>, age_seconds, stale}]}`.
  Age/staleness **facts**, not a ranking signal.

Each data-quality verb exits `0` when the check *ran* (findings ride in the
payload, e.g. `valid:false` / `ok:false`); `1` for unparseable input; `2` for a
missing backend driver.

### Backends + the optional `[store]` extra

`files` is dependency-free (default; data dir via `DR_DATA_DIR`). `mongo`
(`DR_MONGO_URI`, default `mongodb://localhost:27018`) and `neo4j` (`DR_NEO4J_URI`,
default `bolt://localhost:7687`) need the optional extra:

```bash
pip install 'data-refinery-cli[store]'
```

A store/quality verb selecting `--backend mongo|neo4j` without the extra exits
`2` with an install `hint:` — never a traceback.

### Invariants the consumer can rely on

- **Idempotent dedup** — running it twice over the same store yields identical
  state and never a duplicate by `id` or `hash` (within a scope).
- **Public/private scope no-leak** — a private-scope document is **never**
  returned by a public-scope `get`/`list` (`can_serve` is enforced by every
  backend, not just the consumer).

## Wave 3 — the store-migration endpoint (stable)

data-refinery **owns** the on-disk store layout, so it owns the **rewrite** that
upgrades a populated store to the current Envelope format. A consumer upgrading a
legacy store supplies only a **transform** and never constructs a filesystem
write path itself — the path-construction concern (and any path-safety review)
lives with the component that owns, and can reason about, the store directory.

### Importable primitive

```python
from data_refinery.store import migrate

# Upgrade a populated legacy store. The consumer owns its legacy schema and
# passes a converter; data-refinery resolves the root and owns the atomic rewrite.
summary = migrate(record_to_envelope, base_dir="/path/to/store")  # -> dict
# record_to_envelope: Callable[[dict], Envelope | None]  (None drops a record)
```

`migrate(transform=None, *, backend="files", base_dir=None, write_gitignore=False, dry_run=False)`
returns `{backend, files, migrated, migrated_files, skipped, dry_run}`. With
`transform=None` it re-canonicalises data-refinery's own Envelope-JSONL (the
self-heal path the `store migrate` CLI verb uses). The consumer supplies a
transform (and optionally the store root it already owns) — **never** a per-file
write path.

### Invariants the consumer can rely on

- **Idempotent** — a second run rewrites nothing (`migrated: 0`); a file whose
  canonical re-serialisation already equals its bytes is left untouched.
- **Atomic per file** — each file is rewritten via a temp sibling + `os.replace`;
  an interrupted run leaves either the old or the new file intact (never a
  partial file) and is safe to resume.
- **Validated before write** — every produced envelope is checked (a transform
  that yields an unknown `scope.visibility` aborts that file's migration before
  any write, exit `1` with a `hint:`); a corrupt source line aborts with exit `2`
  and leaves the original file untouched. Never a traceback.
- **Files granularity only** today — `mongo` (vectors) / `neo4j` (graph)
  migration are a later granularity and exit `1` with a `hint:`.

### Fail-closed `.gitignore` opt-in (stable)

When a consumer opts in with `write_gitignore=True`, the files backend ensures a
fail-closed `.gitignore` exists in the store `base_dir` with exactly this
content:

```gitignore
*
!.gitignore
!*__public.jsonl
```

It ignores everything and only ever allows public shards (and the `.gitignore`
itself) to be tracked, so any future private filename or sidecar is excluded by
default.

**Behavior:**

- **Opt-in** — default `False`; off is byte-identical to today.
- **Materialise on write, never on read** — written only during an upsert or a
  non-dry `store migrate` apply; never on `get`/`list` or a dry-run.
- **Create-when-absent only** — an existing `.gitignore` is never overwritten.
- **Files backend only** — `mongo`/`neo4j` are a no-op.

**Reachable surfaces:**

- `FilesBackend(base_dir, write_gitignore=True)`
- `data_refinery.store.put/get/list(..., backend="files", base_dir=..., write_gitignore=True)`
  (`get_backend` forwards kwargs to the files `build()`)
- `data_refinery.store.migrate(transform, *, backend="files", base_dir=..., write_gitignore=..., dry_run=...)`

**Rationale:** data-refinery owns the `<scope>__<visibility>.jsonl` on-disk
layout, so it owns the ignore pattern that tracks it; this keeps the `.gitignore`
write-path sink (the consumer's prior pythonsecurity:S2083) on the storage
owner. Continues issues #8 / #1.

## Wave 4 — `refine`: graded colleague work items to training data (stable)

Turns a `colleague feedback export` JSONL stream (one graded work item per
line) into a sloth-ready **chat**-schema train/eval split plus a provenance
`lineage.json` (agentculture/data-refinery-cli#14). Stdlib only: no network,
no LLM call is made by data-refinery itself.

### Input line shape (one JSON object per line)

```json
{
  "task_id": "t-abc123",
  "request": "...",
  "summary": "...",
  "rating": 4,
  "notes": "...",
  "status": "ok",
  "at": "2026-07-05T12:00:00+00:00",
  "stats": {"steps": 6, "files_changed": 2, "bytes_written": 1345}
}
```

`task_id`/`request`/`summary`/`status` are strings; `at` is a non-empty string
(carried verbatim into lineage as `exported_at`). `rating` is an int `1`-`5`
**or** `null` — an ungraded work item (colleague's own feedback store reads
back an ungraded item as `None`, never an error; this mirrors that). `notes`
and `stats` are optional; when present their fields are type-checked but never
required. A line that fails this shape check (bad JSON, wrong types, an
out-of-range rating, a non-int `stats` field) is a **malformed** line: it is
skipped with one diagnostic on stderr and counted in `malformed_count` — never
silently dropped.

### `data-refinery refine dataset`

```text
data-refinery refine dataset --from <graded.jsonl> [--schema chat]
    [--min-rating N] [--split A/B] [--seed N] --out <dir> [--json]
```

Defaults: `--schema chat` (the only schema supported today), `--min-rating 4`,
`--split 90/10`, `--seed 0`.

**Filter** (never enters the dataset silently): a line is kept iff
`status == "ok"` **and** `rating` is graded (non-`null`) **and**
`rating >= --min-rating`.

**Map** (chat schema) — one example per kept line:

```json
{"messages": [
  {"role": "user", "content": "<request>"},
  {"role": "assistant", "content": "<summary>"}
]}
```

The emitted record has **only** the `"messages"` key (matching
`sloth.tune.datasets`'s chat-schema validator exactly — `sloth validate`
accepts the output verbatim).

**Dedup** — examples with identical mapped content (by sha256, the same
same-hash primitive `data-refinery dedup` runs over the store) collapse to one
survivor (first occurrence kept), **before** the split.

**Split** — a deterministic seeded shuffle (`--seed`) of the deduped examples,
then a straight slice by `--split`'s ratio (`A/(A+B)` to train, the remainder
to eval). Train and eval are **disjoint by construction**: slicing a shuffled
list cannot place the same element in both halves. The same input, the same
`--seed`, and the same flags always reproduce byte-identical output.

Writes three files under `--out`:

- `train.jsonl` / `eval.jsonl` — one chat-schema example per line.
- `lineage.json`:

```json
{
  "examples": [
    {"source": "colleague", "task_id": "t-abc123", "rating": 4,
     "content_sha256": "...", "exported_at": "2026-07-05T12:00:00+00:00"}
  ],
  "aggregate": {
    "input_count": 12, "malformed_count": 1, "filtered_count": 3,
    "duplicates_removed": 1, "kept_count": 7,
    "grade_distribution": {"1": 0, "2": 1, "3": 2, "4": 3, "5": 5},
    "min_rating": 4, "split": "90/10", "seed": 0,
    "train_size": 6, "eval_size": 1,
    "train_sha256": "...", "eval_sha256": "..."
  }
}
```

`grade_distribution` tallies every *valid* parsed line's rating (graded or
not, regardless of `--min-rating`) — the full grading spread, zero-filled for
every bucket `1`-`5`. `train_sha256`/`eval_sha256` are `sha256` over the
exact bytes of the emitted `train.jsonl`/`eval.jsonl` (integrity-style, the
same primitive the store's envelope hash uses).

### `data-refinery refine lineage`

```text
data-refinery refine lineage --dataset <dir> [--json]
```

Reads back `<dir>/lineage.json` verbatim. Exits `1` with a `hint:` when
`lineage.json` is absent (an "unknown path" user error, same convention as
every other verb); a corrupt `lineage.json` exits `2` (environment fault).

### Invariants the consumer can rely on

- **No silent admission** — an ungraded, non-`"ok"`-status, or
  below-threshold line never becomes a training example; a malformed line is
  always both diagnosed (stderr) and counted (`malformed_count`).
- **Disjoint split** — no `content_sha256` appears in both `train.jsonl` and
  `eval.jsonl`.
- **Determinism** — identical `--from`/flags/`--seed` reproduce byte-identical
  `train.jsonl`/`eval.jsonl`/`lineage.json`.
- **sloth-ready** — the `chat` schema output matches
  `sloth.tune.datasets.validate_dataset(schema="chat")` exactly.

### Honest limits

- `--schema chat` is the only schema today; a `task`-schema mapping (colleague
  work items don't carry a natural `task`/`input`/`expected_output` split) is
  a documented follow-up, not built.
- A dataset small enough that a split ratio rounds one side to zero examples
  is not rejected — `refine dataset` reports the true sizes; `sloth validate`
  itself rejects an empty JSONL file, so a consumer validating a too-small
  split will see that failure downstream, not from `refine`.
- `--min-rating` and `--split` accept any integer inputs `refine dataset` can
  reason about (e.g. a `--split` where one side is `0`); there is no floor
  enforcing both `train`/`eval` be non-empty.

## Contract 5 — typed envelopes & the neo4j node label

The envelope gains a first-class **`type`** (issue #18): a string describing
*what the record is* (`"memory"`, `"note"`, `"fact"`, …), default `"document"`.
`to_dict()` and every JSON output now include `"type"` (positioned after `"id"`).

### Two orthogonal axes: scope isolates, type describes

`type` and `scope` are **orthogonal** and never interact:

- **`scope` isolates** — who may read a record. The public/private no-leak
  (`can_serve`) is unchanged; `type` has **no** effect on privacy.
- **`type` describes** — what the record is. It never partitions dedup (the
  dedup key stays `{hash, scope}`), so two records with the same content and
  scope but different types still collapse to one survivor.

### The `type` whitelist (validation gate)

`type` is validated at **every** construction against
`^[A-Za-z][A-Za-z0-9_]{0,63}$` (a leading letter, then up to 63 more
letters/digits/underscores). A falsy value (`""`, `null`, absent) coerces to
`"document"`; any non-matching value is **rejected** with the structured exit-`1`
error + `hint:` — never a traceback. A document stored before this contract (no
`"type"`) reads back as `"document"`. The `validate` quality verb applies the
same check to an optional `"type"`, reporting `type: must match
^[A-Za-z][A-Za-z0-9_]{0,63}$` for a bad value.

### neo4j: property is ground truth, label is derived

The **neo4j** backend stores `type` as a node property (the ground truth) and
additionally projects a **derived node label** — the type with its first letter
uppercased — *alongside* the unconditional `:Document` base label. So
`type="memory"` yields `:Document:Memory`; the default `type="document"` adds no
extra label. `:Document` is **always** present — added, never removed:

- **Reads/sweeps stay `:Document`-global.** `get` / `list` / `all` / `dedup` /
  `integrity` all match on the `:Document` base label, so they see every record
  regardless of type. **Existing nodes need zero migration** — the derived label
  is a bonus dimension, never a filter the base operations depend on.
- **The derived label tracks the current type.** Retyping an existing node
  (`memory` → `note`) retires the old derived label in the same write, so a
  node's labels are `:Document:Note` — never a stale `:Document:Memory:Note`.
  The label set therefore always reflects the node's current `type` property,
  which is what makes `MATCH (:Memory)` browse-by-kind trustworthy.
- **The derived label is an injection gate.** Labels cannot be parameterised in
  Cypher, so the label string is interpolated only after **re-validating** it
  against the same `^[A-Za-z][A-Za-z0-9_]{0,63}$` whitelist (defense in depth —
  this is the injection guard issue #18 asked for).
- **No per-process label env var.** There is deliberately **no**
  `DR_NEO4J_LABEL` (or any per-connection typing knob): the label **follows the
  data**, not the process. Every record carries its own type, so one connection
  writes mixed-type nodes correctly with no ambient configuration.

The `files` and `mongo` backends carry `"type"` in the stored JSON/document
verbatim; an absent `"type"` reads back as `"document"`.

### Migration stamps the default type

`store migrate` (the self-canonicalise pass over data-refinery's own
Envelope-JSONL) stamps `"type": "document"` onto any pre-type line — a one-time
rewrite that is **byte-idempotent** afterwards (a second run rewrites nothing). A
consumer-supplied transform is **never** re-applied to a line that is already
canonical: the already-canonical check compares such a line on its own keys, so
a pre-type canonical line is stamped without re-running the transform.

### CLI + importable surface

- `store put --type <t>` sets the envelope type (default `document`); a
  stdin-piped JSON envelope carrying its own `"type"` **wins** over the flag.
- `store list --type <t>` filters to envelopes of that type. A **falsy** type
  (`--type ""` on the CLI, `type=""`/`type=None` in the library) means *no
  filter* — both surfaces treat the empty case identically.
- Importable mirror: `data_refinery.store.list(..., type=...)` takes the same
  filter; `put`/`get` signatures are **unchanged** — the envelope carries the
  type.

### Invariants the consumer can rely on

- **Type never leaks across the privacy boundary** — `type` describes, `scope`
  isolates; the no-leak guarantee is exactly as before.
- **Dedup is type-blind** — the dedup key stays `{hash, scope}`; type never
  splits or merges a dedup group.
- **Backward-compatible reads** — a record written before Contract 5 (no
  `"type"`) reads back as `"document"` on every backend; existing neo4j nodes
  need no migration and stay reachable via the `:Document` base label.
- **Injection-safe labels** — a derived neo4j label is interpolated only after
  re-passing the whitelist; an invalid type is rejected at construction and never
  reaches Cypher.
- **Consistent falsy-type handling** — a falsy `type` (`""` / `0` / absent) is
  coerced to `document` by construction, accepted by `validate`, and treated as
  *no filter* by both `store list --type` and `store.list(type=...)`. `validate`
  accepts exactly what a `put` would store; the CLI and library never diverge on
  the empty case.

### Semver

New optional field (`type`) + new flags (`--type` on `store put`/`store list`) →
a **minor** package bump; the contract version bumps `4` → `5`.

## Wave 5 — graph edges & bounded traversal (stable)

`store neighbors` (issue #20) is data-refinery's answer to a consumer that
wants to walk the graph shape already hiding in the opaque envelope
`metadata`: `links` (a list of ids) and `supersedes` (one id). data-refinery
never interprets what a link *means* — that stays the consumer's semantics —
it only walks it, mechanically, which is why the walk lives on this side of
the #8 storage boundary: a consumer asks for a neighbourhood and never
hand-rolls a traversal against storage internals (Cypher, file layout, or
node labels). This is the section that upgrades eidetic-cli's composite recall
bundle (eidetic-cli#37) from a client-side degrade to full tiers, entirely
through `data_refinery.store` imports.

This section is deliberately both **verb-level** (a brand-new `store neighbors`
CLI verb + importable primitive, in the same shape as Wave 3's `store migrate`)
and **shape-level** (a new pinned `--json` result shape, plus new neo4j write
behavior for the existing `store put`) — it is documented as one `Wave`
section rather than split into a separate `Contract` section, because every
piece of it is new surface introduced by this one issue, not a shape change
layered onto an already-documented verb (contrast Contract 5, which changed
the *existing* envelope shape without adding a verb).

### Importable primitive

```python
from data_refinery.store import neighbors, NeighborsResult, NeighborNode, NeighborEdge

result = neighbors(["a", "b"], scope=..., depth=1, max_nodes=20, backend="files")
```

`neighbors(seed_ids, *, scope, depth, max_nodes, backend, **kwargs) ->
NeighborsResult` is exported alongside `NeighborsResult`, `NeighborNode`, and
`NeighborEdge`. It lands **module-level, beside `migrate`** — outside the
5-method `Backend` Protocol — because one shared breadth-first walk serves
every backend through the backend's own scope-filtered `get`; there is no
per-backend traversal to standardize into the Protocol.

### `data-refinery store neighbors` verb

```text
data-refinery store neighbors <id> [<id>...] [--depth N] [--max-nodes N]
    [--scope <name>] [--visibility public|private]
    [--backend files|mongo|neo4j] [--json]
```

Defaults — `--depth 1`, `--max-nodes 20` — come from `DEFAULT_DEPTH` /
`DEFAULT_MAX_NODES` in `data_refinery.store.neighbors`, single-sourced there
for both the CLI default and the library default. A negative `--depth` or
`--max-nodes` exits `1` with a hint, in both `--json` and text mode.

**No unsupported-backend gate — deliberately unlike `store migrate`.**
`store migrate` exits `1` for `mongo`/`neo4j` (files granularity only, a real
capability gap). `store neighbors` has no such gate: the shared BFS is a full
function on every backend via `get`, so `--backend mongo|neo4j` works exactly
like `files`. The **only** failure path is the optional driver being absent,
which surfaces from the backend resolver as a structured `CliError` with
**exit code `2`** and an install `hint:` — never exit `1`, and never a
traceback. A reader coming from `store migrate`'s exit-1 convention should not
assume the same gate applies here; it does not.

### `--json` shape (`NeighborsResult.to_dict()`)

```json
{"nodes": [{"envelope": {"id": "...", "type": "document", "hash": "...",
                         "content": "...",
                         "scope": {"name": "...", "visibility": "public|private"},
                         "metadata": {}},
            "depth": 0, "via": null}],
 "edges": [{"src": "...", "rel": "LINKS_TO|SUPERSEDES", "dst": "..."}],
 "truncated": false}
```

`via` is `null` for a seed, otherwise the relation (`LINKS_TO`/`SUPERSEDES`) it
was reached by. `nodes` are in discovery order — breadth-first, and for a
given node its `links` are walked in list order, then its `supersedes`.

### Truncation is honest about which bound cut, and never leaks existence

`truncated` means a bound cut *genuinely admissible* material: a target was
**resolved and found servable**, and only then cut. A dangling id or a
scope-rejected target never flips it — flipping it on either would itself
announce that a private record exists at the withheld id.

**Both bounds report their cut:**

- `max_nodes` — a budget over *discovered* nodes (seeds are exempt from it).
  Exhausting it while a resolved, servable target is waiting sets the flag.
- `depth` — the hop horizon. When the walk stops there, every unvisited
  out-edge of the final frontier is resolved and admission-tested (the same
  discipline as `max_nodes`), so a horizon that stopped short of real material
  says so instead of cutting silently.

**`--depth 0` is the one documented exception.** It returns the seeds with
`truncated: false` even when admissible neighbours exist — depth `0` requests
*no walk at all*, so nothing was cut. Do not read `depth` as "a horizon that
never truncates" in general — that was an early, corrected misstatement of
this rule; every `depth >= 1` walk *does* report a horizon cut when one
genuinely occurred. Only `depth == 0` is exempt.

### Scope no-leak, at every hop including the seeds

Every hop — **seeds included** — resolves through the backend's
`can_serve`-filtered read, exactly like `get`/`list` do today. A node the
scope cannot serve is a dead end: it is not returned, and its own out-edges
are never enqueued, so nothing beyond it is reachable either. A private seed
therefore produces output byte-identical to a nonexistent seed — entry is hop
zero, not an exemption.

Edges appear in the result only **between two nodes that are both already
in it**. A served node linking to a private target and a served node linking
to a nonexistent id therefore produce byte-identical output — no edge, no
marker, no count difference. (The served envelope's own `metadata` already
exposes its raw link ids; the leakable bit an edge list could add is
*existence-confirmation*, not the id itself — so this is the invariant that
closes that side channel.)

### neo4j: edges are a derived projection over `metadata`

The neo4j backend additionally projects `metadata["links"]` /
`metadata["supersedes"]` as real `LINKS_TO` / `SUPERSEDES` relationships
between `:Document` nodes, at **every** `store put` — and *reconciles* them: a
re-upsert removes edges its metadata no longer names, and an identical
re-upsert changes nothing. Relationship types are fixed module-level literal
constants (never interpolated from caller data) behind a validate-before-
interpolate whitelist (`^[A-Z][A-Z_]{0,31}$`), narrower than the envelope
`type` whitelist and mirroring the issue-18 label precedent; every id travels
as a bound query parameter, never string-built into the query. The whole
upsert — node write and edge reconcile together — runs in **one explicit
write transaction**, so nothing ever observes a half-reconciled graph: a
crashed or racing write leaves either the old or the new edge set, never a
mix.

**`metadata` remains the single source of truth.** Edges are a pure derived
projection, never a place new data lives only once. The documented recovery
path from any edge-projection bug is: **drop every `LINKS_TO`/`SUPERSEDES`
relationship, then re-upsert every envelope** — the edge set that comes back
is identical to the one before the drop, because it is rebuilt entirely from
`metadata`.

**Placeholders.** A link/supersedes target that has not been stored yet is
`MERGE`d as a placeholder `:Document` node (`placeholder = true`, no other
property) so the edge exists immediately, before its target arrives.
Placeholders never surface as envelopes through `get`/`list`/`all`. When the
real envelope for that id is later `put`, the same write fills it in **as an
insert** — meaning the `{hash, scope}` dedup check still runs for it. This
matters because the ordinary existing-id branch of `upsert` (a replace)
deliberately *skips* dedup; treating a placeholder's fill-in as a replace
would let a real envelope smuggle a duplicate hash past the dedup invariant
unnoticed.

### Two known characteristics (documented, not hidden)

- **Orphan placeholders are not garbage-collected.** Pruning a stale edge
  removes the relationship only; a placeholder node whose last inbound edge is
  gone remains as a bare node afterward. This is harmless today — it is
  invisible to every read path and carries no `hash`/`scope`, so dedup can
  never match it — but it does accumulate over time. A GC pass is parked as a
  follow-up alongside the later real-edge-read change (see Open / follow-up
  below).
- **Edge projection is not scope-aware at write time.** The neo4j graph can
  contain a relationship whose target is a private node — the no-leak
  guarantee above is enforced entirely at the **read** layer (`neighbors()`
  re-applies `can_serve` before any node is returned or traversed through).
  This is sound as built. It is, however, a constraint on future work: a
  later native-Cypher traversal (replacing today's metadata-BFS with real
  edge reads) must re-apply per-hop scope filtering deliberately — the graph
  itself carries no privacy information, and cannot be assumed to.

### Tier 3 — closed, not built

The issue that requested this Wave also asked for persisted vector/chunk
lines (a third tier, alongside edges and traversal). That tier is **closed by
decision, not shipped as code** — permitted by issue #20's own "or a
documented decision" acceptance clause. The decision, recorded here verbatim:

> record text is the atomic citable unit — a record's text is a verbatim
> quote/copy backup of its source, and anything LLM-written is degraded from
> source.

Because a chunk or an embedding is inherently a derived, LLM-adjacent
transformation of the source text, persisting one would violate that
citability guarantee. No persisted chunk/embedding shape ships anywhere in
this change — no new on-disk file shape, no sidecar, no new field. The
`mongo` backend's existing "no embeddings" docstring disclaimer already states
this outcome and needed no revision.

### Invariants the consumer can rely on

- **No unsupported-backend gate.** `neighbors(backend=…)` succeeds on
  `files`/`mongo`/`neo4j` alike; the only raised error is `CliError` code `2`
  for a missing optional driver — never exit `1`.
- **Scope no-leak at every hop, seeds included.** A private or nonexistent
  node is indistinguishable as a seed, as a discovered node, and as an edge
  target — never returned, never traversed through, never marked.
- **Truncation is genuinely-cut-only.** `truncated` never flips on a dangling
  or scope-rejected target; `depth == 0` never truncates, by definition (no
  walk requested).
- **Edges are derivable, never authoritative.** `metadata` is the only
  source of graph structure; the neo4j edge set can always be rebuilt from it
  (drop-all + re-upsert), and an identical re-upsert is a no-op.
- **Placeholder fill-in preserves dedup.** A real envelope arriving at a
  placeholder id still runs `{hash, scope}` dedup as an insert, so a
  placeholder can never be used to smuggle a duplicate past that invariant.
- **Cross-backend equivalence.** On the same dataset, `neighbors()` returns
  the same node set, edge list, and `truncated` flag on `files`, `mongo`, and
  `neo4j`.

### Open / follow-up

- **neo4j real-edge reads.** `neighbors()` v1 runs the same metadata-BFS on
  every backend, including neo4j — so it needs no backfill for stores
  populated before this version, and works identically today. A later change
  may swap in native `LINKS_TO`/`SUPERSEDES` Cypher reads for neo4j under the
  same `neighbors()` signature; when it lands, it must preserve per-hop scope
  filtering deliberately (see "not scope-aware at write time" above), and a
  placeholder/orphan GC pass belongs with it.

### Semver

A new verb (`store neighbors`) + a new pinned `--json` result shape + new
neo4j write behavior (edge projection) on the existing `store put` → a
**minor** package bump; the contract version bumps `5` → `6`.

## Versioning policy

| Change | Requires |
|--------|----------|
| New optional field in a JSON result | minor bump |
| Removed/renamed field, changed type, changed exit-code meaning | major bump |
| New verb | minor bump |
| Image tag-scheme change | major bump + doc update |

Consumers pin a package version (and an image tag) and re-validate this document
on upgrade.
