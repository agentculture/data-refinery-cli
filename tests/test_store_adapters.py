"""Adapter-specific tests for the mongo / neo4j backends (offline).

CRUD + scope are covered generically in test_store_backends / test_scope_no_leak
via the parametrised ``backend`` fixture. Here we cover the bits unique to each
driver-backed adapter: the missing-driver error path, and the document/node
shape round-trip through the injected fakes.
"""

from __future__ import annotations

import pytest

from data_refinery.cli._errors import CliError
from data_refinery.store.backends.mongo import MongoBackend
from data_refinery.store.backends.neo4j import Neo4jBackend, _type_label
from data_refinery.store.envelope import Envelope, Scope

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


def test_adapters_close_is_safe(mongo_backend, neo4j_backend) -> None:
    # close() is a no-op pass-through to the injected client/driver
    mongo_backend.close()
    neo4j_backend.close()
    MongoBackend().close()  # never connected → no-op
    Neo4jBackend().close()
