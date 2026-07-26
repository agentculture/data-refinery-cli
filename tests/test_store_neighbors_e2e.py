"""End-to-end integration sweep for ``store.neighbors`` (issue #20, wave 2).

Distinct from the other two ``neighbors``-adjacent files:

* ``tests/test_store_neighbors.py`` covers the BFS engine's semantics
  exhaustively, on small hand-built two/three-node envelopes.
* ``tests/test_store_adapters.py`` covers the neo4j edge-projection *mechanics*
  in isolation (labels, reconcile, placeholders).

This file's job is the **integration story**: build one small but realistic
graph — a chain, a fan-out, a diamond, and a supersedes relation, all reachable
from one seed — through the *public* ``Backend.upsert`` path, then read it back
through the *public* traversal (``_bfs`` / ``store.neighbors``), per backend, and
prove the whole vertical slice agrees with itself: the BFS's account of the
graph, the neo4j driver's actual projected graph state, and the three backends'
JSON output all have to tell the same story.
"""

from __future__ import annotations

import json

from data_refinery.store.envelope import Envelope, Scope
from data_refinery.store.neighbors import REL_LINKS_TO, REL_SUPERSEDES, NeighborsResult, _bfs

_PUBLIC = Scope("default", "public")
_VAULT = Scope("vault", "private")


def _seed(backend, envelopes: list[Envelope]) -> None:
    for env in envelopes:
        backend.upsert(env)


def _ids(result: NeighborsResult) -> list[str]:
    return [node.envelope.id for node in result.nodes]


def _depths(result: NeighborsResult) -> list[int]:
    return [node.depth for node in result.nodes]


def _vias(result: NeighborsResult) -> list[str | None]:
    return [node.via for node in result.nodes]


def _edges(result: NeighborsResult) -> list[tuple[str, str, str]]:
    return [tuple(edge) for edge in result.edges]


# --- the shared dataset: chain + fan-out + diamond + supersedes ---------
#
#            root --LINKS_TO--> chain1 --LINKS_TO--> chain2 --LINKS_TO--> chain3
#            root --LINKS_TO--> fanA / fanB / fanC (leaves)
#            root --LINKS_TO--> dTop --LINKS_TO--> dLeft \
#                                     --LINKS_TO--> dRight -> dBottom (shared)
#            root --SUPERSEDES--> legacy
#
# Distinct content everywhere: `upsert` dedups identical content by
# {hash, scope} on insert, so identical content would silently drop a node.


def _realistic_graph() -> list[Envelope]:
    return [
        Envelope(
            id="root",
            content="root document",
            metadata={
                "links": ["chain1", "fanA", "fanB", "fanC", "dTop"],
                "supersedes": "legacy",
            },
        ),
        Envelope(id="chain1", content="chain hop 1", metadata={"links": ["chain2"]}),
        Envelope(id="chain2", content="chain hop 2", metadata={"links": ["chain3"]}),
        Envelope(id="chain3", content="chain hop 3"),
        Envelope(id="fanA", content="fan branch a"),
        Envelope(id="fanB", content="fan branch b"),
        Envelope(id="fanC", content="fan branch c"),
        Envelope(id="dTop", content="diamond top", metadata={"links": ["dLeft", "dRight"]}),
        Envelope(id="dLeft", content="diamond left", metadata={"links": ["dBottom"]}),
        Envelope(id="dRight", content="diamond right", metadata={"links": ["dBottom"]}),
        Envelope(id="dBottom", content="diamond bottom"),
        Envelope(id="legacy", content="the superseded document"),
    ]


# The whole reachable set at depth=3 — worked out by hand from the graph above,
# in the BFS's documented discovery order (links before supersedes, frontier
# order preserved hop to hop).
_ALL_IDS = [
    "root",
    "chain1",
    "fanA",
    "fanB",
    "fanC",
    "dTop",
    "legacy",
    "chain2",
    "dLeft",
    "dRight",
    "chain3",
    "dBottom",
]
_ALL_DEPTHS = [0, 1, 1, 1, 1, 1, 1, 2, 2, 2, 3, 3]
_ALL_VIAS = [
    None,
    REL_LINKS_TO,
    REL_LINKS_TO,
    REL_LINKS_TO,
    REL_LINKS_TO,
    REL_LINKS_TO,
    REL_SUPERSEDES,
    REL_LINKS_TO,
    REL_LINKS_TO,
    REL_LINKS_TO,
    REL_LINKS_TO,
    REL_LINKS_TO,
]
_ALL_EDGES = [
    ("root", REL_LINKS_TO, "chain1"),
    ("root", REL_LINKS_TO, "fanA"),
    ("root", REL_LINKS_TO, "fanB"),
    ("root", REL_LINKS_TO, "fanC"),
    ("root", REL_LINKS_TO, "dTop"),
    ("root", REL_SUPERSEDES, "legacy"),
    ("chain1", REL_LINKS_TO, "chain2"),
    ("dTop", REL_LINKS_TO, "dLeft"),
    ("dTop", REL_LINKS_TO, "dRight"),
    ("chain2", REL_LINKS_TO, "chain3"),
    ("dLeft", REL_LINKS_TO, "dBottom"),
    ("dRight", REL_LINKS_TO, "dBottom"),
]


