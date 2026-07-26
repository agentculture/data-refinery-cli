"""Shared fixtures + offline fakes for the store/quality tests.

The mongo/neo4j adapters take an injected ``client``/``driver`` so their
Python-side logic (envelope round-trip, ``can_serve`` filtering, delete) is fully
covered **without** ``pymongo``/``neo4j`` installed and without a live database —
the lazy driver import is never reached when a client/driver is injected.

The neo4j fake classifies queries against the adapter's own query *constants*
(imported here), so it stays in lock-step with the production Cypher. The dynamic
labeled upsert (``SET d:<Label>``) has no constant to match on, so it is
recognised by pattern and its remainder is asserted **equal** to
``_neo4j_mod._UPSERT_TAIL`` — the fake breaks loudly if the production Cypher tail
ever drifts. Cypher it does *not* recognise raises: an adapter that starts issuing
an unmodelled query fails here rather than silently reading an empty result.

The neo4j fake is a small **graph**, not a key-value store: ``_store`` holds nodes
by id and ``_edges`` holds ``(src, rel, dst)`` relationship triples, so the edge
projection (issue #20) is observable. It also models an explicit **write
transaction**: ``session.begin_transaction()`` returns a snapshot-isolated
transaction whose mutations land on a private copy and become visible only on
``commit()``. That is what makes the adapter's atomicity claim provable offline —
a fault injected mid-upsert (via the ``fail_on`` hook) must leave the committed
graph untouched.
"""

from __future__ import annotations

import copy
import re
from types import SimpleNamespace

import pytest

from data_refinery.store.backends import neo4j as _neo4j_mod
from data_refinery.store.backends.files import FilesBackend
from data_refinery.store.backends.mongo import MongoBackend
from data_refinery.store.backends.neo4j import Neo4jBackend

# --- fake mongo (dict-backed) -----------------------------------------


def _doc_matches(doc: dict, filt: dict) -> bool:
    """Match *doc* against a mongo-style filter, honouring dotted paths.

    Supports the filters the adapter actually issues — flat keys (``hash``) and
    dotted keys into the embedded scope (``scope.name``/``scope.visibility``).
    """
    for key, want in filt.items():
        cur: object = doc
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                cur = None
                break
            cur = cur[part]
        if cur != want:
            return False
    return True


class FakeMongoCollection:
    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}

    def replace_one(self, filt, doc, upsert=False):  # noqa: ANN001
        self.docs[filt["_id"]] = dict(doc)
        return SimpleNamespace(matched_count=1, upserted_id=filt["_id"])

    def find_one(self, filt):  # noqa: ANN001
        return self.docs.get(filt["_id"])

    def find(self, _filt):  # noqa: ANN001
        return list(self.docs.values())

    def delete_one(self, filt):  # noqa: ANN001
        existed = filt["_id"] in self.docs
        self.docs.pop(filt["_id"], None)
        return SimpleNamespace(deleted_count=1 if existed else 0)

    def delete_many(self, filt):  # noqa: ANN001
        to_del = [k for k, d in self.docs.items() if _doc_matches(d, filt)]
        for k in to_del:
            del self.docs[k]
        return SimpleNamespace(deleted_count=len(to_del))


class _FakeMongoDB:
    def __init__(self) -> None:
        self._cols: dict[str, FakeMongoCollection] = {}

    def __getitem__(self, name: str) -> FakeMongoCollection:
        return self._cols.setdefault(name, FakeMongoCollection())


class FakeMongoClient:
    def __init__(self) -> None:
        self._dbs: dict[str, _FakeMongoDB] = {}

    def __getitem__(self, name: str) -> _FakeMongoDB:
        return self._dbs.setdefault(name, _FakeMongoDB())

    def close(self) -> None:  # pragma: no cover - parity with the real client
        pass


# --- fake neo4j (query-constant aware) --------------------------------

# Every upsert is `MERGE (d:Document {id: $id}) [REMOVE d:<Old> ][SET d:<New> ]<tail>`
# (both label clauses optional). We capture the retired/added labels and (below)
# assert the remainder equals the production tail, so any Cypher drift breaks here.
_UPSERT_RE = re.compile(
    r"^MERGE \(d:Document \{id: \$id\}\) "
    r"(?:REMOVE d:([A-Za-z][A-Za-z0-9_]{0,63}) )?"
    r"(?:SET d:([A-Za-z][A-Za-z0-9_]{0,63}) )?"
)

