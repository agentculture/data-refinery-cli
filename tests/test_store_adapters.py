"""Adapter-specific tests for the mongo / neo4j backends (offline).

CRUD + scope are covered generically in test_store_backends / test_scope_no_leak
via the parametrised ``backend`` fixture. Here we cover the bits unique to each
driver-backed adapter: the missing-driver error path, and the document/node
shape round-trip through the injected fakes.
"""

from __future__ import annotations

import copy

import pytest

from data_refinery.cli._errors import CliError
from data_refinery.store.backends.mongo import MongoBackend
from data_refinery.store.backends.neo4j import (
    _EDGE_SPECS,
    _MERGE_LINKS_TO,
    _MERGE_SUPERSEDES,
    _PRUNE_LINKS_TO,
    _PRUNE_SUPERSEDES,
    _REL_LINKS_TO,
    _REL_SUPERSEDES,
    Neo4jBackend,
    _edge_queries,
    _edge_targets,
    _type_label,
)
from data_refinery.store.envelope import Envelope, Scope, content_hash

_PUBLIC = Scope("default", "public")
_EDGE_QUERIES = {_PRUNE_LINKS_TO, _MERGE_LINKS_TO, _PRUNE_SUPERSEDES, _MERGE_SUPERSEDES}


def _linked(id_: str, *, links=None, supersedes=None, content: str | None = None, **kwargs):
    """An envelope whose metadata carries the graph-shaped keys (absent when None).

    Content defaults to something *unique per id*: identical content in one scope
    legitimately dedups, and these tests are about edges, not dedup — the one test
    that wants a hash collision states it explicitly.
    """
    content = f"content-{id_}" if content is None else content
    metadata: dict = {}
    if links is not None:
        metadata["links"] = links
    if supersedes is not None:
        metadata["supersedes"] = supersedes
    return Envelope(id=id_, content=content, metadata=metadata, **kwargs)


def _seed_targets(backend) -> None:
    """Three real, edge-less envelopes to point at."""
    for id_ in ("a", "b", "c"):
        backend.upsert(Envelope(id=id_, content=id_.upper()))


# --- missing optional driver → CliError code 2 (no traceback) -----------


def test_mongo_missing_driver_raises_cli_error() -> None:
    backend = MongoBackend()  # no injected client → real lazy import
    with pytest.raises(CliError) as exc:
        backend.list(Scope("default", "public"))
    assert exc.value.code == 2
    assert "pymongo" in exc.value.message
    assert "[store]" in exc.value.remediation


def test_neo4j_missing_driver_raises_cli_error() -> None:
    backend = Neo4jBackend()  # no injected driver → real lazy import
    with pytest.raises(CliError) as exc:
        backend.list(Scope("default", "public"))
    assert exc.value.code == 2
    assert "neo4j" in exc.value.message
    assert "[store]" in exc.value.remediation


# --- mongo doc shape ----------------------------------------------------


def test_mongo_stores_id_as_mongo_key(mongo_backend) -> None:
    mongo_backend.upsert(Envelope(id="a", content="hi"))
    collection = mongo_backend._collection
    assert "a" in collection.docs
    assert collection.docs["a"]["_id"] == "a"
    assert collection.docs["a"]["content"] == "hi"


def test_mongo_delete_missing_is_false(mongo_backend) -> None:
    assert mongo_backend.delete("ghost") is False


def test_mongo_upserted_doc_carries_type(mongo_backend) -> None:
    mongo_backend.upsert(Envelope(id="a", content="hi", type="memory"))
    assert mongo_backend._collection.docs["a"]["type"] == "memory"


def test_mongo_legacy_doc_without_type_reads_as_document(mongo_backend) -> None:
    # A pre-type document (no "type" key) reads back as the default type.
    mongo_backend._collection.docs["old"] = {
        "_id": "old",
        "id": "old",
        "content": "x",
        "hash": "h",
        "scope": {"name": "default", "visibility": "public"},
        "metadata": {},
    }
    got = mongo_backend.get("old", Scope("default", "public"))
    assert got is not None and got.type == "document"


