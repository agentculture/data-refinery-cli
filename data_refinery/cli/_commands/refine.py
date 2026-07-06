"""``data-refinery refine`` — graded colleague work items to sloth-ready training data.

The S6 leg of the colleague/data-refinery/unsloth "refine" arc
(agentculture/data-refinery-cli#14, owner decision recorded on
agentculture/colleague#291): turn a `colleague feedback export` JSONL stream
(one graded work item per line) into a sloth-ready chat-schema train/eval split
plus a provenance ``lineage.json``. Pure library logic lives in
:mod:`data_refinery.refine.dataset`; this module is the CLI mirror, following
the same shell-or-import pattern as ``store``/``validate``/``dedup``/etc.

Contract (agent-first): ``--json`` on every verb; results to stdout,
diagnostics/errors to stderr; a malformed input line is skipped with **one**
stderr diagnostic plus a counted total — never silently dropped; a missing
``--from``/``--dataset`` path exits ``1`` (user-input error) with a ``hint:``,
never a traceback. Stdlib only: no network, no LLM.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from data_refinery.cli._errors import EXIT_USER_ERROR, CliError
from data_refinery.cli._output import emit_diagnostic, emit_result
from data_refinery.refine import dataset

_DEFAULT_MIN_RATING = 4
_DEFAULT_SPLIT = "90/10"
_DEFAULT_SEED = 0


def _add_json_flag(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", action="store_true", help="Emit structured JSON.")


def cmd_refine_dataset(args: argparse.Namespace) -> int:
    json_mode = bool(getattr(args, "json", False))
    from_path = Path(args.from_path)
    if not from_path.is_file():
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"--from file not found: {from_path}",
            remediation=(
                "pass --from pointing at a JSONL file produced by " "'colleague feedback export'"
            ),
        )

    result = dataset.run_refine_dataset(
        from_path,
        schema=args.schema,
        min_rating=args.min_rating,
        split=args.split,
        seed=args.seed,
        out_dir=Path(args.out),
    )
    for diag in result["diagnostics"]:
        emit_diagnostic(diag)

    payload = result["payload"]
    if json_mode:
        emit_result(payload, json_mode=True)
    else:
        agg = payload["aggregate"]
        emit_result(
            f"refine dataset: kept {agg['kept_count']} "
            f"(train {agg['train_size']} / eval {agg['eval_size']}) from "
            f"{agg['input_count']} input line(s) — {agg['malformed_count']} malformed, "
            f"{agg['filtered_count']} filtered, {agg['duplicates_removed']} duplicate(s) "
            f"removed\nwrote {payload['train_file']}, {payload['eval_file']}, "
            f"{payload['lineage_file']}",
            json_mode=False,
        )
    return 0


def cmd_refine_lineage(args: argparse.Namespace) -> int:
    json_mode = bool(getattr(args, "json", False))
    payload = dataset.read_lineage(Path(args.dataset))
    if json_mode:
        emit_result(payload, json_mode=True)
    else:
        agg = payload.get("aggregate", {})
        dist = agg.get("grade_distribution", {})
        lines = [
            f"lineage: {args.dataset}",
            f"kept: {agg.get('kept_count')} "
            f"(train {agg.get('train_size')} / eval {agg.get('eval_size')})",
            f"input: {agg.get('input_count')} "
            f"(malformed {agg.get('malformed_count')}, filtered {agg.get('filtered_count')}, "
            f"duplicates removed {agg.get('duplicates_removed')})",
            f"min_rating: {agg.get('min_rating')}, split: {agg.get('split')}, "
            f"seed: {agg.get('seed')}",
            "grade distribution: " + ", ".join(f"{k}={v}" for k, v in sorted(dist.items())),
            f"train_sha256: {agg.get('train_sha256')}",
            f"eval_sha256: {agg.get('eval_sha256')}",
        ]
        emit_result("\n".join(lines), json_mode=False)
    return 0


def _refine_overview(args: argparse.Namespace) -> int:
    """`data-refinery refine` with no sub-verb prints the noun's overview."""
    from data_refinery.cli._commands.overview import emit_overview

    sections = [
        {
            "title": "Verbs",
            "items": [
                "refine dataset --from <graded.jsonl> --out <dir> — graded colleague work "
                "items -> sloth-ready chat-schema train/eval JSONL + lineage.json",
                "refine lineage --dataset <dir> — read back a dataset's lineage.json "
                "(aggregates + grade distribution)",
            ],
        },
        {
            "title": "Input line shape (colleague `feedback export`)",
            "items": [
                "{task_id, request, summary, rating(int 1-5 | null), notes, status, at, "
                "stats{steps,files_changed,bytes_written}}",
                "one JSON object per line; a malformed line is skipped with a stderr "
                "diagnostic, never silently dropped",
            ],
        },
        {
            "title": "Filter + split rules",
            "items": [
                "kept iff status == 'ok' AND rating is graded (non-null) AND "
                ">= --min-rating (default 4) — ungraded/below-threshold never enters silently",
                "deduped by content hash before splitting (reuses the quality dedup primitive)",
                "train/eval are disjoint by construction: a deterministic seeded shuffle "
                "(--seed, default 0) then a straight slice by --split (default 90/10)",
            ],
        },
        {
            "title": "Conventions",
            "items": [
                "every verb supports --json",
                "stdlib-only: no network, no LLM",
                "--schema chat is the only supported schema today",
            ],
        },
    ]
    emit_overview("data-refinery refine", sections, json_mode=bool(getattr(args, "json", False)))
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "refine",
        help="Turn graded colleague work items into sloth-ready train/eval training data.",
    )
    _add_json_flag(p)
    p.set_defaults(func=_refine_overview, json=False)
    # Propagate the structured-error parser_class to nested verbs.
    verb = p.add_subparsers(dest="refine_command", parser_class=type(p))

    ds = verb.add_parser(
        "dataset",
        help="Build a train/eval JSONL split + lineage.json from graded colleague work items.",
    )
    ds.add_argument(
        "--from",
        dest="from_path",
        required=True,
        help="Path to a JSONL file produced by 'colleague feedback export'.",
    )
    ds.add_argument(
        "--schema",
        default="chat",
        choices=sorted(dataset.KNOWN_SCHEMAS),
        help="Output example schema (default: chat; the only schema supported today).",
    )
    ds.add_argument(
        "--min-rating",
        type=int,
        default=_DEFAULT_MIN_RATING,
        help=f"Minimum feedback rating to keep (default: {_DEFAULT_MIN_RATING}).",
    )
    ds.add_argument(
        "--split",
        default=_DEFAULT_SPLIT,
        help=f"train/eval ratio as A/B (default: {_DEFAULT_SPLIT}).",
    )
    ds.add_argument(
        "--seed",
        type=int,
        default=_DEFAULT_SEED,
        help=f"Seed for the deterministic train/eval shuffle (default: {_DEFAULT_SEED}).",
    )
    ds.add_argument(
        "--out",
        required=True,
        help="Output directory for train.jsonl/eval.jsonl/lineage.json.",
    )
    _add_json_flag(ds)
    ds.set_defaults(func=cmd_refine_dataset)

    lin = verb.add_parser(
        "lineage",
        help="Read back a dataset directory's lineage.json (aggregates + grade distribution).",
    )
    lin.add_argument(
        "--dataset",
        required=True,
        help="Dataset output directory (as produced by 'refine dataset --out').",
    )
    _add_json_flag(lin)
    lin.set_defaults(func=cmd_refine_lineage)

    ov = verb.add_parser("overview", help="Describe the refine noun.")
    _add_json_flag(ov)
    ov.set_defaults(func=_refine_overview)