# The edge-projection Cypher, keyed by the adapter's own constants: every prune /
# merge query maps to (relationship type, operation). Built from `_EDGE_SPECS`, so
# adding a relationship type to the adapter extends the fake automatically — and
# rewording an existing query makes it unrecognised, which now raises.
_EDGE_OPS: dict[str, tuple[str, str]] = {
    query: (rel, op)
    for rel, prune, merge in _neo4j_mod._EDGE_SPECS
    for query, op in ((prune, "prune"), (merge, "merge"))
}


class _FakeCypher:
    """Runs the adapter's recognised Cypher against a (nodes, edges) graph pair.

    Shared by the autocommit session and the write transaction so both classify
    queries identically — and both mutate whichever graph copy they were handed.
    """

    def __init__(self, driver, nodes: dict[str, dict], edges: set) -> None:  # noqa: ANN001
        self._driver = driver
        self._store = nodes
        self._edges = edges

    # -- graph mutations -------------------------------------------------

    def _store_node(self, params: dict, labels: list[str]) -> None:
        # `_labels` is underscore-prefixed bookkeeping: `_node_to_envelope` reads
        # only its explicit node keys (id/content/hash/type/metadata/scope_*), so
        # this extra key never perturbs readback. Rebuilding the dict from params
        # also drops any `placeholder` marker — the production tail's
        # `SET d.placeholder = null`.
        self._store[params["id"]] = {
            "id": params["id"],
            "content": params["content"],
            "hash": params["hash"],
            "type": params["type"],
            "metadata": params["metadata"],
            "scope_name": params["scope_name"],
            "scope_visibility": params["scope_visibility"],
            "_labels": labels,
        }

    def _apply_upsert(self, params: dict, remove_label, set_label) -> None:  # noqa: ANN001
        # Mutate the label set from the node's *current* labels (MERGE semantics),
        # so a stale-accumulating query (SET without the matching REMOVE) would
        # visibly leave the old kind on the node — the regression this models.
        existing = self._store.get(params["id"])
        labels = list(existing["_labels"]) if existing else ["Document"]
        if remove_label and remove_label in labels:
            labels.remove(remove_label)
        if set_label and set_label not in labels:
            labels.append(set_label)
        self._store_node(params, labels)

    def _detach_delete(self, node_id: str) -> bool:
        """DETACH DELETE: drop the node *and* every relationship incident to it."""
        existed = self._store.pop(node_id, None) is not None
        for edge in [e for e in self._edges if node_id in (e[0], e[2])]:
            self._edges.discard(edge)
        return existed

    def _apply_edge_op(self, rel: str, op: str, params: dict) -> None:
        src, targets = params["id"], params["targets"]
        if src not in self._store:
            # Both queries open with `MATCH (d:Document {id: $id})`: no node, no
            # rows, nothing happens (and a nonexistent node has no edges anyway).
            return
        if op == "prune":
            stale = [e for e in self._edges if e[0] == src and e[1] == rel and e[2] not in targets]
            for edge in stale:
                self._edges.discard(edge)
            return
        for tid in targets:
            if tid not in self._store:
                # MERGE (t:Document {id: tid}) ON CREATE SET t.placeholder = true
                self._store[tid] = {"id": tid, "placeholder": True, "_labels": ["Document"]}
            self._edges.add((src, rel, tid))

    # -- query classification --------------------------------------------

    def run(self, query: str, params: dict | None = None):  # noqa: ANN201
        params = params or {}
        self._driver.queries.append((query, params))
        if self._driver.fail_on is not None and self._driver.fail_on(query):
            raise RuntimeError("injected fault")
        upsert = _UPSERT_RE.match(query)
        if upsert is not None:
            # Lock-step: the tail after the (optional) label clauses must be exactly
            # the production tail — assert so any Cypher drift breaks the fake here.
            assert query[upsert.end() :] == _neo4j_mod._UPSERT_TAIL
            self._apply_upsert(params, upsert.group(1), upsert.group(2))
            return [{"d.id": params["id"]}]
        edge_op = _EDGE_OPS.get(query)
        if edge_op is not None:
            self._apply_edge_op(edge_op[0], edge_op[1], params)
            return []
        if query == _neo4j_mod._MATCH_ONE:
            node = self._store.get(params["id"])
            return [{"d": node}] if node is not None else []
        if query == _neo4j_mod._MATCH_ALL:
            return [{"d": node} for node in self._store.values()]
        if query == _neo4j_mod._DELETE:
            return [{"deleted": 1 if self._detach_delete(params["id"]) else 0}]
        if query == _neo4j_mod._DEDUP_BY_HASH:
            # `.get` not `[]`: a placeholder node has no hash/scope properties at
            # all, and must never match the dedup pattern.
            to_del = [
                k
                for k, n in self._store.items()
                if n.get("hash") == params["hash"]
                and n.get("scope_name") == params["scope_name"]
                and n.get("scope_visibility") == params["scope_visibility"]
            ]
            for k in to_del:
                self._detach_delete(k)
            return []
        raise AssertionError(f"fake neo4j got unrecognised Cypher: {query!r}")


