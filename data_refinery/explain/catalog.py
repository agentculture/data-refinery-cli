"""Markdown catalog for ``data-refinery explain <path>``.

Each entry is verbatim markdown. Keys are command-path tuples. The empty tuple
and ``("data-refinery",)`` both resolve to the root entry; ``("data-refinery-cli",)``
is kept as a back-compat alias for the dist/nick name.

Keep bodies self-contained: an agent reading one entry should get enough
context without chaining reads.
"""

from __future__ import annotations

_ROOT = """\
# data-refinery

Agent and CLI for **data quality in storage and retrieval** — validating,
deduplicating, and checking the integrity and freshness of data as it is stored
and fetched. Split out of eidetic-cli so eidetic keeps agent-memory; sibling to
daria, the Data Refinery Intelligent Agent.

The binary is `data-refinery` (the PyPI dist and mesh nick are
`data-refinery-cli`). The default runtime has no third-party dependencies; the
mongo/neo4j store backends live behind the optional `[store]` extra.

## Verbs

- `data-refinery whoami` — identity probe from `culture.yaml`.
- `data-refinery learn` — structured self-teaching prompt.
- `data-refinery explain <path>` — markdown docs for any noun/verb.
- `data-refinery overview` — descriptive snapshot of the agent.
- `data-refinery doctor` — check the agent-identity invariants.
- `data-refinery cli overview` — describe the CLI surface.
- `data-refinery stack up|down|status` — manage the storage substrate (mongo + neo4j).
- `data-refinery store put|get|list` — put/get/list opaque envelopes in the store.
- `data-refinery validate` — check envelope shape for JSON on stdin.
- `data-refinery dedup` — collapse same-hash-same-scope duplicates (idempotent).
- `data-refinery integrity` — check every stored hash matches sha256(content).
- `data-refinery freshness` — report age/staleness facts from a metadata timestamp.
- `data-refinery refine dataset` — graded colleague work items to sloth-ready train/eval JSONL.
- `data-refinery refine lineage` — read back a dataset's lineage.json.

## Exit-code policy

- `0` success
- `1` user-input error
- `2` environment / setup error
- `3+` reserved

## See also

- `data-refinery explain whoami`
- `data-refinery explain doctor`
"""

_WHOAMI = """\
# data-refinery whoami

Reports the agent's identity from `culture.yaml`: nick (`suffix`), backend,
served model, and the package version. Read-only.

## Usage

    data-refinery whoami
    data-refinery whoami --json
"""

_LEARN = """\
# data-refinery learn

Prints a structured self-teaching prompt covering purpose, command map,
exit-code policy, `--json` support, and the `explain` pointer.

## Usage

    data-refinery learn
    data-refinery learn --json
"""

_EXPLAIN = """\
# data-refinery explain <path>

Prints markdown documentation for any noun/verb path. Unlike `--help` (terse,
positional), `explain` is global and addressable by path.

## Usage

    data-refinery explain data-refinery
    data-refinery explain whoami
    data-refinery explain --json <path>
"""

_OVERVIEW = """\
# data-refinery overview

Read-only descriptive snapshot of the agent: identity (from `culture.yaml`), the
verb surface, and the sibling-pattern artifacts the agent carries. Accepts an
ignored `target` so a stray path never hard-fails.

## Usage

    data-refinery overview
    data-refinery overview --json
"""

_DOCTOR = """\
# data-refinery doctor

Checks the agent-identity invariants `steward doctor` verifies:
prompt-file-present and backend-consistency (`colleague` → `AGENTS.colleague.md`),
plus a skills-present check. Exits 1 when unhealthy.

## Usage

    data-refinery doctor
    data-refinery doctor --json
"""

_CLI = """\
# data-refinery cli

Noun group for CLI-surface introspection. `cli overview` describes the CLI
itself (distinct from the global `overview`, which describes the agent).

## Usage

    data-refinery cli overview
    data-refinery cli overview --json
"""


