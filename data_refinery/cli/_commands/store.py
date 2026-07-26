"""``data-refinery store`` — put/get/list opaque envelopes in the store.

The ``store`` noun is the CLI mirror of the importable :mod:`data_refinery.store`
library — both share one implementation. It moves storage-neutral
:class:`~data_refinery.store.envelope.Envelope` documents (id + content + hash +
scope + opaque metadata); it never interprets them as memories.

Contract (agent-first): ``--json`` on every verb; results to stdout,
diagnostics to stderr; an absent optional driver (``mongo`` / ``neo4j`` without
the ``[store]`` extra) exits code ``2`` with a ``hint:`` and never a traceback.
"""

from __future__ import annotations

import argparse
import json
import sys

from data_refinery.cli._errors import EXIT_USER_ERROR, CliError
from data_refinery.cli._output import emit_result
from data_refinery.store import get_backend
from data_refinery.store import migrate as store_migrate
from data_refinery.store import neighbors as store_neighbors
from data_refinery.store.envelope import DEFAULT_SCOPE, DEFAULT_TYPE, Envelope, Scope
from data_refinery.store.neighbors import DEFAULT_DEPTH, DEFAULT_MAX_NODES

_BACKENDS = ("files", "mongo", "neo4j")


def _scope_from_args(args: argparse.Namespace) -> Scope:
    return Scope(
        name=getattr(args, "scope", None) or DEFAULT_SCOPE.name,
        visibility=getattr(args, "visibility", None) or DEFAULT_SCOPE.visibility,
    )


def _read_stdin_json() -> dict | None:
    """Parse a single JSON envelope object piped on stdin, or None if no input."""
    if sys.stdin is None or sys.stdin.isatty():
        return None
    raw = sys.stdin.read().strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"invalid JSON on stdin: {exc}",
            remediation='pipe an envelope object like {"id":"a","content":"hello"}',
        ) from exc
    if not isinstance(obj, dict):
        raise CliError(
            code=EXIT_USER_ERROR,
            message="stdin JSON must be a single envelope object",
            remediation='pipe an object like {"id":"a","content":"hello"}',
        )
    return obj


def _envelope_from_args(args: argparse.Namespace) -> Envelope:
    """Build an Envelope from a piped JSON object, else from --id/--content flags."""
    payload = _read_stdin_json()
    if payload is not None:
        if not payload.get("id"):
            raise CliError(
                code=EXIT_USER_ERROR,
                message="envelope on stdin is missing 'id'",
                remediation='include "id" in the JSON, e.g. {"id":"a","content":"hello"}',
            )
        return Envelope.from_dict(payload)
    if not getattr(args, "id", None):
        raise CliError(
            code=EXIT_USER_ERROR,
            message="no envelope provided",
            remediation="pipe a JSON envelope on stdin, or pass --id (and --content)",
        )
    return Envelope(
        id=args.id,
        content=args.content or "",
        scope=_scope_from_args(args),
        type=getattr(args, "type", None) or DEFAULT_TYPE,
    )


def cmd_store_put(args: argparse.Namespace) -> int:
    json_mode = bool(getattr(args, "json", False))
    backend = get_backend(args.backend)
    envelope = _envelope_from_args(args)
    backend.upsert(envelope)
    if json_mode:
        emit_result(envelope.to_dict(), json_mode=True)
    else:
        scope = envelope.scope
        emit_result(
            f"stored {envelope.id} ({scope.name}/{scope.visibility}) "
            f"type={envelope.type} hash={envelope.hash[:12]}",
            json_mode=False,
        )
    return 0


def cmd_store_get(args: argparse.Namespace) -> int:
    json_mode = bool(getattr(args, "json", False))
    backend = get_backend(args.backend)
    envelope = backend.get(args.id, _scope_from_args(args))
    if json_mode:
        if envelope is None:
            emit_result({"id": args.id, "found": False}, json_mode=True)
        else:
            payload = envelope.to_dict()
            payload["found"] = True
            emit_result(payload, json_mode=True)
    else:
        emit_result(
            f"not found: {args.id}" if envelope is None else envelope.content, json_mode=False
        )
    return 0