# --- neo4j node shape ---------------------------------------------------


def test_neo4j_serialises_metadata_as_json(neo4j_backend) -> None:
    neo4j_backend.upsert(Envelope(id="a", content="hi", metadata={"k": "v"}))
    node = neo4j_backend._driver._store["a"]
    assert node["metadata"] == '{"k": "v"}'  # stored as a JSON string property
    got = neo4j_backend.get("a", Scope("default", "public"))
    assert got is not None and got.metadata == {"k": "v"}


def test_neo4j_delete_missing_is_false(neo4j_backend) -> None:
    assert neo4j_backend.delete("ghost") is False


def test_neo4j_default_type_projects_only_document_label(neo4j_backend) -> None:
    neo4j_backend.upsert(Envelope(id="a", content="x"))
    node = neo4j_backend._driver._store["a"]
    assert node["type"] == "document"
    assert node["_labels"] == ["Document"]  # no extra label for the default type


def test_neo4j_typed_upsert_projects_additive_label(neo4j_backend) -> None:
    neo4j_backend.upsert(Envelope(id="a", content="x", type="memory"))
    node = neo4j_backend._driver._store["a"]
    assert node["type"] == "memory"
    assert node["_labels"] == ["Document", "Memory"]  # additive, keeps :Document
    got = neo4j_backend.get("a", Scope("default", "public"))
    assert got is not None and got.type == "memory"  # type round-trips


def test_neo4j_retype_retires_old_label(neo4j_backend) -> None:
    # Retyping an existing id must not accumulate labels: memory -> note leaves
    # exactly [:Document, :Note], never a stale :Memory alongside.
    neo4j_backend.upsert(Envelope(id="a", content="x", type="memory"))
    assert neo4j_backend._driver._store["a"]["_labels"] == ["Document", "Memory"]
    neo4j_backend.upsert(Envelope(id="a", content="x2", type="note"))
    node = neo4j_backend._driver._store["a"]
    assert node["type"] == "note"
    assert node["_labels"] == ["Document", "Note"]  # :Memory retired, not kept


def test_neo4j_retype_to_default_removes_derived_label(neo4j_backend) -> None:
    # memory -> document drops the derived label back to just :Document.
    neo4j_backend.upsert(Envelope(id="a", content="x", type="memory"))
    neo4j_backend.upsert(Envelope(id="a", content="x2"))  # default type
    node = neo4j_backend._driver._store["a"]
    assert node["type"] == "document"
    assert node["_labels"] == ["Document"]


def test_neo4j_same_type_reupsert_keeps_single_label(neo4j_backend) -> None:
    # Re-putting the same id+type twice must not duplicate the derived label.
    neo4j_backend.upsert(Envelope(id="a", content="x", type="memory"))
    neo4j_backend.upsert(Envelope(id="a", content="x2", type="memory"))
    assert neo4j_backend._driver._store["a"]["_labels"] == ["Document", "Memory"]


def test_neo4j_upsert_rejects_corrupt_stored_type(neo4j_backend) -> None:
    # A tampered/corrupt `type` property on an existing node is stored-data
    # corruption (code 2), surfaced before any label is interpolated from it.
    neo4j_backend._driver._store["a"] = {
        "id": "a",
        "content": "x",
        "hash": "h",
        "type": "bad-dash",  # not whitelist-valid
        "metadata": "{}",
        "scope_name": "default",
        "scope_visibility": "public",
        "_labels": ["Document"],
    }
    env = Envelope(id="a", content="new", type="memory")  # built outside the raises block
    with pytest.raises(CliError) as exc:
        neo4j_backend.upsert(env)
    assert exc.value.code == 2
    assert neo4j_backend._driver._store["a"]["content"] == "x"  # not overwritten