_STACK = """\
# data-refinery stack

Noun group that manages the **storage substrate** data-refinery owns (issue #1):
`mongo:8.0` on host port **27018** and `neo4j:5-community` on **7687** (bolt) +
**7474** (browser UI), apoc, no auth. Wraps `docker compose` over this repo's
`docker-compose.yml` so the agent manages the infra without hand-rolling compose.

The ports/auth match eidetic-cli's historical defaults exactly, so a consumer
connects with zero config change.

## Verbs

- `data-refinery stack up` — `docker compose up -d` (bring the stack up).
- `data-refinery stack down` — `docker compose down` (stop the stack).
- `data-refinery stack status` — per-service state + health (`--json` for structured).

## Behaviour

- `--json` on every verb; results to stdout, diagnostics to stderr.
- Docker absent, compose file missing, or a compose failure → exit `2`
  (environment error) with a `hint:` — never a Python traceback.

## Usage

    data-refinery stack up
    data-refinery stack status --json
    data-refinery stack down
"""


_STORE = """\
# data-refinery store

Noun group that puts/gets/lists **storage-neutral envelopes** — the CLI mirror of
the importable `data_refinery.store` library (one shared implementation). An
envelope is `{id, type, hash, content, scope{name,visibility}, metadata}` with
**no memory semantics**: fields like `lifecycle`/`signal`/`created` ride inside
`metadata` and are never interpreted. The `hash` is `sha256(content)`, filled
automatically when omitted. `type` describes *what the record is* (default
`document`, whitelist `^[A-Za-z][A-Za-z0-9_]{0,63}$`); it is orthogonal to
`scope` (scope isolates, type describes) and never affects dedup or privacy.

## Verbs

- `data-refinery store put` — upsert an envelope (JSON object on stdin, or
  `--id`/`--content`). Idempotent by id; dedups by hash on insert. `--type <t>`
  sets the type (default `document`); a stdin envelope's own `type` wins.
- `data-refinery store get <id>` — fetch an envelope visible to a scope. Returns
  `{...,"found":true}` or `{"id":…,"found":false}`.
- `data-refinery store list` — list envelopes visible to a scope. `--type <t>`
  filters to that type.
- `data-refinery store migrate` — re-canonicalise the store's **own**
  Envelope-JSONL (re-validate each line, re-fill a missing hash, rewrite
  atomically per file). A self-heal / format-version pass; idempotent (a second
  run rewrites nothing). `--dry-run` reports without writing.
- `data-refinery store neighbors <id...>` — bounded, scope-filtered graph
  traversal from one or more seed ids (issue #20). See
  `data-refinery explain store neighbors` for the full contract.

## Backends & scope

- `--backend files` (default, dependency-free, `DR_DATA_DIR`) | `mongo` | `neo4j`
  (the last two need the optional `[store]` extra; an absent driver exits `2`
  with a `hint:`, never a traceback).
- `--scope`/`--visibility` select the scope. A **private**-scope document is
  never returned by a **public**-scope fetch (`can_serve`).
- The `neo4j` backend stores `type` as a property and projects a derived node
  label alongside the base `:Document` (e.g. `type="memory"` → `:Document:Memory`);
  reads/sweeps stay `:Document`-global, so existing nodes need no migration.

## Migration (consumers)

data-refinery **owns** the on-disk layout, so it owns the rewrite. A consumer
upgrading a populated *legacy* store imports the library and supplies only a
transform — never a filesystem write path:

    from data_refinery.store import migrate
    migrate(record_to_envelope, base_dir="/path/to/store")  # files backend

The rewrite is atomic per file (temp sibling + `os.replace`) and idempotent. The
CLI `store migrate` verb cannot carry a Python transform, so it self-canonicalises
data-refinery's own format only. Only the `files` backend migrates today;
`mongo`/`neo4j` are a later granularity and exit `1` with a `hint:`.

## Usage

    echo '{"id":"a","content":"hello"}' | data-refinery store put --json
    data-refinery store get a --json
    data-refinery store list --scope vault --visibility private --json
    data-refinery store migrate --dry-run --json
"""

