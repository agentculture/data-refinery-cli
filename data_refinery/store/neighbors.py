"""Bounded, scope-filtered graph traversal over the store's metadata edges.

Graph structure lives in the envelope's opaque ``metadata`` bag: ``links`` is a
list of id strings and ``supersedes`` is a single id string. data-refinery never
interprets what those relations *mean* (that stays the consumer's semantics) — it
only walks them, which is mechanical storage work and therefore this side of the
boundary. A consumer asks for a neighbourhood; it never hand-rolls a walk against
storage internals.

**One BFS serves every backend** (no per-backend traversal): every hop resolves
through the backend's own scope-filtered :meth:`Backend.get`, so the walk
inherits the :func:`~data_refinery.store.envelope.can_serve` no-leak invariant
from the same chokepoint ``get``/``list`` use. The unfiltered ``all()``
maintenance path is **never** touched — using it would leak by construction. A
driver-backed backend may later swap real-edge Cypher in underneath this
signature; the cross-backend equivalence test is the guard for that change.

Three properties are load-bearing, in order of how badly a regression hurts:

1. **A scope-rejected node is a dead end.** It is not returned, and its own
   edges are never enqueued — so nothing beyond it is reachable either. Seeds get
   no exemption: entry is hop zero, not a bypass.
2. **Nothing in the output confirms that a private record exists.** An edge is
   emitted only between two *served* nodes, so a private target and a
   nonexistent target produce byte-identical results — no edge, no marker, no
   count difference, and no ``truncated`` flip. (The served envelope's own
   metadata already exposes its raw link ids; the leakable bit is
   existence-confirmation, not the id.)
3. **``truncated`` is honest.** It means *genuinely admissible material was
   actually cut* — by **either** bound, and set only after resolving the target
   beyond the cut and finding it servable. A dangling or scope-rejected target
   never flips it, or the flag would itself become the side channel.

Both bounds report their cut. ``max_nodes`` is a budget over *discovered* nodes
(seeds never count against it): exhausting it while a resolved, servable target
waits sets the flag. ``depth`` bounds hop distance, and when the walk stops at
that horizon every unvisited out-edge of the final frontier is resolved and
admission-tested — the same resolve-and-test discipline — so a horizon that
stopped short of real material says so instead of cutting silently.

The one documented exception is ``depth=0``, which returns the seeds with
``truncated=False`` even when admissible neighbours exist. The asymmetry is
deliberate, not an oversight: depth 0 requests *no walk at all*, so nothing was
cut, whereas any depth >= 1 is a walk that a bound cut short. It also matches the
consumer, which short-circuits before traversing at all when asked for zero hops.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, NamedTuple

from data_refinery.store.backend import DEFAULT_BACKEND, Backend, get_backend
from data_refinery.store.envelope import DEFAULT_SCOPE, Envelope, Scope

# Relationship tokens. Literal constants, never interpolated from caller data.
# The neo4j adapter deliberately declares its own Cypher-side constants with the
# same literal values — it owns its query vocabulary, and this module must not
# reach into an optional-dependency backend to name its relations.
REL_LINKS_TO = "LINKS_TO"
REL_SUPERSEDES = "SUPERSEDES"

# The metadata keys the edges are read from (opaque to data-refinery otherwise).
LINKS_KEY = "links"
SUPERSEDES_KEY = "supersedes"

# Documented defaults — the CLI verb and docs/contract.md pin these.
DEFAULT_DEPTH = 1
DEFAULT_MAX_NODES = 20


class NeighborNode(NamedTuple):
    """A served envelope with its hop distance and the relation it arrived by.

    A :class:`~typing.NamedTuple` so the contract reads as ``(envelope, depth,
    via)`` *and* survives attribute access (``node.envelope``) — the shape the
    consumer's traversal node maps from directly.
    """

    envelope: Envelope
    depth: int
    via: str | None  # None for a seed; otherwise LINKS_TO / SUPERSEDES

    def to_dict(self) -> dict[str, Any]:
        return {"envelope": self.envelope.to_dict(), "depth": self.depth, "via": self.via}


class NeighborEdge(NamedTuple):
    """A ``(src, rel, dst)`` edge between two nodes that are both in the result."""

    src: str
    rel: str
    dst: str

    def to_dict(self) -> dict[str, Any]:
        return {"src": self.src, "rel": self.rel, "dst": self.dst}


@dataclass(frozen=True)
class NeighborsResult:
    """The neighbourhood: nodes in discovery order, edges, and an honest flag."""

    nodes: list[NeighborNode]
    edges: list[NeighborEdge]
    truncated: bool

    def to_dict(self) -> dict[str, Any]:
        """The pinned JSON shape (``store neighbors --json`` emits exactly this)."""
        return {
            "nodes": [node.to_dict() for node in self.nodes],
            "edges": [edge.to_dict() for edge in self.edges],
            "truncated": self.truncated,
        }


def _out_edges(envelope: Envelope) -> list[tuple[str, str]]:
    """Read ``(rel, target_id)`` pairs off *envelope*'s metadata, tolerantly.

    ``metadata`` is an opaque free dict, so every shape is possible: the keys may
    be absent, ``None``, or the wrong type. All of that means **no edges** — this
    never raises. A part-bad ``links`` list keeps its valid string members rather
    than dropping the whole list. Deterministic order: ``links`` in list order,
    then ``supersedes``.
    """
    metadata = envelope.metadata
    if not isinstance(metadata, dict):  # defensive: Envelope already coerces this
        return []
    out: list[tuple[str, str]] = []
    links = metadata.get(LINKS_KEY)
    # `list` only, deliberately: a bare string is iterable and would otherwise
    # decompose into one bogus single-character edge per character.
    if isinstance(links, list):
        for value in links:
            if isinstance(value, str) and value:
                out.append((REL_LINKS_TO, value))
    supersedes = metadata.get(SUPERSEDES_KEY)
    if isinstance(supersedes, str) and supersedes:
        out.append((REL_SUPERSEDES, supersedes))
    return out


def _normalize_seeds(seed_ids: Iterable[str] | str) -> list[str]:
    """Order-preserving de-duplication of the seed ids.

    A bare string is treated as a single id rather than iterated character by
    character — the same footgun ``_out_edges`` guards against.
    """
    if isinstance(seed_ids, str):
        seed_ids = [seed_ids]
    seen: set[str] = set()
    out: list[str] = []
    for seed in seed_ids:
        if isinstance(seed, str) and seed and seed not in seen:
            seen.add(seed)
            out.append(seed)
    return out


@dataclass
class _WalkState:
    """Mutable bookkeeping threaded through one BFS walk.

    Bundles the accumulators that would otherwise be six parallel arguments to
    every helper — the walk's ``backend``/``scope`` (read-only for the walk) plus
    the growing result (``nodes``/``edges``), the membership sets that enforce
    the no-leak invariant (``served``/``unservable``), and the budget state
    (``truncated``/``discovered``). One instance lives for the whole walk; helpers
    mutate it in place instead of returning a tuple of updated collections.
    """

    backend: Backend
    scope: Scope
    max_nodes: int
    nodes: list[NeighborNode]
    edges: list[NeighborEdge]
    seen_edges: set[tuple[str, str, str]]
    served: set[str]  # ids already returned in `nodes` (the visited set)
    unservable: set[str]  # resolved to nothing (missing OR scope-rejected)
    truncated: bool = False
    discovered: int = 0  # nodes found by walking; seeds are exempt from max_nodes

    def add_edge(self, src: str, rel: str, dst: str) -> None:
        """Append ``(src, rel, dst)`` once — a repeated link id is one edge.

        Matches what an edge-projecting backend would hold (a ``MERGE`` collapses
        a duplicated link id into a single relationship), so the cross-backend
        equivalence guarantee survives a later real-edge implementation.
        """
        key = (src, rel, dst)
        if key not in self.seen_edges:
            self.seen_edges.add(key)
            self.edges.append(NeighborEdge(src, rel, dst))


def _seed_frontier(state: _WalkState, seed_ids: Iterable[str] | str) -> list[NeighborNode]:
    """Resolve hop zero and return the initial frontier.

    A seed the scope cannot serve is dropped exactly like a discovered node
    would be — and is therefore never expanded. Seeds are exempt from
    ``max_nodes`` (that budget only counts nodes found by walking).
    """
    frontier: list[NeighborNode] = []
    for seed in _normalize_seeds(seed_ids):  # already unique, so no re-check here
        envelope = state.backend.get(seed, state.scope)
        if envelope is None:
            state.unservable.add(seed)
            continue
        node = NeighborNode(envelope, 0, None)
        state.served.add(seed)
        state.nodes.append(node)
        frontier.append(node)
    return frontier


def _expand(state: _WalkState, node: NeighborNode, hop: int) -> list[NeighborNode]:
    """Resolve one frontier node's out-edges, mutating *state* as it goes.

    Returns the newly-discovered nodes reached from *node* (its contribution to
    the next frontier). Each target is one of four things, checked in the order
    that keeps the no-leak and honest-``truncated`` invariants intact:

    - already served (a cycle, self-link, diamond, or seed): report the edge,
      never re-add the node;
    - a known dead end: skip silently, no edge;
    - budget already spent (``truncated`` already set): skip without resolving —
      an over-budget target yields no node, hence no edge either;
    - otherwise resolve it through the scope-filtered ``backend.get`` and either
      record it as a new dead end, flip ``truncated`` (resolved and servable but
      over budget), or admit it as a new node plus edge.
    """
    src = node.envelope.id
    discovered_here: list[NeighborNode] = []
    for rel, dst in _out_edges(node.envelope):
        if dst in state.served:
            state.add_edge(src, rel, dst)
            continue
        if dst in state.unservable:
            continue  # dead end, indistinguishable from a missing id
        if state.truncated:
            continue
        target = state.backend.get(dst, state.scope)
        if target is None:
            # Missing or scope-rejected — a dead end. Deliberately NOT a
            # truncation: nothing admissible was withheld.
            state.unservable.add(dst)
            continue
        if state.discovered >= state.max_nodes:
            # Resolved and servable, i.e. genuinely admissible material
            # actually cut. This is the only thing that sets the flag.
            state.truncated = True
            continue
        found = NeighborNode(target, hop + 1, rel)
        state.served.add(dst)
        state.discovered += 1
        state.nodes.append(found)
        discovered_here.append(found)
        state.add_edge(src, rel, dst)
    return discovered_here


def _bfs(
    backend: Backend,
    seed_ids: Iterable[str] | str,
    *,
    scope: Scope = DEFAULT_SCOPE,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
) -> NeighborsResult:
    """Walk *backend* from *seed_ids*, breadth-first, within the stated bounds.

    The engine, taking an already-built backend — :func:`neighbors` is the public
    wrapper that resolves one by name. Split so the traversal can be exercised
    against an injected backend (offline fakes, no driver, no network).

    Negative bounds are clamped to zero: the CLI validates and rejects them with
    an exit-1 hint, and clamping here guarantees a negative can never be *read*
    as "unbounded" by a library caller that skipped that gate.
    """
    depth = max(0, depth)
    max_nodes = max(0, max_nodes)

    state = _WalkState(
        backend=backend,
        scope=scope,
        max_nodes=max_nodes,
        nodes=[],
        edges=[],
        seen_edges=set(),
        served=set(),
        unservable=set(),
    )

    # Hop zero.
    frontier = _seed_frontier(state, seed_ids)

    hop = 0
    while frontier and hop < depth:
        next_frontier: list[NeighborNode] = []
        for node in frontier:
            next_frontier.extend(_expand(state, node, hop))
        frontier = next_frontier
        hop += 1

    # The depth horizon reports its cut too. `frontier` now holds the nodes at the
    # horizon (or is empty when the walk simply ran out), so resolve-and-test what
    # lies one edge beyond them. `depth == 0` is the documented exception: no walk
    # was requested, so nothing was cut.
    if not state.truncated and depth > 0:
        state.truncated = _has_admissible_beyond(
            backend, frontier, scope, state.served, state.unservable
        )

    return NeighborsResult(nodes=state.nodes, edges=state.edges, truncated=state.truncated)


def _has_admissible_beyond(
    backend: Backend,
    frontier: list[NeighborNode],
    scope: Scope,
    served: set[str],
    unservable: set[str],
) -> bool:
    """Whether the horizon stopped the walk short of material genuinely there.

    Each unvisited out-edge of the final frontier is **resolved and
    admission-tested**, never merely counted: a dangling id, or one the scope
    cannot serve, was never visible material, so cutting before it cuts nothing —
    and a ``truncated`` that flipped on it would announce that a private record
    exists. Short-circuits on the first admissible target; memoises the dead ends
    it resolves, so a shared unservable target is fetched once.
    """
    for node in frontier:
        for _rel, dst in _out_edges(node.envelope):
            if dst in served or dst in unservable:
                continue  # already returned, or a known dead end
            if backend.get(dst, scope) is None:
                unservable.add(dst)
                continue
            return True
    return False


def neighbors(
    seed_ids: Iterable[str] | str,
    *,
    scope: Scope = DEFAULT_SCOPE,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    backend: str = DEFAULT_BACKEND,
    **kwargs: object,
) -> NeighborsResult:
    """Return the bounded neighbourhood of *seed_ids* visible to *scope*.

    Walks ``metadata['links']`` / ``metadata['supersedes']`` breadth-first from
    every seed, up to *depth* hops and *max_nodes* discovered nodes (seeds are
    exempt from the budget). Every hop — seeds included — is resolved through the
    backend's scope-filtered read, so a node the scope cannot serve is a dead end
    that is neither returned nor traversed through, and no edge to it appears.

    ``truncated`` says either bound cut material that was genuinely admissible —
    resolved and found servable — so a dangling or scope-rejected target never
    sets it. ``depth=0`` (no walk requested) is the one documented exception: it
    returns the seeds with ``truncated=False`` regardless.

    Works on every backend (``files`` is dependency-free and needs nothing);
    there is **no** unsupported-backend gate. The only failure path is the
    optional driver being absent for ``mongo``/``neo4j``, which surfaces from the
    backend resolver as a structured :class:`CliError` with code 2 and an install
    ``hint:``.
    """
    return _bfs(
        get_backend(backend, **kwargs),
        seed_ids,
        scope=scope,
        depth=depth,
        max_nodes=max_nodes,
    )
