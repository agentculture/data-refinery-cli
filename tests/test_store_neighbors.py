"""t1 — the shared bounded, scope-filtered graph traversal (``store.neighbors``).

One BFS serves every backend, so almost every test here runs over the
parametrised ``backend`` fixture (files / mongo / neo4j, the latter two through
the offline fakes) — the cross-backend equivalence guard the spec asks for.

The load-bearing assertions are the *negative* ones: a scope-rejected node is a
dead end (never returned, never transited), and a private target is
**byte-identical** in output to a nonexistent one — so the result can never
confirm that a private record exists.
"""

from __future__ import annotations

import inspect
import json

import pytest

import data_refinery.store as store
from data_refinery.cli._errors import CliError
from data_refinery.store.envelope import Envelope, Scope
from data_refinery.store.neighbors import (
    DEFAULT_DEPTH,
    DEFAULT_MAX_NODES,
    REL_LINKS_TO,
    REL_SUPERSEDES,
    NeighborsResult,
    _bfs,
    _out_edges,
)

_PUBLIC = Scope("default", "public")
_VAULT = Scope("vault", "private")

_EMPTY_JSON = '{"nodes": [], "edges": [], "truncated": false}'


def _dataset() -> list[Envelope]:
    """a -> (b, c) links + d supersedes; b -> e. Distinct content everywhere.

    Every envelope carries distinct content on purpose: ``upsert`` dedups by
    ``{hash, scope}`` on insert, so identical content would silently drop a node
    and make these tests lie.
    """
    return [
        Envelope(id="a", content="alpha", metadata={"links": ["b", "c"], "supersedes": "d"}),
        Envelope(id="b", content="bravo", metadata={"links": ["e"]}),
        Envelope(id="c", content="charlie"),
        Envelope(id="d", content="delta"),
        Envelope(id="e", content="echo"),
    ]


def _seed(backend, envelopes: list[Envelope]) -> None:
    for env in envelopes:
        backend.upsert(env)


def _ids(result: NeighborsResult) -> list[str]:
    return [node.envelope.id for node in result.nodes]


def _edges(result: NeighborsResult) -> list[tuple[str, str, str]]:
    return [tuple(edge) for edge in result.edges]


# --- criterion 1: export + result shape ---------------------------------


def test_neighbors_and_result_types_are_exported_from_store() -> None:
    for name in ("neighbors", "NeighborsResult", "NeighborNode", "NeighborEdge"):
        assert name in store.__all__
        assert getattr(store, name) is not None


def test_result_carries_tuple_shaped_nodes_and_edges(backend) -> None:
    _seed(backend, _dataset())
    # depth=2 walks the whole dataset out, so this stays a pure shape test with
    # nothing cut by either bound
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=2, max_nodes=20)
    assert isinstance(result, NeighborsResult)
    # nodes are (envelope, depth, via) — unpackable *and* attribute-addressable
    envelope, depth, via = result.nodes[0]
    assert (envelope.id, depth, via) == ("a", 0, None)  # a seed is hop zero, via None
    assert result.nodes[1].envelope.id == "b"
    assert (result.nodes[1].depth, result.nodes[1].via) == (1, REL_LINKS_TO)
    # edges are (src, rel, dst)
    src, rel, dst = result.edges[0]
    assert (src, rel, dst) == ("a", "LINKS_TO", "b")
    assert result.truncated is False
    assert REL_LINKS_TO == "LINKS_TO" and REL_SUPERSEDES == "SUPERSEDES"


# --- criterion 2: cross-backend equivalence -----------------------------


def test_to_dict_shape_is_identical_on_every_backend(backend) -> None:
    """The pinned JSON shape — asserted literally, so all three backends agree."""
    _seed(backend, _dataset())
    payload = _bfs(backend, ["a"], scope=_PUBLIC, depth=2, max_nodes=20).to_dict()
    assert list(payload) == ["nodes", "edges", "truncated"]
    assert list(payload["nodes"][0]) == ["envelope", "depth", "via"]
    assert [n["envelope"]["id"] for n in payload["nodes"]] == ["a", "b", "c", "d", "e"]
    assert [n["depth"] for n in payload["nodes"]] == [0, 1, 1, 1, 2]
    assert [n["via"] for n in payload["nodes"]] == [
        None,  # seed
        "LINKS_TO",
        "LINKS_TO",
        "SUPERSEDES",  # links walk in list order, then supersedes
        "LINKS_TO",
    ]
    assert payload["edges"] == [
        {"src": "a", "rel": "LINKS_TO", "dst": "b"},
        {"src": "a", "rel": "LINKS_TO", "dst": "c"},
        {"src": "a", "rel": "SUPERSEDES", "dst": "d"},
        {"src": "b", "rel": "LINKS_TO", "dst": "e"},
    ]
    assert payload["truncated"] is False
    # the envelope payload is the store's own Envelope.to_dict(), verbatim
    expected = {e.id: e.to_dict() for e in _dataset()}
    assert payload["nodes"][0]["envelope"] == expected["a"]
    json.dumps(payload)  # the whole result is JSON-serialisable (the CLI needs it)