def test_neo4j_legacy_node_without_type_reads_as_document(neo4j_backend) -> None:
    # A pre-type node (no "type" property) reads back as the default type.
    neo4j_backend._driver._store["old"] = {
        "id": "old",
        "content": "x",
        "hash": "h",
        "metadata": "{}",
        "scope_name": "default",
        "scope_visibility": "public",
    }
    got = neo4j_backend.get("old", Scope("default", "public"))
    assert got is not None and got.type == "document"


def test_neo4j_upsert_rejects_tampered_type_without_writing(neo4j_backend) -> None:
    # The Envelope dataclass is mutable, so a type can be tampered after
    # __post_init__ validated it. The backend re-validates before interpolating
    # the label into Cypher and refuses to write anything.
    env = Envelope(id="a", content="x")
    env.type = "Evil) DETACH DELETE (n"  # bypasses __post_init__
    with pytest.raises(CliError) as exc:
        neo4j_backend.upsert(env)
    assert exc.value.code == 1
    assert "a" not in neo4j_backend._driver._store  # nothing written


@pytest.mark.parametrize(
    "type_, label",
    [
        ("memory", "Memory"),
        ("document", "Document"),
        ("training_example", "Training_example"),
    ],
)
def test_type_label_derives_capitalised_label(type_: str, label: str) -> None:
    assert _type_label(type_) == label


@pytest.mark.parametrize(
    "bad",
    ["Document) DETACH DELETE (n", "lab`el", "1leading", "with-dash", "x" * 65],
)
def test_type_label_rejects_injection(bad: str) -> None:
    with pytest.raises(CliError) as exc:
        _type_label(bad)
    assert exc.value.code == 1


def test_neo4j_corrupt_metadata_raises_cli_error(neo4j_backend) -> None:
    # A node whose metadata property is not valid JSON must surface as a
    # structured code-2 error with a remediation, not a bare JSONDecodeError
    # that the CLI would wrap as a generic "unexpected".
    neo4j_backend._driver._store["bad"] = {
        "id": "bad",
        "content": "x",
        "hash": "h",
        "metadata": "{not valid json",
        "scope_name": "default",
        "scope_visibility": "public",
    }
    with pytest.raises(CliError) as exc:
        neo4j_backend.all()
    assert exc.value.code == 2
    assert "metadata" in exc.value.message
    assert exc.value.remediation


def test_neo4j_query_error_wrapped_as_cli_error() -> None:
    class _Boom:
        def session(self):  # noqa: ANN201
            raise RuntimeError("bolt down")

    backend = Neo4jBackend(driver=_Boom())
    with pytest.raises(CliError) as exc:
        backend.all()
    assert exc.value.code == 2
    assert "Neo4j query failed" in exc.value.message


# --- neo4j edge projection: links / supersedes (issue #20) --------------


def test_neo4j_upsert_projects_links_and_supersedes_edges(neo4j_backend) -> None:
    # metadata["links"] (a list) and metadata["supersedes"] (a single id) become
    # first-class relationships between :Document nodes — exactly those, nothing else.
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a", "b"], supersedes="c"))
    assert neo4j_backend._driver.edges() == {
        ("d", "LINKS_TO", "a"),
        ("d", "LINKS_TO", "b"),
        ("d", "SUPERSEDES", "c"),
    }


def test_neo4j_reupsert_prunes_the_stale_link_edge(neo4j_backend) -> None:
    # Re-upsert reconciles: an edge no longer named in metadata is removed.
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a", "b"], supersedes="c"))
    neo4j_backend.upsert(_linked("d", links=["a"], supersedes="c"))
    assert neo4j_backend._driver.edges() == {
        ("d", "LINKS_TO", "a"),
        ("d", "SUPERSEDES", "c"),
    }


def test_neo4j_reupsert_adds_a_new_link_edge(neo4j_backend) -> None:
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a"]))
    neo4j_backend.upsert(_linked("d", links=["a", "b"]))
    assert neo4j_backend._driver.edges() == {
        ("d", "LINKS_TO", "a"),
        ("d", "LINKS_TO", "b"),
    }