_STORE_NEIGHBORS = """\
# data-refinery store neighbors

Bounded, scope-filtered graph traversal (issue #20) from one or more seed
envelope ids: a breadth-first walk over the opaque graph-shaped metadata keys
every envelope may carry — `metadata["links"]` (a list of ids) and
`metadata["supersedes"]` (a single id). data-refinery never interprets what a
link *means*; it only walks it.

**One shared BFS serves every backend** (`files`, `mongo`, `neo4j`) through the
backend's own scope-filtered `get` — so, unlike `store migrate` (which exits
`1` for an unsupported backend), `store neighbors` has **no** unsupported-backend
gate. The only failure path is the optional driver being absent for
`mongo`/`neo4j`, which exits `2` with an install `hint:`.

## Usage

    data-refinery store neighbors <id> [<id>...] [--depth N] [--max-nodes N]
        [--scope <name>] [--visibility public|private]
        [--backend files|mongo|neo4j] [--json]

Defaults: `--depth 1`, `--max-nodes 20` — `DEFAULT_DEPTH` / `DEFAULT_MAX_NODES`
in `data_refinery.store.neighbors`, single-sourced there for both the CLI and
the library. A negative `--depth`/`--max-nodes` exits `1` with a hint, in both
`--json` and text mode.

## `--json` shape (`NeighborsResult.to_dict()`)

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
was reached by. Nodes are in discovery order (breadth-first); for a given
node, its `links` are walked in list order, then its `supersedes`.

## Scope no-leak

Every hop — seeds included — resolves through the backend's `can_serve`-filtered
read. A node the scope cannot serve is a dead end: never returned, and never
traversed through (so nothing beyond it is reachable either). Edges appear only
between two nodes that are both in the result, so a link to a private target
and a link to a nonexistent id produce byte-identical output — no edge, no
marker, no count difference — the edge list can never confirm a private record
exists.

## Truncation

`truncated` means a bound cut *genuinely admissible* material — resolved and
found servable, then cut. **Both** bounds report their cut: `max_nodes` (the
node budget; seeds are exempt from it) and the `depth` horizon (every unvisited
out-edge one hop beyond the walk is resolved and admission-tested before the
flag is set, the same discipline). A dangling id or a scope-rejected record
never flips the flag — that would itself announce a private record exists.
**`--depth 0`** is the one documented exception: it means no walk was
requested, so nothing was cut, and it never truncates.

## Importable library API

    from data_refinery.store import neighbors, NeighborsResult, NeighborNode, NeighborEdge
    result = neighbors(["a", "b"], scope=..., depth=1, max_nodes=20, backend="files")

`neighbors()` lands module-level, beside `migrate` — outside the 5-method
`Backend` Protocol, since one shared BFS covers every backend.

## Usage examples

    data-refinery store neighbors a --json
    data-refinery store neighbors a b --depth 2 --max-nodes 50 --json
    data-refinery store neighbors a --scope vault --visibility private --json
"""

_VALIDATE = """\
# data-refinery validate

Checks **envelope shape** for JSON piped on stdin (a single object or an array):
`id` is a non-empty string, `content` is a string, `scope.visibility` is
`public`/`private`, `metadata` is an object, and an optional `type` matches
`^[A-Za-z][A-Za-z0-9_]{0,63}$`. A data-quality verb — it reports facts and exits
`0` when the check ran (findings ride in the payload).

## Usage

    echo '{"id":"a","content":"x"}' | data-refinery validate --json
    cat envelopes.json | data-refinery validate
"""

_DEDUP = """\
# data-refinery dedup

Collapses envelopes that share a content `hash` **within the same scope** to one
survivor (the first id is kept). **Idempotent**: running it twice over the same
store yields identical state and never a duplicate. Cross-scope same-content
documents are left alone (scope isolation).

## Usage

    data-refinery dedup --json
    data-refinery dedup --backend mongo --json
"""

_INTEGRITY = """\
# data-refinery integrity

Recomputes `sha256(content)` for every stored envelope and reports any mismatch
against the stored `hash`. Returns `{ok, checked, mismatches}`; exits `0` when
the check ran (`ok:false` signals tampered/corrupt content).

## Usage

    data-refinery integrity --json
    data-refinery integrity --backend neo4j --json
"""

_FRESHNESS = """\
# data-refinery freshness

Reports **age/staleness facts** — not a ranking signal. Reads an ISO-8601
timestamp from `metadata[--field]` (default `created`), computes age in seconds
vs now (`--now` overrides for determinism), and marks `stale` when older than
`--max-age` seconds. data-refinery never owns temporal fields; the consumer names
where its timestamp lives.

## Usage

    data-refinery freshness --field created --max-age 86400 --json
    data-refinery freshness --now 2026-06-20T00:00:00+00:00 --json
"""


