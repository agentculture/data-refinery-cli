"""Graded colleague work items -> sloth-ready chat-schema train/eval JSONL.

Pure functions (no I/O beyond the two file-reading/writing entry points at the
bottom), so the pipeline is unit-testable stage by stage and shared by the CLI
verb. Every stage operates on plain dicts/dataclasses — never network, never an
LLM call, stdlib only (``json``/``hashlib`` via
:func:`data_refinery.store.envelope.content_hash`/``random.Random``/``pathlib``).

Pipeline (mirrors the S6 spec, agentculture/data-refinery-cli#14):

1. :func:`parse_export_jsonl` — parse + shape-validate each input line
   (:func:`validate_export_line`); a malformed line is skipped, never silently
   dropped (the caller gets one diagnostic per bad line).
2. :func:`filter_records` — keep only ``status == "ok"`` **and** a graded
   (non-null) ``rating >= min_rating``; an ungraded or below-threshold line is
   filtered, never enters the dataset silently.
3. :func:`to_example` — map a kept record to the sloth **chat** schema.
4. :func:`dedup_items` — collapse same-content examples, reusing
   :func:`data_refinery.quality.checks.find_duplicate_groups` (the same
   same-hash-same-scope primitive the ``dedup`` verb uses) over synthetic
   per-example :class:`~data_refinery.store.envelope.Envelope` objects.
5. :func:`split_items` — a deterministic seeded shuffle, then a straight slice
   by ratio: train and eval are **disjoint by construction** (a slice of a
   shuffled list can never share an element).
6. :func:`build_lineage` — the per-example provenance + aggregate record.

:func:`run_refine_dataset` composes all of the above and writes the three
output files; :func:`read_lineage` is the read-back half for ``refine lineage``.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from data_refinery.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from data_refinery.quality.checks import find_duplicate_groups
from data_refinery.store.envelope import Envelope, content_hash

KNOWN_SCHEMAS = frozenset({"chat"})
_VALID_ROLES = ("user", "assistant")  # the two roles `refine dataset` emits
_RATING_BUCKETS = ("1", "2", "3", "4", "5")
_TMP_SUFFIX = ".tmp"


# ---------------------------------------------------------------------------
# Stage 1 — parse + shape-validate
# ---------------------------------------------------------------------------


def validate_export_line(obj: Any) -> dict[str, Any]:
    """Shape-check one parsed ``colleague feedback export`` line.

    Required: ``task_id`` (non-empty str), ``request``/``summary``/``status``
    (str), ``at`` (non-empty str, carried verbatim into lineage as
    ``exported_at``), and ``rating`` — present, but its *value* may be an int in
    ``1..5`` **or** ``null`` (an ungraded work item; colleague's own feedback
    store reads back an ungraded item as ``None``, never an error — this mirrors
    that). ``notes``/``stats`` are optional; when present they are type-checked
    but never required, since a real export stream may omit either. Returns
    ``{valid, errors}`` — never raises (the caller decides skip-vs-count).
    """
    if not isinstance(obj, dict):
        return {"valid": False, "errors": ["line must be a JSON object"]}
    errors: list[str] = []
    errors.extend(_required_field_errors(obj))
    errors.extend(_at_errors(obj))
    errors.extend(_rating_errors(obj))
    errors.extend(_notes_errors(obj))
    errors.extend(_stats_errors(obj.get("stats")))
    return {"valid": not errors, "errors": errors}


def _required_field_errors(obj: dict[str, Any]) -> list[str]:
    """Shape-check the required ``task_id``/``request``/``summary``/``status`` string fields."""
    errors: list[str] = []
    for key in ("task_id", "request", "summary", "status"):
        value = obj.get(key)
        if key == "task_id":
            if not isinstance(value, str) or not value:
                errors.append("task_id: must be a non-empty string")
        elif not isinstance(value, str):
            errors.append(f"{key}: must be a string")
    return errors


def _at_errors(obj: dict[str, Any]) -> list[str]:
    """Shape-check the required ``at`` timestamp field."""
    if "at" not in obj or not isinstance(obj.get("at"), str) or not obj.get("at"):
        return ["at: must be a non-empty string (ISO-8601 timestamp)"]
    return []


def _rating_errors(obj: dict[str, Any]) -> list[str]:
    """Shape-check the required ``rating`` key (int 1-5, or ``null`` for ungraded)."""
    if "rating" not in obj:
        return ["rating: required key (int 1-5, or null for ungraded)"]
    rating = obj["rating"]
    if rating is not None and (not isinstance(rating, int) or isinstance(rating, bool)):
        return ["rating: must be an int (1-5) or null"]
    if isinstance(rating, int) and not isinstance(rating, bool) and not 1 <= rating <= 5:
        return ["rating: must be between 1 and 5"]
    return []


def _notes_errors(obj: dict[str, Any]) -> list[str]:
    """Shape-check the optional ``notes`` field when present."""
    if obj.get("notes") is not None and not isinstance(obj.get("notes"), str):
        return ["notes: must be a string when present"]
    return []


def _stats_errors(stats: Any) -> list[str]:
    """Shape-check the optional ``stats`` sub-object; split out for readability."""
    if stats is None:
        return []
    if not isinstance(stats, dict):
        return ["stats: must be an object when present"]
    errors: list[str] = []
    for key in ("steps", "files_changed", "bytes_written"):
        if key in stats and (not isinstance(stats[key], int) or isinstance(stats[key], bool)):
            errors.append(f"stats.{key}: must be an int when present")
    return errors


def parse_export_jsonl(path: Path) -> tuple[list[tuple[int, dict[str, Any]]], list[dict[str, Any]]]:
    """Read *path* line by line; return ``(valid, malformed)``.

    ``valid`` is a list of ``(line_no, record)`` for every shape-valid line (blank
    lines are skipped silently — they don't advance the logical line count, same
    convention as sloth's own JSONL reader). ``malformed`` is a list of
    ``{"line": n, "errors": [...]}`` diagnostics for a bad JSON parse or a
    shape-validation failure — a malformed line is skipped, never silently
    dropped: the caller surfaces one diagnostic per entry plus the count.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CliError(
            code=EXIT_ENV_ERROR,
            message=f"{path} is not valid UTF-8: {exc}",
            remediation="re-export the file as UTF-8 text",
        ) from exc
    except OSError as exc:
        raise CliError(
            code=EXIT_ENV_ERROR,
            message=f"cannot read {path}: {exc.strerror or exc}",
            remediation="check that the file exists and is readable",
        ) from exc

    valid: list[tuple[int, dict[str, Any]]] = []
    malformed: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            malformed.append({"line": line_no, "errors": [f"invalid JSON: {exc.msg}"]})
            continue
        result = validate_export_line(obj)
        if not result["valid"]:
            malformed.append({"line": line_no, "errors": result["errors"]})
            continue
        valid.append((line_no, obj))
    return valid, malformed


# ---------------------------------------------------------------------------
# Stage 2 — filter (graded + status ok + at/above threshold)
# ---------------------------------------------------------------------------


def _is_gradable(record: dict[str, Any], *, min_rating: int) -> bool:
    rating = record.get("rating")
    if not isinstance(rating, int) or isinstance(rating, bool):
        return False  # ungraded (null) — never enters silently
    return record.get("status") == "ok" and rating >= min_rating


def filter_records(
    records: list[tuple[int, dict[str, Any]]], *, min_rating: int
) -> tuple[list[tuple[int, dict[str, Any]]], int]:
    """Keep only ``status == "ok"`` and a graded ``rating >= min_rating``.

    Returns ``(kept, filtered_out_count)``. An ungraded (``rating: null``) or
    below-threshold or non-``"ok"``-status line is counted as filtered, never
    enters the dataset silently.
    """
    kept = [r for r in records if _is_gradable(r[1], min_rating=min_rating)]
    return kept, len(records) - len(kept)


# ---------------------------------------------------------------------------
# Stage 3 — map to the sloth chat schema
# ---------------------------------------------------------------------------


def to_example(record: dict[str, Any]) -> dict[str, Any]:
    """Map one kept record to the sloth **chat** schema.

    Shape matches ``sloth.tune.datasets._validate_chat_record`` exactly: the
    record has **only** the ``"messages"`` key (an extra key fails sloth's
    ``extra = set(record.keys()) - CHAT_KEYS`` check), a non-empty list of
    ``{"role", "content"}`` messages, roles ``"user"`` then ``"assistant"``.
    """
    return {
        "messages": [
            {"role": "user", "content": record["request"]},
            {"role": "assistant", "content": record["summary"]},
        ]
    }


# ---------------------------------------------------------------------------
# Stage 4 — dedup (reuses the quality-check primitive)
# ---------------------------------------------------------------------------


@dataclass
class ExampleItem:
    """One kept, mapped, deduped training example plus its provenance."""

    task_id: str
    rating: int
    at: str
    example: dict[str, Any]
    content_sha256: str


def _canonical_json(example: dict[str, Any]) -> str:
    """A stable text form of *example* to hash — key order is fixed by construction."""
    return json.dumps(example, sort_keys=True, ensure_ascii=False)


def dedup_items(
    records: list[tuple[int, dict[str, Any]]],
) -> tuple[list[ExampleItem], int]:
    """Map every kept record to an example, then dedup by content hash.

    Reuses :func:`data_refinery.quality.checks.find_duplicate_groups` — the
    same same-hash-same-scope primitive the ``dedup`` verb runs over the store —
    by wrapping each mapped example in a synthetic, default-scope
    :class:`Envelope` (id = the record's position, content = the canonical JSON
    of the example). The **first** occurrence of a duplicate content hash is
    kept (matching ``find_duplicate_groups``'s own "first id kept" rule);
    later occurrences are dropped. Returns ``(kept_items, duplicates_removed)``
    in original input order.
    """
    envelopes: list[Envelope] = []
    items: list[ExampleItem] = []
    for i, (_line_no, record) in enumerate(records):
        example = to_example(record)
        canonical = _canonical_json(example)
        envelope = Envelope(id=str(i), content=canonical)
        envelopes.append(envelope)
        items.append(
            ExampleItem(
                task_id=record["task_id"],
                rating=record["rating"],
                at=record["at"],
                example=example,
                content_sha256=envelope.hash,
            )
        )

    groups = find_duplicate_groups(envelopes)
    removed_ids = {rid for group in groups for rid in group["removed"]}
    kept = [item for i, item in enumerate(items) if str(i) not in removed_ids]
    return kept, len(removed_ids)


# ---------------------------------------------------------------------------
# Stage 5 — deterministic disjoint split
# ---------------------------------------------------------------------------


def parse_split_ratio(split: str) -> tuple[int, int]:
    """Parse ``"A/B"`` into ``(a, b)`` non-negative ints, at least one positive."""
    parts = split.split("/")
    if len(parts) != 2:
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"--split must be 'A/B' (e.g. 90/10), got {split!r}",
            remediation="pass two integers separated by '/', e.g. --split 90/10",
        )
    try:
        a, b = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"--split must be two integers separated by '/', got {split!r}",
            remediation="pass two integers separated by '/', e.g. --split 90/10",
        ) from exc
    if a < 0 or b < 0 or a + b == 0:
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"--split values must be non-negative and not both zero, got {split!r}",
            remediation="pass two non-negative integers that aren't both zero, e.g. --split 90/10",
        )
    return a, b