def test_neo4j_identical_reupsert_changes_nothing(neo4j_backend) -> None:
    # Reconciliation is idempotent: a second identical upsert leaves the whole
    # graph — nodes and relationships — byte-identical.
    _seed_targets(neo4j_backend)
    env = _linked("d", links=["a", "b"], supersedes="c")
    neo4j_backend.upsert(env)
    nodes_before = copy.deepcopy(neo4j_backend._driver._store)
    edges_before = neo4j_backend._driver.edges()
    neo4j_backend.upsert(_linked("d", links=["a", "b"], supersedes="c"))
    assert neo4j_backend._driver._store == nodes_before
    assert neo4j_backend._driver.edges() == edges_before


def test_neo4j_reupsert_without_links_removes_every_edge(neo4j_backend) -> None:
    # Dropping the metadata keys entirely prunes the whole projected edge set.
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a", "b"], supersedes="c"))
    neo4j_backend.upsert(Envelope(id="d", content="x"))
    assert neo4j_backend._driver.edges() == set()


def test_neo4j_delete_drops_incident_edges(neo4j_backend) -> None:
    # delete is DETACH DELETE, so a node's relationships go with it.
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a"]))
    assert neo4j_backend.delete("a") is True
    assert neo4j_backend._driver.edges() == set()


def test_neo4j_self_link_projects_a_loop_without_a_placeholder(neo4j_backend) -> None:
    # A self-link is ordinary caller data: it MERGEs onto the node itself, so no
    # placeholder is created and nothing recurses.
    neo4j_backend.upsert(_linked("d", links=["d"]))
    assert neo4j_backend._driver.edges() == {("d", "LINKS_TO", "d")}
    assert set(neo4j_backend._driver._store) == {"d"}


def test_neo4j_two_node_cycle_projects_both_edges(neo4j_backend) -> None:
    neo4j_backend.upsert(_linked("d", links=["e"]))
    neo4j_backend.upsert(_linked("e", links=["d"]))
    assert neo4j_backend._driver.edges() == {("d", "LINKS_TO", "e"), ("e", "LINKS_TO", "d")}


def test_neo4j_edgeless_insert_issues_no_edge_cypher(neo4j_backend) -> None:
    # The overwhelmingly common case (no links, brand-new id) must not pay for
    # four extra round trips: a new node can have no outgoing edges to prune.
    neo4j_backend.upsert(Envelope(id="a", content="A"))
    assert [q for q, _ in neo4j_backend._driver.queries if q in _EDGE_QUERIES] == []


# --- malformed metadata degrades to "no edges", never raises ------------


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"links": None, "supersedes": None},
        {"links": "not-a-list"},
        {"links": {"a": 1}},
        {"links": 7},
        {"links": [1, None, "", {}]},
        {"supersedes": ["c"]},
        {"supersedes": 7},
        {"supersedes": ""},
    ],
)
def test_neo4j_malformed_edge_metadata_projects_no_edges(neo4j_backend, metadata: dict) -> None:
    # metadata is an opaque bag by construction, so every wrong shape is tolerated
    # as "no edges" — no CliError, and no placeholder nodes conjured either.
    neo4j_backend.upsert(Envelope(id="d", content="D", metadata=metadata))
    assert neo4j_backend._driver.edges() == set()
    assert set(neo4j_backend._driver._store) == {"d"}


def test_edge_targets_collapses_duplicates_and_preserves_order() -> None:
    targets = _edge_targets({"links": ["b", "a", "b"], "supersedes": "c"})
    assert targets == {_REL_LINKS_TO: ["b", "a"], _REL_SUPERSEDES: ["c"]}


@pytest.mark.parametrize("metadata", [None, "not-a-dict", 7, []])
def test_edge_targets_tolerates_non_dict_metadata(metadata) -> None:
    assert _edge_targets(metadata) == {_REL_LINKS_TO: [], _REL_SUPERSEDES: []}