def test_truncated_result_is_byte_identical_across_backends(
    files_backend, mongo_backend, neo4j_backend
) -> None:
    """Same dataset, same bound: identical node set, edge list AND truncated flag."""
    payloads = []
    for candidate in (files_backend, mongo_backend, neo4j_backend):
        _seed(candidate, _dataset())
        result = _bfs(candidate, ["a"], scope=_PUBLIC, depth=2, max_nodes=3)
        payloads.append(json.dumps(result.to_dict(), sort_keys=True))
    assert payloads[0] == payloads[1] == payloads[2]
    # non-vacuous: the bound really did cut 'e'
    assert '"truncated": true' in payloads[0]
    assert '"id": "e"' not in payloads[0]


# --- criterion 3: per-hop no-leak ---------------------------------------


def test_private_link_is_never_returned_nor_traversed_through(backend) -> None:
    backend.upsert(Envelope(id="pub", content="shared", metadata={"links": ["priv"]}))
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT, metadata={"links": ["far"]}))
    backend.upsert(Envelope(id="far", content="beyond"))

    public = _bfs(backend, ["pub"], scope=_PUBLIC, depth=3, max_nodes=20)
    assert _ids(public) == ["pub"]  # the private hop is not returned...
    assert _edges(public) == []  # ...leaves no edge...
    assert public.truncated is False  # ...and does not flip the flag
    # 'far' is only reachable *through* the private node: no transit means no 'far'
    assert "far" not in _ids(public)

    # non-vacuous: the same walk in the private scope reaches both hops
    vault = _bfs(backend, ["pub"], scope=_VAULT, depth=3, max_nodes=20)
    assert _ids(vault) == ["pub", "priv", "far"]
    assert _edges(vault) == [("pub", REL_LINKS_TO, "priv"), ("priv", REL_LINKS_TO, "far")]


def test_private_seed_is_byte_identical_to_a_nonexistent_seed(backend) -> None:
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT, metadata={"links": ["far"]}))
    backend.upsert(Envelope(id="far", content="beyond"))
    # non-vacuous: the seed is servable in its own scope
    assert _ids(_bfs(backend, ["priv"], scope=_VAULT, depth=1, max_nodes=20)) == ["priv", "far"]

    private_seed = _bfs(backend, ["priv"], scope=_PUBLIC, depth=2, max_nodes=20)
    missing_seed = _bfs(backend, ["no-such-id"], scope=_PUBLIC, depth=2, max_nodes=20)
    assert json.dumps(private_seed.to_dict()) == json.dumps(missing_seed.to_dict())
    assert json.dumps(private_seed.to_dict()) == _EMPTY_JSON


def test_neighbors_never_touches_the_unfiltered_all_path(backend) -> None:
    """``all()`` ignores scope — a traversal that used it would leak by construction."""

    class _NoAll:
        def __init__(self, inner) -> None:
            self._inner = inner

        def upsert(self, envelope):
            return self._inner.upsert(envelope)

        def get(self, id, scope):
            return self._inner.get(id, scope)

        def list(self, scope):
            return self._inner.list(scope)

        def delete(self, id):
            return self._inner.delete(id)

        def all(self):  # pragma: no cover - reaching this IS the failure
            raise AssertionError("neighbors must never call the unfiltered all() path")

    _seed(backend, _dataset())
    guarded = _NoAll(backend)
    assert _ids(_bfs(guarded, ["a"], scope=_PUBLIC, depth=2, max_nodes=20)) == [
        "a",
        "b",
        "c",
        "d",
        "e",
    ]