# --- criterion 1: fresh-store round trip per backend --------------------


def test_realistic_graph_round_trip_reports_nodes_depths_via_and_edges(backend) -> None:
    """Chain + fan-out + diamond + supersedes, put through upsert, read back whole."""
    _seed(backend, _realistic_graph())
    result = _bfs(backend, ["root"], scope=_PUBLIC, depth=3, max_nodes=20)
    assert _ids(result) == _ALL_IDS
    assert _depths(result) == _ALL_DEPTHS
    assert _vias(result) == _ALL_VIAS
    assert _edges(result) == _ALL_EDGES
    # non-vacuous: the whole reachable set fit inside the bounds
    assert result.truncated is False


# --- criterion 2: the neo4j projection is really there -------------------


def test_neo4j_graph_state_matches_the_bfs_edges(neo4j_backend) -> None:
    """After the same puts, the graph *itself* holds these edges.

    Not merely something the BFS inferred by re-reading each envelope's
    ``metadata`` — ``driver.edges()`` reads the committed relationship triples,
    which the neo4j adapter projects and reconciles at upsert time,
    independently of any traversal.
    """
    _seed(neo4j_backend, _realistic_graph())
    assert neo4j_backend._driver.edges() == set(_ALL_EDGES)


def test_neo4j_projects_the_edge_to_a_private_target_even_though_reads_hide_it(
    neo4j_backend,
) -> None:
    """Projection is purely mechanical from ``metadata``; privacy is enforced only
    at read time (``get``/``list``), never at write/projection time — so the
    committed graph really does carry the edge into a private target, even
    though a public-scope read of that same target is indistinguishable from a
    missing id.
    """
    neo4j_backend.upsert(Envelope(id="pub", content="public gate", metadata={"links": ["priv"]}))
    neo4j_backend.upsert(Envelope(id="priv", content="secret target", scope=_VAULT))
    assert ("pub", REL_LINKS_TO, "priv") in neo4j_backend._driver.edges()
    assert neo4j_backend.get("priv", _PUBLIC) is None
    assert neo4j_backend.get("priv", _VAULT) is not None


# --- criterion 3: cross-backend agreement at the integration level ------


def test_realistic_graph_to_dict_is_byte_identical_across_backends(
    files_backend, mongo_backend, neo4j_backend
) -> None:
    """The same dataset, built through the same public ``upsert`` path, on all
    three backends — the resulting JSON must be indistinguishable."""
    payloads = []
    for candidate in (files_backend, mongo_backend, neo4j_backend):
        _seed(candidate, _realistic_graph())
        result = _bfs(candidate, ["root"], scope=_PUBLIC, depth=3, max_nodes=20)
        payloads.append(json.dumps(result.to_dict(), sort_keys=True))
    assert payloads[0] == payloads[1] == payloads[2]
    # non-vacuous: the full graph really came back on every backend, not some
    # degenerate empty/partial one that happened to agree
    assert '"id": "dBottom"' in payloads[0]
    assert '"truncated": false' in payloads[0]


# --- criterion 4: bounds behave end-to-end -------------------------------


def test_bounds_max_nodes_smaller_than_the_dataset_truncates_honestly(backend) -> None:
    """A budget of 5 stops mid first-hop: exactly which nodes made it in, and
    which edges they arrived by, is asserted — not just the boolean flag."""
    _seed(backend, _realistic_graph())
    result = _bfs(backend, ["root"], scope=_PUBLIC, depth=3, max_nodes=5)
    assert _ids(result) == ["root", "chain1", "fanA", "fanB", "fanC", "dTop"]
    assert _edges(result) == [
        ("root", REL_LINKS_TO, "chain1"),
        ("root", REL_LINKS_TO, "fanA"),
        ("root", REL_LINKS_TO, "fanB"),
        ("root", REL_LINKS_TO, "fanC"),
        ("root", REL_LINKS_TO, "dTop"),
    ]
    assert result.truncated is True


