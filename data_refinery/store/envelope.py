"""Storage-neutral document envelope + scope policy for data-refinery's store.

The :class:`Envelope` is the generic, consumer-agnostic subset of what a stored
document carries: an ``id``, a ``content`` blob, a content ``hash``, a ``type``
naming what *kind* of thing the document is, a named ``scope`` with a visibility
policy, and an opaque ``metadata`` bag. It deliberately has **no memory
semantics** — fields like ``lifecycle`` / ``signal`` / ``recall_count`` /
``created`` are the *consumer's* concern and ride inside ``metadata``;
data-refinery never interprets them.

``type`` and ``scope`` are orthogonal axes: **scope isolates** (who may read a
document — the :func:`can_serve` no-leak invariant), **type describes** (what
the document is — ``document``, ``memory``, …). ``type`` never partitions dedup
or privacy; it exists so a store holding several kinds of data stays browsable
and indexable per kind (the neo4j backend derives a node label from it). It is
constrained to :data:`TYPE_PATTERN` at construction — the whitelist that makes
the derived label safe to place in Cypher.

:func:`can_serve` is the storage-neutral privacy invariant (the same scope
policy eidetic uses — itself originally cited *from* data-refinery): a private
document is served only to a query in the exact same scope; it never leaks to a
public scope or to any other scope.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

Visibility = Literal["public", "private"]
# Single source of truth for the allowed visibilities — derived from the type so
# the validation set can never drift from the `Visibility` literal.
_VISIBILITIES: tuple[str, ...] = get_args(Visibility)

DEFAULT_TYPE = "document"
# Single source of truth for what an envelope `type` may look like. Deliberately
# the shape of a safe Neo4j label (letters/digits/underscore, letter-first,
# ≤64 chars): the neo4j backend derives a node label from the type and places it
# in Cypher by interpolation (labels cannot be parameterised), so this whitelist
# is the injection defense for every backend that renders the type into a query.
TYPE_PATTERN = r"^[A-Za-z][A-Za-z0-9_]{0,63}$"
_TYPE_RE = re.compile(TYPE_PATTERN)


def validate_type(value: Any) -> str:
    """Return *value* as a valid envelope type, raising :class:`CliError` (code 1).

    Falsy (``None`` / ``""``) coerces to :data:`DEFAULT_TYPE`; anything else must
    be a string matching :data:`TYPE_PATTERN`. The rejection is loud and
    structured so a bad type can never travel to a backend that would interpolate
    it into a query.
    """
    if not value:
        return DEFAULT_TYPE
    if isinstance(value, str) and _TYPE_RE.match(value):
        return value
    # Lazy import keeps envelope.py free of an import-time dep on the cli.
    from data_refinery.cli._errors import EXIT_USER_ERROR, CliError

    raise CliError(
        code=EXIT_USER_ERROR,
        message=f"envelope type must match {TYPE_PATTERN}, got {value!r}",
        remediation="use a short letters/digits/underscore type like 'document' or 'memory'",
    )


@dataclass(frozen=True)
class Scope:
    """A named scope with a visibility policy."""

    name: str = "default"
    visibility: Visibility = "public"


DEFAULT_SCOPE: Scope = Scope()


def content_hash(content: str) -> str:
    """Deterministic SHA-256 hex digest of *content*."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@dataclass
class Envelope:
    """A storage-neutral document: id + content + hash + type + scope + metadata."""

    id: str
    content: str
    scope: Scope = DEFAULT_SCOPE
    metadata: dict[str, Any] = field(default_factory=dict)
    hash: str = ""
    type: str = DEFAULT_TYPE

    def __post_init__(self) -> None:
        # Fill the content fingerprint when not supplied so `dedup`/`integrity`
        # always have a stable hash to reason about. Mirrors how eidetic's
        # Record fills its hash at construction.
        if not self.hash:
            object.__setattr__(self, "hash", content_hash(self.content))
        if not isinstance(self.metadata, dict):
            object.__setattr__(self, "metadata", {})
        # Validate the type at every construction path (direct, from_dict, a
        # backend's node/doc readback) — the one choke point that guarantees no
        # backend ever sees a type outside the whitelist.
        object.__setattr__(self, "type", validate_type(self.type))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "hash": self.hash,
            "content": self.content,
            "scope": {"name": self.scope.name, "visibility": self.scope.visibility},
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Envelope:
        scope_data = data.get("scope") or {}
        visibility = scope_data.get("visibility", DEFAULT_SCOPE.visibility)
        if visibility not in _VISIBILITIES:
            # Reject an unknown visibility at the ingestion boundary so a typo
            # ("privat", "secret", …) can never be silently coerced into a
            # servable record. `can_serve` also fails closed as a safety net,
            # but rejecting loudly here gives the operator a remediation. Lazy
            # import keeps envelope.py free of an import-time dep on the cli.
            from data_refinery.cli._errors import EXIT_USER_ERROR, CliError

            raise CliError(
                code=EXIT_USER_ERROR,
                message=f"scope.visibility must be one of {_VISIBILITIES}, got {visibility!r}",
                remediation='set scope.visibility to "public" or "private"',
            )
        scope = Scope(
            name=scope_data.get("name", DEFAULT_SCOPE.name),
            visibility=visibility,
        )
        return cls(
            id=data["id"],
            content=data.get("content", ""),
            scope=scope,
            metadata=data.get("metadata") or {},
            hash=data.get("hash", ""),
            # Absent on every pre-type document (contract < 5) → the default;
            # an invalid value is rejected loudly by __post_init__.
            type=data.get("type", DEFAULT_TYPE),
        )


def can_serve(query_scope: Scope, record_scope: Scope) -> bool:
    """Return True when *record_scope* may satisfy a query from *query_scope*.

    Only an explicitly **public** record is visible to any scope. A private
    record — *or* one whose visibility is unrecognised (the check **fails
    closed**) — is served only to a query in the *same* scope (matching name
    AND visibility); it never leaks to a public scope or to any other scope.
    This is the load-bearing no-leak invariant enforced identically by every
    backend's ``get``/``list``.
    """
    if record_scope.visibility == "public":
        return True
    return query_scope == record_scope