class _FakeNeo4jTx(_FakeCypher):
    """A snapshot-isolated explicit write transaction.

    Mutations land on a private copy of the graph and become visible only on
    ``commit()``; ``close()`` on an uncommitted transaction discards them, and (as
    in the real driver) is a no-op once committed. That is enough to *prove* the
    adapter's atomicity claim rather than assert it: a fault part-way through the
    upsert leaves the committed graph exactly as it was.
    """

    def __init__(self, driver) -> None:  # noqa: ANN001
        super().__init__(driver, copy.deepcopy(driver._store), set(driver._edges))
        self.committed = False
        self.closed = False

    def commit(self) -> None:
        assert not self.closed, "commit() on a closed transaction"
        # Mutate the driver's dict/set in place so tests holding a reference to
        # `driver._store` keep seeing the live committed graph.
        self._driver._store.clear()
        self._driver._store.update(self._store)
        self._driver._edges.clear()
        self._driver._edges.update(self._edges)
        self.committed = True
        self.closed = True

    def rollback(self) -> None:
        self.closed = True

    def close(self) -> None:
        # Discards the buffered mutations unless commit() already applied them.
        self.closed = True


class _FakeNeo4jSession(_FakeCypher):
    """Autocommit session: reads and single-statement writes hit the live graph."""

    def __init__(self, driver) -> None:  # noqa: ANN001
        super().__init__(driver, driver._store, driver._edges)

    def __enter__(self) -> "_FakeNeo4jSession":
        return self

    def __exit__(self, *_exc) -> bool:  # noqa: ANN002
        return False

    def begin_transaction(self) -> _FakeNeo4jTx:
        tx = _FakeNeo4jTx(self._driver)
        self._driver.transactions.append(tx)
        return tx


class FakeNeo4jDriver:
    """An in-memory graph: nodes by id plus (src, rel, dst) relationship triples."""

    def __init__(self) -> None:
        self._store: dict[str, dict] = {}
        self._edges: set[tuple[str, str, str]] = set()
        # Recorded Cypher, in order — lets a test assert *which* statements ran
        # (and that no caller data ever reached the query text).
        self.queries: list[tuple[str, dict]] = []
        self.transactions: list[_FakeNeo4jTx] = []
        # Test hook: a predicate over the Cypher text. The first query it matches
        # raises, injecting a fault at a chosen point in a write.
        self.fail_on = None

    def session(self) -> _FakeNeo4jSession:
        return _FakeNeo4jSession(self)

    def edges(self) -> set[tuple[str, str, str]]:
        """The committed relationship triples — the fake's graph state."""
        return set(self._edges)

    def close(self) -> None:  # pragma: no cover - parity with the real driver
        pass


# --- fixtures ----------------------------------------------------------


@pytest.fixture
def files_backend(tmp_path) -> FilesBackend:
    return FilesBackend(base_dir=str(tmp_path / "store"))


@pytest.fixture
def mongo_backend() -> MongoBackend:
    return MongoBackend(client=FakeMongoClient())


@pytest.fixture
def neo4j_backend() -> Neo4jBackend:
    return Neo4jBackend(driver=FakeNeo4jDriver())


@pytest.fixture(params=["files", "mongo", "neo4j"])
def backend(request, tmp_path):
    """Every backend, exercised through the same offline path."""
    if request.param == "files":
        return FilesBackend(base_dir=str(tmp_path / "store"))
    if request.param == "mongo":
        return MongoBackend(client=FakeMongoClient())
    return Neo4jBackend(driver=FakeNeo4jDriver())


@pytest.fixture
def files_env(tmp_path, monkeypatch) -> str:
    """Point the CLI's default files backend at a throwaway dir (never $HOME)."""
    data_dir = str(tmp_path / "store")
    monkeypatch.setenv("DR_DATA_DIR", data_dir)
    return data_dir