# --- relationship types are fixed literals; caller data stays parameters -


def test_relationship_types_are_fixed_literal_constants() -> None:
    # The whole edge vocabulary is two module-level literals resolved at import.
    assert (_REL_LINKS_TO, _REL_SUPERSEDES) == ("LINKS_TO", "SUPERSEDES")
    assert [rel for rel, _, _ in _EDGE_SPECS] == ["LINKS_TO", "SUPERSEDES"]
    for rel, prune, merge in _EDGE_SPECS:
        assert f"[r:{rel}]" in prune  # relationship type position: the literal only
        assert f"[:{rel}]" in merge
        # every id travels as a bound parameter, never as query text
        assert "$id" in prune and "$targets" in prune
        assert "$id" in merge and "$targets" in merge


@pytest.mark.parametrize(
    "bad",
    ["EVIL]->(x) DETACH DELETE (n", "links_to", "1LEADING", "WITH-DASH", "X" * 33, ""],
)
def test_edge_queries_rejects_a_non_literal_relationship_type(bad: str) -> None:
    # The issue-18 double gate: the whitelist stands in front of the interpolation
    # sink, so even an internal misuse cannot render caller data as a rel type.
    with pytest.raises(CliError) as exc:
        _edge_queries(bad)
    assert exc.value.code == 1


def test_neo4j_malicious_link_id_travels_as_a_parameter(neo4j_backend) -> None:
    # A hostile *target id* is data: it becomes a placeholder node + an edge, and
    # never appears in any Cypher text the adapter issues.
    evil = 'x"}) DETACH DELETE (n) //'
    neo4j_backend.upsert(_linked("d", links=[evil]))
    assert ("d", "LINKS_TO", evil) in neo4j_backend._driver.edges()
    assert all(evil not in query for query, _ in neo4j_backend._driver.queries)
    assert neo4j_backend.get("d", _PUBLIC) is not None  # nothing was deleted


# --- placeholder nodes for dangling targets -----------------------------


def test_neo4j_dangling_target_becomes_a_placeholder_node(neo4j_backend) -> None:
    # The edge must exist before its target arrives, so the target is MERGEd as a
    # bare stub: id + the marker, and nothing else.
    neo4j_backend.upsert(_linked("b", links=["x"], supersedes="y"))
    assert neo4j_backend._driver._store["x"] == {
        "id": "x",
        "placeholder": True,
        "_labels": ["Document"],
    }
    assert neo4j_backend._driver._store["y"]["placeholder"] is True
    assert neo4j_backend._driver.edges() == {("b", "LINKS_TO", "x"), ("b", "SUPERSEDES", "y")}


def test_neo4j_placeholder_never_surfaces_as_an_envelope(neo4j_backend) -> None:
    # Invisible as an envelope on every read path — get, list, all, and the
    # node-to-envelope reader itself.
    neo4j_backend.upsert(_linked("b", links=["x"]))
    assert neo4j_backend.get("x", _PUBLIC) is None
    assert {e.id for e in neo4j_backend.list(_PUBLIC)} == {"b"}
    assert {e.id for e in neo4j_backend.all()} == {"b"}
    assert Neo4jBackend._node_to_envelope(neo4j_backend._driver._store["x"]) is None


def test_neo4j_real_upsert_converts_a_placeholder_in_place(neo4j_backend) -> None:
    # The real envelope's arrival fills the stub in and clears the marker in the
    # same write: one node, edges intact, now visible.
    neo4j_backend.upsert(_linked("b", links=["x"]))
    neo4j_backend.upsert(Envelope(id="x", content="X", type="memory"))
    node = neo4j_backend._driver._store["x"]
    assert "placeholder" not in node  # cleared by the upsert tail
    assert node["_labels"] == ["Document", "Memory"]
    got = neo4j_backend.get("x", _PUBLIC)
    assert got is not None and got.content == "X"
    assert {e.id for e in neo4j_backend.all()} == {"b", "x"}  # no duplicate node
    assert ("b", "LINKS_TO", "x") in neo4j_backend._driver.edges()