# --- criterion 4: the edge list is not a side channel -------------------


def test_private_target_and_dangling_target_are_byte_identical(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["t"]}))
    backend.upsert(Envelope(id="t", content="target", scope=_VAULT))
    # non-vacuous: 't' really is there, and reachable in its own scope
    assert _ids(_bfs(backend, ["a"], scope=_VAULT, depth=1, max_nodes=20)) == ["a", "t"]

    private_target = json.dumps(
        _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20).to_dict()
    )
    assert backend.delete("t") is True  # now the very same link id dangles
    dangling_target = json.dumps(
        _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20).to_dict()
    )
    # identical bytes: no edge, no marker, no count difference — nothing that
    # would confirm the private record exists
    assert private_target == dangling_target


# --- criterion 5: honest bounds -----------------------------------------


def test_depth_zero_returns_seeds_only_and_is_not_truncated(backend) -> None:
    """The one documented exception: 'a' HAS admissible links, and still no flag."""
    _seed(backend, _dataset())
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=0, max_nodes=20)
    assert _ids(result) == ["a"]
    assert _edges(result) == []
    # "you asked for no walk, so nothing was cut" — deliberate asymmetry with the
    # depth>=1 frontier rule below
    assert result.truncated is False


def test_depth_bound_reports_the_material_it_cut(backend) -> None:
    _seed(backend, _dataset())
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20)
    assert _ids(result) == ["a", "b", "c", "d"]  # 'e' is two hops out
    # 'e' is real and servable, so the horizon cut genuinely admissible material
    assert result.truncated is True


def test_depth_bound_with_nothing_beyond_the_frontier_is_not_truncated(backend) -> None:
    _seed(backend, _dataset())
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=2, max_nodes=20)
    assert _ids(result) == ["a", "b", "c", "d", "e"]  # the whole reachable set
    assert result.truncated is False  # the walk ran out before the bound did


def test_depth_frontier_dangling_target_never_flips_truncated(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["b"]}))
    backend.upsert(Envelope(id="b", content="bravo", metadata={"links": ["ghost"]}))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20)
    assert _ids(result) == ["a", "b"]
    # the only thing beyond the horizon does not exist — cutting before it cuts nothing
    assert result.truncated is False


def test_depth_frontier_private_target_never_flips_truncated(backend) -> None:
    """The no-side-channel property has to survive at the horizon too."""
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["b"]}))
    backend.upsert(Envelope(id="b", content="bravo", metadata={"links": ["priv"]}))
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20)
    assert _ids(result) == ["a", "b"]
    # a truncated=true here would announce that 'priv' exists
    assert result.truncated is False
    # non-vacuous: the very same walk in the vault scope DOES report the cut
    assert _bfs(backend, ["a"], scope=_VAULT, depth=1, max_nodes=20).truncated is True


def test_depth_frontier_edge_back_into_a_visited_node_is_not_a_cut(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["b"]}))
    backend.upsert(Envelope(id="b", content="bravo", metadata={"links": ["a"]}))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20)
    assert _ids(result) == ["a", "b"]
    # 'b' points only back at an already-returned node: nothing was withheld
    assert result.truncated is False


def test_truncated_fires_when_an_admissible_node_is_cut(backend) -> None:
    _seed(backend, _dataset())
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=2)
    assert _ids(result) == ["a", "b", "c"]  # 'd' cut by the budget
    assert _edges(result) == [("a", REL_LINKS_TO, "b"), ("a", REL_LINKS_TO, "c")]
    assert result.truncated is True


def test_max_nodes_zero_with_an_admissible_target_truncates(backend) -> None:
    _seed(backend, _dataset())
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=0)
    assert _ids(result) == ["a"]
    assert result.truncated is True


def test_seeds_never_count_against_max_nodes(backend) -> None:
    backend.upsert(Envelope(id="s1", content="one", metadata={"links": ["n"]}))
    backend.upsert(Envelope(id="s2", content="two"))
    backend.upsert(Envelope(id="s3", content="three"))
    backend.upsert(Envelope(id="n", content="found"))
    result = _bfs(backend, ["s1", "s2", "s3"], scope=_PUBLIC, depth=1, max_nodes=1)
    assert _ids(result) == ["s1", "s2", "s3", "n"]  # 3 seeds + 1 discovered
    assert result.truncated is False