def cmd_store_list(args: argparse.Namespace) -> int:
    json_mode = bool(getattr(args, "json", False))
    backend = get_backend(args.backend)
    envelopes = backend.list(_scope_from_args(args))
    if getattr(args, "type", None):
        envelopes = [e for e in envelopes if e.type == args.type]
    if json_mode:
        emit_result([e.to_dict() for e in envelopes], json_mode=True)
    elif not envelopes:
        emit_result("(empty)", json_mode=False)
    else:
        lines = [
            f"- {e.id} ({e.scope.name}/{e.scope.visibility}) type={e.type} hash={e.hash[:12]}"
            for e in envelopes
        ]
        emit_result("\n".join(lines), json_mode=False)
    return 0


def cmd_store_migrate(args: argparse.Namespace) -> int:
    """Re-canonicalise the store's own Envelope-JSONL (self-heal / format bump).

    The CLI boundary cannot carry a Python transform, so this verb only
    normalises data-refinery's **own** format — re-validate each line, re-fill a
    missing hash, rewrite atomically per file. A consumer upgrading a *legacy*
    format imports ``data_refinery.store.migrate(transform)`` and supplies the
    transform there; over the CLI there is no write path for a consumer to
    construct. The store root comes from ``DR_DATA_DIR`` (never a flag), so the
    owner — not the caller — resolves where the rewrite lands.
    """
    json_mode = bool(getattr(args, "json", False))
    result = store_migrate(transform=None, backend=args.backend, dry_run=args.dry_run)
    if json_mode:
        emit_result(result, json_mode=True)
    else:
        verb = "would migrate" if args.dry_run else "migrated"
        emit_result(
            f"{verb} {result['migrated']}/{result['files']} file(s); "
            f"{result['skipped']} already canonical",
            json_mode=False,
        )
    return 0


def cmd_store_neighbors(args: argparse.Namespace) -> None:
    """Bounded, scope-filtered graph traversal from one or more seed ids.

    Returns ``None`` rather than ``0``: every failure path here raises
    :class:`CliError`, so a return value could only ever be the one success
    code, and the dispatcher already maps ``None`` to exit 0. The older
    handlers still ``return 0`` — see the repo-wide cleanup issue.

    A thin argv-to-library shim over :func:`data_refinery.store.neighbors` — no
    callable crosses argv here (unlike ``store migrate``): every argument is a
    scalar or a list, so the library call is built straight from parsed argv.
    Bound validation happens **here**, before dispatch: the library clamps a
    negative ``depth``/``max_nodes`` defensively, but a negative bound reaching
    this verb is a user-input mistake, so it is rejected with an exit-1 hint
    rather than silently clamped.
    """
    json_mode = bool(getattr(args, "json", False))
    if args.depth < 0:
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"--depth must be >= 0, got {args.depth}",
            remediation="pass a non-negative --depth, e.g. --depth 1",
        )
    if args.max_nodes < 0:
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"--max-nodes must be >= 0, got {args.max_nodes}",
            remediation="pass a non-negative --max-nodes, e.g. --max-nodes 20",
        )
    result = store_neighbors(
        args.seeds,
        scope=_scope_from_args(args),
        depth=args.depth,
        max_nodes=args.max_nodes,
        backend=args.backend,
    )
    if json_mode:
        emit_result(result.to_dict(), json_mode=True)
        return

    lines = ["nodes:"]
    if not result.nodes:
        lines.append("(none)")
    else:
        for node in result.nodes:
            via = node.via or "seed"
            lines.append(f"- {node.envelope.id} depth={node.depth} via={via}")
    lines.append("edges:")
    if result.edges:
        for edge in result.edges:
            lines.append(f"- {edge.src} -{edge.rel}-> {edge.dst}")
    else:
        lines.append("(none)")
    lines.append(f"truncated: {result.truncated}")
    emit_result("\n".join(lines), json_mode=False)