def test_neo4j_typeless_placeholder_does_not_trip_the_corrupt_type_guard(neo4j_backend) -> None:
    # A placeholder carries no `type` property at all. Because it is not an
    # existing *envelope*, the corrupt-stored-type code-2 branch must not fire on
    # it and no derived label is retired for it.
    neo4j_backend.upsert(_linked("b", links=["x"]))
    neo4j_backend.upsert(Envelope(id="x", content="X", type="memory"))  # must not raise
    assert not any("REMOVE" in query for query, _ in neo4j_backend._driver.queries)


def test_neo4j_placeholder_conversion_dedups_as_an_insert(neo4j_backend) -> None:
    # THE subtle one. The replace path deliberately skips _DEDUP_BY_HASH, so a
    # placeholder must not make the real envelope's arrival look like a replace:
    # put A(hash H); put B(links=["X"]); put X(hash H) must leave ONE node with H.
    neo4j_backend.upsert(Envelope(id="A", content="same", scope=_PUBLIC))
    neo4j_backend.upsert(_linked("B", links=["X"]))
    neo4j_backend.upsert(Envelope(id="X", content="same", scope=_PUBLIC))
    digest = content_hash("same")
    carriers = [
        node["id"]
        for node in neo4j_backend._driver._store.values()
        if node.get("hash") == digest and node.get("scope_name") == "default"
    ]
    assert carriers == ["X"]  # A was deduped away by the insert path
    assert ("B", "LINKS_TO", "X") in neo4j_backend._driver.edges()


def test_neo4j_placeholder_is_not_deduped_away_by_a_real_insert(neo4j_backend) -> None:
    # The mirror image: a placeholder has no hash/scope properties, so an
    # unrelated insert's dedup must never match (and orphan) it.
    neo4j_backend.upsert(_linked("B", links=["X"]))
    neo4j_backend.upsert(Envelope(id="C", content="fresh"))
    assert "X" in neo4j_backend._driver._store
    assert ("B", "LINKS_TO", "X") in neo4j_backend._driver.edges()


# --- atomicity: the reconcile commits with the node write, or not at all -


def test_neo4j_upsert_is_one_committed_transaction(neo4j_backend) -> None:
    neo4j_backend.upsert(_linked("d", links=["a"]))
    transactions = neo4j_backend._driver.transactions
    assert len(transactions) == 1
    assert transactions[0].committed is True


@pytest.mark.parametrize(
    "fault_query",
    [_PRUNE_LINKS_TO, _MERGE_LINKS_TO, _PRUNE_SUPERSEDES, _MERGE_SUPERSEDES],
    ids=["prune-links", "merge-links", "prune-supersedes", "merge-supersedes"],
)
def test_neo4j_edge_reconcile_is_atomic_with_the_node_write(neo4j_backend, fault_query) -> None:
    # A fault at any seam between the node write and the finished reconcile leaves
    # the graph as it was — the OLD edge set, never a half-reconciled mix (e.g. the
    # stale edge pruned but its replacement not yet merged).
    driver = neo4j_backend._driver
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a", "b"], supersedes="c"))
    nodes_before = copy.deepcopy(driver._store)
    edges_before = driver.edges()
    driver.transactions.clear()
    driver.fail_on = lambda query: query == fault_query
    env = _linked("d", links=["a"], supersedes="a", content="rewritten")
    with pytest.raises(CliError) as exc:
        neo4j_backend.upsert(env)
    assert exc.value.code == 2  # a driver failure is an environment error
    driver.fail_on = None
    assert driver._store == nodes_before  # the node write rolled back with it
    assert driver.edges() == edges_before  # old edge set, intact and complete
    assert driver.transactions[0].committed is False


