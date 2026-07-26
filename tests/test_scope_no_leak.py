"""t12 — public/private scope no-leak, enforced across every backend.

The load-bearing privacy invariant: a private-scope document is never returned
by a public-scope fetch. ``can_serve`` is the single chokepoint and every
backend's ``get``/``list`` routes through it; this proves it holds identically on
files / mongo / neo4j (mongo/neo4j via offline fakes).
"""

from __future__ import annotations

import json

from data_refinery.store.envelope import Envelope, Scope
from data_refinery.store.neighbors import _bfs

_PUBLIC = Scope("default", "public")
_VAULT = Scope("vault", "private")


def _seed(backend) -> None:
    backend.upsert(Envelope(id="pub", content="shared", scope=_PUBLIC))
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT))


def test_public_list_excludes_private(backend) -> None:
    _seed(backend)
    ids = {e.id for e in backend.list(_PUBLIC)}
    assert "pub" in ids
    assert "priv" not in ids  # the private doc must NOT leak to a public list


def test_public_get_cannot_fetch_private(backend) -> None:
    _seed(backend)
    assert backend.get("priv", _PUBLIC) is None  # even a direct id fetch is blocked


def test_matching_private_scope_sees_its_own_and_public(backend) -> None:
    _seed(backend)
    ids = {e.id for e in backend.list(_VAULT)}
    assert ids == {"pub", "priv"}  # private scope sees its own + public docs
    assert backend.get("priv", _VAULT) is not None


def test_different_private_scope_does_not_leak(backend) -> None:
    _seed(backend)
    other = Scope("other", "private")
    assert backend.get("priv", other) is None
    assert "priv" not in {e.id for e in backend.list(other)}


def test_all_is_unfiltered_maintenance_path(backend) -> None:
    _seed(backend)
    # all() deliberately ignores scope so dedup/integrity/freshness see everything
    assert {e.id for e in backend.all()} == {"pub", "priv"}


# --- the invariant survives a walk, not just a single get/list ---------


def test_traversal_private_link_is_never_returned_nor_traversed_through(backend) -> None:
    backend.upsert(Envelope(id="pub", content="shared", metadata={"links": ["priv"]}))
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT, metadata={"links": ["far"]}))
    backend.upsert(Envelope(id="far", content="beyond"))

    public_ids = [
        n.envelope.id for n in _bfs(backend, ["pub"], scope=_PUBLIC, depth=3, max_nodes=20).nodes
    ]
    assert "priv" not in public_ids  # the private hop is never returned...
    assert "far" not in public_ids  # ...so nothing reachable only through it is either

    # non-vacuous: the same walk in the private scope reaches both hops
    vault_ids = [
        n.envelope.id for n in _bfs(backend, ["pub"], scope=_VAULT, depth=3, max_nodes=20).nodes
    ]
    assert vault_ids == ["pub", "priv", "far"]


def test_traversal_private_seed_is_byte_identical_to_a_nonexistent_seed(backend) -> None:
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT))
    private_seed = _bfs(backend, ["priv"], scope=_PUBLIC, depth=1, max_nodes=20).to_dict()
    missing_seed = _bfs(backend, ["no-such-id"], scope=_PUBLIC, depth=1, max_nodes=20).to_dict()
    assert json.dumps(private_seed) == json.dumps(missing_seed)


def test_traversal_edge_list_is_not_an_existence_side_channel(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["t"]}))
    backend.upsert(Envelope(id="t", content="target", scope=_VAULT))

    private_target = json.dumps(
        _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20).to_dict()
    )
    assert backend.delete("t") is True  # the very same link id now dangles
    dangling_target = json.dumps(
        _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20).to_dict()
    )
    # identical bytes: no edge, no marker, no count difference — nothing that
    # would confirm the private record ever existed
    assert private_target == dangling_target


def test_traversal_private_target_beyond_frontier_does_not_flip_truncated(backend) -> None:
    backend.upsert(Envelope(id="a", content="alpha", metadata={"links": ["b"]}))
    backend.upsert(Envelope(id="b", content="bravo", metadata={"links": ["priv"]}))
    backend.upsert(Envelope(id="priv", content="secret", scope=_VAULT))

    result = _bfs(backend, ["a"], scope=_PUBLIC, depth=1, max_nodes=20)
    # a truncated=true here would announce that 'priv' exists
    assert result.truncated is False
    # non-vacuous: the same walk in the vault scope DOES report the cut
    assert _bfs(backend, ["a"], scope=_VAULT, depth=1, max_nodes=20).truncated is True