def test_bounds_dataset_that_fits_the_budget_is_not_truncated(backend) -> None:
    _seed(backend, _realistic_graph())
    result = _bfs(backend, ["root"], scope=_PUBLIC, depth=3, max_nodes=20)
    assert _ids(result) == _ALL_IDS
    assert result.truncated is False


def test_bounds_depth_horizon_reports_its_cut_across_the_whole_graph(backend) -> None:
    """depth=2 stops one hop short of chain3/dBottom — both real and servable."""
    _seed(backend, _realistic_graph())
    result = _bfs(backend, ["root"], scope=_PUBLIC, depth=2, max_nodes=20)
    assert _ids(result) == [
        "root",
        "chain1",
        "fanA",
        "fanB",
        "fanC",
        "dTop",
        "legacy",
        "chain2",
        "dLeft",
        "dRight",
    ]
    assert result.truncated is True


def test_bounds_depth_zero_never_truncates_even_with_admissible_neighbors(backend) -> None:
    """The one documented exception, exercised against a graph rich with
    admissible neighbours: depth=0 requests no walk, so nothing is "cut"."""
    _seed(backend, _realistic_graph())
    result = _bfs(backend, ["root"], scope=_PUBLIC, depth=0, max_nodes=20)
    assert _ids(result) == ["root"]
    assert _edges(result) == []
    assert result.truncated is False


# --- criterion 5: scope isolation end-to-end -----------------------------


def _gate_graph() -> list[Envelope]:
    """A fan-out with a private branch wired into the middle of it.

    ``gate-root`` links to both ``gate-side`` (public) and ``gate-priv``
    (private, with its own outgoing link to ``gate-hidden`` beyond it) — the
    private branch sits in the middle of an otherwise ordinary public graph,
    exactly the shape criterion 5 asks for.
    """
    return [
        Envelope(
            id="gate-root",
            content="gate root",
            metadata={"links": ["gate-side", "gate-priv"]},
        ),
        Envelope(id="gate-side", content="gate side", metadata={"links": ["gate-side-child"]}),
        Envelope(id="gate-side-child", content="gate side child"),
        Envelope(
            id="gate-priv",
            content="gate secret",
            scope=_VAULT,
            metadata={"links": ["gate-hidden"]},
        ),
        Envelope(id="gate-hidden", content="gate hidden beyond the private gate"),
    ]


def test_private_branch_mid_graph_is_neither_returned_nor_traversed_through(backend) -> None:
    _seed(backend, _gate_graph())
    public_view = _bfs(backend, ["gate-root"], scope=_PUBLIC, depth=3, max_nodes=20)
    assert _ids(public_view) == ["gate-root", "gate-side", "gate-side-child"]
    assert _edges(public_view) == [
        ("gate-root", REL_LINKS_TO, "gate-side"),
        ("gate-side", REL_LINKS_TO, "gate-side-child"),
    ]
    # the private branch is a dead end, not a cut: nothing admissible withheld
    assert public_view.truncated is False

    # non-vacuous: the vault scope really does see the whole graph, private
    # branch included, and can transit through it to what lies beyond
    vault_view = _bfs(backend, ["gate-root"], scope=_VAULT, depth=3, max_nodes=20)
    assert _ids(vault_view) == [
        "gate-root",
        "gate-side",
        "gate-priv",
        "gate-side-child",
        "gate-hidden",
    ]


def test_private_branch_is_indistinguishable_from_one_never_stored(backend) -> None:
    """The load-bearing property: remove the private branch after the fact and
    the public-scope traversal's output does not change one byte.

    Deleting turns "existed, but private" into "does not exist at all" while
    holding everything else about the backend constant — the one variable this
    isolates is exactly the claim under test.
    """
    _seed(backend, _gate_graph())
    with_private = json.dumps(
        _bfs(backend, ["gate-root"], scope=_PUBLIC, depth=3, max_nodes=20).to_dict(),
        sort_keys=True,
    )

    assert backend.delete("gate-priv") is True
    assert backend.delete("gate-hidden") is True
    without_private = json.dumps(
        _bfs(backend, ["gate-root"], scope=_PUBLIC, depth=3, max_nodes=20).to_dict(),
        sort_keys=True,
    )

    assert with_private == without_private