def split_items(
    items: list[ExampleItem], *, split: str, seed: int
) -> tuple[list[ExampleItem], list[ExampleItem]]:
    """Deterministic seeded shuffle, then slice by ratio.

    Train and eval are **disjoint by construction**: shuffling a list and then
    slicing it into two contiguous, non-overlapping parts structurally cannot
    place the same element in both halves — there is no separate membership
    test that could itself be wrong. Same *items* + same *seed* always yields
    the same shuffle order (``random.Random(seed)`` is a pure, seeded PRNG —
    nothing wall-clock-derived), so re-running `refine dataset` on the same
    input is reproducible.
    """
    a, b = parse_split_ratio(split)
    order = list(range(len(items)))
    # A deterministic, seeded reproducible shuffle for a dataset split, never a
    # security/cryptographic use of randomness.
    random.Random(seed).shuffle(order)  # nosec B311  (Sonar S2245 waived in sonar cfg)
    shuffled = [items[i] for i in order]
    train_fraction = a / (a + b)
    train_size = round(len(shuffled) * train_fraction)
    return shuffled[:train_size], shuffled[train_size:]


# ---------------------------------------------------------------------------
# Stage 6 — lineage (provenance + aggregate)
# ---------------------------------------------------------------------------


def _grade_distribution(records: list[tuple[int, dict[str, Any]]]) -> dict[str, int]:
    """Tally ratings across every *valid* parsed line (graded or not).

    Reports the full grading spread the operator has to choose a threshold
    against — not just the examples that made the cut — with a zero-filled
    bucket for every rating 1-5 so a consumer never has to guess a missing key.
    """
    dist = dict.fromkeys(_RATING_BUCKETS, 0)
    for _line_no, record in records:
        rating = record.get("rating")
        if isinstance(rating, int) and not isinstance(rating, bool) and 1 <= rating <= 5:
            dist[str(rating)] += 1
    return dist


