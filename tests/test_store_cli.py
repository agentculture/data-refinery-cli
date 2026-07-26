"""Tests for the ``data-refinery store`` CLI noun.

``store put`` reads a JSON envelope on stdin; under pytest's capture
``sys.stdin.read()`` raises, so each test sets ``sys.stdin`` to a StringIO
explicitly (an empty one selects the --id/--content flag path).
"""

from __future__ import annotations

import io
import json
import sys

import pytest

import data_refinery.store as store
from data_refinery.cli import _build_parser, main
from data_refinery.store import neighbors as lib_neighbors
from data_refinery.store.envelope import Scope
from data_refinery.store.neighbors import DEFAULT_DEPTH, DEFAULT_MAX_NODES


def _set_stdin(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


# --- overview / explain (no backend needed) ---------------------------


def test_store_no_verb_prints_overview(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["store"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "# data-refinery store" in out
    assert "storage-neutral" in out


def test_store_overview_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["store", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["subject"] == "data-refinery store"
    assert any(s["title"] == "Backends" for s in payload["sections"])


# --- put / get / list (files backend) ---------------------------------


def test_store_put_from_stdin(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, '{"id":"a","content":"hello"}')
    rc = main(["store", "put", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["id"] == "a"
    assert payload["hash"]  # filled from content


def test_store_put_from_flags(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "")  # empty → flag path
    rc = main(["store", "put", "--id", "b", "--content", "yo", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["id"] == "b"


def test_store_get_found_and_missing(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, '{"id":"a","content":"hello"}')
    main(["store", "put"])
    capsys.readouterr()
    rc = main(["store", "get", "a", "--json"])
    assert rc == 0
    found = json.loads(capsys.readouterr().out)
    assert found["found"] is True and found["content"] == "hello"
    rc = main(["store", "get", "ghost", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == {"id": "ghost", "found": False}


def test_store_put_diagnostics_not_in_json(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, '{"id":"a","content":"hello"}')
    main(["store", "put", "--json"])
    captured = capsys.readouterr()
    json.loads(captured.out)  # stdout is pure JSON


# --- typed envelopes (type flag / stdin / filter) ---------------------


def test_store_put_type_flag_sets_type(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "")  # empty → flag path
    rc = main(["store", "put", "--id", "m", "--content", "hi", "--type", "memory", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["type"] == "memory"


def test_store_put_type_defaults_to_document(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "")  # empty → flag path, no --type
    rc = main(["store", "put", "--id", "d", "--content", "hi", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["type"] == "document"


def test_store_put_stdin_type_wins_over_flag(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A piped envelope carries its own type; the --type flag on the same call
    # must not override it (stdin wins).
    _set_stdin(monkeypatch, '{"id":"a","content":"hello","type":"memory"}')
    rc = main(["store", "put", "--type", "document", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["type"] == "memory"


def test_store_get_returns_type(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, '{"id":"a","content":"hello","type":"memory"}')
    main(["store", "put"])
    capsys.readouterr()
    rc = main(["store", "get", "a", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["type"] == "memory"


def test_store_list_type_filter(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "")  # both puts take the (empty-stdin) flag path
    main(["store", "put", "--id", "m", "--content", "one", "--type", "memory"])
    main(["store", "put", "--id", "d", "--content", "two"])  # defaults to document
    capsys.readouterr()

    main(["store", "list", "--type", "memory", "--json"])
    memory_only = json.loads(capsys.readouterr().out)
    assert [e["id"] for e in memory_only] == ["m"]
    assert memory_only[0]["type"] == "memory"

    main(["store", "list", "--json"])
    everything = json.loads(capsys.readouterr().out)
    assert {e["id"]: e["type"] for e in everything} == {"m": "memory", "d": "document"}

    # An empty --type is *no filter* (matches the library's list(type="")), so
    # the CLI and the importable API agree on the empty case.
    main(["store", "list", "--type", "", "--json"])
    empty_filter = json.loads(capsys.readouterr().out)
    assert {e["id"] for e in empty_filter} == {"m", "d"}


# --- error paths (no traceback) ---------------------------------------


def test_store_put_bad_json_exits_1(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "{not json")
    rc = main(["store", "put"])
    assert rc == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and "hint:" in err
    assert "Traceback" not in err


def test_store_put_no_input_exits_1(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "")  # no stdin, no --id
    rc = main(["store", "put"])
    assert rc == 1
    assert "hint:" in capsys.readouterr().err


def test_store_missing_extra_exits_2(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["store", "list", "--backend", "mongo"])
    assert rc == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and "hint:" in err
    assert "[store]" in err
    assert "Traceback" not in err


def test_store_put_stdin_not_object_exits_1(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "[1, 2, 3]")  # JSON, but not an envelope object
    rc = main(["store", "put"])
    assert rc == 1
    assert "hint:" in capsys.readouterr().err


def test_store_put_stdin_missing_id_exits_1(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, '{"content":"no id"}')
    rc = main(["store", "put"])
    assert rc == 1
    assert "missing 'id'" in capsys.readouterr().err


def test_store_put_bad_type_exits_1(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "")  # flag path
    rc = main(["store", "put", "--id", "x", "--content", "y", "--type", "bad-dash"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""  # nothing on stdout
    assert "hint:" in captured.err
    assert "Traceback" not in captured.err


def test_store_put_bad_type_json_mode_exits_1(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "")  # flag path
    rc = main(["store", "put", "--id", "x", "--content", "y", "--type", "bad-dash", "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""  # nothing on stdout
    err = json.loads(captured.err)  # stderr is one JSON error object
    assert err["code"] == 1
    assert "Traceback" not in captured.err


def test_store_put_stdin_bad_visibility_exits_1(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The stdin-JSON path must reject an out-of-contract visibility so a typo
    # can never be persisted and later leak to a public fetch.
    _set_stdin(monkeypatch, '{"id":"a","content":"x","scope":{"visibility":"secret"}}')
    rc = main(["store", "put"])
    assert rc == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and "hint:" in err
    assert "visibility" in err
    assert "Traceback" not in err


# --- human (non-JSON) output paths ------------------------------------


def test_store_put_get_list_text_mode(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, '{"id":"a","content":"hello"}')
    main(["store", "put"])
    assert "stored a (default/public)" in capsys.readouterr().out
    main(["store", "get", "a"])
    assert capsys.readouterr().out.strip() == "hello"  # get prints content
    main(["store", "get", "ghost"])
    assert "not found: ghost" in capsys.readouterr().out
    main(["store", "list"])
    out = capsys.readouterr().out
    assert "- a (default/public)" in out


def test_store_list_empty_text(files_env: str, capsys: pytest.CaptureFixture[str]) -> None:
    main(["store", "list"])
    assert capsys.readouterr().out.strip() == "(empty)"


def test_store_put_list_text_mode_shows_type(
    files_env: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stdin(monkeypatch, "")  # flag path
    main(["store", "put", "--id", "m", "--content", "hi", "--type", "memory"])
    assert "type=memory" in capsys.readouterr().out  # put line carries the type
    main(["store", "list"])
    assert "type=memory" in capsys.readouterr().out  # list line carries the type


# --- neighbors (t4: bounded scope-filtered graph traversal) ------------
#
# Setup goes straight through the importable `data_refinery.store` library
# (`store.put`) rather than `data-refinery store put`, since building a graph
# needs `metadata={"links": [...]}` and the CLI's put only exposes that via a
# piped JSON envelope. `files_env` points both the library call and the CLI
# invocation at the same throwaway DR_DATA_DIR, so they share one store.


def _seed_chain(files_env: str) -> None:
    """a -> b -> c, one hop each, distinct content (upsert dedups by hash)."""
    store.put(store.Envelope(id="a", content="alpha", metadata={"links": ["b"]}))
    store.put(store.Envelope(id="b", content="bravo", metadata={"links": ["c"]}))
    store.put(store.Envelope(id="c", content="charlie"))


# --- criterion 4: defaults come from the imported constants, never literals


def test_store_neighbors_default_bounds_equal_imported_constants() -> None:
    parser = _build_parser()
    ns = parser.parse_args(["store", "neighbors", "a"])
    assert ns.depth == DEFAULT_DEPTH
    assert ns.max_nodes == DEFAULT_MAX_NODES


# --- criterion 1 + 4: json mode is one line, matches the library's to_dict()


def test_store_neighbors_json_mode_matches_library_shape_exactly(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_chain(files_env)
    rc = main(["store", "neighbors", "a", "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == ""  # never mixed
    assert len(captured.out.strip().splitlines()) == 1  # one JSON line
    cli_payload = json.loads(captured.out)
    expected = lib_neighbors(["a"]).to_dict()  # same call, straight through the library
    assert cli_payload == expected
    assert list(cli_payload) == ["nodes", "edges", "truncated"]
    assert [n["envelope"]["id"] for n in cli_payload["nodes"]] == ["a", "b"]
    assert cli_payload["edges"] == [{"src": "a", "rel": "LINKS_TO", "dst": "b"}]
    # 'c' sits one hop past the default depth=1 horizon
    assert cli_payload["truncated"] is True


# --- criterion 1 + 5: text mode is readable, never mixed with stderr


def test_store_neighbors_text_mode_is_readable(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_chain(files_env)
    rc = main(["store", "neighbors", "a", "--depth", "2"])
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == ""  # never mixed
    out = captured.out
    assert "a" in out and "depth=0" in out and "via=seed" in out
    assert "b" in out and "depth=1" in out and "via=LINKS_TO" in out
    assert "c" in out and "depth=2" in out
    assert "a -LINKS_TO-> b" in out
    assert "b -LINKS_TO-> c" in out
    assert "truncated: False" in out  # depth=2 reaches the whole chain


def test_store_neighbors_text_mode_reports_truncation(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_chain(files_env)
    rc = main(["store", "neighbors", "a"])  # default depth=1 cuts 'c'
    assert rc == 0
    out = capsys.readouterr().out
    assert "- a depth=0 via=seed" in out
    assert "- b depth=1 via=LINKS_TO" in out
    assert "- c depth=" not in out  # cut by the default depth=1 horizon
    assert "truncated: True" in out


# --- criterion 2: negative bounds are a user-input error (exit 1, hint) ---


def test_store_neighbors_negative_depth_exits_1_text_mode(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["store", "neighbors", "a", "--depth", "-1"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error:") and "hint:" in captured.err
    assert "Traceback" not in captured.err


def test_store_neighbors_negative_depth_exits_1_json_mode(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["store", "neighbors", "a", "--depth", "-1", "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)
    assert err["code"] == 1
    assert err["remediation"]
    assert "Traceback" not in captured.err


def test_store_neighbors_negative_max_nodes_exits_1_text_mode(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["store", "neighbors", "a", "--max-nodes", "-5"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error:") and "hint:" in captured.err
    assert "Traceback" not in captured.err


def test_store_neighbors_negative_max_nodes_exits_1_json_mode(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["store", "neighbors", "a", "--max-nodes", "-5", "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)
    assert err["code"] == 1
    assert err["remediation"]
    assert "Traceback" not in captured.err


# --- criterion 3: missing [store] extra is a code-2 environment error ----


def test_store_neighbors_missing_extra_exits_2(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["store", "neighbors", "a", "--backend", "mongo"])
    assert rc == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and "hint:" in err
    assert "[store]" in err
    assert "Traceback" not in err


def test_store_neighbors_missing_extra_exits_2_neo4j(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["store", "neighbors", "a", "--backend", "neo4j", "--json"])
    assert rc == 2
    err = json.loads(capsys.readouterr().err)
    assert err["code"] == 2
    assert "[store]" in err["remediation"]


# --- scope / visibility are honored (no-leak invariant holds over the CLI)


def test_store_neighbors_scope_and_visibility_are_honored(
    files_env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    store.put(store.Envelope(id="pub", content="shared", metadata={"links": ["priv"]}))
    store.put(store.Envelope(id="priv", content="secret", scope=Scope("vault", "private")))

    rc = main(["store", "neighbors", "pub", "--json"])
    assert rc == 0
    public_payload = json.loads(capsys.readouterr().out)
    assert [n["envelope"]["id"] for n in public_payload["nodes"]] == ["pub"]
    assert public_payload["edges"] == []  # the private hop leaves no trace

    rc = main(
        ["store", "neighbors", "pub", "--scope", "vault", "--visibility", "private", "--json"]
    )
    assert rc == 0
    private_payload = json.loads(capsys.readouterr().out)
    assert [n["envelope"]["id"] for n in private_payload["nodes"]] == ["pub", "priv"]