def test_a_dangling_target_never_flips_truncated(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["ghost"]}))
    # even with a zero budget: nothing admissible was cut, so nothing is claimed
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=0)
    assert _ids(result) == ["a"]
    assert result.truncated is False


def test_a_private_target_never_flips_truncated(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["priv"]}))
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=0)
    assert _ids(result) == ["a"]
    # a truncated=true here would be a side channel confirming 'priv' exists
    assert result.truncated is False


# --- criterion 6: cycles, self-links, malformed metadata ----------------


def test_self_link_terminates_and_returns_the_node_once(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["a"]}))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=3, max_nodes=20)
    assert _ids(result) == ["a"]  # exactly once
    assert _edges(result) == [("a", REL_LINKS_TO, "a")]  # the self-edge is still reported
    assert result.truncated is False


def test_two_node_cycle_returns_each_node_exactly_once(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["b"]}))
    backend.upsert(Envelope(id="b", content="bravo", metadata={"links": ["a"]}))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=5, max_nodes=20)
    assert _ids(result) == ["a", "b"]
    assert _edges(result) == [("a", REL_LINKS_TO, "b"), ("b", REL_LINKS_TO, "a")]
    assert result.truncated is False


def test_diamond_returns_the_shared_target_once_with_both_edges(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["b", "c"]}))
    backend.upsert(Envelope(id="b", content="bravo", metadata={"links": ["d"]}))
    backend.upsert(Envelope(id="c", content="charlie", metadata={"links": ["d"]}))
    backend.upsert(Envelope(id="d", content="delta"))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=3, max_nodes=20)
    assert _ids(result) == ["a", "b", "c", "d"]
    assert [n.depth for n in result.nodes] == [0, 1, 1, 2]
    assert _edges(result) == [
        ("a", REL_LINKS_TO, "b"),
        ("a", REL_LINKS_TO, "c"),
        ("b", REL_LINKS_TO, "d"),
        ("c", REL_LINKS_TO, "d"),  # second edge into an already-visited node
    ]


def test_duplicate_link_ids_yield_one_edge(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["b", "b"]}))
    backend.upsert(Envelope(id="b", content="bravo"))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=2, max_nodes=20)
    assert _ids(result) == ["a", "b"]
    assert _edges(result) == [("a", REL_LINKS_TO, "b")]


_MALFORMED = {
    "m1": {"links": "b"},  # a bare string, not a list of ids
    "m2": {"links": [1, None, {}, []]},  # no string members
    "m3": {"links": None},
    "m4": {"links": {"b": 1}},  # a dict
    "m5": {"links": [""]},  # empty id
    "m6": {"supersedes": ["b"]},  # a list, not a single id
    "m7": {"supersedes": None},
    "m8": {"supersedes": 7},
    "m9": {},  # both keys absent
}


@pytest.mark.parametrize("case", sorted(_MALFORMED))
def test_malformed_link_shapes_mean_no_edges_never_a_crash(backend, case) -> None:
    backend.upsert(Envelope(id="b", content="a real target that a valid link would reach"))
    backend.upsert(Envelope(id=case, content=f"holder {case}", metadata=_MALFORMED[case]))
    result = _bfs(backend, [case], scope=_PUBLIC, depth=2, max_nodes=20)
    assert _ids(result) == [case]
    assert _edges(result) == []
    assert result.truncated is False


def test_malformed_members_are_skipped_not_fatal(backend) -> None:
    """A part-bad list still yields the edges of its good members."""
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": [1, "b", None]}))
    backend.upsert(Envelope(id="b", content="bravo"))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=2, max_nodes=20)
    assert _ids(result) == ["a", "b"]
    assert _edges(result) == [("a", REL_LINKS_TO, "b")]


def test_non_dict_metadata_is_tolerated(backend) -> None:
    bad: dict = "not-a-dict"  # type: ignore[assignment]
    backend.upsert(Envelope(id="a", content="alpha", metadata=bad))
    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=2, max_nodes=20)
    assert _ids(result) == ["a"]
    assert _edges(result) == []


def test_out_edges_tolerates_metadata_mutated_after_construction() -> None:
    """``Envelope`` coerces a non-dict at construction, but it stays mutable."""
    envelope = Envelope(id="a", content="alpha", metadata={"links": ["b"]})
    envelope.metadata = "clobbered"  # type: ignore[assignment]
    assert _out_edges(envelope) == []