def build_lineage(
    *,
    train_items: list[ExampleItem],
    eval_items: list[ExampleItem],
    valid_records: list[tuple[int, dict[str, Any]]],
    input_count: int,
    malformed_count: int,
    filtered_count: int,
    duplicates_removed: int,
    min_rating: int,
    split: str,
    seed: int,
    train_sha256: str,
    eval_sha256: str,
) -> dict[str, Any]:
    """Build the ``lineage.json`` payload: per-example provenance + aggregate."""
    examples = [
        {
            "source": "colleague",
            "task_id": item.task_id,
            "rating": item.rating,
            "content_sha256": item.content_sha256,
            "exported_at": item.at,
        }
        for item in (*train_items, *eval_items)
    ]
    aggregate = {
        "input_count": input_count,
        "malformed_count": malformed_count,
        "filtered_count": filtered_count,
        "duplicates_removed": duplicates_removed,
        "kept_count": len(train_items) + len(eval_items),
        "grade_distribution": _grade_distribution(valid_records),
        "min_rating": min_rating,
        "split": split,
        "seed": seed,
        "train_size": len(train_items),
        "eval_size": len(eval_items),
        "train_sha256": train_sha256,
        "eval_sha256": eval_sha256,
    }
    return {"examples": examples, "aggregate": aggregate}


