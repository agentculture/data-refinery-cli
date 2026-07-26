# Changelog

All notable changes to this project will be documented in this file.

Format follows [Keep a Changelog](https://keepachangelog.com/). This project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.12.0] - 2026-07-26

### Added

- `data-refinery store neighbors <id...>` (issue #20): bounded, scope-filtered graph traversal from one or more seed ids — a breadth-first walk over the opaque `metadata["links"]`/`metadata["supersedes"]` edges. `--depth` (default 1) / `--max-nodes` (default 20), both single-sourced from `data_refinery.store.neighbors`. Importable as `data_refinery.store.neighbors(...)` (exported alongside `NeighborsResult`/`NeighborNode`/`NeighborEdge`), module-level beside `migrate`, outside the 5-method Backend Protocol. One shared BFS serves every backend, so unlike `store migrate` there is **no** unsupported-backend gate — the only failure path is a missing optional driver for mongo/neo4j, exit 2 with an install hint
- neo4j backend now projects `metadata["links"]`/`metadata["supersedes"]` as real `LINKS_TO`/`SUPERSEDES` relationships between `:Document` nodes at every `store put`, reconciled on re-upsert (stale edges pruned, an identical re-upsert is a no-op); relationship types are fixed literal constants behind a validate-before-interpolate whitelist (`^[A-Z][A-Z_]{0,31}$`); the node write + edge reconcile run in one explicit write transaction so nothing observes a half-reconciled graph
- neo4j: a link/supersedes target not yet stored is MERGEd as a placeholder `:Document` node (`placeholder=true`, no other property) so the edge exists before its target arrives; placeholders never surface as envelopes via get/list/all, and the real envelope's later arrival fills it in as an insert (so the {hash,scope} dedup invariant still runs, since the ordinary replace path skips it)
- docs/contract.md Wave 5: the `store neighbors` JSON shape, default bounds, the truncation rule (both `max_nodes` and `depth` report their cut; `depth=0` never truncates), the neo4j edge-projection + placeholder conventions and their recovery path (drop-all + re-upsert), two documented known characteristics (orphan placeholders aren't GC'd; edge projection isn't scope-aware at write time — enforced at the read layer instead), and the tier-3 closure decision ("record text is the atomic citable unit") — contract version 5 to 6

## [0.11.0] - 2026-07-21

### Added

- Typed envelopes (issue #18): first-class `type` on the storage Envelope (default `document`, whitelist `^[A-Za-z][A-Za-z0-9_]{0,63}$`, validated at every construction; invalid types exit 1 with a hint) — a describe axis orthogonal to `scope`'s isolate axis; dedup key `{hash, scope}` and the no-leak invariant unchanged
- neo4j backend stores `type` as a node property and additively projects a derived label (`type=memory` → `:Document:Memory`); `:Document` stays unconditional so store-wide sweeps and existing nodes need zero migration; the derived label is re-validated against the whitelist immediately before Cypher interpolation (labels cannot be parameterised) — deliberately no per-process `DR_NEO4J_LABEL` env var: the label follows the data
- `store put --type` and `store list --type` CLI flags, mirrored by the importable `data_refinery.store.list(type=...)` filter; a stdin-piped envelope's own `type` wins over the flag
- `validate` quality verb shape-checks an optional `type` against the whitelist

### Changed

- Contract version 4 → 5 (`docs/contract.md`): typed-envelope semantics, the neo4j label derivation, and the migrate stamping behavior documented as pinnable surface
- `store migrate` self-canonicalise stamps `type: document` onto pre-type lines (one-time rewrite, byte-idempotent after); a consumer transform is never re-applied to a pre-type canonical line

### Fixed

- Review (PR #19): retyping a neo4j node now retires its old derived label in the same write (`memory` → `note` yields `:Document:Note`, never a stale `:Document:Memory:Note`), so a node's labels always reflect its current `type`; a corrupt stored `type` property surfaces as a code-2 environment fault before any label is interpolated
- Review (PR #19): consistent falsy-`type` handling across surfaces — `validate` accepts a falsy `type` (`""`/`0`) exactly as Envelope construction coerces it, and an empty `type` filter (`store list --type ""`, `store.list(type="")`) means *no filter* on both the CLI and the library, so the two never diverge on the empty case

## [0.10.0] - 2026-07-06

### Added

- `data-refinery refine dataset` — turns a `colleague feedback export` JSONL
  stream (one graded work item per line) into a sloth-ready **chat-schema**
  train/eval split plus a provenance `lineage.json`. A pure-function pipeline
  (`data_refinery/refine/dataset.py`): shape-validate each export line (a
  malformed line is skipped, never silently dropped — one diagnostic per bad
  line), filter to `status == "ok"` and a graded rating at/above
  `--min-rating`, map to the sloth chat schema, dedup same-content examples
  (reusing the existing `find_duplicate_groups` same-hash-same-scope
  primitive), and split train/eval via a deterministic seeded shuffle so the
  two sets are **disjoint by construction**. Every example carries its
  per-example provenance (source task id, rating, exported-at timestamp).
- `data-refinery refine lineage` — reads back a `lineage.json` written by
  `refine dataset` for inspection.
- `docs/contract.md` Wave 4 — the `refine` consumer contract (agent-first:
  `--json` on every verb, results to stdout, diagnostics to stderr, exit `1`
  on a missing `--from`/`--dataset` path with a `hint:`).
- New `explain`/`overview`/`learn` catalog entries for `refine dataset` and
  `refine lineage`.
- Stdlib-only, no network, no LLM call — the pipeline is unit-testable stage
  by stage.

### Fixed

- `refine dataset`/`refine lineage` classify a non-UTF-8 input (`--from`) or
  `lineage.json` as a structured environment error (exit `2`, a "not valid
  UTF-8" `hint:`) instead of a generic unexpected error — `UnicodeDecodeError`
  is now caught alongside `OSError` at both read sites (addresses Qodo review
  on #15).

## [0.9.0] - 2026-06-24

### Added

- Files store backend: optional `write_gitignore` flag (default off) that writes a fail-closed `.gitignore` (`*` / `!.gitignore` / `!*__public.jsonl`) into the store `base_dir` on materialization, so a consumer keeps private shards out of git without ever constructing a filesystem write path (issue #12). Reachable via `FilesBackend(base_dir, write_gitignore=True)`, `store.put/get/list(..., backend="files", base_dir=..., write_gitignore=True)`, and `store.migrate(..., write_gitignore=True)`. Written only on a write/materialize (never on a read or a dry-run migrate), create-when-absent (never clobbers an existing `.gitignore`), files backend only (mongo/neo4j are a no-op).

### Changed

- `data_refinery.store.backends.files.build()` now honors `base_dir` and `write_gitignore` kwargs (it previously dropped all kwargs), so the importable `store.put`/`get`/`list` surface can target a caller-owned `base_dir`.
- `.gitignore` materialization is now race-safe: `_ensure_gitignore()` creates the file with an atomic `O_CREAT | O_EXCL` open instead of an `exists()` check plus a shared `.gitignore.tmp` temp-write. This removes the TOCTOU clobber window and the cross-scope temp collision that could surface a spurious `CliError` under concurrent first-writes; the create-when-absent guarantee is now enforced by the OS. The result is memoised so a long-lived backend stats the path at most once.

## [0.8.0] - 2026-06-24

### Added

- **Memory-discipline "Conventions and workflow" section in `CLAUDE.md`** — a
  per-task *recall-before / remember-after* convention (scope localized to this
  repo's nick) so the vendored `remember` / `recall` skills are actually used,
  not just present: `/recall` before non-trivial work to build on prior
  decisions instead of re-deriving them, and `/remember` when a non-obvious
  decision, constraint, fix-and-why, or hard-won gotcha surfaces. The section
  documents this repo's memory as **in-repo and public** — records resolve to
  `<repo-root>/.eidetic/memory` (committed, team- and mesh-shared). Inserted
  idempotently (skipped if already present), slotted under an existing
  "Conventions and workflow" heading when one exists, else appended.

### Changed

- **Refreshed the `remember` + `recall` wrappers from eidetic-cli 0.10.0**
  (cite-don't-import) — picks up eidetic's **project-local store default**: the
  files backend now resolves per record by visibility — PUBLIC records inside a
  git repo go to `<repo-root>/.eidetic/memory` (committed, team-shared), PRIVATE
  records (or any record outside a repo) go to `$HOME/.eidetic/memory` (never
  committed), an explicit `EIDETIC_DATA_DIR` still wins, and recall reads both
  stores and merges. Also carries the 0.9.3 hardening (interactive-stdin guard,
  `help` as a search term, SIGPIPE-safe suffix parsing). **Recipe policy
  override (the wrappers here are NOT byte-verbatim):** the injected default
  visibility is flipped from eidetic's `private` to **`public`**, so a plain
  `/remember` lands the note in `./.eidetic/memory` in this repo, kept as part
  of the repo — pass `--visibility private` to route a record to `$HOME`
  instead. `remember` drives `eidetic remember` (idempotent upsert of one JSON
  record or an NDJSON batch on stdin); `recall` drives `eidetic recall` with
  four search modes (exact / approximate / keyword / hybrid). Each `SKILL.md` is
  localized only in the illustrative `--scope <nick>` examples (Provenance keeps
  "First-party to eidetic-cli"). Runtime dep: the `eidetic` CLI on PATH (else a
  local eidetic-cli checkout with `uv`) — **`eidetic >= 0.10.0`** for the
  in-repo routing; on an older CLI the public records still work but are stored
  in `$HOME/.eidetic/memory` instead of in-repo. Propagated by rollout-cli's
  `eidetic-memory` recipe.

## [0.7.0] - 2026-06-23

### Added

- **Vendored the `remember` + `recall` memory skills from eidetic-cli**
  (cite-don't-import) — the write/read halves of eidetic's shared
  `~/.eidetic/memory` surface, so this agent (Claude and its colleague backend)
  can persist facts across sessions and recall them later, sharing one store.
  `remember` drives `eidetic remember` (idempotent upsert of one JSON record or
  an NDJSON batch on stdin, dedup by id + content hash); `recall` drives
  `eidetic recall` with four search modes — exact / approximate / keyword /
  hybrid — each hit carrying text, full provenance metadata, a relevance score,
  and a freshness signal. The `.sh` wrappers are byte-verbatim from eidetic-cli
  (their first-party origin); each `SKILL.md` is localized only in the
  illustrative `--scope <nick>` examples (Provenance keeps "First-party to
  eidetic-cli"). Both default to this agent's PRIVATE scope, reading the suffix
  from `culture.yaml`. Runtime dep: the `eidetic` CLI on PATH (else a local
  eidetic-cli checkout with `uv`). Propagated by rollout-cli's `eidetic-memory`
  recipe.

## [0.6.0] - 2026-06-21

### Added

- store migration endpoint (issue #8): importable data_refinery.store.migrate(transform, *, backend, base_dir, dry_run) mirrored by the data-refinery store migrate CLI verb — a consumer upgrades a populated on-disk store to the current Envelope format by supplying only a transform, never constructing a filesystem write path (the rewrite, and its path-construction concern, lives behind data-refinery's boundary).
- store migrate is atomic per file (temp sibling + os.replace) and idempotent (a second run rewrites nothing, byte-identical); files granularity only today (mongo/neo4j raise a structured CliError as the files-first seam).

### Changed

- FilesBackend writes are now atomic via a shared _atomic_write helper (temp sibling + os.replace), hardening the day-to-day upsert/delete path against truncate-on-crash, not just migration.
- store migrate validation is now whole-store: every scope file is transformed and validated before any write, so a corrupt line / invalid transform output / symlink escape in any file aborts the whole migration before it touches disk (was per-file). Orphan temp-file reaping moved to the start of the run. (Folded from a colleague review pass.)
- store I/O faults now obey the exit-code contract: an unreadable/unwritable scope file (permissions, full disk, a failed os.replace) surfaces as a structured CliError with exit code 2 and an actionable remediation, and a valid-JSON-but-non-object line or a record missing its id surfaces as a code-2 "corrupt line" — instead of a raw OSError/AttributeError/KeyError wrapped by the dispatcher as a generic code-1 "unexpected" error. Applied to both the migration and the day-to-day load path via a shared _atomic_write / _corrupt_line. (Folded from a Qodo review pass on PR #9.)
- docs/contract.md is now contract version 3 (adds the store-migration endpoint).

## [0.5.2] - 2026-06-21

### Changed

- `publish-stack.yml` now runs on every push to `main`: a `tag` job derives the version from `pyproject.toml` and creates the `v<version>` git tag (tags now track the PyPI release 1:1), and the stack OCI image is **republished only when `docker-compose.yml` changed** since the previous tag — most releases bump the CLI, not the substrate, so the image no longer churns on every merge. A `workflow_dispatch` with a `tag` input still force-(re)publishes a specific version. (`docs/stack-image.md` + `CLAUDE.md` updated.)

## [0.5.1] - 2026-06-21

### Changed

- CI stamps each SonarCloud analysis with `sonar.projectVersion` read from `pyproject.toml`, so the "Previous version" New Code period has a real per-release boundary to diff against (`.github/workflows/tests.yml`)

### Fixed

- Cleared 4 pre-existing SonarCloud smells in `data_refinery/cli/_commands/stack.py` (wave-1), behaviour-preserving: merged the implicitly concatenated `_DOCKER_HINT` literal (S5799), extracted `_load_ps_rows` to drop `_parse_ps` cognitive complexity (S3776), single-exit `cmd_stack_status` via a `_render_status_text` helper (S3516), and an `_add_json_flag` helper for the repeated `"Emit structured JSON."` literal (S1192)

## [0.5.0] - 2026-06-20

### Added

- Generic storage-neutral envelope {id,hash,content,scope{name,visibility},metadata} with no memory semantics (data_refinery/store/envelope.py)
- Importable store library data_refinery.store.put/get/list, mirrored by the data-refinery store put/get/list CLI noun over one shared implementation
- Backend Protocol with files (dependency-free default), mongo, and neo4j adapters; neo4j/pymongo live behind the optional [store] extra and are lazy-imported (dependencies = [] stays the default)
- Data-quality verbs validate, dedup (idempotent by id/hash), integrity (hash matches content), and freshness (age/staleness facts) — all --json
- Public/private scope no-leak (can_serve) enforced by every backend get/list; a private-scope document is never returned by a public-scope fetch

### Changed

- docs/contract.md bumped to contract version 2 documenting the store + data-quality verb JSON shapes and the [store] extra
- README, CLAUDE.md, AGENTS.colleague.md, learn, overview, and the explain catalog updated for the Wave 2 surface

### Fixed

- mongo/neo4j store put now dedups by content hash within the scope on insert, matching the files backend and the documented "dedups by hash on insert" contract (Qodo PR #5 review)
- neo4j adapter guards metadata JSON parsing: a corrupt node surfaces as a structured exit-2 error with a remediation instead of an uncaught JSONDecodeError wrapped as a generic "unexpected" (Qodo PR #5 review)
- SonarCloud new-code cleanups (PR #5), behaviour-preserving: single-exit store get/list handlers (S3516), repeated literals extracted into `_add_json_flag` helpers / a `_JSONL_GLOB` constant (S1192), and `validate_payload` cognitive complexity reduced via a `_scope_errors` helper (S3776)

### Security

- Scope visibility is validated at ingestion (store put / from_dict reject any value other than public|private with exit 1) and the can_serve no-leak check fails closed — an unrecognised visibility is treated as private, never served across scopes (Qodo PR #5 review)

## [0.4.0] - 2026-06-20

### Added

- Storage substrate docker-compose.yml: mongo:8.0 (host 27018) + neo4j:5-community (7687 bolt, 7474 ui, apoc, no auth) with healthchecks and named volumes; ports/auth match eidetic so its env connects unchanged (issue #1, wave 1)
- `data-refinery stack up/down/status` verb wrapping docker compose (--json, structured health, `--wait` on up; docker-absent/compose-missing/compose-failure exit 2 with a hint, never a traceback)
- GitHub Actions workflow publish-stack.yml: publishes the compose as a versioned OCI artifact to GHCR and attaches it to the release on a v* tag
- docs/stack-image.md (image name + tag scheme) and docs/contract.md (the pinnable consumer contract)
- Opt-in wave-1 live test (tests/test_live_stack.py) verifying a consumer connects to the substrate on eidetic default endpoints

### Changed

- README, CLAUDE.md, AGENTS.colleague.md and `overview` realigned from the inherited template framing to the storage + data-quality domain (wave 1 shipped)

### Security

- Stack ports bind to `127.0.0.1` only by default (the DBs are unauthenticated: `NEO4J_AUTH=none`, no mongo auth), so they are not reachable from other hosts; `DR_BIND=0.0.0.0` opts into all-interfaces on a trusted network (Qodo PR #4 review)

## [0.3.3] - 2026-06-20

### Changed

- `/init`: rewrote the seed `CLAUDE.md` placeholder into a full Claude Code
  runtime prompt — the three-name split (`data-refinery` command vs
  `data-refinery-cli` dist/nick vs `data_refinery` package), the CLI contracts
  (`CliError`/exit-codes, stdout/stderr split, the explain catalog, the `doctor`
  invariants), the `colleague` backend + dual prompt files, version-bump-every-PR,
  the CI gates, the skills kit, and the issue #1 storage/data-quality domain
  roadmap.
- Reconciled the CLI command-surface text from `data-refinery-cli` to the actual
  binary name `data-refinery` (argparse `prog`/description, `learn`, the `explain`
  catalog bodies + headings, `overview`/`cli` subjects, `doctor` output, and the
  README quickstart). `data-refinery-cli` is kept as `whoami`'s nick and a
  back-compat `explain` alias.
- CLI self-description (`learn`/`explain`/`overview`) no longer calls the agent
  "a clonable template" — it names the data-quality domain and notes the domain
  verbs are not built yet.

### Fixed

- Agent-first rubric (`teken cli doctor . --strict`) was red on `explain_self`:
  it runs `explain data-refinery` (the `[project.scripts]` command) but the
  catalog only keyed `("data-refinery-cli",)`. Added the `("data-refinery",)` root
  entry (alias kept) — rubric back to 26/26.
- `pyproject.toml` license `MIT` → `Apache-2.0` (+ matching classifier) to match
  the `LICENSE` file and README (org-wide scaffold bug inherited from the
  template; a correction, not a relicense).

## [0.3.2] - 2026-06-18

### Added

- ask-colleague skill: `monitor`/`guide`/`stop` pilot verbs plus a `--watch`
  flag to dispatch, watch the live feed of, send mid-flight guidance to, and
  cooperatively stop a running colleague flight (re-vendored from colleague).

### Changed

- README: correct the License section from MIT to Apache 2.0 to match the
  `LICENSE` file.

## [0.3.1] - 2026-06-13

### Changed

- CLAUDE.md: add a convention to reach for the `ask-colleague` skill reflexively
  for explore/review/write/grade — read-only `review`/`explore` are always safe;
  side-effecting `write` needs the user's go-ahead.

## [0.3.0] - 2026-06-13

### Added

- AGENTS.colleague.md resident prompt file (backend colleague <-> AGENTS.colleague.md)

### Changed

- Promote agent identity to a colleague resident: culture.yaml backend
  claude -> colleague with a pinned model. The `doctor` backend-consistency
  map gains `colleague` -> AGENTS.colleague.md.

## [0.2.1] - 2026-06-12

### Changed

- **Re-vendored the `ask-colleague` skill from colleague (now 1.7.0, up from the
  0.39.2 sync)** — the wrapper had drifted multiple releases behind origin. Picks
  up the `clean` verb (reap stale/corrupt `colleague/*` branches + orphaned
  `.colleague/` artifacts a crashed run left behind), the `--json` flag on every
  verb (result JSON on stdout, diagnostics/digest on stderr), the
  `_colleague_via_uv` local-dev resolution that honors `--repo`, and the
  tri-state (0/1/2) exit-code contract. `scripts/ask-colleague.sh` + `prompts/`
  are byte-identical to the origin; `SKILL.md` diverges only in the one
  consumer-identifying Provenance clause (`data-refinery-cli vendors from
  guildmaster`). `docs/skill-sources.md` sync row updated to
  `2026-06-12 (colleague 1.7.0, direct)`. Refs: colleague#183, #186.

## [0.2.0] - 2026-06-06

### Added

- **`ask-colleague` skill** (`.claude/skills/ask-colleague/`) — the first-party front door to the `colleague` CLI (the renamed `convertible`). On top of `explore` / `review` / `write` it adds a `feedback` verb (grade a finished work item — the ROI loop), and `write` now **previews by default** in a throwaway worktree (no side effects) unless `--apply` / `--pr` is given. Reach for it reflexively — `review` for a diverse second opinion on a committed diff before opening a PR, `explore` for a fresh read of an unfamiliar area.

### Changed

- **Replaced the `outsource` skill with `ask-colleague`.** `outsource` was renamed to `ask-colleague` upstream ([colleague#148](https://github.com/agentculture/colleague/pull/148)). Because guildmaster has not re-broadcast the rename yet (its kit still ships the old `outsource`), `ask-colleague` is vendored **directly from the sibling `colleague` checkout** rather than from guildmaster — a tracked local divergence recorded in `docs/skill-sources.md`, parallel to the `agex` → `devex` one. Vendored verbatim except one consumer-identifying clause in the Provenance paragraph.
- **Ledger + CLAUDE.md + `.gitignore`:** point `docs/skill-sources.md` and the CLAUDE.md Skills section at `colleague` / `ask-colleague`, swap the *optional* runtime prerequisite `convertible` → `colleague` (env prefix `CONVERTIBLE_*` → `COLLEAGUE_*`, with the legacy names kept as a deprecated fallback), and gitignore the `.colleague/` run-artifact dir the skill writes (plus the stale `.agex/`).

## [0.1.4] - 2026-05-31

### Added

- **Vendor the `outsource` skill** (`.claude/skills/outsource/`) from
  guildmaster's canonical copy (origin
  [`agentculture/convertible`](https://github.com/agentculture/convertible),
  re-broadcast via guildmaster — guildmaster
  [#51](https://github.com/agentculture/guildmaster/pull/51)). Every agent
  cloned from this template now inherits the ability to hand a scoped task to a
  *different* engine/mind: `explore` (read-only investigation), `review` (a
  diverse second opinion on the committed diff), and `write` (delegate a small
  implementation). `explore`/`review` run isolated in a throwaway `git worktree`;
  `write` refuses a dirty tree. Fulfils
  [#8](https://github.com/agentculture/data-refinery-cli/issues/8).
- **Ledger + CLAUDE.md:** record `outsource` in `docs/skill-sources.md`
  (origin = convertible, re-broadcast via guildmaster; vendored verbatim — it
  already carries `type: command`) and document its *optional* runtime
  dependency on the `convertible` CLI (the skill exits with an install hint if
  absent, so a clone that never uses it is unaffected).

### Changed

### Fixed

## [0.1.3] - 2026-05-31

### Changed

- Expanded the clone-and-rename instructions in `CLAUDE.md`: added `README.md` to
  the rename targets and a portable `git grep` discovery command so a cloner can
  find every occurrence of the template name (hard-coded in ~100 places across the
  package, including the CLI command files and `_ISSUES_URL` in
  `data_refinery/cli/__init__.py`) rather than renaming by hand.
- Synced `README.md`'s "Make it your own" checklist with `CLAUDE.md`: it now lists
  `README.md` itself as a rename target and points to `CLAUDE.md`'s discovery
  command as the authoritative procedure, so the two onboarding checklists no
  longer drift.

## [0.1.2] - 2026-05-30

### Changed

- Renamed the PR-lifecycle CLI references `agex` / `agex-cli` to `devex` (same
  tool, new name) across `CLAUDE.md`, `docs/skill-sources.md`, `.gitignore`, and
  the vendored `cicd`, `assign-to-workforce`, and `communicate` skills — the
  `cicd` scripts now invoke `devex pr`.
- Logged the vendored-skill in-place patch as a local divergence in
  `docs/skill-sources.md`; the matching canonical rename is tracked upstream for
  guildmaster in
  [agentculture/guildmaster#48](https://github.com/agentculture/guildmaster/issues/48)
  so a future re-sync reconciles cleanly.
- Aligned the documented `devex` version floor to `>=0.21` across the vendored
  `cicd` `SKILL.md` and `workflow.sh` install hint (were `>=0.1`), matching
  `docs/skill-sources.md` and the `await`-era feature set; flagged upstream on
  guildmaster#48.

### Fixed

- SonarCloud now reports code coverage — added `relative_files = true` to
  `[tool.coverage.run]` so `coverage.xml` emits repo-relative paths that map to
  `sonar.sources=data_refinery` (absolute / `.venv` paths were dropped
  as unmappable). Mirrors the sibling `convertible` setup.

## [0.1.1] - 2026-05-26

### Changed

- **CI gates on the SonarCloud quality gate**
  ([issue #3](https://github.com/agentculture/data-refinery-cli/issues/3)) —
  added `sonar.qualitygate.wait=true` to `sonar-project.properties` so a failing
  gate fails the `test` job when `SONAR_TOKEN` is set. Token-less repos and fork
  PRs remain green (the scan step is guarded by `if: env.SONAR_TOKEN != ''`).

## [0.1.0] - 2026-05-26

### Added

- **Onboarded into the AgentCulture mesh** ([issue #1](https://github.com/agentculture/data-refinery-cli/issues/1)).
- **Agent-first CLI** cited from teken's (`afi-cli`) `python-cli` reference
  (`teken cli cite`) — verbs `whoami`, `learn`, `explain`, `overview`, `doctor`,
  and the `cli` noun group. Runtime is self-contained (`dependencies = []`);
  `teken>=0.8` is a dev dependency only. Passes the seven-bundle agent-first
  rubric (`teken cli doctor . --strict`). `doctor` checks the agent-identity
  invariants (prompt-file-present, backend-consistency, skills-present).
- **Mesh identity**: `culture.yaml` (`suffix: data-refinery-cli`,
  `backend: claude`) and the matching `CLAUDE.md` prompt file.
- **Canonical guildmaster skill kit** (11 skills) vendored under
  `.claude/skills/` (cite-don't-import): `agent-config`, `assign-to-workforce`,
  `cicd`, `communicate`, `doc-test-alignment`, `pypi-maintainer`, `run-tests`,
  `sonarclaude`, `spec-to-plan`, `think`, `version-bump`. Every `SKILL.md`
  carries `type: command` (load-bearing for the culture/claude backend);
  `cicd` / `communicate` consumer-identifying prose adapted, all script bodies
  verbatim. Provenance in `docs/skill-sources.md`. Three skills (`think`,
  `spec-to-plan`, `assign-to-workforce`) originate in `devague`, re-broadcast
  via guildmaster.
- **Build + deploy baseline**: `pyproject.toml` (hatchling), `tests/` (pytest,
  xdist, coverage), `.github/workflows/{tests,publish}.yml` (CI rubric/lint gate,
  PyPI Trusted Publishing), `.flake8`, `.markdownlint-cli2.yaml`,
  `sonar-project.properties`, and `.claude/skills.local.yaml.example`.

### Changed

### Fixed