def test_two_sources_sharing_an_unservable_target_stay_dead_ends(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["priv"]}))
    backend.upsert(Envelope(id="b", content="bravo", metadata={"links": ["priv", "ghost"]}))
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT))
    result = _bfs(backend, ["a", "b"], scope=_PUBLIC, depth=2, max_nodes=20)
    assert _ids(result) == ["a", "b"]
    assert _edges(result) == []
    assert result.truncated is False


# --- seeds: order, dedup, and overlap with discovered nodes -------------


def test_seed_order_is_preserved_and_duplicates_collapse(backend) -> None:
    _seed(backend, _dataset())
    result = _bfs(backend, ["c", "a", "c"], scope=_PUBLIC, depth=0, max_nodes=20)
    assert _ids(result) == ["c", "a"]
    assert [n.depth for n in result.nodes] == [0, 0]


def test_a_seed_that_is_also_a_link_target_stays_at_depth_zero(backend) -> None:
    _seed(backend, _dataset())
    result = _bfs(backend, ["a", "b"], scope=_PUBLIC, depth=1, max_nodes=20)
    # both seeds sit at hop zero and are both expanded, so 'e' (one hop from the
    # seed 'b') is in range even though it is two hops from 'a'
    assert _ids(result) == ["a", "b", "c", "d", "e"]
    assert [n.depth for n in result.nodes] == [0, 0, 1, 1, 1]
    assert result.nodes[1].via is None  # discovered as a seed, not via an edge
    assert ("a", REL_LINKS_TO, "b") in _edges(result)  # the edge is still reported


def test_non_string_and_empty_seeds_are_ignored(backend) -> None:
    _seed(backend, _dataset())
    result = _bfs(backend, [None, "", 7, "c"], scope=_PUBLIC, depth=0, max_nodes=20)
    assert _ids(result) == ["c"]


def test_no_seeds_yields_an_empty_result(backend) -> None:
    _seed(backend, _dataset())
    result = _bfs(backend, [], scope=_PUBLIC, depth=2, max_nodes=20)
    assert json.dumps(result.to_dict()) == _EMPTY_JSON


# --- the public wrapper (backend resolution) ----------------------------


def test_wrapper_resolves_the_default_files_backend(files_env: str) -> None:
    store.put(Envelope(id="a", content="alpha", metadata={"links": ["b"]}))
    store.put(Envelope(id="b", content="bravo", metadata={"links": ["c"]}))
    store.put(Envelope(id="c", content="charlie"))
    result = store.neighbors(["a"])
    assert [n.envelope.id for n in result.nodes] == ["a", "b"]  # default depth 1
    assert result.truncated is True  # 'c' sits one hop past the default horizon


def test_wrapper_default_bounds_are_one_hop_and_twenty_nodes() -> None:
    params = inspect.signature(store.neighbors).parameters
    assert params["depth"].default == DEFAULT_DEPTH == 1
    assert params["max_nodes"].default == DEFAULT_MAX_NODES == 20


def test_wrapper_accepts_a_bare_string_seed(files_env: str) -> None:
    store.put(Envelope(id="a", content="alpha", metadata={"links": ["b"]}))
    store.put(Envelope(id="b", content="bravo"))
    assert [n.envelope.id for n in store.neighbors("a").nodes] == ["a", "b"]


def test_wrapper_honours_scope(files_env: str) -> None:
    store.put(Envelope(id="p", content="secret", scope=_VAULT))
    assert json.dumps(store.neighbors(["p"]).to_dict()) == _EMPTY_JSON
    assert [n.envelope.id for n in store.neighbors(["p"], scope=_VAULT).nodes] == ["p"]


@pytest.mark.parametrize("name", ["mongo", "neo4j"])
def test_wrapper_missing_optional_driver_is_a_code_2_error(name: str) -> None:
    """The only error path: the optional driver is absent (never an exit-1 gate)."""
    with pytest.raises(CliError) as exc:
        store.neighbors(["a"], backend=name)
    assert exc.value.code == 2
    assert "[store]" in exc.value.remediation


def test_wrapper_unknown_backend_is_a_structured_error() -> None:
    with pytest.raises(CliError) as exc:
        store.neighbors(["a"], backend="bogus")
    assert exc.value.code == 2
    assert "unknown store backend" in exc.value.message
