"""data-refinery's ``refine`` surface — graded colleague work items to training data.

Turns a `colleague feedback export` JSONL stream (one graded work item per line)
into a sloth-ready chat-schema train/eval split plus a provenance ``lineage.json``
— the S6 leg of the colleague/data-refinery/unsloth "refine" arc
(agentculture/data-refinery-cli#14). Pure stdlib: no network, no LLM, no third-
party dependency. Importable as a library (``data_refinery.refine.dataset``) and
mirrored by the CLI verbs ``refine dataset`` / ``refine lineage``, the same
shell-or-import pattern as :mod:`data_refinery.store` / :mod:`data_refinery.quality`.
"""

from __future__ import annotations

from data_refinery.refine.dataset import (
    KNOWN_SCHEMAS,
    ExampleItem,
    build_lineage,
    dedup_items,
    filter_records,
    parse_export_jsonl,
    parse_split_ratio,
    read_lineage,
    run_refine_dataset,
    split_items,
    to_example,
    validate_export_line,
)

__all__ = [
    "KNOWN_SCHEMAS",
    "ExampleItem",
    "validate_export_line",
    "parse_export_jsonl",
    "filter_records",
    "to_example",
    "dedup_items",
    "parse_split_ratio",
    "split_items",
    "build_lineage",
    "read_lineage",
    "run_refine_dataset",
]
