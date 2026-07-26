"""Neo4j store backend — behind the optional ``[store]`` extra.

``neo4j`` is **lazy-imported inside ``_get_driver``** (never at module top
level), so importing this module never pulls the driver and the default
``dependencies = []`` invariant holds. A static test asserts the rule. When the
driver is absent the verb exits code ``2`` with an install ``hint:`` — never a
traceback.

Storage-neutral: one ``:Document`` node per envelope, with ``metadata`` stored
as a JSON string property and the scope split into ``scope_name`` /
``scope_visibility``. The envelope's ``type`` is stored as the ``type`` property
(ground truth) **and** projected as an additive node label (issue #18): every
node keeps ``:Document`` unconditionally — so store-wide sweeps (``list`` /
``all`` / ``dedup`` / ``integrity``) stay global and existing nodes need no
migration — and a non-default type adds its derived label alongside
(``type="memory"`` → ``:Document:Memory``), making the graph browsable and
label-indexable per kind. Retyping an existing node retires its old derived
label in the same write, so a node's label set always reflects its current
``type`` (never a stale accumulation). Labels cannot be parameterised in Cypher,
so every interpolated label is derived **only after** :func:`_type_label`
re-validates it against the envelope type whitelist. The default URI + no-auth
match the data-refinery stack (``bolt://localhost:7687``).

**Edges** (issue #20): the two graph-shaped metadata keys the consumer already
writes — ``links`` (a list of ids) and ``supersedes`` (one id) — are projected at
every upsert as ``LINKS_TO`` / ``SUPERSEDES`` relationships between
``:Document`` nodes and *reconciled*, so a re-upsert removes the edges its
metadata no longer names. ``metadata`` remains the single source of truth: edges
are a pure derived projection, and the recovery path from any projection bug is
to drop every relationship and re-upsert. Relationship types are fixed module
literals behind the same validate-before-interpolate gate as labels, and every
id travels as a bound parameter. A target that has not been stored yet is
MERGEd as a **placeholder** node (``placeholder = true``, no other property) so
the edge exists immediately; placeholders never surface as envelopes, and the
real envelope's later arrival fills one in as an *insert* (dedup included). The
whole upsert runs in one explicit write transaction, so nothing observes a
half-reconciled graph.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from data_refinery.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from data_refinery.store.backend import Backend
from data_refinery.store.envelope import DEFAULT_TYPE, TYPE_PATTERN, Envelope, Scope, can_serve

_DEFAULT_URI = "bolt://localhost:7687"

_BASE_LABEL = "Document"
_TYPE_RE = re.compile(TYPE_PATTERN)

# The marker property on a stub node MERGEd for a not-yet-stored edge target.
_PLACEHOLDER_PROP = "placeholder"

# `d.placeholder = null` removes the property in Cypher: when the real envelope
# arrives at an id another record's edge already pointed at, the *same* write that
# fills the node in also stops it being a placeholder. It is a no-op on every
# ordinary node, so the tail stays a single unconditional statement.
_UPSERT_TAIL = (
    "SET d.content = $content, d.hash = $hash, d.type = $type, d.metadata = $metadata, "
    f"d.scope_name = $scope_name, d.scope_visibility = $scope_visibility, "
    f"d.{_PLACEHOLDER_PROP} = null "
    "RETURN d.id"
)
_UPSERT = "MERGE (d:Document {id: $id}) " + _UPSERT_TAIL


def _type_label(type_: str) -> str:
    """Derive the node label for an envelope *type* (``memory`` → ``Memory``).

    Envelope construction already constrains ``type`` to the whitelist, but the
    Envelope dataclass is mutable and this label is *interpolated* into Cypher —
    so the backend re-validates immediately before rendering (defense in depth;
    the injection sink stays behind its own gate). Rejection is the structured
    code-1 error, never a traceback.
    """
    if not _TYPE_RE.match(type_):
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"envelope type must match {TYPE_PATTERN}, got {type_!r}",
            remediation="use a short letters/digits/underscore type like 'document' or 'memory'",
        )
    return type_[:1].upper() + type_[1:]


def _upsert_query(new_label: str, old_label: str | None = None) -> str:
    """Build the upsert query: project *new_label*, retire a changed *old_label*.

    Both labels MUST come from :func:`_type_label` — that call is the whitelist
    gate in front of the interpolation here. A ``REMOVE`` is emitted only when an
    existing node's derived label actually changes, so a node's label set always
    reflects its current ``type`` (``memory`` → ``note`` yields ``:Document:Note``,
    never a stale ``:Document:Memory:Note``). ``:Document`` is never added or
    removed — it stays unconditional. For a new default-typed node this returns
    exactly :data:`_UPSERT` (no ``REMOVE``, no ``SET`` label).
    """
    clauses = "MERGE (d:Document {id: $id}) "
    if old_label and old_label != _BASE_LABEL and old_label != new_label:
        clauses += f"REMOVE d:{old_label} "
    if new_label != _BASE_LABEL:
        clauses += f"SET d:{new_label} "
    return clauses + _UPSERT_TAIL


_MATCH_ONE = "MATCH (d:Document {id: $id}) RETURN d"
_MATCH_ALL = "MATCH (d:Document) RETURN d"
_DELETE = "MATCH (d:Document {id: $id}) DETACH DELETE d RETURN count(d) AS deleted"
_DEDUP_BY_HASH = (
    "MATCH (d:Document {hash: $hash, scope_name: $scope_name, "
    "scope_visibility: $scope_visibility}) DETACH DELETE d"
)

# -- edge projection (issue #20) ----------------------------------------
#
# Relationship types are FIXED LITERAL constants. Cypher can no more parameterise
# a relationship type than a label, so the type is *interpolated* — and the only
# strings ever interpolated are these two literals, resolved once at import time.
# Caller data (link target ids) travels exclusively as the `$targets` parameter.
_REL_LINKS_TO = "LINKS_TO"
_REL_SUPERSEDES = "SUPERSEDES"

# The two metadata keys the projection reads. `metadata` stays an opaque bag —
# these are read leniently and never validated into the envelope (see
# `_edge_targets`), so no memory semantics leak into the store.
_LINKS_KEY = "links"
_SUPERSEDES_KEY = "supersedes"

# Shape of a safe Cypher relationship type — the whitelist standing in front of
# the interpolation sink in `_edge_queries`, mirroring TYPE_PATTERN's role for
# labels.
_REL_PATTERN = r"^[A-Z][A-Z_]{0,31}$"
_REL_RE = re.compile(_REL_PATTERN)


def _edge_queries(rel: str) -> tuple[str, str]:
    """Return the ``(prune, merge)`` Cypher pair for relationship type *rel*.

    Mirrors the issue-18 validate-before-interpolate double gate: *rel* is
    re-validated against :data:`_REL_PATTERN` immediately before it is rendered
    into relationship-type position. In practice this is called exactly twice, at
    import time, with the two module literals — no caller-supplied string can
    reach it — but the gate stands in front of the sink regardless.

    ``prune`` deletes the edges of that type whose target is no longer named in
    ``$targets``; ``merge`` adds the current set, MERGEing each target as a
    placeholder node when it does not exist yet. ``UNWIND`` over an empty
    ``$targets`` yields no rows, so ``merge`` degrades to a no-op rather than a
    special case.
    """
    if not _REL_RE.match(rel):
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"relationship type must match {_REL_PATTERN}, got {rel!r}",
            remediation="relationship types are fixed literals — never pass caller data here",
        )
    prune = f"MATCH (d:Document {{id: $id}})-[r:{rel}]->(t) WHERE NOT t.id IN $targets DELETE r"
    merge = (
        "MATCH (d:Document {id: $id}) UNWIND $targets AS tid "
        f"MERGE (t:Document {{id: tid}}) ON CREATE SET t.{_PLACEHOLDER_PROP} = true "
        f"MERGE (d)-[:{rel}]->(t)"
    )
    return prune, merge


_PRUNE_LINKS_TO, _MERGE_LINKS_TO = _edge_queries(_REL_LINKS_TO)
_PRUNE_SUPERSEDES, _MERGE_SUPERSEDES = _edge_queries(_REL_SUPERSEDES)

# The complete edge vocabulary: (relationship type, prune query, merge query).
# The whole projection iterates this tuple, so nothing dynamic is ever built at
# call time — and the test fake classifies incoming Cypher against it.
_EDGE_SPECS: tuple[tuple[str, str, str], ...] = (
    (_REL_LINKS_TO, _PRUNE_LINKS_TO, _MERGE_LINKS_TO),
    (_REL_SUPERSEDES, _PRUNE_SUPERSEDES, _MERGE_SUPERSEDES),
)


def _unique_ids(values: Any) -> list[str]:
    """Non-empty string ids from *values*, de-duplicated, order preserved."""
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if isinstance(value, str) and value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _edge_targets(metadata: Any) -> dict[str, list[str]]:
    """Read the edge targets out of an envelope's opaque ``metadata`` bag.

    ``metadata["links"]`` is a list of id strings and ``metadata["supersedes"]``
    a single id string — the two graph-shaped keys the consumer already writes.
    Metadata is uninterpreted by construction (``envelope.py``), so either key may
    be absent, ``None``, or the wrong type: every malformed shape degrades to *no
    edges* and this never raises. Duplicates collapse (``MERGE`` is idempotent
    anyway) and order is preserved so the emitted query is deterministic.
    """
    links: list[str] = []
    supersedes: list[str] = []
    if isinstance(metadata, dict):
        raw_links = metadata.get(_LINKS_KEY)
        if isinstance(raw_links, (list, tuple)):
            links = _unique_ids(raw_links)
        raw_supersedes = metadata.get(_SUPERSEDES_KEY)
        if isinstance(raw_supersedes, str) and raw_supersedes:
            supersedes = [raw_supersedes]
    return {_REL_LINKS_TO: links, _REL_SUPERSEDES: supersedes}


def _tx_run(tx: Any, query: str, params: dict) -> list:
    """Run *query* in the explicit write transaction *tx*, forcing consumption.

    Mirrors :meth:`Neo4jBackend._run`'s ``list(session.run(...))`` convention for
    the autocommit path: every ``tx.run(...)`` call site in this module goes
    through here, so the driver's ``Result`` — whether or not the statement
    returns records — is always fully materialized before the next statement
    runs. Uniform materialization (rather than ``.consume()`` for write-only
    statements) keeps every call site identical and matches the established
    non-transactional convention, so there is nothing to remember about which
    helper a given query needs.
    """
    return list(tx.run(query, params))


def _is_placeholder(node: Any) -> bool:
    """True for a stub node MERGEd by edge projection for a missing target.

    A placeholder carries only ``id`` + ``placeholder = true`` — no content, hash,
    scope, or type — because the edge must exist before its target arrives. It is
    therefore deliberately **invisible as an envelope**: ``get`` / ``list`` /
    ``all`` skip it until the real envelope is upserted and the same write clears
    the flag.
    """
    return bool(node.get(_PLACEHOLDER_PROP))


class Neo4jBackend:
    """Persist envelopes as ``:Document`` nodes, one node per envelope."""

    def __init__(
        self,
        driver: Any = None,
        uri: str | None = None,
        user: str | None = None,
        password: str | None = None,
        timeout_ms: int | None = None,
    ) -> None:
        self._driver = driver
        self._uri = uri
        self._user = user
        self._password = password
        self._timeout_ms = timeout_ms

    def close(self) -> None:
        """Close the driver connection (no-op if never connected)."""
        if self._driver is not None:
            self._driver.close()

    # -- Backend protocol ------------------------------------------------

    def upsert(self, envelope: Envelope) -> None:
        """Idempotent by id; dedups by content hash within the scope on insert.

        Mirrors the files backend: when *id* is new, drop any other node with
        the same content hash in the same scope before creating this one, so
        re-putting identical content under a new id never accumulates
        duplicates. Replacing an existing id is not an insert and skips dedup.
        Dedup keys on ``{hash, scope}`` only — ``type`` never partitions it.

        The envelope's type is written as the ``type`` property, and a
        non-default type additionally as a derived node label alongside the
        unconditional ``:Document`` (``memory`` → ``:Document:Memory``). The
        label is validated (:func:`_type_label`) before it is interpolated.
        Retyping an existing node retires its previous derived label in the same
        write, so the label set never accumulates stale kinds.

        ``metadata["links"]`` / ``metadata["supersedes"]`` are additionally
        projected as ``LINKS_TO`` / ``SUPERSEDES`` relationships and reconciled
        against what the node already had (issue #20).

        The **whole** write — the insert-vs-replace decision, the dedup, the node
        write, and the edge reconcile — runs in one explicit write transaction, so
        it commits together or not at all. That both makes the stale-edge DELETE
        atomic with the new-edge MERGE (a crash or racing writer sees the old or
        the new edge set, never a mix) and closes the pre-existing seam between
        the three statements this method already issued.
        """
        new_label = _type_label(envelope.type)  # validate BEFORE building any query
        targets = _edge_targets(envelope.metadata)
        driver = self._get_driver()
        try:
            with driver.session() as session:
                tx = session.begin_transaction()
                try:
                    self._upsert_in_tx(tx, envelope, new_label, targets)
                    tx.commit()
                finally:
                    # Rolls back an uncommitted transaction and is a no-op once
                    # committed, so any failure above leaves the graph untouched.
                    tx.close()
        except CliError:
            raise
        except Exception as exc:
            raise self._query_failed(exc) from exc

    def _upsert_in_tx(
        self,
        tx: Any,
        envelope: Envelope,
        new_label: str,
        targets: dict[str, list[str]],
    ) -> None:
        """The upsert's statements, all inside the caller's write transaction."""
        rows = _tx_run(tx, _MATCH_ONE, {"id": envelope.id})
        node = rows[0]["d"] if rows else None
        node_existed = node is not None
        if node is not None and _is_placeholder(node):
            # A placeholder is a stub another record's edge projection MERGEd, not
            # a stored envelope — so the real envelope's arrival is an INSERT. That
            # matters: the replace path deliberately skips _DEDUP_BY_HASH, and
            # treating this as a replace would silently defeat the {hash, scope}
            # dedup invariant. It also carries no `type` property, so there is no
            # previous derived label to retire and nothing for the corrupt-type
            # guard below to reject.
            node = None
        old_label: str | None = None
        if node is not None:
            # Existing node: derive its current label so a changed type retires
            # the old one. Reading the stored `type` and re-validating it keeps
            # the whitelist gate in front of the REMOVE interpolation too; a
            # tampered/corrupt stored type is an environment fault (code 2), not
            # an injection vector.
            old_type = node.get("type", DEFAULT_TYPE)
            if not isinstance(old_type, str) or not _TYPE_RE.match(old_type):
                detail = f"corrupt 'type' property {old_type!r} on node {envelope.id!r}"
                raise CliError(
                    code=EXIT_ENV_ERROR,
                    message=detail,
                    remediation="repair or remove the node's malformed 'type' property",
                )
            old_label = _type_label(old_type)
        else:
            # New id (or a placeholder being filled in): dedup by content hash
            # within the scope before creating. A placeholder carries no
            # hash/scope properties, so it never matches this pattern itself.
            _tx_run(
                tx,
                _DEDUP_BY_HASH,
                {
                    "hash": envelope.hash,
                    "scope_name": envelope.scope.name,
                    "scope_visibility": envelope.scope.visibility,
                },
            )
        _tx_run(
            tx,
            _upsert_query(new_label, old_label),
            {
                "id": envelope.id,
                "content": envelope.content,
                "hash": envelope.hash,
                "type": envelope.type,
                "metadata": json.dumps(envelope.metadata),
                "scope_name": envelope.scope.name,
                "scope_visibility": envelope.scope.visibility,
            },
        )
        self._reconcile_edges(tx, envelope.id, targets, node_existed=node_existed)

    @staticmethod
    def _reconcile_edges(
        tx: Any,
        id_: str,
        targets: dict[str, list[str]],
        *,
        node_existed: bool,
    ) -> None:
        """Bring the node's projected edges in line with its metadata.

        Per relationship type: prune the edges whose target is no longer named,
        then MERGE the current set (MERGEing a placeholder node for any target
        that does not exist yet). Both statements run inside the caller's
        transaction, which is what makes the delete atomic with respect to the
        MERGE — no observable half-reconciled state.

        ``metadata`` stays the single source of truth: edges are a pure derived
        projection, so recovery from any projection bug is to drop every
        ``LINKS_TO``/``SUPERSEDES`` relationship and re-upsert.
        """
        for rel, prune, merge in _EDGE_SPECS:
            ids = targets[rel]
            if not ids and not node_existed:
                # A brand-new node cannot have outgoing edges, so with nothing to
                # merge there is nothing to prune either — skip both round trips
                # (the common edge-less case pays nothing for the projection).
                continue
            _tx_run(tx, prune, {"id": id_, "targets": ids})
            if ids:
                _tx_run(tx, merge, {"id": id_, "targets": ids})

    def get(self, id: str, scope: Scope) -> Envelope | None:
        rows = self._run(_MATCH_ONE, {"id": id})
        for row in rows:
            env = self._node_to_envelope(row["d"])
            if env is None:
                return None  # a placeholder stub is not (yet) a stored envelope
            return env if can_serve(scope, env.scope) else None
        return None

    def list(self, scope: Scope) -> list[Envelope]:
        out: list[Envelope] = []
        for row in self._run(_MATCH_ALL, {}):
            env = self._node_to_envelope(row["d"])
            if env is not None and can_serve(scope, env.scope):
                out.append(env)
        return out

    def all(self) -> list[Envelope]:
        envs = (self._node_to_envelope(row["d"]) for row in self._run(_MATCH_ALL, {}))
        return [env for env in envs if env is not None]

    def delete(self, id: str) -> bool:
        rows = self._run(_DELETE, {"id": id})
        for row in rows:
            return int(row["deleted"]) > 0
        return False

    # -- internal helpers ------------------------------------------------

    def _get_driver(self) -> Any:
        if self._driver is not None:
            return self._driver
        # The driver import gates the optional [store] extra; the ImportError
        # path is exercised offline (no extra installed). The live connect below
        # needs a real neo4j driver + server, hence its pragma.
        try:
            import neo4j
        except ImportError as exc:
            raise CliError(
                code=EXIT_ENV_ERROR,
                message="the 'neo4j' backend needs the neo4j driver, which is not installed",
                remediation="install the store extra: pip install 'data-refinery-cli[store]'",
            ) from exc
        uri = self._uri or os.environ.get("DR_NEO4J_URI", _DEFAULT_URI)  # pragma: no cover
        user = self._user or os.environ.get("DR_NEO4J_USER")  # pragma: no cover
        password = self._password or os.environ.get("DR_NEO4J_PASSWORD")  # pragma: no cover
        opts: dict[str, Any] = {}  # pragma: no cover
        if self._timeout_ms is not None:  # pragma: no cover
            opts["connection_timeout"] = self._timeout_ms / 1000.0
        try:  # pragma: no cover
            if user and password:
                self._driver = neo4j.GraphDatabase.driver(uri, auth=(user, password), **opts)
            else:
                self._driver = neo4j.GraphDatabase.driver(uri, **opts)
        except Exception as exc:  # pragma: no cover
            raise CliError(
                code=EXIT_ENV_ERROR,
                message=f"failed to connect to Neo4j at {uri}: {exc}",
                remediation="check DR_NEO4J_URI and that the data-refinery stack is up",
            ) from exc
        return self._driver  # pragma: no cover

    def _run(self, query: str, params: dict) -> list[Any]:
        driver = self._get_driver()
        try:
            with driver.session() as session:
                return list(session.run(query, params))
        except CliError:
            raise
        except Exception as exc:
            raise self._query_failed(exc) from exc

    @staticmethod
    def _query_failed(exc: Exception) -> CliError:
        """Translate a driver-level failure into the structured code-2 error."""
        return CliError(
            code=EXIT_ENV_ERROR,
            message=f"Neo4j query failed: {exc}",
            remediation="check your Neo4j connection and retry",
        )

    @staticmethod
    def _node_to_envelope(node: Any) -> Envelope | None:
        """Read a node back as an :class:`Envelope`, or ``None`` for a placeholder.

        A placeholder stub (see :func:`_is_placeholder`) is deliberately invisible
        as an envelope: it exists only so an edge can point at a target that has
        not been stored yet, and carries none of an envelope's fields.
        """
        if _is_placeholder(node):
            return None
        metadata = node.get("metadata", "{}")
        if isinstance(metadata, str):
            # Guard the parse: a corrupt metadata property must surface as a
            # structured code-2 error with a remediation (mirroring the files
            # backend's corrupt-line handling), not escape as a bare
            # JSONDecodeError that the CLI would wrap as a generic "unexpected".
            try:
                metadata = json.loads(metadata or "{}")
            except json.JSONDecodeError as exc:
                raise CliError(
                    code=EXIT_ENV_ERROR,
                    message=f"corrupt metadata JSON on Document node {node.get('id')!r}: {exc}",
                    remediation="repair or remove the node's corrupt metadata property",
                ) from exc
        scope = Scope(
            name=node.get("scope_name", "default"),
            visibility=node.get("scope_visibility", "public"),
        )
        return Envelope(
            id=node["id"],
            content=node.get("content", ""),
            scope=scope,
            metadata=metadata,
            hash=node.get("hash", ""),
            # Pre-type nodes have no `type` property → the default. A tampered
            # property is rejected by Envelope's construction-time whitelist.
            type=node.get("type", DEFAULT_TYPE),
        )


def build(*, timeout_ms: int | None = None, **_kwargs: object) -> Backend:
    """Factory: a default Neo4jBackend (connects lazily on first use)."""
    return Neo4jBackend(timeout_ms=timeout_ms)