_REFINE = """\
# data-refinery refine

Turns a `colleague feedback export` JSONL stream (one graded work item per
line) into a sloth-ready **chat**-schema train/eval split plus a provenance
`lineage.json` — the S6 leg of the colleague/data-refinery/unsloth "refine"
arc (agentculture/data-refinery-cli#14). Stdlib only: no network, no LLM.

## Input line shape

```json
{"task_id": "...", "request": "...", "summary": "...",
 "rating": 4, "notes": "...", "status": "ok",
 "at": "2026-07-05T12:00:00+00:00",
 "stats": {"steps": 6, "files_changed": 2, "bytes_written": 1345}}
```

`rating` is an int `1`-`5` **or** `null` (an ungraded work item — colleague's
own feedback store reads back an ungraded item as `None`, never an error).
`notes`/`stats` are optional. A malformed line (bad JSON, wrong types, an
out-of-range rating) is skipped with **one** stderr diagnostic — never
silently dropped — and counted in `malformed_count`.

## `data-refinery refine dataset`

    data-refinery refine dataset --from graded.jsonl --out ./dataset --json

Flags: `--from <path>` (required), `--schema chat` (default + only schema
today), `--min-rating N` (default `4`), `--split A/B` (default `90/10`),
`--seed N` (default `0`), `--out <dir>` (required).

- **Filter:** kept iff `status == "ok"` **and** `rating` is graded (non-null)
  **and** `>= --min-rating` — an ungraded or below-threshold line is filtered,
  never enters the dataset silently.
- **Map:** `{"messages": [{"role": "user", "content": <request>},
  {"role": "assistant", "content": <summary>}]}` — matches
  `sloth.tune.datasets` chat-schema validation exactly (`sloth validate`
  accepts the output).
- **Dedup:** by content hash, before splitting (reuses the same
  same-hash-same-scope primitive `data-refinery dedup` runs over the store).
- **Split:** a deterministic seeded shuffle (`--seed`) then a straight slice by
  `--split` — train/eval are **disjoint by construction**.

Writes `train.jsonl`, `eval.jsonl`, and `lineage.json` under `--out`.

## `data-refinery refine lineage`

    data-refinery refine lineage --dataset ./dataset --json

Reads back `<dataset>/lineage.json`: per-example provenance
(`{source: "colleague", task_id, rating, content_sha256, exported_at}`) plus an
aggregate (input/malformed/filtered/duplicate counts, grade distribution,
split sizes, seed, min_rating, and the sha256 of both emitted files). Exits `1`
with a `hint:` if `lineage.json` is absent.

## Usage

    data-refinery refine dataset --from graded.jsonl --min-rating 4 \\
        --split 90/10 --out ./dataset --json
    data-refinery refine lineage --dataset ./dataset --json
"""


ENTRIES: dict[tuple[str, ...], str] = {
    (): _ROOT,
    ("data-refinery",): _ROOT,
    # Back-compat alias for the dist/nick name (the binary is `data-refinery`).
    ("data-refinery-cli",): _ROOT,
    ("whoami",): _WHOAMI,
    ("learn",): _LEARN,
    ("explain",): _EXPLAIN,
    ("overview",): _OVERVIEW,
    ("doctor",): _DOCTOR,
    ("cli",): _CLI,
    ("cli", "overview"): _CLI,
    ("stack",): _STACK,
    ("stack", "up"): _STACK,
    ("stack", "down"): _STACK,
    ("stack", "status"): _STACK,
    ("stack", "overview"): _STACK,
    ("store",): _STORE,
    ("store", "put"): _STORE,
    ("store", "get"): _STORE,
    ("store", "list"): _STORE,
    ("store", "migrate"): _STORE,
    ("store", "neighbors"): _STORE_NEIGHBORS,
    ("store", "overview"): _STORE,
    ("validate",): _VALIDATE,
    ("dedup",): _DEDUP,
    ("integrity",): _INTEGRITY,
    ("freshness",): _FRESHNESS,
    ("refine",): _REFINE,
    ("refine", "dataset"): _REFINE,
    ("refine", "lineage"): _REFINE,
    ("refine", "overview"): _REFINE,
}
