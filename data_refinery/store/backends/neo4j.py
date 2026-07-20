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

_UPSERT_TAIL = (
    "SET d.content = $content, d.hash = $hash, d.type = $type, d.metadata = $metadata, "
    "d.scope_name = $scope_name, d.scope_visibility = $scope_visibility "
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
        """
        new_label = _type_label(envelope.type)  # validate BEFORE building any query
        rows = self._run(_MATCH_ONE, {"id": envelope.id})
        old_label: str | None = None
        if rows:
            # Existing node: derive its current label so a changed type retires
            # the old one. Reading the stored `type` and re-validating it keeps
            # the whitelist gate in front of the REMOVE interpolation too; a
            # tampered/corrupt stored type is an environment fault (code 2), not
            # an injection vector.
            old_type = rows[0]["d"].get("type", DEFAULT_TYPE)
            if not isinstance(old_type, str) or not _TYPE_RE.match(old_type):
                raise CliError(
                    code=EXIT_ENV_ERROR,
                    message=(
                        f"corrupt 'type' property {old_type!r} on " f"Document node {envelope.id!r}"
                    ),
                    remediation="repair or remove the node's malformed 'type' property",
                )
            old_label = _type_label(old_type)
        else:
            # New id: dedup by content hash within the scope before creating.
            self._run(
                _DEDUP_BY_HASH,
                {
                    "hash": envelope.hash,
                    "scope_name": envelope.scope.name,
                    "scope_visibility": envelope.scope.visibility,
                },
            )
        self._run(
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

    def get(self, id: str, scope: Scope) -> Envelope | None:
        rows = self._run(_MATCH_ONE, {"id": id})
        for row in rows:
            env = self._node_to_envelope(row["d"])
            return env if can_serve(scope, env.scope) else None
        return None

    def list(self, scope: Scope) -> list[Envelope]:
        out: list[Envelope] = []
        for row in self._run(_MATCH_ALL, {}):
            env = self._node_to_envelope(row["d"])
            if can_serve(scope, env.scope):
                out.append(env)
        return out

    def all(self) -> list[Envelope]:
        return [self._node_to_envelope(row["d"]) for row in self._run(_MATCH_ALL, {})]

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
            raise CliError(
                code=EXIT_ENV_ERROR,
                message=f"Neo4j query failed: {exc}",
                remediation="check your Neo4j connection and retry",
            ) from exc

    @staticmethod
    def _node_to_envelope(node: Any) -> Envelope:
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