# ---------------------------------------------------------------------------
# Orchestration + I/O
# ---------------------------------------------------------------------------


def _atomic_write(path: Path, text: str) -> None:
    """Write *text* to *path* atomically (temp sibling + ``os.replace``).

    Mirrors :meth:`data_refinery.store.backends.files.FilesBackend._atomic_write`
    — a crash leaves either no file or the old one, never a half-written one.
    """
    import os

    tmp = path.with_name(path.name + _TMP_SUFFIX)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:  # pragma: no cover - best effort cleanup
            pass
        raise CliError(
            code=EXIT_ENV_ERROR,
            message=f"could not write {path}: {exc}",
            remediation=f"check free space and permissions on {path.parent}",
        ) from exc


def _serialize_examples(items: list[ExampleItem]) -> str:
    return "".join(json.dumps(item.example, ensure_ascii=False) + "\n" for item in items)


def run_refine_dataset(
    from_path: Path,
    *,
    schema: str = "chat",
    min_rating: int = 4,
    split: str = "90/10",
    seed: int = 0,
    out_dir: Path,
) -> dict[str, Any]:
    """Run the full pipeline and write ``train.jsonl``/``eval.jsonl``/``lineage.json``.

    Returns ``{"diagnostics": [str, ...], "payload": {...}}`` — one diagnostic
    string per malformed line (for the caller to route to stderr) plus the
    result payload (paths + the same aggregate that lands in ``lineage.json``).
    """
    if schema not in KNOWN_SCHEMAS:
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"unknown schema {schema!r}; must be one of {sorted(KNOWN_SCHEMAS)}",
            remediation="pass --schema chat (the only schema refine dataset supports today)",
        )
    # Validate the split string early (before any I/O) so a bad --split fails
    # fast with a clean error, not after writing partial output.
    parse_split_ratio(split)

    valid_records, malformed = parse_export_jsonl(from_path)
    diagnostics = [
        f"refine: skipping malformed line {m['line']}: {'; '.join(m['errors'])}" for m in malformed
    ]

    kept_records, filtered_count = filter_records(valid_records, min_rating=min_rating)
    items, duplicates_removed = dedup_items(kept_records)
    train_items, eval_items = split_items(items, split=split, seed=seed)

    out_dir = Path(out_dir)
    train_path = out_dir / "train.jsonl"
    eval_path = out_dir / "eval.jsonl"
    lineage_path = out_dir / "lineage.json"

    train_text = _serialize_examples(train_items)
    eval_text = _serialize_examples(eval_items)
    train_sha256 = content_hash(train_text)
    eval_sha256 = content_hash(eval_text)

    lineage = build_lineage(
        train_items=train_items,
        eval_items=eval_items,
        valid_records=valid_records,
        input_count=len(valid_records) + len(malformed),
        malformed_count=len(malformed),
        filtered_count=filtered_count,
        duplicates_removed=duplicates_removed,
        min_rating=min_rating,
        split=split,
        seed=seed,
        train_sha256=train_sha256,
        eval_sha256=eval_sha256,
    )

    _atomic_write(train_path, train_text)
    _atomic_write(eval_path, eval_text)
    _atomic_write(lineage_path, json.dumps(lineage, ensure_ascii=False, indent=2) + "\n")

    payload = {
        "out": str(out_dir.resolve()),
        "train_file": str(train_path),
        "eval_file": str(eval_path),
        "lineage_file": str(lineage_path),
        "aggregate": lineage["aggregate"],
    }
    return {"diagnostics": diagnostics, "payload": payload}


def read_lineage(dataset_dir: Path) -> dict[str, Any]:
    """Read back ``<dataset_dir>/lineage.json``. Raises CliError if absent/corrupt."""
    lineage_path = Path(dataset_dir) / "lineage.json"
    if not lineage_path.is_file():
        raise CliError(
            code=EXIT_USER_ERROR,
            message=f"no lineage.json found in {dataset_dir}",
            remediation=(
                "run 'data-refinery refine dataset --out <dir>' first, or point --dataset "
                "at a directory it produced"
            ),
        )
    try:
        text = lineage_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CliError(
            code=EXIT_ENV_ERROR,
            message=f"{lineage_path} is not valid UTF-8: {exc}",
            remediation="the lineage.json is corrupt; re-run 'refine dataset' to regenerate it",
        ) from exc
    except OSError as exc:
        raise CliError(
            code=EXIT_ENV_ERROR,
            message=f"cannot read {lineage_path}: {exc.strerror or exc}",
            remediation="check permissions on the dataset directory",
        ) from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise CliError(
            code=EXIT_ENV_ERROR,
            message=f"corrupt lineage.json in {dataset_dir}: {exc.msg}",
            remediation="regenerate the dataset with 'data-refinery refine dataset'",
        ) from exc