def test_neo4j_retry_after_a_fault_lands_the_new_edge_set(neo4j_backend) -> None:
    # The other admissible outcome: once the fault clears, the retry commits the
    # complete NEW edge set.
    driver = neo4j_backend._driver
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a", "b"]))
    driver.fail_on = lambda query: query == _MERGE_LINKS_TO
    env = _linked("d", links=["c"])
    with pytest.raises(CliError):
        neo4j_backend.upsert(env)
    driver.fail_on = None
    neo4j_backend.upsert(_linked("d", links=["c"]))
    assert driver.edges() == {("d", "LINKS_TO", "c")}


def test_neo4j_corrupt_stored_type_rolls_back_the_whole_upsert(neo4j_backend) -> None:
    # The structured code-2 guard also aborts the transaction: a rejected upsert
    # writes neither the node nor any edge.
    neo4j_backend._driver._store["a"] = {
        "id": "a",
        "content": "x",
        "hash": "h",
        "type": "bad-dash",
        "metadata": "{}",
        "scope_name": "default",
        "scope_visibility": "public",
        "_labels": ["Document"],
    }
    env = _linked("a", links=["z"], content="new")
    with pytest.raises(CliError) as exc:
        neo4j_backend.upsert(env)
    assert exc.value.code == 2
    assert neo4j_backend._driver.edges() == set()
    assert "z" not in neo4j_backend._driver._store  # no placeholder either


# --- edges are a derived, rebuildable projection of metadata ------------


def test_neo4j_edges_are_rebuildable_from_metadata(neo4j_backend) -> None:
    # The documented recovery path from any projection bug: drop every
    # LINKS_TO/SUPERSEDES relationship and re-upsert. metadata is the single source
    # of truth, so the edge set must come back identical.
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a", "b"], supersedes="c"))
    neo4j_backend.upsert(_linked("e", links=["d", "ghost"]))
    before = neo4j_backend._driver.edges()
    # Pinned explicitly: an accidentally-empty (or shrunken) graph would make the
    # round trip below pass vacuously.
    assert before == {
        ("d", "LINKS_TO", "a"),
        ("d", "LINKS_TO", "b"),
        ("d", "SUPERSEDES", "c"),
        ("e", "LINKS_TO", "d"),
        ("e", "LINKS_TO", "ghost"),
    }

    neo4j_backend._driver._edges.clear()  # drop every projected relationship
    for envelope in neo4j_backend.all():
        neo4j_backend.upsert(envelope)

    assert neo4j_backend._driver.edges() == before


# --- the fake stays a guard: unrecognised Cypher fails loudly -----------


def test_fake_neo4j_rejects_unrecognised_cypher(neo4j_backend) -> None:
    session = neo4j_backend._driver.session()
    with pytest.raises(AssertionError, match="unrecognised Cypher"):
        session.run("MATCH (n) DETACH DELETE n", {})


def test_fake_neo4j_recognises_every_adapter_query(neo4j_backend) -> None:
    # Every statement the adapter issues across a full lifecycle is modelled — the
    # fake raising above is what makes that assertion meaningful.
    _seed_targets(neo4j_backend)
    neo4j_backend.upsert(_linked("d", links=["a"], supersedes="c", type="memory"))
    neo4j_backend.upsert(_linked("d", links=["b"], type="note"))
    neo4j_backend.get("d", _PUBLIC)
    neo4j_backend.list(_PUBLIC)
    neo4j_backend.all()
    neo4j_backend.delete("d")
    issued = {query for query, _ in neo4j_backend._driver.queries}
    assert _EDGE_QUERIES <= issued  # all four prune/merge statements exercised


def test_adapters_close_is_safe(mongo_backend, neo4j_backend) -> None:
    # close() is a no-op pass-through to the injected client/driver
    mongo_backend.close()
    neo4j_backend.close()
    MongoBackend().close()  # never connected → no-op
    Neo4jBackend().close()