def _store_overview(args: argparse.Namespace) -> int:
    """`data-refinery store` with no sub-verb prints the noun's overview."""
    from data_refinery.cli._commands.overview import emit_overview

    sections = [
        {
            "title": "Verbs",
            "items": [
                "store put — upsert an envelope (JSON on stdin, or --id/--content)",
                "store get <id> — fetch an envelope visible to a scope",
                "store list — list envelopes visible to a scope",
                "store migrate — re-canonicalise the store's own Envelope-JSONL (self-heal)",
                "store neighbors <id...> — bounded, scope-filtered graph traversal",
            ],
        },
        {
            "title": "Envelope",
            "items": [
                "storage-neutral: {id, type, hash, content, scope{name,visibility}, metadata}",
                "type — what kind of record this is (default 'document'); "
                "neo4j projects it as an additive node label",
                "no memory semantics — lifecycle/signal/etc. ride inside metadata",
                "hash is sha256(content), filled automatically when absent",
            ],
        },
        {
            "title": "Backends",
            "items": [
                "files — dependency-free JSONL (default; DR_DATA_DIR)",
                "mongo / neo4j — behind the optional [store] extra (lazy-imported)",
            ],
        },
        {
            "title": "Conventions",
            "items": [
                "every verb supports --json",
                "private-scope docs never leak to a public-scope fetch (can_serve)",
                "missing [store] driver → exit 2 with a hint:, never a traceback",
            ],
        },
    ]
    emit_overview("data-refinery store", sections, json_mode=bool(getattr(args, "json", False)))
    return 0


def _add_scope_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--scope", help="Scope name (default: 'default').")
    p.add_argument(
        "--visibility",
        choices=("public", "private"),
        help="Scope visibility (default: public).",
    )


def _add_backend_flag(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--backend",
        choices=_BACKENDS,
        default="files",
        help="Store backend (default: files; mongo/neo4j need the [store] extra).",
    )


def _add_json_flag(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", action="store_true", help="Emit structured JSON.")


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("store", help="Put/get/list opaque envelopes in the store.")
    _add_json_flag(p)
    p.set_defaults(func=_store_overview, json=False)
    # Propagate the structured-error parser_class to nested verbs.
    verb = p.add_subparsers(dest="store_command", parser_class=type(p))

    put = verb.add_parser("put", help="Upsert an envelope (JSON on stdin or --id/--content).")
    put.add_argument("--id", help="Envelope id (when not piping JSON).")
    put.add_argument("--content", help="Envelope content (when not piping JSON).")
    put.add_argument("--type", help="Envelope type (default: document; e.g. memory).")
    _add_scope_flags(put)
    _add_backend_flag(put)
    _add_json_flag(put)
    put.set_defaults(func=cmd_store_put)

    get_p = verb.add_parser("get", help="Fetch an envelope by id (scope-filtered).")
    get_p.add_argument("id", help="Envelope id to fetch.")
    _add_scope_flags(get_p)
    _add_backend_flag(get_p)
    _add_json_flag(get_p)
    get_p.set_defaults(func=cmd_store_get)

    list_p = verb.add_parser("list", help="List envelopes visible to a scope.")
    list_p.add_argument("--type", help="Only list envelopes of this type.")
    _add_scope_flags(list_p)
    _add_backend_flag(list_p)
    _add_json_flag(list_p)
    list_p.set_defaults(func=cmd_store_list)

    mig = verb.add_parser(
        "migrate",
        help="Re-canonicalise the store's own Envelope-JSONL (self-heal / format bump).",
    )
    _add_backend_flag(mig)
    mig.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would change without writing.",
    )
    _add_json_flag(mig)
    mig.set_defaults(func=cmd_store_migrate)

    nb = verb.add_parser(
        "neighbors",
        help="Bounded, scope-filtered graph traversal from one or more seed ids.",
    )
    nb.add_argument("seeds", nargs="+", help="Seed envelope id(s) to traverse from.")
    nb.add_argument(
        "--depth",
        type=int,
        default=DEFAULT_DEPTH,
        help=f"Max hop distance from the seeds (default: {DEFAULT_DEPTH}).",
    )
    nb.add_argument(
        "--max-nodes",
        dest="max_nodes",
        type=int,
        default=DEFAULT_MAX_NODES,
        help=(
            "Max discovered nodes; seeds are exempt from the budget "
            f"(default: {DEFAULT_MAX_NODES})."
        ),
    )
    _add_scope_flags(nb)
    _add_backend_flag(nb)
    _add_json_flag(nb)
    nb.set_defaults(func=cmd_store_neighbors)

    ov = verb.add_parser("overview", help="Describe the store noun.")
    _add_json_flag(ov)
    ov.set_defaults(func=_store_overview)
